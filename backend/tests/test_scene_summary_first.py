"""摘要先行（Narrator v3.1）的验收测试。

改造动机（2026-11-25/26 的日志）：
- 逐回合渲染 600~1000 字，一次 500 秒跑完才发现闸门不过，整章重来；
- 正文太长，每次调用只看得到部分上文，于是「Turn2 捡了手表、Turn3 又捡一次」。

新链路：逐回合只出 300~500 字摘要 + 3~6 个 beat，正文在整章末尾**一次**渲染。
这里锁四件事：
1. 摘要能解析成 beats，解析失败要兜底而不是抛异常；
2. 整章渲染只调用**一次**模型，按 beat 顺序拼接；
3. 每个 beat 的字数配额按叙事权重分配，合计等于整章目标字数；
4. 渲染不出正文时 fail-closed，绝不把摘要当正文交出去。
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


@pytest.mark.asyncio
async def test_summarize_turn_parses_beats():
    payload = {
        "summary": "陈屿清点罐头时应急灯转红，苏晚在隔壁笑了一声。",
        "beats": [
            {"action": "陈屿翻罐头", "dialogue": "", "prop": "罐头", "weight": 1},
            {"action": "灯转红", "dialogue": "四十分钟。", "prop": "应急灯", "weight": 2},
        ],
        "end_state": "两人在走廊，剩 40 分钟",
    }
    with patch(
        "app.services.narrator_v3.model_gateway.chat_completion", AsyncMock(return_value=_resp(payload))
    ):
        out = await summarize_turn_scene_v3(
            session=AsyncMock(),
            chapter_no=1,
            current_turn=1,
            estimated_turns=3,
            selected_option={"dramatic_intent": {"dramatic_goal": "清点物资"}},
            runtime_state={},
            previous_scenes=[],
        )
    assert isinstance(out, TurnSceneSummary)
    assert len(out.beats) == 2
    assert out.beats[1].weight == 2
    assert "40 分钟" in out.end_state


@pytest.mark.asyncio
async def test_summarize_turn_falls_back_instead_of_raising():
    """模型返回空 → 用方案的"必须产生的结果"兜底，绝不返回空摘要。"""
    option = {
        "dramatic_intent": {"dramatic_goal": "清点物资"},
        "state_deltas": {"timeline_event_summary": "应急灯亮起 40 分钟倒计时"},
    }
    with patch(
        "app.services.narrator_v3.model_gateway.chat_completion", AsyncMock(return_value=_resp(None))
    ):
        out = await summarize_turn_scene_v3(
            session=AsyncMock(),
            chapter_no=1,
            current_turn=1,
            estimated_turns=3,
            selected_option=option,
            runtime_state={},
        )
    assert out.summary == "应急灯亮起 40 分钟倒计时"
    assert len(out.beats) == 1, "没有 beat 时必须补一个，否则整章渲染会拿到空清单"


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
async def test_render_chapter_accepts_plain_prose_when_json_is_missing():
    """模型没按 JSON 输出时，整段当正文用——总比丢稿好。"""
    with patch(
        "app.services.narrator_v3.model_gateway.chat_completion",
        AsyncMock(return_value=SimpleNamespace(parsed_json=None, content="他推开门，风灌进来。", provider="omlx")),
    ):
        prose, _ = await render_chapter_from_scenes(
            session=AsyncMock(), chapter_no=1, scenes=_scenes(), target_word_count=2500
        )
    assert prose == "他推开门，风灌进来。"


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
    gateway = AsyncMock(return_value=_resp({"summary": "一段摘要", "beats": [{"action": "翻冷柜"}]}))
    with patch("app.services.narrator_v3.model_gateway.chat_completion", gateway):
        await summarize_turn_scene_v3(
            session=AsyncMock(),
            chapter_no=1,
            current_turn=2,
            estimated_turns=3,
            selected_option={"dramatic_intent": {"dramatic_goal": "找吃的"}},
            runtime_state={},
            beat_ledger_text="T1｜翻找冷柜｜拿到两罐豆子",
            required_new_events=["必须发生一次塌方"],
        )
    prompt = gateway.await_args.kwargs["messages"][1]["content"]
    assert "T1｜翻找冷柜" in prompt
    assert "必须发生一次塌方" in prompt
    assert "严禁重演" in prompt
