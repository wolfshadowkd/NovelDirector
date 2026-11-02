"""模型端点探测：先分清「连不上」和「被拒绝」，再说话。

真实故障（2026-11-01）：作者配了远程 OpenAI 兼容端点
`https://developer.amd.com.cn/radeon/api/v1`，探测结果却是
「Cannot connect ... Please ensure Ollama or local model server is running」。
实际原因是端点返回 `401 {"detail":"Invalid bearer token"}` —— 网络通、端点在线，
被拒的是 Key。旧实现只认 HTTP 200，其它全部落到同一句本地 Ollama 文案，
远程/本地的诊断因此完全没有区分。
"""

from __future__ import annotations

import httpx
import pytest

from app.core import model_config
from app.core.model_config import (
    describe_probe_failure,
    endpoint_kind,
    http_error_hint,
    model_config_manager,
)

REMOTE = "https://developer.amd.com.cn/radeon/api/v1"
LOCAL = "http://127.0.0.1:11434/v1"


def test_endpoint_kind_separates_local_from_remote() -> None:
    assert endpoint_kind(LOCAL) == "local"
    assert endpoint_kind("http://localhost:8000/v1") == "local"
    assert endpoint_kind("http://127.0.0.1:8888/v1") == "local"
    assert endpoint_kind(REMOTE) == "remote"
    assert endpoint_kind("http://192.168.1.20:8000/v1") == "remote"


def test_401_is_reported_as_auth_failure_not_as_a_dead_server() -> None:
    failure = describe_probe_failure(
        target_url=REMOTE, status_code=401, detail="Invalid bearer token"
    )
    assert failure["error_kind"] == "auth"
    message = failure["message"]
    assert "远程模型端点" in message
    assert "401" in message
    assert "Invalid bearer token" in message
    assert "Key" in message
    # 本地/远程没区分的旧文案不能再出现
    assert "ollama" not in message.lower()
    assert "本地服务" not in message


def test_local_401_is_still_an_auth_problem() -> None:
    failure = describe_probe_failure(target_url=LOCAL, status_code=401)
    assert failure["error_kind"] == "auth"
    assert "启动" not in failure["message"]


def test_remote_connect_error_does_not_tell_you_to_start_ollama() -> None:
    failure = describe_probe_failure(
        target_url=REMOTE, exc=httpx.ConnectError("[Errno 61] Connection refused")
    )
    assert failure["error_kind"] == "unreachable"
    assert "远程模型端点" in failure["message"]
    assert "ollama" not in failure["message"].lower()


def test_local_connect_error_points_at_the_local_service() -> None:
    failure = describe_probe_failure(
        target_url=LOCAL, exc=httpx.ConnectError("[Errno 61] Connection refused")
    )
    assert failure["error_kind"] == "unreachable"
    assert "本地模型端点" in failure["message"]
    assert "Ollama" in failure["message"]


def test_dns_failure_is_named_as_dns() -> None:
    failure = describe_probe_failure(
        target_url="https://no-such-host.invalid/v1",
        exc=httpx.ConnectError("[Errno 8] nodename nor servname provided"),
    )
    assert failure["error_kind"] == "dns"
    assert "域名解析失败" in failure["message"]


def test_missing_models_endpoint_is_not_a_connection_failure() -> None:
    failure = describe_probe_failure(target_url=REMOTE, status_code=404)
    assert failure["error_kind"] == "no_models_endpoint"
    assert "可达" in failure["message"]


def test_server_error_blames_the_server() -> None:
    failure = describe_probe_failure(target_url=REMOTE, status_code=502)
    assert failure["error_kind"] == "server_error"
    assert "服务端故障" in failure["message"]
    assert "配置" in failure["message"]


def test_http_error_hint_is_actionable() -> None:
    assert "Key" in http_error_hint(401)
    assert "/v1" in http_error_hint(404)
    assert "限流" in http_error_hint(429)
    assert http_error_hint(400) == ""


@pytest.mark.asyncio
async def test_probe_route_forwards_provider_and_model(client, monkeypatch) -> None:
    captured: dict[str, object] = {}

    async def fake_probe(**kwargs):
        captured.update(kwargs)
        return {
            "ok": False,
            "error_kind": "auth",
            "latency_ms": 1,
            "target_url": kwargs["base_url"],
            "models": [],
            "message": "stub",
        }

    monkeypatch.setattr(model_config.model_config_manager, "test_connection", fake_probe)

    res = await client.post(
        "/api/model-config/test",
        json={
            "base_url": REMOTE,
            "api_key": "sk-test",
            "provider": "openai_compatible",
            "model": "DeepSeek-V4.1-Flash",
        },
    )
    assert res.status_code == 200, res.text
    assert captured == {
        "base_url": REMOTE,
        "api_key": "sk-test",
        "provider": "openai_compatible",
        "model": "DeepSeek-V4.1-Flash",
    }
    assert res.json()["error_kind"] == "auth"


