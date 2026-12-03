"""Kernel 提示词与传参的回归用例。

背景（2026-11-29 日志复盘）：

1. 第一屏设了视角、体量、单章字数与平台，真正喂给 Kernel 的只有
   `platform_id: fanqie`。作者选的是「第一人称 / 3 万字短篇」，模型却按长篇
   连载设计引擎——参数在界面上是硬约束，在提示词里根本不存在。
2. System Prompt 里写着「末世 / 时间回溯 / 黑色幽默 /《我在末世拯救死党》」，
   模型把它们当成模板，无关创意也被拽回末日拯救死党；还要求「所有字段不得为
   空数组」，逼着模型给线性叙事硬造一个不存在的「穿越回溯」机制。

这组用例锁住四件事：第一屏的每一项都进提示词、缺省项有明确文案、提示词里没有
题材示例、`narrative_mechanisms` 允许空数组。
"""

from __future__ import annotations

import pytest

from app.services import kernel as kernel_service
from app.services.kernel import (
    KERNEL_SYSTEM_PROMPT,
    build_user_prompt,
    fallback_kernel,
)
from app.services.model_gateway import GatewayResponse

#: 明确不允许再出现的题材锚点。模型看到具体例子就会照着套。
FORBIDDEN_ANCHORS = ("末世", "时间回溯", "时间循环", "黑色幽默", "我在末世拯救死党", "末日")


def test_user_prompt_carries_every_control_from_the_first_screen():
    prompt = build_user_prompt(
        raw_idea="一个大学生能看见别人的死亡倒计时",
        constraints="节奏要轻松搞笑",
        selected_genre="light_comedy",
        tone_tags=["轻松幽默", "反套路"],
        avoid_tags=["苦情绝症"],
        platform_id="fanqie",
        volume_tier="short_1_5w",
        target_total_words=30000,
        target_chapter_words=4000,
        pov_mode="first_person",
        opening_preference="crisis_in_medias_res",
    )

    # 创意与约束
    assert "一个大学生能看见别人的死亡倒计时" in prompt
    assert "节奏要轻松搞笑" in prompt
    # 题材代码要翻成中文，否则模型得自己猜 light_comedy 是什么
    assert "轻喜剧" in prompt
    # 基调 / 避雷
    assert "轻松幽默、反套路" in prompt
    assert "苦情绝症" in prompt
    # 平台名与节奏要求（不是只有 fanqie 这个代号）
    assert "番茄小说" in prompt
    assert "前三章必须显形核心金手指" in prompt
    # 体量与字数
    assert "短篇" in prompt
    assert "预计总字数约 3 万字" in prompt
    assert "单章建议约 4000 字" in prompt
    # 视角与开局
    assert "第一人称" in prompt
    assert "突发危机" in prompt


def test_missing_optional_fields_get_explicit_defaults():
    """没填的项要给「由你判断」的明确授权，而不是留空。"""
    prompt = build_user_prompt(raw_idea="一句话脑洞")

    assert "无额外手动约束" in prompt
    assert "由模型根据故事创意自行提炼" in prompt
    assert "无额外快捷避雷项" in prompt
    assert "未指定平台" in prompt
    assert "按商业网文通用节奏执行" in prompt
    assert "未指定（请按创意的天然容量判断" in prompt
    assert "第三人称有限视角" in prompt


def test_system_prompt_has_no_genre_anchor():
    """System Prompt 里不许出现任何具体题材示例。"""
    hits = [anchor for anchor in FORBIDDEN_ANCHORS if anchor in KERNEL_SYSTEM_PROMPT]
    assert hits == [], f"System Prompt 里仍有题材锚点：{hits}"


def test_system_prompt_allows_empty_narrative_mechanisms():
    """线性叙事允许 narrative_mechanisms 为 []，不许逼模型硬造机制。"""
    assert "必须输出空数组 []" in KERNEL_SYSTEM_PROMPT
    # 同时不能还留着「所有字段不得为空数组」这种一刀切
    assert "不得为空数组" not in KERNEL_SYSTEM_PROMPT


def test_system_prompt_caps_mechanism_length():
    """机制是一句结构说明，给模型一个与归一化上限一致的字数。"""
    assert "每条不超过 60 字" in KERNEL_SYSTEM_PROMPT
    assert "结构怎么运转" in KERNEL_SYSTEM_PROMPT


def test_system_prompt_requires_a_benefit_and_a_cost():
    """core_mechanism 必须同时写收益与代价，不能只有纯惩罚。"""
    assert "核心收益" in KERNEL_SYSTEM_PROMPT
    assert "代价或限制" in KERNEL_SYSTEM_PROMPT


def test_system_prompt_forbids_field_echo():
    assert "严禁把同一句话改换语序复制到多个字段" in KERNEL_SYSTEM_PROMPT


@pytest.mark.asyncio
async def test_propose_kernel_asks_for_a_creative_temperature(monkeypatch):
    """0.3 会把创意锁死成套路；这个节点要 0.65。"""
    captured: dict = {}

    async def fake_completion(**kwargs):
        captured.update(kwargs)
        return GatewayResponse(
            content="",
            parsed_json=fallback_kernel(original_idea="一句话脑洞"),
            node="kernel",
            provider="stub",
            model="stub",
            latency_ms=1,
        )

    monkeypatch.setattr(kernel_service.model_gateway, "chat_completion", fake_completion)

    await kernel_service.propose_kernel(raw_idea="一句话脑洞", platform_id="fanqie")

    assert captured["node"] == "kernel"
    assert captured["temperature"] == pytest.approx(0.65)
    # 思考模式保留：这个节点需要推演，不需要靠关掉思考来省 token
    assert "reasoning_effort" not in captured or captured["reasoning_effort"] != "none"


@pytest.mark.asyncio
async def test_propose_kernel_passes_the_first_screen_into_the_prompt(monkeypatch):
    """端到端：传进来的控制参数要真的出现在 user prompt 里。"""
    captured: dict = {}

    async def fake_completion(**kwargs):
        captured.update(kwargs)
        return GatewayResponse(
            content="",
            parsed_json=fallback_kernel(original_idea="一句话脑洞"),
            node="kernel",
            provider="stub",
            model="stub",
            latency_ms=1,
        )

    monkeypatch.setattr(kernel_service.model_gateway, "chat_completion", fake_completion)

    await kernel_service.propose_kernel(
        raw_idea="一句话脑洞",
        constraints="不要苦大仇深",
        selected_genre="light_comedy",
        tone_tags=["轻松幽默"],
        avoid_tags=["苦情绝症"],
        platform_id="qidian",
        volume_tier="medium",
        target_total_words=300000,
        target_chapter_words=2800,
        pov_mode="third_omniscient",
        opening_preference="flashback_suspense",
    )

    user_prompt = captured["messages"][1]["content"]
    assert "不要苦大仇深" in user_prompt
    assert "轻喜剧" in user_prompt
    assert "轻松幽默" in user_prompt
    assert "苦情绝症" in user_prompt
    assert "起点中文网" in user_prompt
    assert "中长篇" in user_prompt
    assert "预计总字数约 30 万字" in user_prompt
    assert "第三人称全知视角" in user_prompt
    assert "倒叙悬念" in user_prompt
