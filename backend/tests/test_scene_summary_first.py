"""互动片段 + 整章按 beat 渲染（Narrator v3.2）的验收测试。

两层职责：
- 结算产出结构化 beat（唯一事实来源）；
- 互动层只把 beat 演成 150~250 字第二人称短片段，**不许改写 / 新增 beat**；
- 成稿按 beat 一次渲染，**不读互动片段**（避免「你」与片段细节漏进成稿）。

这里锁四件事：
1. 片段节点只认模型给的 summary，beats 原样抄自结算，模型吐出的 beats 被丢弃；
2. 片段两次都拿不到 → 抛错，不拿"必须产生的结果"糊弄作者；
3. 整章渲染按 beat 顺序拼接，缺拍 / 非 JSON 重试后仍失败就返回空（fail-closed）；
4. 每个 beat 的字数配额按叙事权重分配，合计等于整章目标字数。
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.core.errors import Conflict
from app.schemas.execution_v3 import TurnSceneSummary
from app.services.chapter_execution import _render_chapter_prose
from app.services.narrator_v3 import (
    _plan_beat_budgets,
    render_chapter_from_scenes,
    summarize_turn_scene_v3,
)


def _resp(payload):
    return SimpleNamespace(parsed_json=payload, content="", provider="omlx")


def _scenes() -> list[dict]:
    return [
        {
            "turn_no": 1,
            "summary": "陈屿在走廊尽头的物资堆前清点罐头，应急灯亮起 40 分钟倒计时。",
            "beats": [
                {"action": "陈屿翻找罐头", "dialogue": "", "prop": "罐头", "weight": 1},
                {"action": "应急灯由黄转红", "dialogue": "还有四十分钟。", "prop": "应急灯", "weight": 3},
            ],
        },
        {
            "turn_no": 2,
            "summary": "断层震动，陈屿冲出走廊，苏晚把他顶出裂缝。",
            "beats": [
                {"action": "地面塌陷", "dialogue": "", "prop": "", "weight": 2},
                {"action": "苏晚把陈屿顶出去", "dialogue": "走！", "prop": "银色手表", "weight": 3},
            ],
        },
    ]


def test_beat_budgets_follow_narrative_weight():
    plan = _plan_beat_budgets(_scenes(), 2500)
    assert len(plan) == 4
    assert sum(row["budget"] for row in plan) == 2500, "配额合计必须等于整章目标字数"
    # 权重 3 的拍必须比权重 1 的拍分到更多字
    assert plan[1]["budget"] > plan[0]["budget"]
    for row in plan:
        assert row["min"] < row["budget"] < row["max"]


def test_beat_budgets_scale_down_when_many_beats():
    """拍数变多时单拍上限自动收紧，不允许一拍吃掉半章。"""
    many = [{"turn_no": i, "beats": [{"weight": 2}] * 4} for i in (1, 2, 3)]
    plan = _plan_beat_budgets(many, 2500)
    assert len(plan) == 12
    assert max(row["budget"] for row in plan) < 600


def _resolution() -> dict:
    return {
        "outcome": "partial_success",
        "scene_beats": [
            {"action": "陈屿翻罐头", "dialogue": "", "subtext": "", "prop": "罐头", "weight": 1},
            {"action": "灯转红", "dialogue": "“四十分钟。”", "subtext": "", "prop": "应急灯", "weight": 2},
        ],
        "end_state": "两人在走廊，剩 40 分钟",
        "draft_deltas": {"timeline_event_summary": "应急灯转红，剩 40 分钟"},
    }


@pytest.mark.asyncio
async def test_summarize_turn_copies_beats_from_resolution_and_drops_model_beats():
    """片段节点只演 summary：beats / end_state 原样抄结算，模型另给的 beats 丢弃。"""
    payload = {
        "summary": "你捏开罐头皮，指甲缝里全是灰。应急灯忽然转红，苏晚在隔壁笑了一声：“还有四十分钟呢。”",
        "beats": [
            {"action": "模型自己编的拍", "dialogue": "", "prop": "", "weight": 3},
        ],
        "end_state": "模型自己写的结束处境",
    }
    with patch(
        "app.services.narrator_v3.model_gateway.chat_completion", AsyncMock(return_value=_resp(payload))
    ):
        out = await summarize_turn_scene_v3(
            session=AsyncMock(),
            chapter_no=1,
            current_turn=1,
            estimated_turns=3,
            selected_option={"action_intent": "清点物资", "scene_location": "走廊"},
            resolution=_resolution(),
            runtime_state={},
            previous_scenes=[],
        )
    assert isinstance(out, TurnSceneSummary)
    assert "你捏开罐头皮" in out.summary
    assert [b.action for b in out.beats] == ["陈屿翻罐头", "灯转红"]
    assert out.beats[1].dialogue == "“四十分钟。”"
    assert out.end_state == "两人在走廊，剩 40 分钟"


@pytest.mark.asyncio
async def test_summarize_turn_raises_when_model_returns_no_summary():
    """两次都拿不到片段 → 抛错，不拿"必须产生的结果"编一段像摘要的东西。"""
    from app.core.errors import HardValidationFailed

    gateway = AsyncMock(return_value=_resp({"summary": ""}))
    with patch("app.services.narrator_v3.model_gateway.chat_completion", gateway):
        with pytest.raises(HardValidationFailed):
            await summarize_turn_scene_v3(
                session=AsyncMock(),
                chapter_no=1,
                current_turn=1,
                estimated_turns=3,
                selected_option={"action_intent": "清点物资", "scene_location": "走廊"},
                resolution=_resolution(),
                runtime_state={},
            )
    assert gateway.await_count == 2, "第一次拿不到片段要重试一次，不立刻放弃"


@pytest.mark.asyncio
async def test_summarize_turn_prompt_uses_resolution_beats_not_summary_facts():
    """片段提示词里给的是结算 beat，且明确告诉模型不许新增事实。"""
    gateway = AsyncMock(return_value=_resp({"summary": "你伸手去摸罐头皮。"}))
    with patch("app.services.narrator_v3.model_gateway.chat_completion", gateway):
        await summarize_turn_scene_v3(
            session=AsyncMock(),
            chapter_no=1,
            current_turn=1,
            estimated_turns=3,
            selected_option={"action_intent": "清点物资", "scene_location": "走廊"},
            resolution=_resolution(),
            runtime_state={},
        )
    prompt = gateway.await_args.kwargs["messages"][1]["content"]
    assert "陈屿翻罐头" in prompt
    assert "灯转红" in prompt
    assert "四十分钟。" in prompt
    assert "不许新增" in prompt or "不许改写" in prompt
    assert "150~250" in prompt


@pytest.mark.asyncio
async def test_render_chapter_uses_one_call_and_keeps_beat_order():
    payload = {
        "beats": [
            {"beat_no": 1, "text": "陈屿把手伸进罐头皮，指甲缝里全是灰。"},
            {"beat_no": 2, "text": "应急灯由黄转红，蜂鸣撕开走廊的安静。"},
            {"beat_no": 3, "text": "地面塌了一块，他左脚陷进去。"},
            {"beat_no": 4, "text": "苏晚从后面顶住他的肩，把他推出裂缝。"},
        ]
    }
    gateway = AsyncMock(return_value=_resp(payload))
    with patch("app.services.narrator_v3.model_gateway.chat_completion", gateway):
        prose, plan = await render_chapter_from_scenes(
            session=AsyncMock(), chapter_no=1, scenes=_scenes(), target_word_count=2500
        )

    assert gateway.await_count == 1, "整章必须一次渲染——分次渲染就会把同一件道具再捡一遍"
    assert len(plan) == 4
    assert prose.index("指甲缝里全是灰") < prose.index("苏晚从后面顶住")
    assert "beat_no" not in prose, "正文里不许残留结构字段"


@pytest.mark.asyncio
async def test_render_chapter_returns_empty_when_json_is_missing_twice():
    """模型没按 JSON 输出：重试一次，两次都拿不到 beats 就返回空（不拿普通文本充数）。"""
    gateway = AsyncMock(
        return_value=SimpleNamespace(parsed_json=None, content="他推开门，风灌进来。", provider="omlx")
    )
    with patch("app.services.narrator_v3.model_gateway.chat_completion", gateway):
        prose, plan = await render_chapter_from_scenes(
            session=AsyncMock(), chapter_no=1, scenes=_scenes(), target_word_count=2500
        )
    assert prose == ""
    assert len(plan) == 4
    assert gateway.await_count == 2


@pytest.mark.asyncio
async def test_render_chapter_raises_when_beats_missing_twice():
    """缺拍 = 残章：重试一次仍缺就抛错，不拿"已有部分"交差。"""
    from app.core.errors import HardValidationFailed

    payload = {"beats": [{"beat_no": 1, "text": "陈屿把手伸进罐头皮。"}]}
    gateway = AsyncMock(return_value=_resp(payload))
    with patch("app.services.narrator_v3.model_gateway.chat_completion", gateway):
        with pytest.raises(HardValidationFailed):
            await render_chapter_from_scenes(
                session=AsyncMock(), chapter_no=1, scenes=_scenes(), target_word_count=2500
            )
    assert gateway.await_count == 2


@pytest.mark.asyncio
async def test_render_chapter_prose_is_fail_closed():
    """渲染不出正文时抛 Conflict，不许把摘要当正文写进 full_prose。"""
    ctx = {
        "chapter_no": 1,
        "working_title": "第一章",
        "scene_summaries": _scenes(),
        "full_prose": "摘要摘要摘要",
        "prose_rendered": False,
        "target_word_count": 2500,
    }
    with patch(
        "app.services.chapter_execution.render_chapter_from_scenes",
        AsyncMock(return_value=("", [])),
    ):
        with pytest.raises(Conflict):
            await _render_chapter_prose(AsyncMock(), ctx)
    assert ctx["prose_rendered"] is False, "失败时不能把状态改成已渲染"


@pytest.mark.asyncio
async def test_render_chapter_prose_writes_back_and_flags_rendered():
    ctx = {
        "chapter_no": 1,
        "working_title": "第一章",
        "scene_summaries": _scenes(),
        "full_prose": "摘要摘要摘要",
        "prose_rendered": False,
        "target_word_count": 2500,
    }
    plan = [{"beat_no": i, "budget": 600, "min": 450, "max": 810} for i in range(1, 5)]
    with patch(
        "app.services.chapter_execution.render_chapter_from_scenes",
        AsyncMock(return_value=("他推开门，风灌进来。" * 20, plan)),
    ):
        prose = await _render_chapter_prose(AsyncMock(), ctx)

    assert prose == ctx["full_prose"]
    assert ctx["prose_rendered"] is True
    assert ctx["current_chars"] > 0
    assert len(ctx["beat_plan"]) == 4


@pytest.mark.asyncio
async def test_summarizer_gets_ledger_and_required_events():
    """摘要阶段同样要拿到"本章已演过什么"，否则它会把同一件事再规划一遍。"""
    gateway = AsyncMock(return_value=_resp({"summary": "一段摘要"}))
    with patch("app.services.narrator_v3.model_gateway.chat_completion", gateway):
        await summarize_turn_scene_v3(
            session=AsyncMock(),
            chapter_no=1,
            current_turn=2,
            estimated_turns=3,
            selected_option={"action_intent": "找吃的", "scene_location": "走廊"},
            resolution=_resolution(),
            runtime_state={},
            beat_ledger_text="T1｜翻找冷柜｜拿到两罐豆子",
            required_new_events=["必须发生一次塌方"],
        )
    prompt = gateway.await_args.kwargs["messages"][1]["content"]
    assert "T1｜翻找冷柜" in prompt
    assert "必须发生一次塌方" in prompt
    assert "严禁重演" in prompt


def test_director_option_prompt_demands_short_interactive_copy():
    """选项文案是互动式短文案（15~25 字、第二人称/极简动作宣言、无地点前缀/类型标签/结果）。"""
    from app.services.director_v3 import DIRECTOR_SYSTEM_PROMPT

    assert "15~25 个字" in DIRECTOR_SYSTEM_PROMPT
    assert "第二人称" in DIRECTOR_SYSTEM_PROMPT
    assert "不带地点前缀" in DIRECTOR_SYSTEM_PROMPT
    assert "不带类型标签" in DIRECTOR_SYSTEM_PROMPT
    assert "不剧透" in DIRECTOR_SYSTEM_PROMPT


def test_director_option_prompt_carries_previous_tail():
    """上一拍末两句必须进提示词，三选项才接得住上一拍结尾。"""
    from app.services.director_v3 import build_director_user_prompt

    prompt = build_director_user_prompt(
        chapter_no=1,
        chapter_title="停尸房夜班",
        current_turn=2,
        estimated_turns=4,
        chapter_blueprint={
            "chapter_goal": "撑过第一夜",
            "entry_premise": "你在值班室听到走廊有脚步声",
            "scene_affordances": [],
        },
        runtime_state={},
        contract={},
        previous_tail="脚步声停在门外。你握着门把，屏住了呼吸。",
    )
    assert "上一拍怎么收的" in prompt
    assert "脚步声停在门外" in prompt