def test_manager_is_still_a_singleton() -> None:
    assert model_config.model_config_manager is model_config_manager


def test_api_key_normalization() -> None:
    from app.core.model_config import normalize_api_key

    assert normalize_api_key("  sk-abc\n") == "sk-abc"
    assert normalize_api_key("Bearer sk-abc") == "sk-abc"
    assert normalize_api_key("bearer   sk-abc  ") == "sk-abc"
    assert normalize_api_key("") == ""
    assert normalize_api_key(None) == ""


def test_update_config_strips_and_unwraps_the_key() -> None:
    manager = model_config.model_config_manager
    before = manager.get_config()
    try:
        updated = manager.update_config({"api_key": "  Bearer sk-test  "})
        assert updated.api_key == "sk-test"
        # 其它字段也要去首尾空白，否则 base_url 末尾的换行会拼出坏路径。
        updated = manager.update_config({"base_url": " https://example.com/v1 \n"})
        assert updated.base_url == "https://example.com/v1"
    finally:
        manager.update_config(before.model_dump())


# ---------------------------------------------------------------------------
# 探测必须和保存对同一个输入得出同一个结论
# ---------------------------------------------------------------------------


class _FakeResponse:
    status_code = 200
    text = '{"data":[{"id":"model-a"}]}'

    def json(self) -> dict:
        return {"data": [{"id": "model-a"}]}


def _install_fake_httpx(monkeypatch, captured: dict) -> None:
    class _FakeClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, url, headers=None):
            captured["url"] = url
            captured["headers"] = headers
            return _FakeResponse()

        async def post(self, url, json=None, headers=None):
            captured["url"] = url
            return _FakeResponse()

    monkeypatch.setattr(model_config.httpx, "AsyncClient", _FakeClient)


@pytest.mark.asyncio
async def test_probe_trims_whitespace_exactly_like_saving_does(monkeypatch) -> None:
    """粘贴的 URL 带尾部空格/换行时，直接点「测试连接」不能报错。

    真实故障（2026-11-01）：输入 base_url + key 后直接测试 → 报错；先保存再测试
    → 正常。原因是保存路径 `_clean_profile_fields()` 会把字符串 strip 一遍，而
    探测路径只 `rstrip("/")`，于是未保存的 `"…/v1\\n"` 被拼成
    `"…/v1\\n/models"` → InvalidURL。同一个输入，两种结论。
    """
    captured: dict = {}
    _install_fake_httpx(monkeypatch, captured)

    result = await model_config_manager.test_connection(
        base_url="  https://api.example.com/v1 \n",
        api_key="  sk-test  ",
        provider="openai_compatible",
        model=" model-a ",
    )

    assert result["ok"] is True, result
    assert result["target_url"] == "https://api.example.com/v1"
    assert captured["url"] == "https://api.example.com/v1/models"
    # Key 也要洗干净，不能带着空白进 Authorization 头。
    assert captured["headers"] == {"Authorization": "Bearer sk-test"}


@pytest.mark.asyncio
async def test_probe_of_a_blank_base_url_asks_for_it_instead_of_probing(
    monkeypatch,
) -> None:
    """表单里地址是空的，就别偷偷去测库里那个旧地址。"""
    captured: dict = {}
    _install_fake_httpx(monkeypatch, captured)

    result = await model_config_manager.test_connection(
        base_url="   \n", provider="openai_compatible"
    )

    assert result["ok"] is False
    assert result["error_kind"] == "config"
    assert "Base URL" in result["message"]
    assert "url" not in captured, "不该发出任何请求"


@pytest.mark.asyncio
async def test_probe_uses_the_model_from_the_form_not_the_saved_one(monkeypatch) -> None:
    """成功文案里的模型名必须来自表单，不能是库里那个。"""
    captured: dict = {}
    _install_fake_httpx(monkeypatch, captured)

    result = await model_config_manager.test_connection(
        base_url="https://api.example.com/v1",
        api_key="sk-test",
        provider="openai_compatible",
        model="model-from-form",
    )

    assert result["ok"] is True
    assert "model-from-form" in result["message"]


