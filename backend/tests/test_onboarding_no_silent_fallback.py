"""开书向导：模型答坏了就让作者重试，绝不静默换成手写模板。

这条规则来自一次真实对话：作者发现「分析想法」返回的三套书名、卖点、金手指
全是系统写死的，而界面上看起来像是模型给的。既然这些模板句最终会进入圣经、
大纲和正文，那它们就不能在没有提示的情况下冒充模型产出。

唯一例外是 `provider=fake`——那不是「模型答坏了」，而是根本没有模型，
用于离线演示与测试。这条路径必须保留，否则整套测试与演示都走不动。

因此四个步骤（分析 / 商业对标 / 世界观圣经 / 分章细纲）共用同一套契约：

* 真实 provider + 没有可用 JSON  → 422，告诉作者重试；
* 真实 provider + JSON 缺字段    → 422，列出缺了哪些字段；
* provider=fake + 什么都没有     → 用手写模板（这是模拟，不是降级）。
"""

from __future__ import annotations

import pytest

from app.core.errors import HardValidationFailed
from app.services import onboarding as ob
from app.services.model_gateway import GatewayResponse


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

    monkeypatch.setattr(ob.model_gateway, "chat_completion", fake_chat_completion)


@pytest.mark.asyncio
async def test_market_fit_errors_instead_of_returning_a_template(
    session_factory, monkeypatch
):
    _stub(monkeypatch, None, provider="omlx")

    async with session_factory() as session:
        with pytest.raises(HardValidationFailed) as excinfo:
            await ob.evaluate_market_fit(session, "末世回溯救好友", "time_loop", "qidian")

    assert excinfo.value.details["label"] == "商业对标建议"
    assert "重试" in str(excinfo.value)


@pytest.mark.asyncio
async def test_market_fit_keeps_the_template_only_for_the_fake_provider(
    session_factory, monkeypatch
):
    _stub(monkeypatch, None, provider="fake")

    async with session_factory() as session:
        result = await ob.evaluate_market_fit(session, "末世回溯救好友", "time_loop", "qidian")

    assert result.degraded is True
    assert result.innovation_score is None


@pytest.mark.asyncio
async def test_bible_errors_instead_of_returning_a_template(session_factory, monkeypatch):
    _stub(monkeypatch, None, provider="omlx")

    async with session_factory() as session:
        with pytest.raises(HardValidationFailed) as excinfo:
            await ob.generate_world_bible(
                session, "雾港试作", "一个停在十一点五十九分的钟楼。", "suspense", "fanqie"
            )

    assert excinfo.value.details["label"] == "世界观圣经"


@pytest.mark.asyncio
async def test_plan_errors_instead_of_returning_a_template(session_factory, monkeypatch):
    _stub(monkeypatch, None, provider="omlx")

    async with session_factory() as session:
        with pytest.raises(HardValidationFailed) as excinfo:
            await ob.generate_story_plan(
                session,
                "雾港试作",
                "suspense",
                "fanqie",
                {"power_system": {"name": "钟摆", "levels": []}},
                [{"name": "林寻", "role": "protagonist"}],
            )

    assert excinfo.value.details["label"] == "分章细纲"


@pytest.mark.asyncio
async def test_market_fit_endpoint_returns_422_not_a_template(client, monkeypatch):
    """端到端：第 2 步拿到的是 422 + 一句人话，而不是一份冒充模型的模板。"""
    _stub(monkeypatch, None, provider="omlx")

    response = await client.post(
        "/api/onboarding/market-fit",
        json={
            "idea_summary": "朋友为救我而死，我无限回溯",
            "genre_primary": "time_loop",
            "platform_id": "qidian",
        },
    )

    assert response.status_code == 422, response.text
    body = response.json()["error"]
    assert body["code"] == "HARD_VALIDATION_FAILED"
    assert "商业对标建议" in body["message"]
    assert "重试" in body["message"]


@pytest.mark.asyncio
async def test_bible_endpoint_returns_422_not_a_template(client, monkeypatch):
    _stub(monkeypatch, None, provider="omlx")

    response = await client.post(
        "/api/onboarding/generate-bible",
        json={
            "title": "雾港试作",
            "seed_idea": "一个停在十一点五十九分的钟楼。",
            "genre_primary": "suspense",
            "platform_id": "fanqie",
        },
    )

    assert response.status_code == 422, response.text
    assert response.json()["error"]["details"]["label"] == "世界观圣经"
