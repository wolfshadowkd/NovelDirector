"""章节策略层（P2 / P3）测试。

覆盖三层：
1. 纯函数：锚点窗口、场景功能位、收敛余量、锚点结算；
2. 校验器：三案同构判定、按 slack 的收敛要求；
3. 执行层接线：选定策略后重建锚点窗口、按策略预算重排场景、生成第一批选项。
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.schemas.arc_blueprint import (
    ChapterBlueprint,
    ChapterWaypoint,
    ExitHookSpec,
    GravityPull,
    SceneAffordance,
)
from app.schemas.chapter_strategy import (
    ChapterAnchor,
    ChapterStrategy,
    ChapterStrategyOptions,
    ConvergenceState,
    SceneSlot,
    anchor_closure,
    anchor_states,
    convergence_state,
    default_slot_plan,
    derive_anchor_window,
)
from app.schemas.execution_v3 import (
    CostPaidV3,
    DirectorOptionV3,
    DirectorOptionsOutputV3,
    DivergenceV3,
    DramaticIntentV3,
    InventoryOpV3,
    KnowledgeGainV3,
    StateDeltasV3,
)
from app.services import chapter_execution as ce
from app.services.chapter_strategy import (
    build_strategy_block,
    clamp_scene_budget,
    derive_anchor_pool,
    derive_default_strategy,
    scene_budget_range,
    settle_anchors,
    validate_convergence,
    validate_option_divergence,
    validate_strategy_anchors,
)


# ---------------------------------------------------------------------------
# 夹具
# ---------------------------------------------------------------------------


def _blueprint(estimated_turns: int = 3, waypoints: int = 3) -> ChapterBlueprint:
    return ChapterBlueprint(
        chapter_no=2,
        working_title="第二章 冷柜",
        chapter_goal="拿到能撑过今晚的食物",
        entry_premise="林巡在废弃厨房清点余粮",
        active_conflict_and_pressure="外面有搜捕队，天亮前必须离开",
        target_word_count=2400,
        estimated_turns=estimated_turns,
        involved_character_ids=["c1"],
        waypoints=[
            ChapterWaypoint(
                waypoint_id=f"wp_{i}",
                order=i,
                objective=f"完成第 {i} 件事的推进",
            )
            for i in range(1, waypoints + 1)
        ],
        gravity_pull=GravityPull(advance_thread_ids=["t1"]),
        director_freedom_space="怎么找、找的顺序",
        exit_hook=ExitHookSpec(hook_type="cliffhanger", hook_target="门外传来脚步"),
    )


def _strategy(budget: int = 3, anchor_ids: list[str] | None = None) -> ChapterStrategy:
    return ChapterStrategy(
        strategy_id="S1",
        title="先摸清再动手",
        chapter_goal="拿到食物并确认搜捕队的巡逻间隙",
        central_conflict="林巡要食物，巡逻队要清空这片街区，靠定点搜捕拦他",
        anchor_ids=anchor_ids if anchor_ids is not None else ["wp_1", "wp_2", "wp_3"],
        scene_budget=budget,
        scene_slots=default_slot_plan(budget),
        hook_target="门外的脚步停在门口没有离开",
        source="derived",
    )


def _option(
    option_id: str,
    *,
    fulfills: list[str] | None = None,
    cost_id: str = "",
    irreversible: bool = False,
    inventory: bool = True,
    knowledge: bool = True,
) -> DirectorOptionV3:
    deltas = StateDeltasV3(timeline_event_summary="发生了一件事")
    if inventory:
        deltas.inventory_ops.append(
            InventoryOpV3(action="gain", owner_character_id="c1", item_name="罐头")
        )
    if knowledge:
        deltas.knowledge_gains.append(
            KnowledgeGainV3(character_id="c1", fact_key="k1", fact="巡逻间隙是七分钟")
        )
    deltas.fulfills_waypoint_ids = list(fulfills or [])
    return DirectorOptionV3(
        option_id=option_id,
        strategy_type="advance_main",
        title=f"方案 {option_id} 的动作",
        scene_location="废弃厨房",
        turn_beat_outline=[
            f"方案{option_id}：他先贴着门听了一会儿",
            f"方案{option_id}：然后才动手翻找",
        ],
        risk_or_cost="体力消耗",
        dramatic_intent=DramaticIntentV3(dramatic_goal="活下去", emotional_shift="紧绷"),
        state_deltas=deltas,
        cost_paid=CostPaidV3(cost_id=cost_id, cost="一夜的睡眠", irreversible=irreversible),
        divergence=DivergenceV3(fulfills=list(fulfills or []), three_turns_later="他离开了厨房"),
    )


# ---------------------------------------------------------------------------
# 1. 锚点窗口与场景功能位
# ---------------------------------------------------------------------------


def test_anchor_windows_are_monotonic_and_end_on_last_scene():
    for budget in (2, 3, 4, 5):
        windows = [derive_anchor_window(i, 3, budget) for i in (1, 2, 3)]
        # 最早场不倒退
        assert [w[0] for w in windows] == sorted(w[0] for w in windows)
        # 截止场不倒退，且最后一个锚点的截止场正好是最后一场
        assert [w[1] for w in windows] == sorted(w[1] for w in windows)
        assert windows[-1][1] == budget
        for earliest, deadline in windows:
            assert 1 <= earliest <= deadline <= budget


def test_first_anchor_gets_one_scene_of_grace():
    """开场戏经常只是把读者放进现场，第一场就逼着落地第一个锚点会挤掉后文。"""
    assert derive_anchor_window(1, 3, 3) == [1, 2]
    assert derive_anchor_window(1, 3, 2) == [1, 2]


def test_default_slot_plan_always_opens_and_converges():
    for budget in range(2, 7):
        slots = default_slot_plan(budget)
        assert len(slots) == budget
        assert slots[0].kind == "open"
        assert slots[-1].kind == "converge"
        assert [s.index for s in slots] == list(range(1, budget + 1))
        assert all(s.function for s in slots)


def test_strategy_rejects_slot_count_mismatch():
    with pytest.raises(ValueError, match="场景功能位"):
        ChapterStrategy(
            strategy_id="S1",
            chapter_goal="g",
            central_conflict="c",
            scene_budget=3,
            scene_slots=[SceneSlot(index=1, kind="open"), SceneSlot(index=2, kind="converge")],
        )


def test_strategy_rejects_early_converge():
    with pytest.raises(ValueError, match="收束只能出现在最后一场"):
        ChapterStrategy(
            strategy_id="S1",
            chapter_goal="g",
            central_conflict="c",
            scene_budget=3,
            scene_slots=[
                SceneSlot(index=1, kind="open"),
                SceneSlot(index=2, kind="converge"),
                SceneSlot(index=3, kind="converge"),
            ],
        )


def test_scene_budget_range_allows_plus_minus_one():
    bp = _blueprint(estimated_turns=3)
    assert scene_budget_range(bp) == (2, 4)
    assert clamp_scene_budget(bp, 99) == 4
    assert clamp_scene_budget(bp, 0) == 2
    assert clamp_scene_budget(bp, "not-a-number") == 3


def test_derive_default_strategy_uses_blueprint_only():
    bp = _blueprint(estimated_turns=4, waypoints=2)
    strategy = derive_default_strategy(bp)
    assert strategy.scene_budget == 4
    assert strategy.source == "derived"
    assert strategy.chapter_goal == bp.chapter_goal
    assert strategy.hook_target == "门外传来脚步"
    assert [s.kind for s in strategy.scene_slots][0] == "open"


# ---------------------------------------------------------------------------
# 2. 收敛余量
# ---------------------------------------------------------------------------


def test_convergence_mode_follows_slack():
    pool = derive_anchor_pool(_blueprint(estimated_turns=3), scene_budget=3)
    strategy = _strategy(budget=3)
    modes = [
        convergence_state(strategy, pool, used_scenes=used, fulfilled_ids=set()).mode
        for used in (0, 1, 2)
    ]
    assert modes == ["free", "advance", "converge"]

    slack = convergence_state(strategy, pool, used_scenes=1, fulfilled_ids=set()).slack
    assert slack == 1


def test_convergence_tracks_anchor_status():
    pool = derive_anchor_pool(_blueprint(estimated_turns=3), scene_budget=3)
    strategy = _strategy(budget=3)

    fresh = convergence_state(strategy, pool, used_scenes=0, fulfilled_ids=set())
    assert fresh.due_anchor_ids == ["wp_1", "wp_2"]

    after_first = convergence_state(strategy, pool, used_scenes=1, fulfilled_ids={"wp_1"})
    assert "wp_1" not in after_first.remaining_anchor_ids
    assert "wp_3" in after_first.due_anchor_ids

    late = convergence_state(strategy, pool, used_scenes=2, fulfilled_ids={"wp_1"})
    assert late.mode == "converge"
    assert late.remaining_anchor_ids == ["wp_2", "wp_3"]


def test_anchor_states_marks_missed_only_after_window_closes():
    anchors = [ChapterAnchor(anchor_id="a1", label="", window=[1, 1])]
    assert anchor_states(anchors, used_scenes=0)[0].status == "due"
    # 第 1 场已经演完且没落地 → 窗口关闭
    assert anchor_states(anchors, used_scenes=1)[0].status == "missed"
    assert anchor_states(anchors, used_scenes=1, fulfilled_ids={"a1"})[0].status == "fulfilled"


# ---------------------------------------------------------------------------
# 3. 校验器
# ---------------------------------------------------------------------------


def test_validate_convergence_free_mode_never_blocks():
    state = ConvergenceState(
        scene_budget=4,
        used_scenes=0,
        slack=3,
        mode="free",
        next_scene=1,
        remaining_anchor_ids=["wp_1"],
    )
    assert validate_convergence([_option("A"), _option("B"), _option("C")], state) == []


def test_validate_convergence_advance_mode_needs_one_option_to_move():
    state = ConvergenceState(
        scene_budget=3,
        used_scenes=1,
        slack=1,
        mode="advance",
        next_scene=2,
        remaining_anchor_ids=["wp_2"],
    )
    idle = [_option("A"), _option("B"), _option("C")]
    errors = validate_convergence(idle, state)
    assert len(errors) == 1 and "都没有推进任何剩余锚点" in errors[0]

    moving = [_option("A", fulfills=["wp_2"]), _option("B"), _option("C")]
    assert validate_convergence(moving, state) == []


def test_validate_convergence_converge_mode_needs_every_option_to_land_one():
    state = ConvergenceState(
        scene_budget=3,
        used_scenes=2,
        slack=0,
        mode="converge",
        next_scene=3,
        remaining_anchor_ids=["wp_2", "wp_3"],
    )
    options = [
        _option("A", fulfills=["wp_2"]),
        _option("B"),
        _option("C", fulfills=["wp_3"]),
    ]
    errors = validate_convergence(options, state)
    assert len(errors) == 1 and "选项 B" in errors[0]


def test_divergence_rejects_identical_triples():
    a = _option("A", fulfills=["wp_1"], cost_id="cost_sleep")
    b = _option("B", fulfills=["wp_1"], cost_id="cost_sleep")
    errors = validate_option_divergence([a, b, _option("C", fulfills=["wp_2"], cost_id="x")])
    assert errors and "A/B" in errors[0]


def test_divergence_allows_empty_fulfills_when_cost_and_deltas_differ():
    """有些方案本场就是不推进锚点（纯铺垫），那时必须靠代价与状态增量区分开。"""
    plain = _option("A", fulfills=[], cost_id="cost_sleep", inventory=False, knowledge=True)
    other = _option("B", fulfills=[], cost_id="cost_trust", inventory=True, knowledge=False)
    assert validate_option_divergence([plain, other]) == []


def test_divergence_rejects_three_way_clones():
    clones = [_option(i, fulfills=["wp_1"], cost_id="c") for i in ("A", "B", "C")]
    errors = validate_option_divergence(clones)
    assert len(errors) == 3  # 三对两两相同


def test_strategy_anchor_validation_catches_unknown_ids():
    pool = derive_anchor_pool(_blueprint(), scene_budget=3)
    errors = validate_strategy_anchors([_strategy(anchor_ids=["wp_1", "wp_99"])], pool)
    assert errors and "wp_99" in errors[0]

    assert validate_strategy_anchors([_strategy()], pool) == []


def test_strategy_options_reject_same_goal_and_conflict():
    with pytest.raises(ValueError, match="不算三组策略"):
        ChapterStrategyOptions(
            strategies=[
                _strategy(),
                _strategy(),
            ]
        )


# ---------------------------------------------------------------------------
# 4. 锚点结算与章末压力
# ---------------------------------------------------------------------------


def test_anchor_closure_carries_unlanded_anchor_to_hook():
    pool = derive_anchor_pool(_blueprint(), scene_budget=3)
    settlement = settle_anchors(pool, used_scenes=3, fulfilled_ids={"wp_1"})
    closure = settlement["closure"]
    assert closure["all_must_hit_landed"] is False
    carried = {item["anchor_id"] for item in closure["carried_to_hook"]}
    assert carried == {"wp_2", "wp_3"}


def test_anchor_closure_marks_substituted_when_substitute_landed():
    anchors = [
        ChapterAnchor(anchor_id="a1", label="拿到钥匙", window=[1, 1], substitutes=["a2"]),
        ChapterAnchor(anchor_id="a2", label="从窗户进去", window=[1, 2]),
    ]
    states = anchor_states(anchors, used_scenes=2, fulfilled_ids={"a2"})
    closure = anchor_closure(anchors, states)
    assert closure["substituted"] == [
        {"anchor_id": "a1", "substitute_id": "a2", "label": "拿到钥匙"}
    ]
    assert closure["carried_to_hook"] == []
    assert closure["all_must_hit_landed"] is True


def test_anchor_closure_skips_non_must_hit():
    anchors = [ChapterAnchor(anchor_id="a1", label="可选支线", window=[1, 1], must_hit=False)]
    states = anchor_states(anchors, used_scenes=2, fulfilled_ids=set())
    closure = anchor_closure(anchors, states)
    assert closure["carried_to_hook"] == []
    assert closure["dropped"] == [{"anchor_id": "a1", "label": "可选支线"}]


# ---------------------------------------------------------------------------
# 5. 提示词
# ---------------------------------------------------------------------------


def test_strategy_block_states_slot_slack_and_missed_anchor():
    pool = derive_anchor_pool(_blueprint(), scene_budget=3)
    strategy = _strategy(budget=3)
    state = convergence_state(strategy, pool, used_scenes=2, fulfilled_ids={"wp_1"})
    block = build_strategy_block(strategy, state, pool, fulfilled_ids={"wp_1"})

    assert "本场功能位：converge" in block
    assert "slack=0" in block
    assert "第 3 / 3 场" in block
    assert "wp_1" in block and "已落地" in block

    # 窗口已过的锚点要给出改走方向，否则作者跑偏一次就再也到不了它
    missed_state = convergence_state(strategy, pool, used_scenes=2, fulfilled_ids={"wp_3"})
    assert missed_state.missed_anchor_ids == ["wp_1"]
    missed_block = build_strategy_block(
        strategy, missed_state, pool, fulfilled_ids={"wp_3"}
    )
    assert "窗口已过" in missed_block
    assert "不要再补演" in missed_block
    assert "改走" in missed_block


# ---------------------------------------------------------------------------
# 6. 执行层接线
# ---------------------------------------------------------------------------


def _ctx(estimated_turns: int = 3) -> dict:
    bp = _blueprint(estimated_turns=estimated_turns)
    return {
        "project_id": "p1",
        "chapter_id": "ch1",
        "chapter_no": bp.chapter_no,
        "working_title": bp.working_title,
        "blueprint": bp,
        "runtime_state": None,
        "contract": {},
        "bible": {},
        "architecture": {},
        "previous_chapter_tail": "",
        "current_turn": 1,
        "estimated_turns": estimated_turns,
        "target_word_count": bp.target_word_count,
        "current_chars": 0,
        "current_hanzi": 0,
        "pending_waypoints": [w.model_dump(mode="json") for w in bp.waypoints],
        "completed_waypoints": [],
        "freedom_space": bp.director_freedom_space,
        "exit_hook": bp.exit_hook.model_dump(mode="json"),
        "current_options": [],
        "turn_history": [],
        "scene_summaries": [],
        "full_prose": "",
        "status": "in_progress",
        "review_result": None,
        "gate_detail": None,
        "editor_result": None,
        "reconciliation_result": None,
        "chapter_snapshot": None,
        "is_committed": False,
        "state_version": 0,
    }


def test_ensure_strategy_derives_without_model_call():
    ctx = _ctx()
    strategy = ce.ensure_chapter_strategy(ctx)
    assert strategy.source == "derived"
    assert ctx["chapter_strategy"]["strategy_id"] == "S0"
    assert len(ctx["anchor_pool"]) == 3
    assert ctx["strategy_source"] == "derived"


def test_fulfilled_anchor_ids_reads_deltas_and_completed_waypoints():
    ctx = _ctx()
    ctx["turn_history"] = [
        {"state_deltas": {"fulfills_waypoint_ids": ["wp_1"]}},
        {"state_deltas": {"fulfills_waypoint_ids": []}},
    ]
    ctx["completed_waypoints"] = [{"waypoint_id": "wp_2"}]
    assert ce._fulfilled_anchor_ids(ctx) == {"wp_1", "wp_2"}


def test_convergence_for_ctx_counts_summaries_as_scenes():
    ctx = _ctx()
    ce.ensure_chapter_strategy(ctx)
    ctx["scene_summaries"] = [{"summary": "s1"}, {"summary": "s2"}]
    conv = ce._convergence_for_ctx(ctx)
    assert conv.used_scenes == 2
    assert conv.mode == "converge"


@pytest.mark.asyncio
async def test_select_strategy_rebuilds_windows_and_budget(monkeypatch):
    ctx = _ctx(estimated_turns=3)
    ce._EXECUTION_STATE_CACHE["p1:ch1"] = ctx
    ce.ensure_chapter_strategy(ctx)

    chosen = _strategy(budget=4, anchor_ids=["wp_1", "wp_2"])
    ctx["strategy_options"] = [ce.summarize_strategy(chosen)]

    option = _option("A", fulfills=["wp_1"])
    generate = AsyncMock(return_value=[option])
    monkeypatch.setattr(ce, "_persist_checkpoint", AsyncMock())
    monkeypatch.setattr(ce, "generate_director_turn_options", generate)
    monkeypatch.setattr(ce, "get_or_create_execution_context", AsyncMock(return_value="view"))

    out = await ce.select_chapter_strategy(AsyncMock(), "p1", "ch1", "S1")

    assert out == "view"
    assert ctx["estimated_turns"] == 4
    assert ctx["strategy_source"] == "user"
    assert ctx["chapter_strategy"]["scene_budget"] == 4
    assert ctx["current_options"] == [option.model_dump(mode="json")]
    # 策略没点名的锚点不再算"必须落地"，否则它会一直被算进收敛要求里
    must_hit = {a["anchor_id"]: a["must_hit"] for a in ctx["anchor_pool"]}
    assert must_hit == {"wp_1": True, "wp_2": True, "wp_3": False}
    # 预算变成 4 场，最后一个锚点的截止场必须是第 4 场
    windows = {a["anchor_id"]: a["window"] for a in ctx["anchor_pool"]}
    assert windows["wp_3"][1] == 4
    generate.assert_awaited_once()

    ce._EXECUTION_STATE_CACHE.pop("p1:ch1", None)


@pytest.mark.asyncio
async def test_select_strategy_never_shrinks_below_played_scenes(monkeypatch):
    ctx = _ctx(estimated_turns=4)
    ce._EXECUTION_STATE_CACHE["p1:ch1"] = ctx
    ce.ensure_chapter_strategy(ctx)
    ctx["scene_summaries"] = [{"summary": f"s{i}"} for i in range(3)]
    ctx["strategy_options"] = [ce.summarize_strategy(_strategy(budget=2))]

    monkeypatch.setattr(ce, "_persist_checkpoint", AsyncMock())
    monkeypatch.setattr(ce, "generate_director_turn_options", AsyncMock(return_value=[]))
    monkeypatch.setattr(ce, "get_or_create_execution_context", AsyncMock(return_value="view"))

    await ce.select_chapter_strategy(AsyncMock(), "p1", "ch1", "S1")

    # 已经演了 3 场，预算不能掉到 3 以下，否则已写好的场次会被挤出本章
    assert ctx["estimated_turns"] >= 3
    assert len(ctx["chapter_strategy"]["scene_slots"]) == ctx["estimated_turns"]
    assert ctx["chapter_strategy"]["scene_slots"][-1]["kind"] == "converge"

    ce._EXECUTION_STATE_CACHE.pop("p1:ch1", None)


@pytest.mark.asyncio
async def test_strategy_failure_falls_back_instead_of_blocking_chapter(monkeypatch):
    ctx = _ctx()
    ce._EXECUTION_STATE_CACHE["p1:ch1"] = ctx
    ce.ensure_chapter_strategy(ctx)

    async def boom(*_a, **_k):
        raise RuntimeError("model down")

    monkeypatch.setattr(ce, "generate_chapter_strategies", boom)

    options = await ce.generate_chapter_strategy_options(AsyncMock(), "p1", "ch1")

    # 拿不到模型结果就退回当前策略——作者点"生成策略"是为了更好，不是为了才能开始写
    assert len(options) == 1
    assert options[0]["strategy_id"] == "S0"
    assert "model down" in ctx["strategy_error"]

    ce._EXECUTION_STATE_CACHE.pop("p1:ch1", None)


def test_strategy_pending_is_pure_and_never_calls_model():
    """判据是纯函数：只看开关 / 是否选过 / 是否开演，不做任何生成。

    这条是"进导演台不自动推演"的核心保证——`get_or_create_execution_context`
    只调用它，因此打开章节永远是一次读库，不是一次 3~5 分钟的模型调用。
    """
    ctx = _ctx()
    ce.ensure_chapter_strategy(ctx)

    with patch.object(ce.settings, "chapter_strategy_enabled", True):
        # 一章没演、作者也没选过 → 待定
        assert ce._strategy_pending(ctx) is True
        # 已经生成过三组也只是"待选"，仍然拦着场景选项
        ctx["strategy_options"] = [{"strategy_id": "S1"}, {"strategy_id": "S2"}]
        assert ce._strategy_pending(ctx) is True
        # 作者亲手选过 → 已定
        ctx["strategy_source"] = "user"
        assert ce._strategy_pending(ctx) is False
        # 演过一场 → 已定（这时再让作者"选策略"等于把已写好的场次挂到新框架下）
        ctx["strategy_source"] = "derived"
        ctx["scene_summaries"] = [{"summary": "s1"}]
        assert ce._strategy_pending(ctx) is False

    # 开关关掉时整套策略层都不介入，直接按老流程出场景
    fresh = _ctx()
    ce.ensure_chapter_strategy(fresh)
    with patch.object(ce.settings, "chapter_strategy_enabled", False):
        assert ce._strategy_pending(fresh) is False


@pytest.mark.asyncio
async def test_opening_chapter_does_not_auto_generate_anything(monkeypatch):
    """打开章节（含切 tab 回来）必须是纯读：策略和场景都不能自动生成。

    以前这里会自动打两次模型，于是"点进导演台看一眼"要等 3~5 分钟，
    还会把在途的生成任务挤掉。
    """
    ctx = _ctx()
    ce.ensure_chapter_strategy(ctx)
    ce._EXECUTION_STATE_CACHE["p1:ch1"] = ctx

    strategies = AsyncMock()
    options = AsyncMock()
    monkeypatch.setattr(ce, "generate_chapter_strategy_options", strategies)
    monkeypatch.setattr(ce, "generate_director_turn_options", options)
    # 上下文已在缓存里，只剩"读章节行 + 读蓝图"这一处 DB 访问
    monkeypatch.setattr(
        ce,
        "_load_chapter_and_blueprint",
        AsyncMock(return_value=({"status": "ready_to_render"}, ctx["blueprint"])),
    )
    # 字数口径会读 platform_profiles / projects.chapter_word_target，是纯 SQL
    # （不打模型），但这条用例喂的是裸 AsyncMock session，直接桩掉。
    monkeypatch.setattr(
        ce,
        "_length_plan_for",
        AsyncMock(return_value=None),
    )

    with patch.object(ce.settings, "chapter_strategy_enabled", True):
        view = await ce.get_or_create_execution_context(AsyncMock(), "p1", "ch1")

    strategies.assert_not_awaited()
    options.assert_not_awaited()
    # 但界面仍要知道"该先定策略"，否则作者会以为章节坏了
    assert view.strategy_pending_selection is True
    assert view.current_options == []
    assert view.chapter_strategy is not None

    ce._EXECUTION_STATE_CACHE.pop("p1:ch1", None)


@pytest.mark.asyncio
async def test_options_refuse_until_strategy_chosen(monkeypatch):
    """策略没定就生成场景，等于让三个方案先于「这一章要论证什么」出现。"""
    ctx = _ctx()
    ce._EXECUTION_STATE_CACHE["p1:ch1"] = ctx
    ce.ensure_chapter_strategy(ctx)
    ctx["strategy_options"] = [{"strategy_id": "S1"}, {"strategy_id": "S2"}]

    # conftest 默认把策略层关掉（让老用例走老路径），这条要显式打开
    with patch.object(ce.settings, "chapter_strategy_enabled", True):
        with pytest.raises(ce.Conflict, match="还没选定章节策略"):
            await ce.generate_director_turn_options(AsyncMock(), "p1", "ch1")

    ce._EXECUTION_STATE_CACHE.pop("p1:ch1", None)


@pytest.mark.asyncio
async def test_generate_strategies_stores_options_in_context(monkeypatch):
    ctx = _ctx(estimated_turns=3)
    ce._EXECUTION_STATE_CACHE["p1:ch1"] = ctx
    ce.ensure_chapter_strategy(ctx)

    first = _strategy(budget=3)
    other = ChapterStrategy(
        strategy_id="S2",
        title="一路加压不回头",
        chapter_goal="天亮前冲出街区",
        central_conflict="他要活着出去，街区封锁线要把他留在里面，靠逐段收缩拦他",
        anchor_ids=["wp_1", "wp_2", "wp_3"],
        scene_budget=4,
        scene_slots=default_slot_plan(4),
    )

    async def fake_generate(*_a, **_k):
        return [first, other]

    monkeypatch.setattr(ce, "generate_chapter_strategies", fake_generate)

    options = await ce.generate_chapter_strategy_options(AsyncMock(), "p1", "ch1")

    assert [o["strategy_id"] for o in options] == ["S1", "S2"]
    assert ctx["strategy_options"] == options
    # 场景功能位要以可读形式展开，前端直接画，不再自己拼词表
    assert [s["kind"] for s in options[1]["slot_plan"]] == ["open", "probe", "escalate", "converge"]

    ce._EXECUTION_STATE_CACHE.pop("p1:ch1", None)


# ---------------------------------------------------------------------------
# 7. Director 接线
# ---------------------------------------------------------------------------


def test_director_prompt_carries_strategy_block():
    from app.services.director_v3 import build_director_user_prompt

    pool = derive_anchor_pool(_blueprint(), scene_budget=3)
    strategy = _strategy(budget=3)
    state = convergence_state(strategy, pool, used_scenes=1, fulfilled_ids={"wp_1"})
    block = build_strategy_block(strategy, state, pool, fulfilled_ids={"wp_1"})

    prompt = build_director_user_prompt(
        chapter_no=2,
        chapter_title="第二章 冷柜",
        current_turn=2,
        estimated_turns=3,
        chapter_blueprint=_blueprint(),
        runtime_state={"world_snapshot": {}, "narrative_tracker": {}},
        contract={},
        strategy_block=block,
    )
    assert "本章策略（已选定" in prompt
    # 策略段必须排在回合调度坐标之前：导演台最容易犯的错是越位演后面场次的戏
    assert prompt.index("本章策略") < prompt.index("回合调度坐标")


@pytest.mark.asyncio
async def test_director_retries_when_convergence_unsatisfied(monkeypatch):
    """最后一场三个方案都没落地锚点时必须打回重试，而不是放行一个收不住的结尾。"""
    from app.services import director_v3

    pool = derive_anchor_pool(_blueprint(), scene_budget=3)
    state = convergence_state(_strategy(budget=3), pool, used_scenes=2, fulfilled_ids={"wp_1"})
    idle = DirectorOptionsOutputV3(options=[_option(i) for i in ("A", "B", "C")])

    calls: list[int] = []

    async def fake_chat(**_kwargs):
        calls.append(1)
        response = AsyncMock()
        response.parsed_json = idle
        response.provider = "fake"
        return response

    monkeypatch.setattr(director_v3.model_gateway, "chat_completion", fake_chat)

    with pytest.raises(director_v3.HardValidationFailed, match="雷同"):
        await director_v3.generate_director_options_v3(
            AsyncMock(),
            chapter_no=2,
            chapter_title="第二章",
            current_turn=3,
            estimated_turns=3,
            chapter_blueprint=_blueprint(),
            runtime_state={"world_snapshot": {}, "narrative_tracker": {}},
            contract={},
            convergence=state,
        )

    # 两次都收不住 → 报错让作者换一批，而不是给他一个必然烂尾的结尾
    assert len(calls) == 2


# ---------------------------------------------------------------------------
# 8. 断点：策略必须与锚点一起存活
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_checkpoint_round_trips_strategy_and_anchor_pool(session_factory):
    """断点不存策略，恢复后锚点窗口会按 `estimated_turns` 重算一遍，
    作者看到的余量会莫名其妙变一次。"""
    from sqlalchemy import text

    from app.db.session import fetch_one

    project_id = "00000000-0000-0000-0000-0000000000aa"
    chapter_id = "00000000-0000-0000-0000-0000000000bb"
    async with session_factory() as session:
        await session.execute(
            text(
                "INSERT INTO projects (id, user_id, title, seed_idea) "
                "VALUES (:pid, '00000000-0000-0000-0000-000000000001', '断点测试', '一句话')"
            ),
            {"pid": project_id},
        )
        await session.execute(
            text(
                "INSERT INTO chapters (id, project_id, chapter_no, title) "
                "VALUES (:cid, :pid, 1, '第一章')"
            ),
            {"cid": chapter_id, "pid": project_id},
        )
        await session.commit()

        ctx = _ctx(estimated_turns=3)
        ctx["chapter_id"] = chapter_id
        ctx["project_id"] = project_id
        strategy = ce.ensure_chapter_strategy(ctx)
        ctx["strategy_source"] = "user"
        ctx["strategy_pending_selection"] = False
        ctx["estimated_turns"] = strategy.scene_budget

        await ce._persist_checkpoint(session, project_id, chapter_id, ctx)
        await session.commit()

        row = await fetch_one(
            session,
            "SELECT state FROM chapter_execution_checkpoints WHERE chapter_id = :cid",
            cid=chapter_id,
        )
        assert row is not None

        restored: dict = {
            "chapter_id": chapter_id,
            "project_id": project_id,
            "status": "in_progress",
            "estimated_turns": 3,
        }
        assert await ce._restore_checkpoint(session, restored) is True
        assert restored["chapter_strategy"]["strategy_id"] == strategy.strategy_id
        assert len(restored["anchor_pool"]) == 3
        assert restored["strategy_source"] == "user"


@pytest.mark.asyncio
async def test_select_strategy_reports_option_failure_without_losing_the_choice(monkeypatch):
    """策略选好了、场景方案没生成出来：策略必须保留，原因必须带回去。

    2026-11-26 23:32 的真实故障：作者选了策略，后端存好策略后生成方案连续两次
    被判"三案同构"，整个请求返回 422，前端把响应丢掉——页面还停在"选策略"那一屏，
    作者看到的是"点了没反应"，而服务端的策略其实已经变了（刷新才看得出）。
    """
    ctx = _ctx(estimated_turns=3)
    ce._EXECUTION_STATE_CACHE["p1:ch1"] = ctx
    ce.ensure_chapter_strategy(ctx)
    ctx["strategy_options"] = [ce.summarize_strategy(_strategy(budget=3))]

    from app.core.errors import HardValidationFailed

    async def boom(**_kwargs):
        raise HardValidationFailed("场景导演台: 三个方案过于雷同，已连续两次打回。")

    monkeypatch.setattr(ce, "_persist_checkpoint", AsyncMock())
    monkeypatch.setattr(ce, "generate_director_turn_options", boom)
    monkeypatch.setattr(ce, "get_or_create_execution_context", AsyncMock(return_value="view"))

    out = await ce.select_chapter_strategy(AsyncMock(), "p1", "ch1", "S1")

    assert out == "view", "方案生成失败不该让整个选策略请求失败"
    assert ctx["strategy_source"] == "user", "策略必须留下"
    assert ctx["current_options"] == []
    assert "过于雷同" in ctx["option_generation_error"]

    ce._EXECUTION_STATE_CACHE.pop("p1:ch1", None)


@pytest.mark.asyncio
async def test_select_strategy_clears_a_previous_option_error(monkeypatch):
    ctx = _ctx(estimated_turns=3)
    ce._EXECUTION_STATE_CACHE["p1:ch1"] = ctx
    ce.ensure_chapter_strategy(ctx)
    ctx["strategy_options"] = [ce.summarize_strategy(_strategy(budget=3))]
    ctx["option_generation_error"] = "上一次失败了"

    monkeypatch.setattr(ce, "_persist_checkpoint", AsyncMock())
    monkeypatch.setattr(
        ce, "generate_director_turn_options", AsyncMock(return_value=[_option("A")])
    )
    monkeypatch.setattr(ce, "get_or_create_execution_context", AsyncMock(return_value="view"))

    await ce.select_chapter_strategy(AsyncMock(), "p1", "ch1", "S1")

    assert ctx["option_generation_error"] == ""

    ce._EXECUTION_STATE_CACHE.pop("p1:ch1", None)


def test_divergence_names_the_real_defect_when_nobody_pays_a_cost():
    """两个方案都没写 cost_id 时，光说「同构」等于让模型回去改标题。

    2026-11-26 的真实日志：三个方案的 `cost_paid.cost_id` 全为空，只有一段
    描述性的 cost 文本，于是「代价类型」这一维在引擎里恒为 reversible——
    模型以为它们付了不同的代价，引擎看到的是同一个。
    """
    clones = [_option(i, fulfills=["wp_1"], inventory=False, knowledge=False) for i in ("A", "B", "C")]
    errors = validate_option_divergence(clones)
    assert len(errors) == 3, "三对两两同构"
    assert all("同构选项" in e for e in errors)
    assert all("cost_paid.cost_id" in e for e in errors), "必须点出真正缺的东西"


def test_any_one_differing_dimension_is_enough_to_pass():
    """判同构看的是三元组**全等**：锚点、代价、状态增量任一项不同就算区分开了。

    这条是语义基线——如果哪天有人把它改成「三维都必须不同」，纯铺垫型方案
    （不推进锚点）就会被永久判死。
    """
    a = _option("A", cost_id="cost_01", fulfills=["wp_1"])
    b = _option("B", cost_id="cost_01", fulfills=["wp_1"], inventory=False)
    assert validate_option_divergence([a, b]) == []


def test_divergence_calls_out_a_reused_cost_id():
    """同一个 id 打三遍也是一张牌。只说「同构」模型不知道该动代价。"""
    a = _option("A", cost_id="cost_01", fulfills=["wp_1"])
    b = _option("B", cost_id="cost_01", fulfills=["wp_1"])
    errors = validate_option_divergence([a, b])
    assert "cost_paid.cost_id = cost_01" in errors[0]
    assert "同一张牌" in errors[0]


# ---------------------------------------------------------------------------
# 6.5 代价 id：提示词要说清、重试要贴清单
# ---------------------------------------------------------------------------


def _pressure():
    from app.schemas.pressure import ChapterPressure, CostEntry

    return ChapterPressure(
        chapter_no=3,
        active_antagonist_id="ant_01",
        available_costs=[
            CostEntry(cost_id="cost_01", action="使用机制", cost="忘记顾言的名字", irreversible=True),
            CostEntry(cost_id="cost_02", action="救人", cost="暴露藏身点"),
        ],
    )


def test_director_prompt_demands_the_cost_id_not_the_prose():
    """提示词只说「取自代价表；没有则留空」，模型就真的留空了。

    引擎按 id 判代价类型，留空 = 三案同一个代价 = 同构打回。所以提示词必须
    把「填冒号前的 id、三案各不相同」写成硬约束。
    """
    from app.services.director_v3 import DIRECTOR_SYSTEM_PROMPT

    assert "cost_paid.cost_id" in DIRECTOR_SYSTEM_PROMPT
    assert "各不相同" in DIRECTOR_SYSTEM_PROMPT
    assert "取自代价表；没有则留空" not in DIRECTOR_SYSTEM_PROMPT


def test_available_cost_ids_lists_what_is_left():
    from app.services.director_v3 import _available_cost_ids

    assert _available_cost_ids(_pressure()) == ["cost_01", "cost_02"]
    assert _available_cost_ids(None) == []


def test_available_cost_ids_survives_an_exhausted_ledger():
    """账本打空时 `next_available` 会抛 PressureExhausted——重试提示写不全，
    不该把一次正常的生成升级成 500。"""
    from app.schemas.pressure import SpentMaterial
    from app.services.director_v3 import _available_cost_ids

    cp = _pressure()
    cp.escalation_ladder = []
    cp.spent = [
        SpentMaterial(turn_no=1, actor="刀疤", method="正面拦截", cost=c.cost)
        for c in cp.available_costs
    ]
    assert _available_cost_ids(cp) == []


@pytest.mark.asyncio
async def test_retry_message_pastes_the_cost_ids(monkeypatch):
    """回灌时说「请引用代价 id」而手里没有清单，模型会自己编一个 id 出来。"""
    from app.services import director_v3

    prompts: list[str] = []
    idle = DirectorOptionsOutputV3(options=[_option(i, fulfills=["wp_1"]) for i in ("A", "B", "C")])

    async def fake_chat(**kwargs):
        prompts.append(kwargs["messages"][-1]["content"])
        response = AsyncMock()
        response.parsed_json = idle
        response.provider = "fake"
        return response

    monkeypatch.setattr(director_v3.model_gateway, "chat_completion", fake_chat)

    with pytest.raises(director_v3.HardValidationFailed):
        await director_v3.generate_director_options_v3(
            AsyncMock(),
            chapter_no=3,
            chapter_title="第三章",
            current_turn=1,
            estimated_turns=3,
            chapter_blueprint=_blueprint(),
            runtime_state={"world_snapshot": {}, "narrative_tracker": {}},
            contract={},
            chapter_pressure=_pressure(),
        )

    assert len(prompts) == 2
    assert "`cost_01`" in prompts[1] and "`cost_02`" in prompts[1]


def test_divergence_stops_asking_for_distinct_ids_when_the_deck_is_too_small():
    """牌池只有两张时，「让每个方案取一个不同的代价 id」是做不到的。

    2026-11-27 第 3 回合：`next_available` 只剩升级牌 `esc_1`，三个方案全填
    `esc_1`，校验器每次都要求"各用不同的 id"，模型照着改、改不出来、再撞，
    连续两次打回 → 422。打回理由必须改成它做得到的事。
    """
    a = _option("A", cost_id="esc_1", fulfills=["wp_1"])
    b = _option("B", cost_id="esc_1", fulfills=["wp_1"])
    c = _option("C", cost_id="esc_1", fulfills=["wp_1"])
    errors = validate_option_divergence([a, b, c], cost_ids=["cost_01", "esc_1"])
    assert len(errors) == 3, "三对两两同构"
    assert all("别再改代价 id" in e for e in errors)
    assert all("状态增量" in e for e in errors)
    assert all("各取一个不同的代价 id" not in e for e in errors)


def test_divergence_still_asks_for_distinct_ids_when_the_deck_is_big_enough():
    """牌够用时，换一张牌就是最省事的修法，别把它往"改锚点"上引。"""
    a = _option("A", cost_id="cost_01", fulfills=["wp_1"])
    b = _option("B", cost_id="cost_01", fulfills=["wp_1"])
    errors = validate_option_divergence(
        [a, b], cost_ids=["cost_01", "cost_02", "cost_03"]
    )
    assert len(errors) == 1
    assert "请让每个方案取一个不同的代价 id" in errors[0]


def test_different_facts_are_enough_to_tell_two_options_apart():
    """三个方案让主角知道了**不同的事**，就不该判同构。

    旧指纹只记种类（`know`）：终章回合三个方案必须落同一批锚点、牌又只剩两张，
    "种类"这一维救不了场，只能一路判死。具体到"知道了什么"才是读者能感到的差别。
    """
    from app.schemas.execution_v3 import KnowledgeGainV3

    a = _option("A", cost_id="esc_1", fulfills=["wp_1"], knowledge=False)
    b = _option("B", cost_id="esc_1", fulfills=["wp_1"], knowledge=False)
    a.state_deltas.knowledge_gains.append(
        KnowledgeGainV3(character_id="c1", fact_key="rule_countdown", fact="倒计时按白化速度走")
    )
    b.state_deltas.knowledge_gains.append(
        KnowledgeGainV3(character_id="c1", fact_key="clerk_hides_terms", fact="条文官会藏条款")
    )
    assert validate_option_divergence([a, b], cost_ids=["esc_1"]) == []


# ---------------------------------------------------------------------------
# 7. v4.0 收尾判定：字数窗口 + 钩子就绪 + 回合软预算
# ---------------------------------------------------------------------------


def _exit_chapter() -> ChapterBlueprint:
    return ChapterBlueprint(
        chapter_no=1,
        working_title="第一章 断墙带",
        chapter_goal="在围追堵截中拿到旧军表",
        entry_premise="追兵从两侧压近",
        active_conflict_and_pressure="时间与地形的双重挤压",
        target_word_count=2500,
        estimated_turns=3,
        scene_affordances=[
            SceneAffordance(affordance_id="af_exit", kind="exit", label="半塌窄道石缝"),
            SceneAffordance(affordance_id="af_watch", kind="opportunity", label="排水沟里的反光物件"),
            SceneAffordance(affordance_id="af_press", kind="pressure", label="稽核队从另一侧压近"),
        ],
        gravity_pull=GravityPull(advance_thread_ids=["t1"]),
        director_freedom_space="先碰哪张要素",
        exit_hook=ExitHookSpec(hook_type="cliffhanger", hook_target="应急灯只剩 40 分钟"),
    )


def _exit_ctx() -> dict:
    bp = _exit_chapter()
    return {
        **_ctx(),
        "blueprint": bp,
        "chapter_no": bp.chapter_no,
        "estimated_turns": bp.estimated_turns,
        "pending_waypoints": [],
        "exit_hook": bp.exit_hook.model_dump(mode="json"),
    }


def test_affordance_pool_has_no_order():
    """局面要素无先后：每个锚点的窗口都是整章，先碰哪张都一样合法。"""
    bp = _exit_chapter()
    pool = derive_anchor_pool(bp, scene_budget=4)
    assert [a.anchor_id for a in pool] == ["af_exit", "af_watch", "af_press"]
    assert all(a.window == [1, 4] for a in pool)
    # 要素不是「必须落地」——作者完全可以绕开它走别的路
    assert not any(a.must_hit for a in pool)


def test_affordance_pool_keeps_waypoint_windows_for_legacy_blueprints():
    """旧蓝图没有要素时退回按比例摊窗口：打开旧章节不该发现窗口全变成整章。"""
    bp = _blueprint(estimated_turns=3)
    pool = derive_anchor_pool(bp, scene_budget=3)
    # 与 `derive_anchor_window` 一致：截止场按比例摊开，最后一个锚点截止于最后一场
    assert [a.window for a in pool] == [
        derive_anchor_window(i, 3, 3) for i in (1, 2, 3)
    ]


def test_exit_needs_both_word_window_and_a_hook():
    from app.schemas.arc_blueprint import WordWindow
    from app.schemas.chapter_strategy import evaluate_exit

    window = WordWindow(min=1800, max=3200, target=2500)

    # 700 字就达成局面：不许切章，否则发出去是残章
    early = evaluate_exit(
        current_chars=700, used_scenes=1, scene_budget=3,
        word_window=window, hook=(False, ()),
    )
    assert not early.can_close and early.short
    assert "字数还差" in early.reason

    # 字数够了，但结尾干净得像收尾：也不许切
    clean = evaluate_exit(
        current_chars=2400, used_scenes=3, scene_budget=3,
        word_window=window, hook=(False, ()),
    )
    assert not clean.can_close
    assert "钩子" in clean.reason

    # 字数进窗口 + 钩子成立 = 可以收
    ok = evaluate_exit(
        current_chars=2400, used_scenes=3, scene_budget=3,
        word_window=window, hook=(True, ("代价未偿：砍骨刀",)),
    )
    assert ok.can_close and ok.hook_ready
    assert ok.hook_reasons == ["代价未偿：砍骨刀"]


def test_hook_ready_ignores_anchors_landed_in_earlier_scenes():
    """钩子看的是**最近一场**：第 1 场注册的秘密早就被前面几场消化掉了。"""
    from app.schemas.chapter_strategy import hook_ready

    anchors = [ChapterAnchor(anchor_id="af_watch", must_hit=False)]
    first = ce.TurnExecutionRecord(
        turn_no=1, selected_option=_option("A"), scene_text="", word_count=0,
        state_deltas=StateDeltasV3(timeline_event_summary="知道了一个秘密"),
    )
    first.state_deltas.knowledge_gains.append(
        KnowledgeGainV3(character_id="c1", fact_key="secret_order", fact="稽核队要活捉")
    )
    calm = ce.TurnExecutionRecord(
        turn_no=2, selected_option=_option("B"), scene_text="", word_count=0,
        state_deltas=StateDeltasV3(timeline_event_summary="跑到了墙外"),
    )
    ready, _ = hook_ready([first, calm], anchors, states=[], same_scene=set())
    assert not ready

    ready, reasons = hook_ready([first], anchors, states=[], same_scene=set())
    assert ready and "秘密外泄" in reasons[0]


def test_hook_ready_accepts_an_unpaid_cost_in_the_last_scene():
    from app.schemas.chapter_strategy import hook_ready

    anchors = [ChapterAnchor(anchor_id="wp_keep", must_hit=True)]
    cost = ce.TurnExecutionRecord(
        turn_no=2, selected_option=_option("C"), scene_text="", word_count=0,
        state_deltas=StateDeltasV3(timeline_event_summary="丢了背包"),
    )
    cost.state_deltas.inventory_ops.append(
        InventoryOpV3(action="lose", owner_character_id="c1", item_name="砍骨刀")
    )
    ready, reasons = hook_ready(
        [cost], anchors, states=[], same_scene={"wp_keep"}
    )
    assert ready and "代价未偿" in reasons[0]


def test_hook_ready_counts_unlanded_must_hit_anchors():
    from app.schemas.chapter_strategy import hook_ready

    anchors = [
        ChapterAnchor(anchor_id="wp_1", must_hit=True),
        ChapterAnchor(anchor_id="wp_2", must_hit=True),
    ]
    calm = ce.TurnExecutionRecord(
        turn_no=1, selected_option=_option("A"), scene_text="", word_count=0,
        state_deltas=StateDeltasV3(timeline_event_summary="什么都没发生"),
    )
    # 两条都必须落地，一条都没落：未完成本身就是下一章的引力
    ready, _ = hook_ready([calm], anchors, states=[], same_scene=set())
    assert ready
    # 都落完了，又没有代价/秘密，这一场就收得太干净
    ready, _ = hook_ready([calm], anchors, states=[], same_scene={"wp_1", "wp_2"})
    assert not ready


def test_clock_guard_detection_reads_timeline_guards():
    from app.schemas.chapter_strategy import clock_guard_ids

    contract = {
        "timeline_guards": [
            {"guard_id": "tg_power", "blocking_rule": "应急灯只剩 40 分钟，之后全黑"},
            {"guard_id": "tg_quiet", "event_description": "哨塔换班"},
        ]
    }
    assert clock_guard_ids(contract) == {"tg_power"}


def test_exit_state_for_ctx_refuses_to_close_a_short_chapter():
    ctx = _exit_ctx()
    ce.ensure_chapter_strategy(ctx)
    ctx["full_prose"] = "很" * 600
    ctx["current_chars"] = 600
    state = ce._exit_state_for_ctx(ctx)
    assert not state.can_close and state.short
    assert state.word_window.min == 1875  # 2500 × 0.75


@pytest.mark.asyncio
async def test_chapter_does_not_end_because_the_turn_budget_ran_out(monkeypatch):
    """死穴：回合数用完就切章。字数没到窗口时，下一场必须是第 4 场，而不是完成。"""
    ctx = _exit_ctx()
    ctx["turn_history"] = [
        {"turn_no": i, "state_deltas": {"fulfills_waypoint_ids": []}}
        for i in range(1, 4)
    ]
    ctx["current_turn"] = 3
    # 当前一批选项：确认这次执行是"选 A"，而不是"没有选项"
    ctx["current_options"] = [_option("A").model_dump(mode="json")]
    ce._EXECUTION_STATE_CACHE["p1:ch1"] = ctx
    ce.ensure_chapter_strategy(ctx)

    monkeypatch.setattr(
        ce, "apply_state_deltas_v3", lambda *_a, **_k: None
    )
    monkeypatch.setattr(ce, "get_or_create_execution_context", AsyncMock(return_value="view"))
    monkeypatch.setattr(ce, "_persist_checkpoint", AsyncMock())
    monkeypatch.setattr(ce, "generate_director_turn_options", AsyncMock(return_value=[]))
    scene = SimpleNamespace(
        summary="他贴着墙根爬出断墙带，铁皮片还在内衬里。",
        end_state="秦九退到断墙带外沿",
        beats=[],
        model_dump=lambda **_k: {"summary": "他贴着墙根爬出断墙带。"},
    )
    monkeypatch.setattr(ce, "summarize_turn_scene_v3", AsyncMock(return_value=scene))
    monkeypatch.setattr(
        ce, "_required_new_events", lambda *_a, **_k: []
    )
    monkeypatch.setattr(
        ce,
        "_chapter_pressure_for",
        AsyncMock(return_value=None),
    )
    try:
        await ce.execute_turn_select_and_render(
            AsyncMock(), "p1", "ch1", option_id="A"
        )
    except Exception:  # noqa: BLE001 - 下游预生成选项在单测里失败，状态机已推进
        pass
    assert ctx["status"] == "in_progress"
    assert ctx["current_turn"] == 4

    ce._EXECUTION_STATE_CACHE.pop("p1:ch1", None)


@pytest.mark.asyncio
async def test_chapter_closes_when_words_and_hook_are_both_there(monkeypatch):
    """字数进窗口 + 章末有真钩子 → 在**第 2 场**就收，而不是硬撑到第 3 场。

    旧实现是"回合数用完才收"，于是第 2 场已经写完的戏还要再塞一场。
    """
    ctx = _exit_ctx()
    ctx["current_turn"] = 2
    ctx["full_prose"] = "字" * 2000  # 已过窗口下限 1875
    ctx["current_chars"] = 2000
    # 最近一场丢了一把刀且没偿清：这是一个结构上成立的钩子
    last = _option("A")
    last.state_deltas.inventory_ops.append(
        InventoryOpV3(action="lose", owner_character_id="c1", item_name="砍骨刀")
    )
    ctx["turn_history"] = [
        {"turn_no": 1, "state_deltas": {"fulfills_waypoint_ids": []}},
        last.model_dump(mode="json"),
    ]
    ctx["current_options"] = [last.model_dump(mode="json")]
    ce._EXECUTION_STATE_CACHE["p1:ch1"] = ctx
    ce.ensure_chapter_strategy(ctx)

    monkeypatch.setattr(ce, "apply_state_deltas_v3", lambda *_a, **_k: None)
    monkeypatch.setattr(ce, "get_or_create_execution_context", AsyncMock(return_value="view"))
    monkeypatch.setattr(ce, "_persist_checkpoint", AsyncMock())
    monkeypatch.setattr(ce, "generate_director_turn_options", AsyncMock(return_value=[]))
    monkeypatch.setattr(ce, "_required_new_events", lambda *_a, **_k: [])
    monkeypatch.setattr(ce, "_chapter_pressure_for", AsyncMock(return_value=None))
    scene = SimpleNamespace(
        summary="他把刀留在碎石里，两手空空地翻过矮墙。",
        end_state="秦九空手翻过矮墙，砍骨刀留在墙内",
        beats=[],
        model_dump=lambda **_k: {"summary": "翻过矮墙"},
    )
    monkeypatch.setattr(ce, "summarize_turn_scene_v3", AsyncMock(return_value=scene))

    try:
        await ce.execute_turn_select_and_render(AsyncMock(), "p1", "ch1", option_id="A")
    except Exception:  # noqa: BLE001 - 下游预生成选项在单测里失败，状态机已收尾
        pass

    assert ctx["status"] == "turns_completed"
    assert ctx["chapter_exit"]["can_close"] is True
    assert any("代价未偿" in r for r in ctx["chapter_exit"]["hook_reasons"])

    ce._EXECUTION_STATE_CACHE.pop("p1:ch1", None)


@pytest.mark.asyncio
async def test_a_clean_landing_keeps_the_chapter_open(monkeypatch):
    """足够长、但结尾收得干干净净（没有未偿代价/秘密/未落地锚点）→ 不切章。"""
    ctx = _exit_ctx()
    ctx["current_turn"] = 2
    ctx["full_prose"] = "字" * 2600
    ctx["current_chars"] = 2600
    calm = _option("B")
    ctx["turn_history"] = [
        {"turn_no": 1, "state_deltas": {"fulfills_waypoint_ids": []}},
        calm.model_dump(mode="json"),
    ]
    ctx["current_options"] = [calm.model_dump(mode="json")]
    ce._EXECUTION_STATE_CACHE["p1:ch1"] = ctx
    ce.ensure_chapter_strategy(ctx)

    monkeypatch.setattr(ce, "apply_state_deltas_v3", lambda *_a, **_k: None)
    monkeypatch.setattr(ce, "get_or_create_execution_context", AsyncMock(return_value="view"))
    monkeypatch.setattr(ce, "_persist_checkpoint", AsyncMock())
    monkeypatch.setattr(ce, "generate_director_turn_options", AsyncMock(return_value=[]))
    monkeypatch.setattr(ce, "_required_new_events", lambda *_a, **_k: [])
    monkeypatch.setattr(ce, "_chapter_pressure_for", AsyncMock(return_value=None))
    scene = SimpleNamespace(
        summary="两人进了涵洞，生起火，把这一夜安稳过了。",
        end_state="秦九与苏黎在涵洞里过夜",
        beats=[],
        model_dump=lambda **_k: {"summary": "安稳过夜"},
    )
    monkeypatch.setattr(ce, "summarize_turn_scene_v3", AsyncMock(return_value=scene))

    try:
        await ce.execute_turn_select_and_render(AsyncMock(), "p1", "ch1", option_id="B")
    except Exception:  # noqa: BLE001
        pass

    assert ctx["status"] == "in_progress"
    assert ctx["current_turn"] == 3
    state = ce._exit_state_for_ctx(ctx)
    assert not state.can_close
    assert "钩子" in state.reason

    ce._EXECUTION_STATE_CACHE.pop("p1:ch1", None)
