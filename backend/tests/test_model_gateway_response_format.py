"""Some OpenAI-compatible servers refuse `response_format={"type":"json_object"}`.

Real failure (local model at 127.0.0.1:8888):

    RuntimeError: 本地模型端点 HTTP 400：
    {"error":"'response_format.type' must be 'json_schema' or 'text'"}

That is a server capability difference, not a bad request: the prompt already
specifies the JSON shape, so the gateway should retry without the field and
remember the endpoint instead of turning every JSON call into a hard failure.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest

from app.services import model_gateway as gw

REJECTION = "'response_format.type' must be 'json_schema' or 'text'"
BASE_URL = "http://127.0.0.1:9999/v1"


@pytest.fixture(autouse=True)
def clean_endpoint_cache():
    gw._JSON_MODE_REJECTED.clear()
    yield
    gw._JSON_MODE_REJECTED.clear()


def _install(monkeypatch, client_cls, *, thinking_mode: str = "off") -> None:
    monkeypatch.setattr(gw.httpx, "AsyncClient", client_cls)
    monkeypatch.setattr(
        gw.model_config_manager,
        "get_config",
        lambda: SimpleNamespace(
            provider="openai_compatible",
            base_url=BASE_URL,
            api_key="",
            timeout=30,
            temperature=0.7,
            max_tokens=8192,
            # 默认 thinking_mode="off"：本文件测的是 response_format 的往返与重试。
            # `auto` 下本地端点的未知模型会跳过语法遮罩（因为 response_format 会掐掉
            # 思考，见 model_gateway.resolve_thinking 的实测记录），那样就测不到了。
            # 思考相关的断言集中在 test_thinking_mode.py。
            thinking_mode=thinking_mode,
        ),
    )
    monkeypatch.setattr(
        gw.model_config_manager, "get_model_for_node", lambda node: "local-model"
    )


class _RecordingClient:
    """Records each payload; the first `reject_times` calls fail with `reject_text`."""

    def __init__(self, *, reject_times: int = 0, reject_text: str = REJECTION):
        self.payloads: list[dict] = []
        self.reject_times = reject_times
        self.reject_text = reject_text

    def __call__(self, *args, **kwargs):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def post(self, url, headers=None, json=None):
        self.payloads.append(dict(json or {}))
        if len(self.payloads) <= self.reject_times:
            return httpx.Response(
                400,
                json={"error": self.reject_text},
                request=httpx.Request("POST", url),
            )
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '{"options": [1]}'}}],
                "usage": {"prompt_tokens": 7, "completion_tokens": 3},
            },
            request=httpx.Request("POST", url),
        )


@pytest.mark.asyncio
async def test_json_object_rejection_is_retried_without_the_field(monkeypatch):
    client = _RecordingClient(reject_times=1)
    _install(monkeypatch, client)

    response = await gw.model_gateway.invoke(
        node="director",
        messages=[{"role": "user", "content": "给三个选项"}],
        response_format="json_object",
    )

    assert len(client.payloads) == 2
    assert client.payloads[0]["response_format"] == {"type": "json_object"}
    assert "response_format" not in client.payloads[1]
    # 去掉 response_format 不代表放弃 JSON 解析：调用方要的是 JSON，仍然要解。
    assert response.parsed_json == {"options": [1]}
    assert response.content == '{"options": [1]}'


@pytest.mark.asyncio
async def test_the_endpoint_is_remembered_so_the_next_call_skips_the_probe(monkeypatch):
    client = _RecordingClient(reject_times=1)
    _install(monkeypatch, client)

    await gw.model_gateway.invoke(
        node="director",
        messages=[{"role": "user", "content": "第一轮"}],
        response_format="json_object",
    )
    await gw.model_gateway.invoke(
        node="director",
        messages=[{"role": "user", "content": "第二轮"}],
        response_format="json_object",
    )

    # 4 次请求：第一次 400 + 重发，第二次直接不带该字段。
    assert len(client.payloads) == 3
    assert "response_format" not in client.payloads[2]


@pytest.mark.asyncio
async def test_other_400s_still_fail_loudly(monkeypatch):
    """与 response_format 无关的 400：摘掉思考扩展字段重试一次后仍须抛错。

    thinking_mode=off 时 payload 显式带关思考字段（enable_thinking=False 等）；
    严格网关不认这些字段时靠「摘字段重试」兜底，所以通用的 400 会多一次
    廉价重试——但第二次仍 400 就必须大声失败，不许无限重试。
    """
    client = _RecordingClient(reject_times=99, reject_text="messages must be a list")
    _install(monkeypatch, client)

    with pytest.raises(RuntimeError) as excinfo:
        await gw.model_gateway.invoke(
            node="director",
            messages=[{"role": "user", "content": "给三个选项"}],
            response_format="json_object",
        )

    assert "HTTP 400" in str(excinfo.value)
    assert client.payloads[0]["enable_thinking"] is False
    assert len(client.payloads) == 2, "摘掉思考字段后重试一次，两次都 400 才抛错"
    assert "enable_thinking" not in client.payloads[1]
    assert "chat_template_kwargs" not in client.payloads[1]
    assert BASE_URL + "/chat/completions" not in gw._JSON_MODE_REJECTED


@pytest.mark.asyncio
async def test_dict_response_format_is_normalised_too(monkeypatch):
    """调用方传的是 OpenAI 形状的 dict；不归一化就既不发约束也不解析 JSON。"""
    client = _RecordingClient(reject_times=0)
    _install(monkeypatch, client)

    response = await gw.model_gateway.invoke(
        node="onboarding",
        messages=[{"role": "user", "content": "给出内核定义"}],
        response_format={"type": "json_object"},
    )

    assert client.payloads[0]["response_format"] == {"type": "json_object"}
    assert response.parsed_json == {"options": [1]}


@pytest.mark.asyncio
async def test_the_failed_probe_is_visible_in_the_log(monkeypatch):
    """日志里要能看到「这次调用实际发了两次请求」，否则耗时对不上。"""
    from app.core.logging import get_recent_llm_logs

    client = _RecordingClient(reject_times=1)
    _install(monkeypatch, client)

    await gw.model_gateway.invoke(
        node="director",
        messages=[{"role": "user", "content": "给三个选项"}],
        project_id="response-format-test",
        response_format="json_object",
    )

    rows = get_recent_llm_logs(limit=3, project_id="response-format-test")
    assert len(rows) == 1
    assert rows[0]["status"] == "SUCCESS"
    assert json.loads(rows[0]["output"]["raw_content"]) == {"options": [1]}


class _ContentSequencingClient:
    """Returns a sequence of contents for successive calls."""

    def __init__(self, contents: list[str | tuple[str, str]]):
        self.contents = contents
        self.calls = 0

    def __call__(self, *args, **kwargs):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def post(self, url, headers=None, json=None):
        idx = min(self.calls, len(self.contents) - 1)
        item = self.contents[idx]
        self.calls += 1
        if isinstance(item, tuple):
            content, finish_reason = item
        else:
            content, finish_reason = item, "stop"
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": content}, "finish_reason": finish_reason}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 10},
            },
            request=httpx.Request("POST", url),
        )


@pytest.mark.asyncio
async def test_retry_on_parse_failure_succeeds_within_3_retries(monkeypatch):
    """前2次返回坏数据（无法解析也无法修复），第3次返回好数据：应自动重试并在第3次成功。"""
    client = _ContentSequencingClient([
        "invalid json text that cannot be parsed",
        "<think>thinking incomplete...",
        '{"valid": true}',
    ])
    _install(monkeypatch, client)

    response = await gw.model_gateway.invoke(
        node="director",
        messages=[{"role": "user", "content": "test"}],
        response_format="json_object",
        max_retries=3,
    )

    assert response.parsed_json == {"valid": True}
    assert client.calls == 3


@pytest.mark.asyncio
async def test_retry_exhaustion_raises_instead_of_faking_a_response(monkeypatch):
    """连续 4 次都无法解析：直接抛错，不拿 fallback_fn 编一份"成功"的响应。"""
    client = _ContentSequencingClient([
        "bad 1",
        "bad 2",
        "bad 3",
        "bad 4",
    ])
    _install(monkeypatch, client)

    with pytest.raises(Exception):
        await gw.model_gateway.invoke(
            node="director",
            messages=[{"role": "user", "content": "test"}],
            response_format="json_object",
            max_retries=3,
            # 真实 provider 会忽略 fallback_fn：它只服务于 fake provider 测试替身。
            fallback_fn=lambda: {"fallback": True},
        )

    assert client.calls == 4  # 1 initial + 3 retries


@pytest.mark.asyncio
async def test_retry_on_json_array_when_object_expected(monkeypatch):
    """当期待 json_object 但模型返回 [1] 时，必须判定为协议不符并自动重试。"""
    client = _ContentSequencingClient([
        "[1]",
        "[1, 2]",
        '{"valid_object": true}',
    ])
    _install(monkeypatch, client)

    response = await gw.model_gateway.invoke(
        node="opening_anchor_proposal",
        messages=[{"role": "user", "content": "test"}],
        response_format={"type": "json_object"},
        max_retries=3,
    )

    assert response.parsed_json == {"valid_object": True}
    assert client.calls == 3


@pytest.mark.asyncio
async def test_exhaustion_on_json_array_fails_loudly_without_fallback(monkeypatch):
    """当模型持续返回 [1] 且未提供测试桩 fallback_fn 时，重试耗尽后必须对外大声报错，禁止静默掩盖。"""
    client = _ContentSequencingClient(["[1]"] * 5)
    _install(monkeypatch, client)

    with pytest.raises(Exception) as exc_info:
        await gw.model_gateway.invoke(
            node="opening_anchor_proposal",
            messages=[{"role": "user", "content": "test"}],
            response_format={"type": "json_object"},
            max_retries=3,
        )

    assert "Expected JSON object (dict)" in str(exc_info.value)
    assert client.calls == 4  # 1 initial + 3 retries


def test_clean_json_markdown_handles_think_tags_and_preambles():
    raw = "<think>\nThinking step by step...\n</think>\n```json\n{\"key\": \"value\"}\n```"
    assert gw._clean_json_markdown(raw) == '{"key": "value"}'

    raw_unclosed = "<think>Broken thinking\n{\"key\": 123}"
    assert gw._clean_json_markdown(raw_unclosed) == '{"key": 123}'

    raw_talk = "好的，这是您要的结构：\n{\"key\": \"ok\"}\n请查收。"
    assert gw._clean_json_markdown(raw_talk) == '{"key": "ok"}'


@pytest.mark.asyncio
async def test_retry_on_finish_reason_length_succeeds_on_second_attempt(monkeypatch):
    """第一次因为达到 token 限制被截断 (finish_reason='length')，必须自动重试并在第二次成功。"""
    client = _ContentSequencingClient([
        ('{"options": [{"id": 1}], "half_written": "err', "length"),
        ('{"options": [{"id": 1}], "half_written": "complete"}', "stop"),
    ])
    _install(monkeypatch, client)

    response = await gw.model_gateway.invoke(
        node="director",
        messages=[{"role": "user", "content": "test"}],
        response_format="json_object",
        max_retries=3,
    )

    assert response.parsed_json == {"options": [{"id": 1}], "half_written": "complete"}
    assert response.finish_reason == "stop"
    assert client.calls == 2


@pytest.mark.asyncio
async def test_exhaustion_on_finish_reason_length_raises_error_when_no_fallback(monkeypatch):
    """模型持续因达到长度限制截断 (finish_reason='length') 且未开启 json_repair 时，重试耗尽后必须抛出异常，禁止判定为成功。"""
    client = _ContentSequencingClient([
        ('{"truncated": true', "length"),
        ('{"truncated": true', "length"),
        ('{"truncated": true', "length"),
        ('{"truncated": true', "length"),
    ])
    _install(monkeypatch, client)

    with pytest.raises(Exception) as exc_info:
        await gw.model_gateway.invoke(
            node="director",
            messages=[{"role": "user", "content": "test"}],
            response_format="json_object",
            max_retries=3,
        )

    assert "被最大长度截断" in str(exc_info.value)
    assert client.calls == 4  # 1 initial + 3 retries


@pytest.mark.asyncio
async def test_truncated_json_does_not_silently_salvage_when_json_repair_false(monkeypatch):
    """当 json_repair=False 时，残缺 JSON 绝不能在第一次尝试时静默打捞而跳过重试，必须重试拿到完整数据。"""
    client = _ContentSequencingClient([
        ('{"title": "完整的标题", "items": [{"id": 1}, {"id": 2', "stop"),
        ('{"title": "完整的标题", "items": [{"id": 1}, {"id": 2}]}', "stop"),
    ])
    _install(monkeypatch, client)

    response = await gw.model_gateway.invoke(
        node="kernel",
        messages=[{"role": "user", "content": "test"}],
        response_format="json_object",
        json_repair=False,
        max_retries=3,
    )

    assert response.parsed_json == {"title": "完整的标题", "items": [{"id": 1}, {"id": 2}]}
    assert client.calls == 2


@pytest.mark.asyncio
async def test_plain_text_truncated_retries(monkeypatch):
    """纯文本输出若被 length 截断，同样必须触发自动重试。"""
    client = _ContentSequencingClient([
        ("这是一个被截断的句子，未完待", "length"),
        ("这是一个完整的句子，已经全部生成完毕。", "stop"),
    ])
    _install(monkeypatch, client)

    response = await gw.model_gateway.invoke(
        node="narrator",
        messages=[{"role": "user", "content": "test"}],
        response_format=None,
        max_retries=3,
    )

    assert response.content == "这是一个完整的句子，已经全部生成完毕。"
    assert response.finish_reason == "stop"
    assert client.calls == 2


@pytest.mark.asyncio
async def test_reasoning_models_skip_response_format_to_preserve_thinking(monkeypatch):
    """思考推理模型（如 Inkling, DeepSeek-R1 等）不应注入硬语法 response_format，避免压制思考链。"""
    client = _RecordingClient(reject_times=0)
    _install(monkeypatch, client, thinking_mode="auto")
    monkeypatch.setattr(
        gw.model_config_manager, "get_model_for_node", lambda node: "Inkling-2-Mini-oQ4e-mtp"
    )

    await gw.model_gateway.invoke(
        node="kernel",
        messages=[{"role": "user", "content": "给出故事内核"}],
        response_format="json_object",
    )

    assert len(client.payloads) == 1
    # 确认没有 response_format 语法锁，保留了模型输出 <think> 的空间
    assert "response_format" not in client.payloads[0]


@pytest.mark.asyncio
async def test_reasoning_models_inject_thinking_convergence_directive(monkeypatch):
    """思考推理模型在无约束提示词时，全局自动在 system 提示词中注入思考收敛硬约束。"""
    client = _RecordingClient(reject_times=0)
    _install(monkeypatch, client, thinking_mode="auto")
    monkeypatch.setattr(
        gw.model_config_manager, "get_model_for_node", lambda node: "Inkling-2-Mini-oQ4e-mtp"
    )

    await gw.model_gateway.invoke(
        node="kernel",
        messages=[{"role": "user", "content": "给出故事内核"}],
    )

    assert len(client.payloads) == 1
    outbound_messages = client.payloads[0]["messages"]
    system_msg = next((m for m in outbound_messages if m["role"] == "system"), None)
    assert system_msg is not None
    assert "思考与推演收敛硬约束" in system_msg["content"]
    assert "Thinking Directive" in system_msg["content"]


@pytest.mark.asyncio
async def test_reasoning_models_preserve_existing_thinking_directive(monkeypatch):
    """若提示词已经包含 Thinking Directive，不再重复注入。"""
    client = _RecordingClient(reject_times=0)
    _install(monkeypatch, client)
    monkeypatch.setattr(
        gw.model_config_manager, "get_model_for_node", lambda node: "DeepSeek-R1-Distill"
    )

    custom_sys = "你是架构师。\n\n【思考与推演收敛硬约束（Thinking Directive）】\n1. 自定义收敛"
    await gw.model_gateway.invoke(
        node="kernel",
        messages=[
            {"role": "system", "content": custom_sys},
            {"role": "user", "content": "给出故事内核"},
        ],
    )

    assert len(client.payloads) == 1
    outbound_messages = client.payloads[0]["messages"]
    system_msg = next((m for m in outbound_messages if m["role"] == "system"), None)
    assert system_msg is not None
    # 确认没有重复追加
    assert system_msg["content"].count("Thinking Directive") == 1


@pytest.mark.asyncio
async def test_400_on_thinking_extension_fields_is_retried_without_them(monkeypatch):
    """我们加的思考扩展字段不是协议的一部分：换一台严格网关就可能被 400。

    `enable_thinking` / `thinking_budget` / `chat_template_kwargs` 全是锦上添花，
    400 时摘掉重试一次，别让「想少一点」变成「整次调用失败」。
    """
    client = _RecordingClient(
        reject_times=1, reject_text="unknown field: enable_thinking"
    )
    _install(monkeypatch, client)  # BASE_URL 是 127.0.0.1 → 本地端点

    response = await gw.model_gateway.invoke(
        node="editor",
        messages=[{"role": "user", "content": "给一条编辑"}],
        no_think=True,
    )

    assert len(client.payloads) == 2, "扩展字段的 400 应该摘字段重试，而不是直接失败"
    assert client.payloads[0]["enable_thinking"] is False
    for key in gw.THINKING_EXTENSION_KEYS:
        assert key not in client.payloads[1]
    assert response.content == '{"options": [1]}'