# ---------------------------------------------------------------------------
# /models 被策略拒绝，不等于 Key 不能用
# ---------------------------------------------------------------------------

ORIGIN_403 = '{"detail":"Invalid request origin"}'


class _RoutedResponse:
    def __init__(self, status_code: int, text: str = "") -> None:
        self.status_code = status_code
        self.text = text

    def json(self) -> dict:
        import json

        return json.loads(self.text) if self.text else {}


def _install_routed_httpx(
    monkeypatch,
    captured: dict,
    *,
    get: tuple[int, str],
    post: tuple[int, str] | Exception,
) -> None:
    """按方法返回不同状态，模拟「/models 拒绝、生成接口正常」的网关。"""

    class _FakeClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, url, headers=None):
            captured.setdefault("calls", []).append(("GET", url))
            return _RoutedResponse(*get)

        async def post(self, url, json=None, headers=None):
            captured.setdefault("calls", []).append(("POST", url))
            if isinstance(post, Exception):
                raise post
            return _RoutedResponse(*post)

    monkeypatch.setattr(model_config.httpx, "AsyncClient", _FakeClient)


@pytest.mark.asyncio
async def test_models_403_does_not_condemn_a_key_that_can_generate(monkeypatch) -> None:
    """真实故障（2026-11-01）：`GET /models` 返回 403「Invalid request origin」。

    作者的 `curl POST /chat/completions` 完全正常——那家网关把 /models 当成控制台
    接口（要求浏览器 Origin），生成接口接受 Bearer Key。旧实现只要 /models 不是
    200 就下结论「这个 API Key 有效，但没有调用该模型的权限」，等于让作者拿着一个
    能用的 Key 去服务商那边白折腾。结论必须由生成接口给出。
    """
    captured: dict = {}
    _install_routed_httpx(
        monkeypatch,
        captured,
        get=(403, ORIGIN_403),
        post=(200, '{"choices":[{"message":{"content":"p"}}]}'),
    )

    result = await model_config_manager.test_connection(
        base_url=REMOTE,
        api_key="sk-good",
        provider="openai_compatible",
        model="llama-3.1-8b",
    )

    assert result["ok"] is True, result
    assert ("POST", f"{REMOTE}/chat/completions") in captured["calls"], (
        "403 之后必须用真正会被调用的接口复核"
    )
    # 成功文案要说清「被拒的是 /models，不是生成」。
    assert "403" in result["message"]
    assert "可以调用" in result["message"]


@pytest.mark.asyncio
async def test_models_403_and_generation_403_is_still_a_failure(monkeypatch) -> None:
    """两个接口都被拒，才轮到报鉴权失败。"""
    captured: dict = {}
    _install_routed_httpx(
        monkeypatch,
        captured,
        get=(403, ORIGIN_403),
        post=(403, '{"detail":"Invalid bearer token"}'),
    )

    result = await model_config_manager.test_connection(
        base_url=REMOTE,
        api_key="sk-bad",
        provider="openai_compatible",
        model="llama-3.1-8b",
    )

    assert result["ok"] is False
    assert result["error_kind"] == "auth"
    assert "Invalid bearer token" in result["message"]


@pytest.mark.asyncio
async def test_models_403_without_a_model_name_explains_both_causes(monkeypatch) -> None:
    """没填模型名时无法做生成探测，文案要把两种可能都摆出来，不能只怪 Key。"""
    captured: dict = {}
    _install_routed_httpx(
        monkeypatch, captured, get=(403, ORIGIN_403), post=(200, "{}")
    )

    result = await model_config_manager.test_connection(
        base_url=REMOTE, api_key="sk-good", provider="openai_compatible", model="  "
    )

    assert result["ok"] is False
    assert result["error_kind"] == "auth"
    assert "访问来源" in result["message"]
    assert "没有调用该模型的权限，请在服务商侧开通" not in result["message"]


@pytest.mark.asyncio
async def test_generation_probe_network_error_does_not_raise(monkeypatch) -> None:
    """生成探测超时/连不上时不能抛 UnboundLocalError（旧代码读了未赋值的 `res`）。"""
    captured: dict = {}
    _install_routed_httpx(
        monkeypatch,
        captured,
        get=(404, ""),
        post=httpx.ConnectError("[Errno 61] Connection refused"),
    )

    result = await model_config_manager.test_connection(
        base_url=REMOTE,
        api_key="sk-good",
        provider="openai_compatible",
        model="llama-3.1-8b",
    )

    assert result["ok"] is False
    assert result["error_kind"] == "unreachable"
    assert result["status_code"] is None
