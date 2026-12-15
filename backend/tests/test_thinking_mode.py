"""思考链判定：不能靠模型名白名单「猜」，漏判的代价是把输出预算烧光。

真实事故（2026-11-24）：作者把模型换成 `Qwen3.8-27B-TurboFCFusion-…`。
`_is_reasoning_model()` 只认 `("r1","think","reason","qwq","inkling")`，一个都
不命中，于是网关：

* 不注入「思考收敛硬约束」；
* payload 里没有 `enable_thinking`，前端徽章显示「默认 / 未启用」。

而这个模型**默认就在思考**（实测 `reasoning_tokens=77`），没人约束它，
16384 的预算被思考链吃光。

所以这里钉住三件事：

1. `auto` 下，本地端点的未知模型**按思考模型处理**（注入收敛指令 + 下发
   `enable_thinking`，宁可多注入，也不要漏）；
2. 远程端点不认识的模型仍按非思考处理——远程 API 不认识 `enable_thinking`
   这个字段，乱发会 400，不能赌；
3. 只对**确认**的思考模型（白名单命中 / 配置 on）跳过 `response_format` 语法
   遮罩。对「本地未知模型」只加指令、不动结构约束——那是基于假设的删减，
   而实测该模型带 json_schema 仍能正常思考。
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from pydantic import BaseModel

from app.core.model_config import ModelConfigManager, ProviderProfile
from app.services import model_gateway as gw

LOCAL_URL = "http://127.0.0.1:8888/v1"
REMOTE_URL = "https://api.example.com/v1"
QWEN38 = "Qwen3.8-27B-TurboFCFusion-735-882-Here-Uncen-NEO-CODER-MAX-MTP-Q4_K_M"


class TestResolveThinking:
    @pytest.mark.parametrize(
        (
            "model",
            "mode",
            "base_url",
            "no_think",
            "enabled",
            "send",
            "skip_mask",
            "logged",
            "send_disable",
        ),
        [
            # 事故现场：本地端点 + 不在白名单里的新模型 → 必须按思考模型处理。
            # skip_mask=True：实测该端点一旦收到 response_format，思考直接被掐掉
            # （reasoning_tokens=0，0.9 秒直出），所以结构化节点也不能挂语法遮罩。
            (QWEN38, "auto", LOCAL_URL, False, True, True, True, "enabled_local_default", False),
            # 白名单命中：原始事故场景（Inkling 被语法锁掐掉思考链）——跳过遮罩
            ("deepseek-r1:8b", "auto", REMOTE_URL, False, True, True, True, "enabled_whitelist", False),
            ("Inkling-2-Mini-oQ4e-mtp", "auto", REMOTE_URL, False, True, True, True, "enabled_whitelist", False),
            # 远程 + 不认识 → 保守：不发非标准字段
            ("gpt-4o", "auto", REMOTE_URL, False, False, False, False, "not_applicable", False),
            # 显式强制
            ("gpt-4o", "on", REMOTE_URL, False, True, True, True, "enabled_by_config", False),
            # 配置 off：必须显式下发关思考字段。不发时默认思考的模型照常想
            # （2026-12-15 kernel 日志：off 下 payload 无任何关思考字段，
            # 实测 5026 reasoning token / 97 秒）。
            ("deepseek-r1:8b", "off", LOCAL_URL, False, False, False, False, "disabled_by_config", True),
            # 调用方要求关闭，优先于一切配置
            ("deepseek-r1:8b", "on", LOCAL_URL, True, False, False, False, "disabled_via_no_think", True),
        ],
    )
    def test_matrix(
        self, model, mode, base_url, no_think, enabled, send, skip_mask, logged, send_disable
    ):
        decision = gw.resolve_thinking(
            model, mode, base_url=base_url, no_think=no_think
        )
        assert decision.enabled is enabled
        assert decision.send_enable_thinking is send
        assert decision.skip_grammar_mask is skip_mask
        assert decision.mode == logged
        assert decision.send_disable_thinking is send_disable

    def test_unknown_config_value_falls_back_to_auto(self):
        # 老配置文件里没有这个字段，或者写了个不认识的值，都不能炸。
        decision = gw.resolve_thinking(QWEN38, None, base_url=LOCAL_URL)
        assert decision.mode == "enabled_local_default"


class _OkClient:
    """只记录 payload，回一个能通过 schema 校验的最小响应。"""

    def __init__(self) -> None:
        self.payloads: list[dict] = []

    def __call__(self, *args, **kwargs):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def post(self, url, headers=None, json=None):
        self.payloads.append(dict(json or {}))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"content": '{"ok": true}'},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 7, "completion_tokens": 3},
            },
            request=httpx.Request("POST", url),
        )


class _Out(BaseModel):
    ok: bool


def _install(
    monkeypatch,
    client,
    *,
    base_url: str,
    thinking_mode: str,
    reasoning_effort: str = "auto",
    max_tokens: int = 8192,
) -> None:
    monkeypatch.setattr(gw.httpx, "AsyncClient", client)
    monkeypatch.setattr(
        gw.model_config_manager,
        "get_config",
        lambda: SimpleNamespace(
            provider="local",
            base_url=base_url,
            api_key="",
            timeout=30,
            temperature=0.7,
            max_tokens=max_tokens,
            thinking_mode=thinking_mode,
            reasoning_effort=reasoning_effort,
        ),
    )
    monkeypatch.setattr(gw.model_config_manager, "get_model_for_node", lambda node: QWEN38)


@pytest.mark.asyncio
async def test_local_unknown_model_gets_directive_and_thinking_flag(monkeypatch):
    client = _OkClient()
    _install(monkeypatch, client, base_url=LOCAL_URL, thinking_mode="auto")

    await gw.model_gateway.invoke(
        node="onboarding",
        messages=[{"role": "system", "content": "你是策划师"}],
        schema_validator=_Out,
    )

    payload = client.payloads[0]
    assert payload["enable_thinking"] is True
    # 实测结论（2026-11-24，本地 omlx 端点）：response_format 与思考互斥。
    # 只要带上 json_schema / json_object，reasoning_tokens 就是 0，
    # 且 enable_thinking=true 会被静默忽略。宁可放弃语法遮罩，也不能掐掉思考，
    # 结构正确性改由 prompt 约束 + JSON 清洗 + schema 校验重试来兜。
    assert "response_format" not in payload
    # 收敛指令必须落到 system message 里
    system = payload["messages"][0]
    assert system["role"] == "system"
    assert "思考与推演收敛硬约束" in system["content"]


@pytest.mark.asyncio
async def test_thinking_off_sends_explicit_disable_and_keeps_json_schema(monkeypatch):
    """配置 off 必须显式下发关思考字段（以前只不发任何字段）。

    默认就思考的本地模型收到裸请求会照常思考：2026-12-15 日志里
    thinking_mode=off 的 kernel 调用 payload 没有任何关思考字段，
    实测 5026 reasoning token / 97.7 秒。
    """
    client = _OkClient()
    _install(monkeypatch, client, base_url=LOCAL_URL, thinking_mode="off")

    await gw.model_gateway.invoke(
        node="onboarding",
        messages=[{"role": "system", "content": "你是策划师"}],
        schema_validator=_Out,
    )

    payload = client.payloads[0]
    assert payload["enable_thinking"] is False
    assert payload["chat_template_kwargs"] == {"enable_thinking": False}
    assert payload["thinking_budget"] == 0
    # 没开思考就不该有收敛指令与 reasoning_effort
    assert "思考与推演收敛硬约束" not in payload["messages"][0]["content"]
    assert payload["response_format"]["type"] == "json_schema"


@pytest.mark.asyncio
async def test_remote_unknown_model_never_gets_the_nonstandard_flag(monkeypatch):
    """远程 API 不认识 enable_thinking，发了就是 400——这里不能「宁可多注入」。"""
    client = _OkClient()
    _install(monkeypatch, client, base_url=REMOTE_URL, thinking_mode="auto")

    await gw.model_gateway.invoke(
        node="onboarding",
        messages=[{"role": "system", "content": "你是策划师"}],
        schema_validator=_Out,
    )

    payload = client.payloads[0]
    assert "enable_thinking" not in payload
    assert payload["response_format"]["type"] == "json_schema"


class TestConfigPersistence:
    def test_profile_defaults_to_auto(self):
        assert ProviderProfile().thinking_mode == "auto"

    def test_thinking_mode_survives_a_round_trip(self):
        # 用 tempfile 而不是 pytest 的 tmp_path：某些沙箱环境下 tmp_path 的
        # `pytest-of-*` 基目录会 mkdir EEXIST，测试还没开始就报错。
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "model_config.json"
            manager = ModelConfigManager(persistence_path=path)
            manager.update_config({"provider": "local", "thinking_mode": "off"})

            saved = json.loads(path.read_text(encoding="utf-8"))
            assert saved["thinking_mode"] == "off"
            assert saved["profiles"]["local"]["thinking_mode"] == "off"

            # 重启后从磁盘恢复
            reloaded = ModelConfigManager(persistence_path=path)
            assert reloaded.get_config().thinking_mode == "off"

    def test_rejects_an_unknown_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = ModelConfigManager(persistence_path=Path(tmp) / "c.json")
            with pytest.raises(Exception):
                manager.update_config({"thinking_mode": "sometimes"})


class TestThinkingBudget:
    """开启思考的调用**至少**给 32768。

    思考链与正文**共用** `max_tokens`：16384 时实测被思考吃光、正文零产出
    （见 `resolve_thinking` 里 2026-11-24 那组对照）。调用点各传各的
    （8192 / 12288 / 16384），逐个改必然漏，所以兜底做在网关里。

    是**下限**不是固定值：`max_tokens` 已经是模型设置里的可配置项，固定覆盖会
    让那个输入框变成摆设（作者填 65536，实际仍发 32768）。
    """

    @pytest.mark.asyncio
    async def test_thinking_call_gets_32768_even_when_the_caller_asked_for_less(self, monkeypatch):
        client = _OkClient()
        _install(monkeypatch, client, base_url=LOCAL_URL, thinking_mode="auto")

        await gw.model_gateway.invoke(
            node="director",
            messages=[{"role": "user", "content": "写一拍"}],
            max_tokens=8192,
        )

        assert client.payloads[0]["max_tokens"] == gw.THINKING_MAX_TOKENS
        assert gw.THINKING_MAX_TOKENS == 32768

    @pytest.mark.asyncio
    async def test_non_thinking_call_keeps_the_caller_budget(self, monkeypatch):
        """远程未知模型不按思考处理，预算就该是调用方给的那个。"""
        client = _OkClient()
        _install(monkeypatch, client, base_url=REMOTE_URL, thinking_mode="auto")

        await gw.model_gateway.invoke(
            node="director",
            messages=[{"role": "user", "content": "写一拍"}],
            max_tokens=8192,
        )

        assert client.payloads[0]["max_tokens"] == 8192

    @pytest.mark.asyncio
    async def test_no_think_call_keeps_the_caller_budget(self, monkeypatch):
        """`no_think=True` 的调用不需要为思考留余量，不该被抬到 32k。"""
        client = _OkClient()
        _install(monkeypatch, client, base_url=LOCAL_URL, thinking_mode="auto")

        await gw.model_gateway.invoke(
            node="actor",
            messages=[{"role": "user", "content": "试演一句"}],
            max_tokens=4096,
            no_think=True,
        )

        assert client.payloads[0]["max_tokens"] == 4096

    @pytest.mark.asyncio
    async def test_config_default_is_overridden_for_thinking_calls(self, monkeypatch):
        """调用方完全不传 max_tokens 时，落的是 config.max_tokens（8192）——
        思考调用同样要抬到 32k，否则「没传」的节点永远是短板。"""
        client = _OkClient()
        _install(monkeypatch, client, base_url=LOCAL_URL, thinking_mode="auto")

        await gw.model_gateway.invoke(
            node="bible",
            messages=[{"role": "user", "content": "提炼设定"}],
        )

        assert client.payloads[0]["max_tokens"] == gw.THINKING_MAX_TOKENS


class TestAuthorBudgetIsAFloor:
    """`max_tokens` 是下限不是固定值——否则模型设置里的输入框就是摆设。"""

    @pytest.mark.asyncio
    async def test_author_budget_above_the_floor_is_respected(self, monkeypatch):
        client = _OkClient()
        _install(
            monkeypatch, client, base_url=LOCAL_URL, thinking_mode="auto", max_tokens=65536
        )

        await gw.model_gateway.invoke(
            node="architecture",
            messages=[{"role": "user", "content": "构建架构"}],
        )

        assert client.payloads[0]["max_tokens"] == 65536

    @pytest.mark.asyncio
    async def test_author_budget_below_the_floor_is_raised(self, monkeypatch):
        client = _OkClient()
        _install(
            monkeypatch, client, base_url=LOCAL_URL, thinking_mode="auto", max_tokens=8192
        )

        await gw.model_gateway.invoke(
            node="architecture",
            messages=[{"role": "user", "content": "构建架构"}],
        )

        assert client.payloads[0]["max_tokens"] == gw.THINKING_MAX_TOKENS


class TestReasoningEffort:
    """思考强度是「起点不是上限」：配了才发，且只在确认思考模型时发。

    远程端点上的非思考模型收到 `reasoning_effort` 可能直接 400，所以不能跟着
    `is_reasoning` 之外的任何条件走；`no_think` 的调用更是连思考都不开。

    注：`no_think` 那三个字段**是否生效取决于模型的 chat template**（2026-11-28
    实测：Qwen3.8 认，Inkling-Unbound 不认）。所以这里只断言"发了什么"，
    不断言"服务端一定照办"——那不是客户端能保证的事。
    """

    @pytest.mark.asyncio
    async def test_configured_effort_is_sent_with_thinking(self, monkeypatch):
        client = _OkClient()
        _install(
            monkeypatch,
            client,
            base_url=LOCAL_URL,
            thinking_mode="auto",
            reasoning_effort="medium",
        )

        await gw.model_gateway.invoke(
            node="director", messages=[{"role": "user", "content": "写一拍"}]
        )

        payload = client.payloads[0]
        assert payload["enable_thinking"] is True
        assert payload["reasoning_effort"] == "medium"

    @pytest.mark.asyncio
    async def test_auto_sends_no_effort_at_all(self, monkeypatch):
        client = _OkClient()
        _install(monkeypatch, client, base_url=LOCAL_URL, thinking_mode="auto")

        await gw.model_gateway.invoke(
            node="director", messages=[{"role": "user", "content": "写一拍"}]
        )

        assert "reasoning_effort" not in client.payloads[0]

    @pytest.mark.asyncio
    async def test_thinking_off_never_sends_effort(self, monkeypatch):
        client = _OkClient()
        _install(
            monkeypatch,
            client,
            base_url=LOCAL_URL,
            thinking_mode="off",
            reasoning_effort="high",
        )

        await gw.model_gateway.invoke(
            node="director", messages=[{"role": "user", "content": "写一拍"}]
        )

        assert "reasoning_effort" not in client.payloads[0]

    @pytest.mark.asyncio
    async def test_no_think_never_sends_effort(self, monkeypatch):
        client = _OkClient()
        _install(
            monkeypatch,
            client,
            base_url=LOCAL_URL,
            thinking_mode="auto",
            reasoning_effort="high",
        )

        await gw.model_gateway.invoke(
            node="actor",
            messages=[{"role": "user", "content": "试演一句"}],
            no_think=True,
        )

        assert "reasoning_effort" not in client.payloads[0]

    @pytest.mark.asyncio
    async def test_remote_unknown_model_never_gets_effort(self, monkeypatch):
        client = _OkClient()
        _install(
            monkeypatch,
            client,
            base_url=REMOTE_URL,
            thinking_mode="auto",
            reasoning_effort="high",
        )

        await gw.model_gateway.invoke(
            node="director", messages=[{"role": "user", "content": "写一拍"}]
        )

        assert "reasoning_effort" not in client.payloads[0]


class TestEffortPersistence:
    def test_effort_is_saved_per_profile(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            manager = ModelConfigManager(persistence_path=path)
            manager.update_config({"provider": "local", "reasoning_effort": "low"})

            assert manager.get_config().reasoning_effort == "low"
            saved = json.loads(path.read_text(encoding="utf-8"))
            assert saved["reasoning_effort"] == "low"
            assert saved["profiles"]["local"]["reasoning_effort"] == "low"

            reloaded = ModelConfigManager(persistence_path=path)
            assert reloaded.get_config().reasoning_effort == "low"

    def test_default_is_auto(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = ModelConfigManager(persistence_path=Path(tmp) / "config.json")
            assert manager.get_config().reasoning_effort == "auto"

    def test_rejects_an_unknown_effort(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = ModelConfigManager(persistence_path=Path(tmp) / "config.json")
            with pytest.raises(Exception):
                manager.update_config({"reasoning_effort": "extreme"})
