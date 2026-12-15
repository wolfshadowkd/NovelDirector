"""章节策略层（P2 / P3）测试。

覆盖三层：
1. 纯函数：锚点窗口、场景功能位、收敛余量、锚点结算；
2. 校验器：三条路是不是真的不同（选前只剩意图，所以只查意图）；
3. 执行层接线：选定策略后重建锚点窗口、按策略预算重排场景、生成第一批选项。
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.schemas.arc_blueprint import (
    ChapterBlueprint,
    CommercialGuardrails,
    ExitHookSpec,
    GravityPull,
    SceneAffordance,
    WordWindow,
)
from app.schemas.chapter_strategy import (
    ChapterAnchor,
    ChapterStrategy,
    ChapterStrategyOptions,
    SceneSlot,
    anchor_closure,
    anchor_states,
    convergence_state,
    default_slot_plan,
    derive_anchor_window,
)
from app.schemas.execution_v3 import (
    DirectorNotesV3,
    DirectorOptionV3,
    DirectorOptionsOutputV3,
    DraftDeltasV3,
    InventoryOpV3,
    KnowledgeGainV3,
    SceneBeat,
    StateDeltasV3,
    TurnResolutionV3,
)
from app.services import chapter_execution as ce
from app.services.chapter_strategy import (
    build_strategy_block,
    clamp_scene_budget,
    derive_anchor_pool,
    derive_default_strategy,
    scene_budget_range,
    settle_anchors,
    validate_option_intents,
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
        scene_affordances=[
            SceneAffordance(affordance_id=f"af_{i}", label=f"可碰的要素 {i}")
            for i in range(1, waypoints + 1)
        ],
        gravity_pull=GravityPull(advance_thread_ids=["t1"]),
        director_freedom_space="怎么找、找的顺序",
        commercial_guardrails=CommercialGuardrails(
            hook_requirement="章末必须卡在一个因本章选择产生的更坏局面或强烈悬念瞬间",
        ),
        exit_hook=ExitHookSpec(hook_type="cliffhanger"),
    )


def _strategy(budget: int = 3, anchor_ids: list[str] | None = None) -> ChapterStrategy:
    return ChapterStrategy(
        strategy_id="S1",
        title="先摸清再动手",
        chapter_goal="拿到食物并确认搜捕队的巡逻间隙",
        central_conflict="林巡要食物，巡逻队要清空这片街区，靠定点搜捕拦他",
        anchor_ids=anchor_ids if anchor_ids is not None else ["af_1", "af_2", "af_3"],
        scene_budget=budget,
        scene_slots=default_slot_plan(budget),
        hook_target="门外的脚步停在门口没有离开",
        source="derived",
    )


def _option(
    option_id: str,
    *,
    intent: str | None = None,
    strategy_type: str = "advance_main",
    fulfills: list[str] | None = None,
) -> DirectorOptionV3:
    """一条**选前**的轻意图。

    选前的选项只有「打算干什么 + 赌什么」，没有 beat / 代价 / 状态增量——
    那些在作者选定之后由 `TurnResolutionV3` 单线推演。
    """
    return DirectorOptionV3(
        option_id=option_id,
        strategy_type=strategy_type,  # type: ignore[arg-type]
        title=f"方案 {option_id} 的动作",
        scene_location="废弃厨房",
        action_intent=intent if intent is not None else f"方案{option_id}：他先贴着门听一会儿再动手翻找",
        stakes_and_risk="翻得越久越容易被搜捕队听见",
        director_notes=DirectorNotesV3(
            information_gap="巡逻队不知道他就在冷柜后面",
            tone_hint="克制、短句、压着呼吸",
        ),
    )


def _resolution(
    *,
    beats: list[str] | None = None,
    cost: str = "一夜的睡眠",
    fulfills: list[str] | None = None,
    summary: str = "他摸到了半罐罐头",
    inventory: list[InventoryOpV3] | None = None,
) -> TurnResolutionV3:
    """选后结算：这一条路真的怎么走完、留下了什么。"""
    actions = beats or ["他贴着门听了一会儿", "然后才动手翻找", "摸到半罐罐头，手背划了一道"]
    return TurnResolutionV3(
        outcome="partial_success",
        scene_beats=[
            SceneBeat(beat_no=index, action=action, weight=2)
            for index, action in enumerate(actions, start=1)
        ],
        end_state="他退到墙角，手里攥着刚摸到的东西",
        draft_deltas=DraftDeltasV3(
            timeline_event_summary=summary,
            fulfills_affordance_ids=list(fulfills or []),
            inventory_ops=list(inventory or []),
        ),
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
    # 钩子只取**性质标准**：旧版写死的那句章末画面不该再进策略
    assert strategy.hook_target == bp.commercial_guardrails.hook_requirement
    assert "门外传来脚步" not in strategy.hook_target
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

    # 要素没有顺序：窗口是整章，刚开场三个都"本场可落地"
    fresh = convergence_state(strategy, pool, used_scenes=0, fulfilled_ids=set())
    assert fresh.due_anchor_ids == ["af_1", "af_2", "af_3"]

    after_first = convergence_state(strategy, pool, used_scenes=1, fulfilled_ids={"af_1"})
    assert "af_1" not in after_first.remaining_anchor_ids
    assert "af_3" in after_first.due_anchor_ids

    late = convergence_state(strategy, pool, used_scenes=2, fulfilled_ids={"af_1"})
    assert late.mode == "converge"
    assert late.remaining_anchor_ids == ["af_2", "af_3"]


def test_anchor_states_marks_missed_only_after_window_closes():
    anchors = [ChapterAnchor(anchor_id="a1", label="", window=[1, 1])]
    assert anchor_states(anchors, used_scenes=0)[0].status == "due"
    # 第 1 场已经演完且没落地 → 窗口关闭
    assert anchor_states(anchors, used_scenes=1)[0].status == "missed"
    assert anchor_states(anchors, used_scenes=1, fulfilled_ids={"a1"})[0].status == "fulfilled"


# ---------------------------------------------------------------------------
# 3. 校验器
# ---------------------------------------------------------------------------


def test_validate_option_intents_accepts_three_distinct_roads():
    options = [
        _option("A", intent="亮出锁骨编号，咬死待复秤的货不算死人", strategy_type="advance_main"),
        _option("B", intent="绕到过秤房背面，先看那本账册记了什么", strategy_type="foreshadow"),
        _option("C", intent="把袋口松开一条缝，让孟骝自己闻见味道", strategy_type="conflict_escalation"),
    ]
    assert validate_option_intents(options) == []


def test_validate_option_intents_catches_the_same_road_twice():
    """同一件事换三种说法等于只有一条路——作者点哪个都一样。"""
    options = [
        _option("A", intent="亮出编号硬顶规程，把死人算成待复秤的货"),
        _option("B", intent="亮出编号硬顶规程，把死人算成待复秤的货件"),
        _option("C", intent="转身就往涵洞深处跑，赌他们不敢开枪", strategy_type="reversal"),
    ]
    errors = validate_option_intents(options)
    assert errors and "A" in errors[0] and "B" in errors[0]


def test_validate_option_intents_rejects_a_shared_strategy_type():
    options = [
        _option("A", intent="亮出编号硬顶规程，把死人算成待复秤的货"),
        _option("B", intent="绕到过秤房背面，先看那本账册记了什么"),
        _option("C", intent="转身就往涵洞深处跑，赌他们不敢开枪"),
    ]
    errors = validate_option_intents(options)
    assert any("strategy_type" in e for e in errors)


def test_validate_option_intents_rejects_an_empty_intent():
    options = [
        _option("A", intent="亮出编号硬顶规程"),
        _option("B", intent=""),
    ]
    errors = validate_option_intents(options)
    assert any("action_intent" in e for e in errors)


def test_strategy_anchor_validation_catches_unknown_ids():
    pool = derive_anchor_pool(_blueprint(), scene_budget=3)
    errors = validate_strategy_anchors([_strategy(anchor_ids=["af_1", "af_99"])], pool)
    assert errors and "af_99" in errors[0]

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
    # 世界要素是机会不是待办：must_hit 只由**作者亲手选的策略**声明
    pool = derive_anchor_pool(_blueprint(), scene_budget=3)
    for anchor in pool:
        object.__setattr__(anchor, "must_hit", True)
    settlement = settle_anchors(pool, used_scenes=3, fulfilled_ids={"af_1"})
    closure = settlement["closure"]
    assert closure["all_must_hit_landed"] is False
    carried = {item["anchor_id"] for item in closure["carried_to_hook"]}
    assert carried == {"af_2", "af_3"}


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
    state = convergence_state(strategy, pool, used_scenes=2, fulfilled_ids={"af_1"})
    block = build_strategy_block(strategy, state, pool, fulfilled_ids={"af_1"})

    assert "本场功能位：converge" in block
    assert "slack=0" in block
    assert "第 3 / 3 场" in block
    assert "af_1" in block and "已落地" in block

    # 要素没有顺序，也就没有"窗口已过"——唯一还会过期的只有"必须落地"的锚点，
    # 而那只由作者亲手选的策略声明。这里钉住无序要素永远不会被判 missed。
    unused_state = convergence_state(strategy, pool, used_scenes=2, fulfilled_ids={"af_3"})
    assert unused_state.missed_anchor_ids == []
    assert {"af_1", "af_2"} <= set(unused_state.remaining_anchor_ids)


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
        "pending_waypoints": ce._affordance_items(bp),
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


def test_fulfilled_anchor_ids_reads_settlement_fulfillments_and_completed():
    """锚点落地只认结算自己声明的 `fulfills_affordance_ids`，外加已完成清单。

    旧记录里要素藏在 `option.divergence.fulfillments`，也要读得到——回滚到
    重排前的章节不能因为字段搬家就丢掉"这一章碰过什么"。
    """
    ctx = _ctx()
    ctx["turn_history"] = [
        {"fulfills_affordance_ids": ["af_1"], "option": {}},
        {"fulfills_affordance_ids": [], "option": {}},
        {"option": {"divergence": {"fulfillments": ["af_3"]}}},
    ]
    ctx["completed_waypoints"] = [{"waypoint_id": "af_2"}]
    assert ce._fulfilled_anchor_ids(ctx) == {"af_1", "af_2", "af_3"}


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

    chosen = _strategy(budget=4, anchor_ids=["af_1", "af_2"])
    ctx["strategy_options"] = [ce.summarize_strategy(chosen)]

    option = _option("A", fulfills=["af_1"])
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
    assert must_hit == {"af_1": True, "af_2": True, "af_3": False}
    # 预算变成 4 场，最后一个锚点的截止场必须是第 4 场
    windows = {a["anchor_id"]: a["window"] for a in ctx["anchor_pool"]}
    assert windows["af_3"][1] == 4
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
async def test_strategy_failure_raises_instead_of_falling_back(monkeypatch):
    ctx = _ctx()
    ce._EXECUTION_STATE_CACHE["p1:ch1"] = ctx
    ce.ensure_chapter_strategy(ctx)

    async def boom(*_a, **_k):
        raise RuntimeError("model down")

    monkeypatch.setattr(ce, "generate_chapter_strategies", boom)

    # 2026-12-12：策略层默认关闭，这条链路只在开关打开时才走模型。
    # 2026-12-15：打开时模型失败**照实报错**，不再吞掉异常返回一份默认策略。
    with patch.object(ce.settings, "chapter_strategy_enabled", True):
        with pytest.raises(ce.HardValidationFailed, match="model down"):
            await ce.generate_chapter_strategy_options(AsyncMock(), "p1", "ch1")

    assert ctx["chapter_strategy"]["strategy_id"] == "S0"
    assert "strategy_options" not in ctx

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
        anchor_ids=["af_1", "af_2", "af_3"],
        scene_budget=4,
        scene_slots=default_slot_plan(4),
    )

    async def fake_generate(*_a, **_k):
        return [first, other]

    monkeypatch.setattr(ce, "generate_chapter_strategies", fake_generate)

    # 同上：默认关，这条测的是"打开时三组策略会落进 ctx"。
    with patch.object(ce.settings, "chapter_strategy_enabled", True):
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
    state = convergence_state(strategy, pool, used_scenes=1, fulfilled_ids={"af_1"})
    block = build_strategy_block(strategy, state, pool, fulfilled_ids={"af_1"})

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
    state = convergence_state(_strategy(budget=3), pool, used_scenes=2, fulfilled_ids={"af_1"})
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


@pytest.mark.asyncio
async def test_retry_message_says_what_is_actually_wrong(monkeypatch):
    """回灌重试时说「三条路太像」而不点出是哪两条、差在哪，模型只会改标题。

    选前没有代价 id 可引用了：可引用的只有「意图重复 / strategy_type 撞车」。
    """
    from app.services import director_v3

    prompts: list[str] = []
    clones = DirectorOptionsOutputV3(
        options=[
            _option("A", intent="亮出编号硬顶规程，把死人算成待复秤的货"),
            _option("B", intent="亮出编号硬顶规程，把死人算成待复秤的货件"),
            _option("C", intent="亮出编号硬顶规程，把死人算成待复秤的货件啊"),
        ]
    )

    async def fake_chat(**kwargs):
        prompts.append(kwargs["messages"][-1]["content"])
        response = AsyncMock()
        response.parsed_json = clones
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
        )

    assert len(prompts) == 2
    assert "【重试】" in prompts[1]
    assert "action_intent" in prompts[1] or "同一件事" in prompts[1]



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
        commercial_guardrails=CommercialGuardrails(
            word_window=WordWindow(min=1875, max=3125, target=2500),
            hook_requirement="章末必须卡在一个因本章选择产生的更坏局面或强烈悬念瞬间",
        ),
        exit_hook=ExitHookSpec(hook_type="cliffhanger"),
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
        "commercial_guardrails": bp.commercial_guardrails.model_dump(mode="json"),
    }


def _record(
    turn_no: int,
    option_id: str = "A",
    *,
    fulfills: tuple[str, ...] = (),
    deltas: StateDeltasV3 | None = None,
    summary: str = "",
) -> dict:
    """一条回合留痕。要素落地记在 `fulfills_affordance_ids`，状态增量在 deltas。"""
    rec = ce.TurnExecutionRecord(
        turn_no=turn_no,
        selected_option=_option(option_id),
        scene_text="",
        word_count=0,
        state_deltas=deltas or StateDeltasV3(timeline_event_summary=summary),
        fulfills_affordance_ids=list(fulfills),
    )
    return rec.model_dump(mode="json")


def _fake_resolution(**kwargs) -> TurnResolutionV3:
    """选后结算的替身：不碰模型，只给一段能过流程的 beat。"""
    return _resolution(**kwargs)


def test_affordance_pool_has_no_order():
    """局面要素无先后：每个锚点的窗口都是整章，先碰哪张都一样合法。"""
    bp = _exit_chapter()
    pool = derive_anchor_pool(bp, scene_budget=4)
    assert [a.anchor_id for a in pool] == ["af_exit", "af_watch", "af_press"]
    assert all(a.window == [1, 4] for a in pool)
    # 要素不是「必须落地」——作者完全可以绕开它走别的路
    assert not any(a.must_hit for a in pool)


def test_affordance_pool_has_no_second_source():
    """锚点池只剩一个来源：局面要素。旧版的 waypoints 摊窗已随字段一起删除。"""
    legacy = {
        "chapter_no": 3,
        "working_title": "旧章",
        "chapter_goal": "旧目标",
        "entry_premise": "旧起点",
        "waypoints": [
            {"waypoint_id": "wp_1", "order": 1, "objective": "旧路标一"},
            {"waypoint_id": "wp_2", "order": 2, "objective": "旧路标二"},
        ],
    }
    assert derive_anchor_pool(legacy, scene_budget=3) == []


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
        ChapterAnchor(anchor_id="af_1", must_hit=True),
        ChapterAnchor(anchor_id="af_2", must_hit=True),
    ]
    calm = ce.TurnExecutionRecord(
        turn_no=1, selected_option=_option("A"), scene_text="", word_count=0,
        state_deltas=StateDeltasV3(timeline_event_summary="什么都没发生"),
    )
    # 两条都必须落地，一条都没落：未完成本身就是下一章的引力
    ready, _ = hook_ready([calm], anchors, states=[], same_scene=set())
    assert ready
    # 都落完了，又没有代价/秘密，这一场就收得太干净
    ready, _ = hook_ready([calm], anchors, states=[], same_scene={"af_1", "af_2"})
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
        _record(i, "A", fulfills=(aid,))
        for i, aid in enumerate(("af_exit", "af_watch", "af_press"), start=1)
    ]
    ctx["current_turn"] = 3
    # 当前一批选项：确认这次执行是"选 A"，而不是"没有选项"
    ctx["current_options"] = [_option("A").model_dump(mode="json")]
    ce._EXECUTION_STATE_CACHE["p1:ch1"] = ctx
    ce.ensure_chapter_strategy(ctx)

    monkeypatch.setattr(
        ce, "apply_state_deltas_v3", lambda *_a, **_k: None
    )
    monkeypatch.setattr(ce, "resolve_turn_v3", AsyncMock(return_value=_fake_resolution()))
    monkeypatch.setattr(ce, "get_or_create_execution_context", AsyncMock(return_value="view"))
    monkeypatch.setattr(ce, "_persist_checkpoint", AsyncMock())
    monkeypatch.setattr(ce, "generate_director_turn_options", AsyncMock(return_value=[]))
    scene = SimpleNamespace(
        summary="你贴着墙根爬出断墙带，铁皮片还在内衬里。",
        end_state="秦九退到断墙带外沿",
        beats=[
            SceneBeat(beat_no=1, action="秦九贴着墙根爬出断墙带", weight=2),
            SceneBeat(beat_no=2, action="铁皮片还在内衬里", weight=2),
        ],
        model_dump=lambda **_k: {"summary": "你贴着墙根爬出断墙带。", "beats": [{"action": "秦九贴着墙根爬出断墙带"}], "end_state": "秦九退到断墙带外沿"},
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
    lost = StateDeltasV3(timeline_event_summary="他把砍骨刀留在了碎石里")
    lost.inventory_ops.append(
        InventoryOpV3(action="lose", owner_character_id="c1", item_name="砍骨刀")
    )
    last = _record(2, "A", fulfills=("af_exit",), deltas=lost)
    ctx["turn_history"] = [
        _record(1, "B"),
        last,
    ]
    ctx["current_options"] = [_option("A").model_dump(mode="json")]
    ce._EXECUTION_STATE_CACHE["p1:ch1"] = ctx
    ce.ensure_chapter_strategy(ctx)

    monkeypatch.setattr(ce, "apply_state_deltas_v3", lambda *_a, **_k: None)
    monkeypatch.setattr(
        ce,
        "resolve_turn_v3",
        AsyncMock(
            return_value=_fake_resolution(
                fulfills=["af_exit"],
                # 钩子要的是"最近一场留下了未偿的代价"——这一刀是那一拍真的丢的，
                # 不是选项在选前预告的。
                inventory=[
                    InventoryOpV3(action="lose", owner_character_id="c1", item_name="砍骨刀")
                ],
            )
        ),
    )
    monkeypatch.setattr(ce, "get_or_create_execution_context", AsyncMock(return_value="view"))
    monkeypatch.setattr(ce, "_persist_checkpoint", AsyncMock())
    monkeypatch.setattr(ce, "generate_director_turn_options", AsyncMock(return_value=[]))
    monkeypatch.setattr(ce, "_required_new_events", lambda *_a, **_k: [])
    monkeypatch.setattr(ce, "_chapter_pressure_for", AsyncMock(return_value=None))
    # 收尾判据看**拍数**（不再看片段字数）：前面一回合已经凑够 9 拍，
    # 这一回合再落 1 拍，正好到目标 2500 字 / 300 = 9 拍。
    filled = [
        SceneBeat(beat_no=i, action=f"前面第 {i} 拍", weight=2)
        for i in range(1, 10)
    ]
    ctx["scene_summaries"] = [{"turn_no": 1, "summary": "前情", "beats": [b.model_dump() for b in filled[:8]], "end_state": ""}]
    scene = SimpleNamespace(
        summary="他把刀留在碎石里，两手空空地翻过矮墙。",
        end_state="秦九空手翻过矮墙，砍骨刀留在墙内",
        beats=[SceneBeat(beat_no=1, action="翻过矮墙", weight=2)],
        model_dump=lambda **_k: {
            "summary": "翻过矮墙",
            "beats": [{"action": "翻过矮墙"}],
            "end_state": "秦九空手翻过矮墙，砍骨刀留在墙内",
        },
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
    calm = _record(2, "B", fulfills=("af_exit",))
    ctx["turn_history"] = [
        _record(1, "A"),
        calm,
    ]
    ctx["current_options"] = [_option("B").model_dump(mode="json")]
    ce._EXECUTION_STATE_CACHE["p1:ch1"] = ctx
    ce.ensure_chapter_strategy(ctx)

    monkeypatch.setattr(ce, "apply_state_deltas_v3", lambda *_a, **_k: None)
    monkeypatch.setattr(
        ce,
        "resolve_turn_v3",
        AsyncMock(return_value=_fake_resolution(fulfills=["af_exit"])),
    )
    monkeypatch.setattr(ce, "get_or_create_execution_context", AsyncMock(return_value="view"))
    monkeypatch.setattr(ce, "_persist_checkpoint", AsyncMock())
    monkeypatch.setattr(ce, "generate_director_turn_options", AsyncMock(return_value=[]))
    monkeypatch.setattr(ce, "_required_new_events", lambda *_a, **_k: [])
    monkeypatch.setattr(ce, "_chapter_pressure_for", AsyncMock(return_value=None))
    # 拍数已经够（9 拍），但结尾收得干净：判据应该接着卡在钩子上。
    enough = [SceneBeat(beat_no=i, action=f"前面第 {i} 拍", weight=2) for i in range(1, 10)]
    ctx["scene_summaries"] = [
        {"turn_no": 1, "summary": "前情", "beats": [b.model_dump() for b in enough], "end_state": ""}
    ]
    scene = SimpleNamespace(
        summary="两人进了涵洞，生起火，把这一夜安稳过了。",
        end_state="秦九与苏黎在涵洞里过夜",
        beats=[SceneBeat(beat_no=1, action="两人进涵洞生火过夜", weight=2)],
        model_dump=lambda **_k: {
            "summary": "安稳过夜",
            "beats": [{"action": "两人进涵洞生火过夜"}],
            "end_state": "秦九与苏黎在涵洞里过夜",
        },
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


@pytest.mark.asyncio
async def test_strategy_layer_is_off_by_default_and_never_calls_the_model(monkeypatch):
    """2026-12-12：独立的 Strategist 节点默认关闭。

    日志 d61184d1 / d31e9d9b 的证据：蓝图已经把 waypoints 与 exit_hook 定死，
    策略层只能在这组硬约束里换措辞——三套策略的 anchor_ids 全部塞满
    wp_1_1~wp_1_3、hook_target 全部收在同一个画面，作者选哪套都一样，还白花
    57 秒，并且把"本章会丢什么、付哪个 cost_id"提前剧透。

    所以默认路径必须是：这个入口只回读当前（蓝图派生的）策略，不碰模型。
    """
    ctx = _ctx(estimated_turns=3)
    ce._EXECUTION_STATE_CACHE["p1:ch1"] = ctx
    ce.ensure_chapter_strategy(ctx)

    async def boom(*_a, **_k):
        raise AssertionError("策略层关闭时不许调模型")

    monkeypatch.setattr(ce, "generate_chapter_strategies", boom)

    assert ce.settings.chapter_strategy_enabled is False, "默认必须是关的"
    options = await ce.generate_chapter_strategy_options(AsyncMock(), "p1", "ch1")

    assert [o["strategy_id"] for o in options] == ["S0"]
    assert ctx["strategy_source"] == "derived"

    ce._EXECUTION_STATE_CACHE.pop("p1:ch1", None)


def test_director_prompt_carries_the_unordered_affordances():
    """局面要素必须进导演台提示词（日志 d31e9d9b 的根因之一）。

    蓝图给了 6 个要素，导演台提示词里却从来没有这一段：模型只能围着 waypoints
    换措辞，于是三个方案是"同一件事的三种说法"。真正的分化长在要素上。
    """
    from app.services.director_v3 import build_director_user_prompt

    bp = ChapterBlueprint(
        chapter_no=1,
        working_title="九哥，借过",
        chapter_goal="他得在窄道合口前决定硬闯还是绕涵洞",
        entry_premise="他背着人跑进断墙带，窄道被落石堵了一半",
        active_conflict_and_pressure="孟骝带人从另一侧压过来",
        estimated_turns=3,
        scene_affordances=[
            SceneAffordance(
                affordance_id="af_exit",
                kind="exit",
                label="灰坳涵洞那条只容侧身的窄路",
                detail="背人挤不进去，得先决定卸不卸重量",
                trigger="被落石逼到洞口时才看见",
            ),
            SceneAffordance(
                affordance_id="af_press",
                kind="pressure",
                label="孟骝在断墙另一侧的客气喊话",
                detail="答一句就多耗一段能走的路",
            ),
            SceneAffordance(
                affordance_id="af_opp",
                kind="opportunity",
                label="楼板缝里那只停在某格的旧军表",
                detail="握住它眼前会闪过还没发生的塌方",
            ),
        ],
        gravity_pull=GravityPull(advance_thread_ids=["t1"]),
        director_freedom_space="允许自由选择先碰哪个要素",
        exit_hook=ExitHookSpec(hook_type="cliffhanger", hook_target="碎石越掉越快"),
    )

    prompt = build_director_user_prompt(
        chapter_no=1,
        chapter_title="九哥，借过",
        current_turn=1,
        estimated_turns=3,
        chapter_blueprint=bp,
        runtime_state={"world_snapshot": {}, "narrative_tracker": {}},
        contract={},
    )

    assert "本章局面要素" in prompt
    assert "灰坳涵洞" in prompt and "孟骝在断墙另一侧" in prompt and "旧军表" in prompt
    # 要素是「可以碰什么」，不是「第几步做什么」
    assert "[出口 / 退路]" in prompt and "[契机]" in prompt
    assert "各自踩不同的要素" in prompt
    # 排序约束：局面要素在回合坐标之后、实时状态之前——先知道现在第几回合，再看桌上有什么
    assert prompt.index("回合调度坐标") < prompt.index("本章局面要素")
    assert prompt.index("本章局面要素") < prompt.index("当前实时世界状态")


def test_director_prompt_without_affordances_stays_clean():
    """没有要素的旧蓝图不塞空标题：空标题会让模型以为"桌上什么都没有"。"""
    from app.services.director_v3 import build_director_user_prompt

    bp = ChapterBlueprint(
        chapter_no=1,
        working_title="旧章",
        chapter_goal="旧目标",
        entry_premise="旧起点",
    )
    prompt = build_director_user_prompt(
        chapter_no=1,
        chapter_title="旧章",
        current_turn=1,
        estimated_turns=3,
        chapter_blueprint=bp,
        runtime_state={"world_snapshot": {}, "narrative_tracker": {}},
        contract={},
    )
    assert "本章局面要素" not in prompt


def test_derived_strategy_does_not_impose_a_scene_slot_track():
    """策略层关闭时不能有"第 N 场该做什么"的轨道。

    日志 d31e9d9b 的 S1 把场景排成 1 open → 2 escalate → 3 probe → 4 cost →
    5 converge：刚在蓝图里砍掉的"死路标"，被这张功能位表又装了回去。
    作者没亲手选过策略时，这张表没有任何人授权，就不该约束这一场。
    """
    pool = derive_anchor_pool(_blueprint(), scene_budget=3)
    strategy = _strategy(budget=3)
    state = convergence_state(strategy, pool, used_scenes=1, fulfilled_ids={"af_1"})

    derived = build_strategy_block(strategy, state, pool, honor_slot_plan=False)
    assert "本场功能位" not in derived
    assert "没有「第几场该做什么」的轨道" in derived
    # 软预算、锚点窗口、收尾判定照旧——去掉的只是功能位这条轨道
    assert "软预算" in derived
    assert "锚点窗口" in derived

    chosen = build_strategy_block(strategy, state, pool, honor_slot_plan=True)
    assert "本场功能位" in chosen
