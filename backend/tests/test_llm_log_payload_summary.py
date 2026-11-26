"""日志里的「请求参数」不该把整棵 JSON Schema 抄一遍。

真实体感：日志面板那格叫「请求参数」，展开却是一屏 `$defs` / `properties` /
字段 description——真实样本里 `response_format` 一个字段就 4833 字符，
而其余五个参数加起来不到 60 字符。排查「这次为什么没按结构输出」时，
真正要看的是「用了哪个 schema、严不严格、多少字段」，不是 schema 正文；
正文由代码里的 Pydantic 模型决定，随代码版本走，日志里存一份只会膨胀。

这里钉住三件事：
1. messages 不进请求参数（它在面板下方有独立区域）；
2. json_schema 被压成摘要，正文不再落盘；
3. json_object / 非 dict 原样保留——压过头会让「到底有没有发结构约束」看不出来。
"""

from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from pydantic import BaseModel

from app.core import logging as log_module
from app.core.logging import get_recent_llm_logs
from app.services import model_gateway as gw


class _Out(BaseModel):
    ok: bool
    note: str = ""


SCHEMA_PAYLOAD = {
    "type": "json_schema",
    "json_schema": {
        "name": "_Out",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {"ok": {"type": "boolean"}, "note": {"type": "string"}},
            "$defs": {"Nested": {"type": "object", "properties": {"x": {"type": "string"}}}},
        },
    },
}


class TestSummarizeResponseFormat:
    def test_schema_body_is_replaced_by_a_summary(self):
        out = gw._summarize_response_format(SCHEMA_PAYLOAD)
        assert out["type"] == "json_schema"
        assert out["name"] == "_Out"
        assert out["strict"] is True
        assert out["fields"] == 2
        assert out["schema_chars"] > 0
        # 关键：正文不能留
        assert "schema" not in out
        assert "properties" not in json.dumps(out)

    def test_json_object_is_untouched(self):
        assert gw._summarize_response_format({"type": "json_object"}) == {
            "type": "json_object"
        }

    def test_non_dict_is_untouched(self):
        assert gw._summarize_response_format("none") == "none"
        assert gw._summarize_response_format(None) is None


class TestSummarizePayload:
    def test_messages_are_dropped(self):
        out = gw._summarize_payload(
            {"model": "m", "messages": [{"role": "user", "content": "x" * 5000}]}
        )
        assert "messages" not in out
        assert out["model"] == "m"

    def test_payload_shrinks_by_an_order_of_magnitude(self):
        # 真实样本：ArcBlueprintV3 的 schema 4833 字符，其余参数不到 60 字符。
        # 这里造一个同量级的 schema，确认压完之后体积掉一个数量级。
        big = {
            "type": "object",
            "properties": {
                f"field_{i}": {"type": "string", "description": "字段说明" * 4}
                for i in range(30)
            },
            "$defs": {
                f"Def{i}": {"type": "object", "properties": {"a": {"type": "string"}}}
                for i in range(20)
            },
        }
        payload = {
            "model": "Qwen3.6-35B",
            "temperature": 0.5,
            "max_tokens": 8192,
            "stream": False,
            "enable_thinking": True,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "Big", "strict": True, "schema": big},
            },
        }
        before = len(json.dumps(payload, ensure_ascii=False))
        after = len(json.dumps(gw._summarize_payload(payload), ensure_ascii=False))
        assert before > 3000
        assert after < before / 10

    def test_other_params_survive_verbatim(self):
        out = gw._summarize_payload(
            {"temperature": 0.5, "max_tokens": 8192, "stream": False, "enable_thinking": True}
        )
        assert out == {
            "temperature": 0.5,
            "max_tokens": 8192,
            "stream": False,
            "enable_thinking": True,
        }


class _Client:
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
                    {"message": {"content": '{"ok": true}'}, "finish_reason": "stop"}
                ],
                "usage": {"prompt_tokens": 7, "completion_tokens": 3},
            },
            request=httpx.Request("POST", url),
        )


@pytest.fixture
def isolated_llm_log(monkeypatch):
    tmp_dir = Path(tempfile.mkdtemp(prefix="noveldirector-payload-log-"))
    monkeypatch.setattr(log_module, "_llm_jsonl_path", tmp_dir / "llm.jsonl")
    saved = list(log_module._llm_buffer)
    log_module._llm_buffer.clear()
    log_module._llm_pending.clear()
    log_module._llm_pending_started.clear()
    try:
        yield log_module._llm_jsonl_path
    finally:
        log_module._llm_buffer.clear()
        log_module._llm_buffer.extend(saved)
        log_module._llm_pending.clear()
        log_module._llm_pending_started.clear()
        shutil.rmtree(tmp_dir, ignore_errors=True)


@pytest.mark.asyncio
async def test_logged_request_params_are_compact(monkeypatch, isolated_llm_log):
    """端到端：真正发出去的 payload 里 schema 是完整的，落盘的日志里是摘要。"""
    client = _Client()
    monkeypatch.setattr(gw.httpx, "AsyncClient", client)
    monkeypatch.setattr(
        gw.model_config_manager,
        "get_config",
        lambda: SimpleNamespace(
            provider="local",
            base_url="http://127.0.0.1:8888/v1",
            api_key="",
            timeout=30,
            temperature=0.5,
            max_tokens=8192,
            fallback_to_fake=False,
            # 这里要测的是「response_format 摘要」，必须让它真的被发出去。
            # `auto` 下本地未知模型会跳过语法遮罩（response_format 会掐掉思考），
            # 那样 payload 里压根没有 response_format，摘要逻辑就测不到了。
            thinking_mode="off",
        ),
    )
    monkeypatch.setattr(
        gw.model_config_manager, "get_model_for_node", lambda node: "Qwen3.6-35B"
    )

    await gw.model_gateway.invoke(
        node="onboarding",
        messages=[{"role": "system", "content": "你是策划师"}],
        schema_validator=_Out,
    )

    # 发出去的仍是完整 schema（模型需要它）
    assert "schema" in client.payloads[0]["response_format"]["json_schema"]

    entry = get_recent_llm_logs(limit=5, node="onboarding")[0]
    params = entry["input"]["parameters"]
    logged = params["http_payload"]
    assert "messages" not in logged
    rf = logged["response_format"]
    assert rf["type"] == "json_schema"
    assert rf["name"] == "_Out"
    assert "schema" not in rf
    # 顶部平铺的 response_format 也必须是摘要，否则前端两个地方读数不一致
    assert "schema" not in params["response_format"]
