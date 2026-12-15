"""节拍账本（v4.0 P1-7）测试。

诊断里的第 4 号根因是**每回合失忆**：旧实现只把上一回合末尾 120 字喂给
Narrator，于是模型重复倒数第二句——日志里「空罐」演了两次、最终稿出现 8 次。

这组测试锁住三件事：
1. 账本能从 `turn_history` 重建（断点恢复后靠这条路径）；
2. 字面完全一致才硬拦，模糊相似只提示（否则会误杀合理承接）；
3. 账本真的进了 Narrator 提示词，且重复的拍在渲染前就被 409 拦下。
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from app.core.errors import BeatRepeated
from app.schemas.arc_blueprint import (
    ChapterBlueprint,
    ExitHookSpec,
    GravityPull,
    SceneAffordance,
)
from app.schemas.execution_v3 import (
    SceneBeat,
    DirectorNotesV3,
    DirectorOptionV3,
    DraftDeltasV3,
    TurnResolutionV3,
)
from app.schemas.runtime_state import (
    ChapterEditorialContext,
    NarrativeTracker,
    RuntimeStateV2,
    WorldSnapshotCore,
)
from app.services import chapter_execution as ce
from app.services.beat_ledger import Beat, BeatLedger, clip_result, jaccard

# ---------------------------------------------------------------------------
# 1. 纯函数层
# ---------------------------------------------------------------------------


def test_jaccard_ignores_punctuation():
    assert jaccard("翻找冷柜", "翻找冷柜") == 1.0
    assert jaccard("翻找，冷柜。", "翻找冷柜") == 1.0
    assert jaccard("", "翻找冷柜") == 0.0
    assert jaccard("翻找冷柜", "砸开空罐") < 0.3


def test_beat_from_option_uses_the_intent_as_action():
    """账本记的是**意图**：同一句话再选一次才是真重复。

    选后的结算给"结果"与"代价"，但它不该当 action——否则下一回合拿"意图"
    去和"结果"比，判重永远对不上。
    """
    opt = DirectorOptionV3(
        option_id="A",
        strategy_type="advance_main",
        title="翻找冷柜",
        scene_location="厨房",
        action_intent="翻找冷柜",
        stakes_and_risk="暴露位置",
        director_notes=DirectorNotesV3(
            information_gap="罐子为什么是空的", tone_hint="压着呼吸"
        ),
    )
    res = TurnResolutionV3(
        outcome="partial_success",
        scene_beats=[
            SceneBeat(beat_no=1, action="翻找冷柜", weight=2),
            SceneBeat(beat_no=2, action="只找到一只空罐", weight=2),
        ],
        draft_deltas=DraftDeltasV3(
            timeline_event_summary="林巡翻遍冷柜只找到空罐",
            cost_paid={"summary": "冷柜门轴响了一声"},
        ),
    )
    beat = Beat.from_option(turn_no=1, option=opt, resolution=res)
    assert beat.action == "翻找冷柜"
    assert beat.result == "林巡翻遍冷柜只找到空罐"
    assert beat.cost == "冷柜门轴响了一声"
    assert beat.signature  # 指纹非空，否则判重失效


def test_find_repeat_exact_only_does_not_kill_reasonable_continuation():
    ledger = BeatLedger()
    ledger.add(
        Beat(turn_no=1, actor="林巡", action="翻找冷柜", signature="林巡翻找冷柜")
    )
    # 字面完全一致 → 硬拦
    assert ledger.find_repeat("翻找冷柜", exact_only=True) is not None
    # 合理承接（同场景、下一动作）→ 不能硬拦
    assert ledger.find_repeat("走向门边", exact_only=True) is None


def test_fuzzy_repeat_catches_paraphrase_but_exact_only_does_not():
    ledger = BeatLedger()
    ledger.add(
        Beat(turn_no=1, actor="林巡", action="翻找冷柜", signature="林巡翻找冷柜")
    )
    # 「打开冷柜翻找」与「翻找冷柜」字符集高度重叠 → 模糊判重命中
    assert ledger.find_repeat("打开冷柜翻找") is not None
    # 但硬拦只认字面，不认模糊
    assert ledger.find_repeat("打开冷柜翻找", exact_only=True) is None


def test_ledger_prompt_is_empty_chapter_safe():
    assert "第一拍" in BeatLedger().as_prompt()


def test_ledger_prompt_lists_turn_actor_action_result_cost():
    ledger = BeatLedger()
    ledger.add(
        Beat(turn_no=1, actor="林巡", action="翻找冷柜", result="只找到空罐", cost="无")
    )
    ledger.add(
        Beat(turn_no=2, actor="林巡", action="砸开空罐", result="虫蛀，不能吃", cost="暴露位置")
    )
    text = ledger.as_prompt()
    assert "T1｜林巡｜翻找冷柜｜结果：只找到空罐｜代价：无" in text
    assert "T2｜林巡｜砸开空罐｜结果：虫蛀，不能吃｜代价：暴露位置" in text


def test_from_turn_history_rebuilds_ledger():
    """断点恢复路径：只靠 turn_history 就能重建账本。"""
    history = [
        {
            "turn_no": 1,
            "selected_option": {
                "option_id": "A",
                "turn_beat_outline": ["翻找冷柜", "只找到空罐"],
                "risk_or_cost": "暴露位置",
            },
            "state_deltas": {"timeline_event_summary": "林巡翻遍冷柜只找到空罐"},
        },
        {
            "turn_no": 2,
            "selected_option": {
                "option_id": "B",
                "turn_beat_outline": ["砸开空罐"],
            },
            "timeline_summary": "罐子里全是虫蛀的米",
        },
    ]
    ledger = BeatLedger.from_turn_history(history)
    assert [b.turn_no for b in ledger.beats] == [1, 2]
    assert ledger.beats[0].result == "林巡翻遍冷柜只找到空罐"
    # turn_history 没有 state_deltas 时退回 timeline_summary
    assert ledger.beats[1].result == "罐子里全是虫蛀的米"
    assert ledger.as_action_list() == ["翻找冷柜", "砸开空罐"]


def test_clip_result_keeps_result_to_one_sentence():
    """账本的"结果"必须是短句：它同时进提示词和界面。

    摘要先行模式下 `timeline_summary` 是 300+ 字的整段摘要，直接当"结果"
    会让界面一条拍占掉五行、Narrator 每回合多读 300 字。
    """
    long = "沈一舟贴紧墙根，耳朵贴近潮湿混凝土，辨认出远处的滴水与金属回响。" * 4
    clipped = clip_result(long)
    assert len(clipped) <= 140
    # 在句号处收，不从半句中间砍
    assert clipped.endswith("。")
    assert clip_result("只找到空罐") == "只找到空罐"
    assert clip_result("") == ""


def test_ledger_shows_names_and_end_state_instead_of_raw_ids():
    """界面上的账本必须是「沈一舟 / 结果：他贴在墙根」，
    而不是「char_protagonist / 结果：<300 字整段摘要>」。"""
    long_summary = "断电走廊里只剩冷光格栅的微弱光。" * 20
    ctx = {
        "bible": {"characters": [{"character_id": "char_protagonist", "name": "沈一舟"}]},
        "turn_history": [
            {
                "turn_no": 1,
                "selected_option": {"option_id": "A", "turn_beat_outline": ["贴墙听辨"]},
                "state_deltas": {
                    "timeline_event_summary": long_summary,
                    "character_updates": [{"character_id": "char_protagonist"}],
                },
                "timeline_summary": long_summary,
            }
        ],
        "scene_summaries": [
            {
                "turn_no": 1,
                "summary": long_summary,
                "beats": [],
                "end_state": "他贴在墙根，手里握着表壳；苏晚脚踝肿胀。",
            }
        ],
    }

    ledger = ce._beat_ledger_for(ctx)
    beat = ledger.beats[0]

    # 角色 ID 换成名字：ID 进提示词会被模型当人名抄进正文
    assert beat.actor == "沈一舟"
    # 结果用 end_state（这一场落到哪），不是截断的摘要开头
    assert beat.result == "他贴在墙根，手里握着表壳；苏晚脚踝肿胀。"
    assert "沈一舟｜贴墙听辨｜结果：他贴在墙根" in ledger.as_prompt()


def test_ledger_falls_back_to_clipped_summary_when_end_state_missing():
    """老回合没有 scene_summaries（或没有 end_state）时，截断也不能是整段。"""
    long_summary = "断电走廊里只剩冷光格栅的微弱光。" * 20
    ctx = {
        "bible": {},
        "turn_history": [
            {
                "turn_no": 1,
                "selected_option": {"option_id": "A", "turn_beat_outline": ["贴墙听辨"]},
                "timeline_summary": long_summary,
            }
        ],
        "scene_summaries": [],
    }

    beat = ce._beat_ledger_for(ctx).beats[0]
    assert len(beat.result) <= 140
    assert beat.actor == ""  # 认不出就不猜，界面显示「—」


# ---------------------------------------------------------------------------
# 2. 执行层接线
# ---------------------------------------------------------------------------


@pytest.fixture
def sample_runtime_state() -> RuntimeStateV2:
    return RuntimeStateV2(
        story_id="proj_beat",
        state_version=0,
        world_snapshot=WorldSnapshotCore(
            active_location_id="loc_kitchen",
            active_location_env="废弃厨房，冷柜结着薄霜",
        ),
        narrative_tracker=NarrativeTracker(),
        editorial_context=ChapterEditorialContext(chapter_no=1),
    )


@pytest.fixture
def sample_blueprint() -> ChapterBlueprint:
    return ChapterBlueprint(
        chapter_no=1,
        working_title="第一章 空罐",
        chapter_goal="找到吃的",
        entry_premise="林巡在废弃厨房清点余粮",
        active_conflict_and_pressure="外面有搜捕队",
        target_word_count=2000,
        estimated_turns=3,
        involved_character_ids=["c1"],
        scene_affordances=[
SceneAffordance(affordance_id="wp_1", label="确认冷柜里还有什么"),
SceneAffordance(affordance_id="wp_2", label="找到能吃的东西"),
],
        gravity_pull=GravityPull(advance_thread_ids=["t1"]),
        director_freedom_space="怎么找、找的顺序",
        exit_hook=ExitHookSpec(hook_type="cliffhanger", hook_target="门外传来脚步"),
    )


def _option(option_id: str, action: str, *, summary: str = "") -> DirectorOptionV3:
    return DirectorOptionV3(
        option_id=option_id,
        strategy_type="advance_main",
        title=action,
        scene_location="废弃厨房",
        action_intent=action,
        stakes_and_risk="体力消耗",
        director_notes=DirectorNotesV3(
            information_gap="还有没有吃的", tone_hint="压着呼吸"
        ),
    )


def _resolution(action: str, *, summary: str = "") -> TurnResolutionV3:
    return TurnResolutionV3(
        outcome="partial_success",
        scene_beats=[
            SceneBeat(beat_no=1, action=action, weight=2),
            SceneBeat(beat_no=2, action="结果未知", weight=2),
        ],
        draft_deltas=DraftDeltasV3(
            timeline_event_summary=summary or f"{action}完成",
            cost_paid={"summary": "体力消耗"},
        ),
    )


def _ctx(blueprint: ChapterBlueprint, state: RuntimeStateV2, history: list[dict]) -> dict:
    return {
        "project_id": "p_beat",
        "chapter_id": "c_beat",
        "chapter_no": 1,
        "working_title": blueprint.working_title,
        "blueprint": blueprint,
        "runtime_state": state,
        "contract": None,
        "bible": None,
        "architecture": None,
        "current_turn": len(history) + 1,
        "estimated_turns": blueprint.estimated_turns,
        "target_word_count": blueprint.target_word_count,
        "current_chars": 0,
        "current_hanzi": 0,
        "pending_waypoints": ce._affordance_items(blueprint),
        "completed_waypoints": [],
        "freedom_space": blueprint.director_freedom_space,
        "exit_hook": blueprint.exit_hook.model_dump(mode="json"),
        "current_options": [],
        "turn_history": history,
        "full_prose": "林巡推开厨房门，冷柜发出空洞的回响。",
        "status": "in_progress",
        "review_result": None,
        "editor_result": None,
        "reconciliation_result": None,
        "chapter_snapshot": None,
        "is_committed": False,
        "state_version": len(history),
    }


def _history_item(turn_no: int, action: str) -> dict:
    return {
        "turn_no": turn_no,
        "selected_option": {
            "option_id": f"T{turn_no}",
            "turn_beat_outline": [action],
            "risk_or_cost": "无",
        },
        "state_deltas": {"timeline_event_summary": f"{action}，什么也没找到"},
    }


@pytest.mark.asyncio
async def test_execute_turn_blocks_exact_repeat_before_rendering(
    sample_blueprint, sample_runtime_state
):
    """这一拍字面演过 → 渲染前就 409，绝不再烧一次模型调用。"""
    from app.services import chapter_execution as ce

    cache_key = "p_beat:c_beat"
    ce._EXECUTION_STATE_CACHE[cache_key] = _ctx(
        sample_blueprint, sample_runtime_state, [_history_item(1, "翻找冷柜")]
    )
    ce._EXECUTION_STATE_CACHE[cache_key]["current_options"] = [
        _option("A", "翻找冷柜").model_dump(mode="json"),
        _option("B", "撬开地板").model_dump(mode="json"),
    ]

    with patch.object(ce, "render_turn_scene_v3", new=AsyncMock()) as render_mock:
        with pytest.raises(BeatRepeated) as exc_info:
            await ce.execute_turn_select_and_render(
                session=None,  # 重复拦截发生在任何 DB 访问之前
                project_id="p_beat",
                chapter_id="c_beat",
                option_id="A",
            )
    render_mock.assert_not_awaited()
    details = exc_info.value.details
    assert details["repeated_from_turn"] == 1
    assert details["action"] == "翻找冷柜"
    assert "B" in details["remaining_option_ids"]


@pytest.mark.asyncio
async def test_execute_turn_passes_ledger_and_records_new_beat(
    sample_blueprint, sample_runtime_state
):
    """账本进提示词；渲染成功后新的一拍进账本。"""
    from app.schemas.execution_v3 import TurnRenderResponse
    from app.services import chapter_execution as ce

    cache_key = "p_beat:c_beat2"
    ce._EXECUTION_STATE_CACHE[cache_key] = _ctx(
        sample_blueprint, sample_runtime_state, [_history_item(1, "翻找冷柜")]
    )
    ce._EXECUTION_STATE_CACHE[cache_key]["current_options"] = [
        _option("B", "撬开地板").model_dump(mode="json")
    ]

    rendered = TurnRenderResponse(
        chapter_no=1,
        turn_no=2,
        prose="林巡蹲下去，把撬棍塞进地板缝。木板一声闷响。",
        word_count=24,
        timeline_event_summary="地板下露出一格干燥的米",
    )
    view = AsyncMock()
    with patch.object(ce, "render_turn_scene_v3", new=AsyncMock(return_value=rendered)) as render_mock, \
         patch.object(ce, "_chapter_pressure_for", new=AsyncMock(return_value=None)), \
         patch.object(ce, "generate_director_turn_options", new=AsyncMock(return_value=[])), \
         patch.object(ce, "_persist_checkpoint", new=AsyncMock()), \
         patch.object(ce.settings, "chapter_summary_first", False), \
         patch.object(ce, "get_or_create_execution_context", new=AsyncMock(return_value=view)):
        await ce.execute_turn_select_and_render(
            session=None,
            project_id="p_beat",
            chapter_id="c_beat2",
            option_id="B",
        )

    kwargs = render_mock.await_args.kwargs
    assert "T1｜" in kwargs["beat_ledger_text"]
    assert "翻找冷柜" in kwargs["beat_ledger_text"]
    # 还没碰过的局面要素作为"桌上还有什么"下发（机会，不是待办）
    assert kwargs["required_new_events"] == ["确认冷柜里还有什么", "找到能吃的东西"]

    ledger = ce._EXECUTION_STATE_CACHE[cache_key]["_beat_ledger"]
    assert len(ledger.beats) == 2
    assert ledger.beats[-1].action == "撬开地板"
    assert ledger.beats[-1].result == "地板下露出一格干燥的米"


@pytest.mark.asyncio
async def test_summary_mode_beat_result_is_end_state_not_whole_summary(
    sample_blueprint, sample_runtime_state
):
    """摘要先行模式：账本的"结果"取 `end_state`，不是 300 字的整段摘要。

    整段摘要要留在 `turn_history.timeline_summary`（Canon 事实记录），
    但账本会被塞进提示词、也会画在导演台上——那里只能是短句。
    """
    from app.schemas.execution_v3 import SceneBeat, TurnSceneSummary
    from app.services import chapter_execution as ce

    long_summary = "断电走廊里只剩冷光格栅的微弱光，沈一舟贴着墙根低位。" * 12
    end_state = "他贴在墙根，手里握着表壳；苏晚脚踝肿胀。"

    cache_key = "p_beat:c_beat_summary"
    ce._EXECUTION_STATE_CACHE[cache_key] = _ctx(
        sample_blueprint, sample_runtime_state, [_history_item(1, "翻找冷柜")]
    )
    ce._EXECUTION_STATE_CACHE[cache_key]["current_options"] = [
        _option("B", "撬开地板").model_dump(mode="json")
    ]

    summary = TurnSceneSummary(
        turn_no=2,
        summary=long_summary,
        beats=[SceneBeat(beat_no=1, action="他蹲下去撬地板", weight=2)],
        end_state=end_state,
    )
    view = AsyncMock()
    with patch.object(
        ce, "summarize_turn_scene_v3", new=AsyncMock(return_value=summary)
    ), patch.object(ce, "_chapter_pressure_for", new=AsyncMock(return_value=None)), \
         patch.object(ce, "generate_director_turn_options", new=AsyncMock(return_value=[])), \
         patch.object(ce, "_persist_checkpoint", new=AsyncMock()), \
         patch.object(ce.settings, "chapter_summary_first", True), \
         patch.object(ce, "get_or_create_execution_context", new=AsyncMock(return_value=view)):
        await ce.execute_turn_select_and_render(
            session=None, project_id="p_beat", chapter_id="c_beat_summary", option_id="B"
        )

    ctx = ce._EXECUTION_STATE_CACHE[cache_key]
    record = ctx["turn_history"][-1]
    # Canon 事实记录来自**结算**的客观一句，不是互动片段（片段是第二人称参考稿）
    assert "撬开地板" in record["timeline_summary"]
    assert record["timeline_summary"] != long_summary
    # 账本用的是短结果
    assert record["beat_result"] == end_state
    assert ctx["_beat_ledger"].beats[-1].result == end_state


@pytest.mark.asyncio
async def test_execute_turn_rejects_stale_state_version(
    sample_blueprint, sample_runtime_state
):
    """双击「确认」：第二次带的是旧版本号，必须被 409 挡住而不是再渲染一遍。"""
    from app.core.errors import IdempotencyMismatch
    from app.services import chapter_execution as ce

    cache_key = "p_beat:c_beat3"
    ctx = _ctx(sample_blueprint, sample_runtime_state, [_history_item(1, "翻找冷柜")])
    ctx["current_options"] = [_option("B", "撬开地板").model_dump(mode="json")]
    ce._EXECUTION_STATE_CACHE[cache_key] = ctx

    view = AsyncMock()
    view.model_dump.return_value = {}
    with patch.object(ce, "render_turn_scene_v3", new=AsyncMock()) as render_mock, \
         patch.object(ce, "get_or_create_execution_context", new=AsyncMock(return_value=view)):
        with pytest.raises(IdempotencyMismatch) as exc_info:
            await ce.execute_turn_select_and_render(
                session=None,
                project_id="p_beat",
                chapter_id="c_beat3",
                option_id="B",
                expected_state_version=0,
            )
    render_mock.assert_not_awaited()
    assert exc_info.value.details["expected_state_version"] == 0
    assert exc_info.value.details["current_state_version"] == 1


def test_required_new_events_skips_objectives_already_played(
    sample_blueprint, sample_runtime_state
):
    """已经碰过的要素不再重复下发，否则提示词天天喊同一句。"""
    from app.services.chapter_execution import _required_new_events

    ctx = _ctx(sample_blueprint, sample_runtime_state, [])
    ledger = BeatLedger()
    ledger.add(
        Beat(
            turn_no=1,
            actor="林巡",
            action="确认冷柜里还有什么",
            signature="林巡确认冷柜里还有什么",
        )
    )
    events = _required_new_events(ctx, ledger)
    assert events == ["找到能吃的东西"]


# ---------------------------------------------------------------------------
# 3. 提示词接线：Director 与 Narrator 拿到的是同一份账本
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_narrator_prompt_carries_ledger_and_new_events(sample_runtime_state):
    """账本与"必须新发生"两块真的进了 Narrator 提示词。"""
    from app.services.narrator_v3 import render_turn_scene_v3

    captured: list[str] = []

    async def mock_chat(**kwargs):
        for m in kwargs.get("messages", []):
            if m.get("role") == "user":
                captured.append(m.get("content", ""))
        res = AsyncMock()
        res.content = "林巡蹲下去，把撬棍塞进地板缝。"
        res.provider = "test"
        return res

    opt = _option("B", "撬开地板")
    with patch("app.services.model_gateway.model_gateway.chat_completion", side_effect=mock_chat):
        await render_turn_scene_v3(
            session=AsyncMock(),
            chapter_no=1,
            chapter_title="第一章 空罐",
            contract=None,
            bible=None,
            current_turn=2,
            estimated_turns=3,
            selected_option=opt,
            runtime_state=sample_runtime_state,
            beat_ledger_text="- T1｜林巡｜翻找冷柜｜结果：只找到空罐｜代价：无",
            required_new_events=["找到能吃的东西"],
        )

    assert captured
    prompt = captured[-1]
    assert "本章已经演过的内容" in prompt
    assert "T1｜林巡｜翻找冷柜" in prompt
    assert "本回合必须新发生的事" in prompt
    assert "找到能吃的东西" in prompt


def test_director_prompt_carries_ledger(sample_blueprint, sample_runtime_state):
    """Director 也要看到账本——让它一开始就别提重复方案。"""
    from app.services.director_v3 import build_director_user_prompt

    prompt = build_director_user_prompt(
        chapter_no=1,
        chapter_title="第一章 空罐",
        current_turn=2,
        estimated_turns=3,
        chapter_blueprint=sample_blueprint,
        runtime_state=sample_runtime_state,
        contract={},
        played_beats="- T1｜林巡｜翻找冷柜｜结果：只找到空罐｜代价：无",
    )
    assert "本章已经演过的拍" in prompt
    assert "翻找冷柜" in prompt

    # 没有账本（第一回合）时不该出现空标题
    bare = build_director_user_prompt(
        chapter_no=1,
        chapter_title="第一章 空罐",
        current_turn=1,
        estimated_turns=3,
        chapter_blueprint=sample_blueprint,
        runtime_state=sample_runtime_state,
        contract={},
    )
    assert "本章已经演过的拍" not in bare
