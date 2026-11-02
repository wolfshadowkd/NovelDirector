"""开书向导第 1 步「分析想法」不能因为模型少写一个花括号就 500。

线上事故（2026-10-31 15:03，provider=omlx / Qwen3.6-35B-A3B）：

模型的原始输出少了 `protagonist` 的闭合花括号，`tone` 于是被写进了
`protagonist` 里面 —— JSON 本身合法，内容也一个不少，只是根上缺 `tone`。
`analyze_idea` 当时用 `OnboardingAnalyzeResponse(**data)` 裸构造，pydantic 抛
ValidationError，落到全局 handler 就是：

    POST /api/onboarding/analyze -> 500 (15485ms) unhandled ValidationError
    前端：「服务内部错误（ValidationError）」

作者等了 15 秒，丢掉了一份 90% 完好的答案，只拿到一句看不懂的话。

这里钉住两条契约：
1. 字段**位置**错（tone 落在 protagonist 里）→ 无损搬回根上，答案照用；
2. 字段**真缺** → 422 + 明确的缺失清单，而不是 500，且不写入任何数据。
"""

from __future__ import annotations

import json

import pytest

from app.core.errors import HardValidationFailed
from app.services import onboarding as onboarding_service
from app.services.model_gateway import GatewayResponse

#: 线上那条返回，逐字复刻（含 tone 嵌在 protagonist 里的错误位置）。
_MISPLACED_TONE = {
    "titles": [
        "时间循环：为了救你，我死了一万次",
        "末世：朋友救我而死，我无限回溯",
        "死神手表：我在末世无限读档",
    ],
    "suggested_genre": "time_loop",
    "suggested_platform": "fanqie",
    "platform_fit_reason": "番茄小说读者偏好快节奏、强情绪、高反转的爽文。",
    "golden_finger": {
        "name": "逆时之表（Chronos Watch）",
        "mechanism": "通过手表读取时间回溯能力，回溯后保留全部记忆。",
        "cost": "每次回溯消耗精神锚点。",
        "visual_cue": "表盘泛起幽蓝色波纹。",
    },
    "selling_points": [
        "宿命悖论：朋友必死，主角通过无数次死亡寻找唯一生路",
        "信息差爽点：利用前世记忆卡BUG、避陷阱、提前截胡资源",
        "悬疑反转：末世真相并非丧尸，而是高维文明的筛选实验",
    ],
    "protagonist": {
        "name": "林溯",
        "identity": "末世幸存者 / 秘密的情报贩子",
        "core_desire": "复活好友并揭开末世真相",
        "core_fear": "忘记真正重要的事",
        "personality": ["吐槽役", "隐忍坚韧", "死脑筋", "乐观派"],
        # ↓ 错误位置：本该在根上
        "tone": {"humor": 0.4, "suspense": 0.6, "darkness": 0.4, "passion": 0.8},
    },
}


def _stub(monkeypatch, payload: dict | None, *, provider: str = "omlx") -> None:
    async def fake_chat_completion(**_kwargs) -> GatewayResponse:
        return GatewayResponse(
            content="",
            parsed_json=payload,
            node="onboarding",
            provider=provider,
            model="stub",
            latency_ms=1,
            input_tokens=1,
            output_tokens=1,
        )

    monkeypatch.setattr(
        onboarding_service.model_gateway, "chat_completion", fake_chat_completion
    )


@pytest.mark.asyncio
async def test_misplaced_tone_is_hoisted_not_a_500(client, session_factory, monkeypatch):
    _stub(monkeypatch, _MISPLACED_TONE)

    async with session_factory() as session:
        result = await onboarding_service.analyze_idea(
            session, "朋友为救我而死，我无限回溯", genre_primary="time_loop"
        )

    # 答案完整保留，tone 回到了根上，数值一个没改。
    assert result.tone == {
        "humor": 0.4,
        "suspense": 0.6,
        "darkness": 0.4,
        "passion": 0.8,
    }
    assert result.protagonist["name"] == "林溯"
    assert "tone" not in result.protagonist, "搬走之后不该在原地留一份"
    assert result.titles[0] == "时间循环：为了救你，我死了一万次"


@pytest.mark.asyncio
async def test_really_missing_field_raises_422_not_500(client, session_factory, monkeypatch):
    """字段真的没了：不许编，也不许 500 —— 说清楚缺什么，让作者重试。"""
    payload = {k: v for k, v in _MISPLACED_TONE.items() if k != "selling_points"}
    _stub(monkeypatch, payload)

    async with session_factory() as session:
        with pytest.raises(HardValidationFailed) as excinfo:
            await onboarding_service.analyze_idea(session, "一个没有爽点的故事")

    assert "selling_points" in str(excinfo.value)
    assert excinfo.value.details["missing_fields"] == ["selling_points"]


@pytest.mark.asyncio
async def test_analyze_endpoint_returns_422_with_a_readable_message(client, monkeypatch):
    """端到端：接口层给出 422 + 能读懂的话，而不是「服务内部错误」。

    这里模拟「模型根本没写 tone」——protagonist 还在，但里面也没有 tone，
    属于无损修复救不回来的情况。
    """
    payload = json.loads(json.dumps(_MISPLACED_TONE))
    payload["protagonist"].pop("tone")
    _stub(monkeypatch, payload)

    response = await client.post(
        "/api/onboarding/analyze",
        json={"idea": "朋友为救我而死，我无限回溯", "genre_primary": "time_loop"},
    )

    assert response.status_code == 422, response.text
    body = response.json()["error"]
    assert body["code"] == "HARD_VALIDATION_FAILED"
    assert "缺少" in body["message"]
    assert "tone" in body["message"]
    assert body["details"]["missing_fields"] == ["tone"]


@pytest.mark.asyncio
async def test_real_provider_with_no_json_asks_the_author_to_retry(
    client, session_factory, monkeypatch
):
    """真实 provider 没给出 JSON：422 让作者重试，**不许**拿模板冒充模型方案。"""
    _stub(monkeypatch, None, provider="omlx")

    async with session_factory() as session:
        with pytest.raises(HardValidationFailed) as excinfo:
            await onboarding_service.analyze_idea(session, "随便一个想法")

    assert "重试" in str(excinfo.value)
    assert excinfo.value.details["label"] == "立项分析"


@pytest.mark.asyncio
async def test_fake_provider_still_uses_the_template(client, session_factory, monkeypatch):
    """`provider=fake` 不是「模型答坏了」，是根本没有模型——离线演示与测试专用。

    这是唯一允许模板顶上的情况，否则整个离线链路（以及所有测试）都走不动。
    """
    _stub(monkeypatch, None, provider="fake")

    async with session_factory() as session:
        result = await onboarding_service.analyze_idea(session, "随便一个想法")

    assert result.titles and result.tone
