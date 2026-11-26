"""一次逻辑调用 = 一条链：每次尝试都落盘，面板仍然只有一行。

真实事故（2026-11-25，Blueprint v3.0）：`[LLM CALL 0f48bb6b]` 跑了 22 分 40 秒，
第 1、2 次都在 32768 tokens 处被截断，第 3 次成功。llm.jsonl 里却只有
`PENDING` 和 `SUCCESS` 两条——两次失败连一条记录都没有，复盘时看起来像
「一次干净的成功，只是慢」。

这里钉住四件事：

1. 每次尝试各落一条（同一 `chain_id`，`attempt` 递增）；
2. 截断的尝试**不落正文**，只落状态、token 数与原因；
3. 完整返回的数据（哪怕格式不对）整段记录；
4. 读侧按 `chain_id` 折成一行，行 id = 任务 id，并带上「上次失败原因」。
"""

from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest

from app.core import logging as applog
from app.core import task_registry
from app.services import model_gateway as gw

LOCAL_URL = "http://127.0.0.1:8888/v1"
MODEL = "Inkling-2-Mini-oQ4e-mtp"


def _resp(
    url: str,
    *,
    content: str,
    finish_reason: str,
    out_tokens: int = 100,
    reasoning: int = 0,
) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "choices": [
                {"message": {"content": content}, "finish_reason": finish_reason}
            ],
            "usage": {
                "prompt_tokens": 21199,
                "completion_tokens": out_tokens,
                "completion_tokens_details": {"reasoning_tokens": reasoning},
            },
        },
        request=httpx.Request("POST", url),
    )


class _SequenceClient:
    """按顺序吐出预设响应，并记下每次真实下发的 payload。"""

    def __init__(self, responses: list[httpx.Response]) -> None:
        self._responses = list(responses)
        self.payloads: list[dict] = []

    def __call__(self, *args, **kwargs):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def post(self, url, headers=None, json=None):
        self.payloads.append(dict(json or {}))
        return self._responses.pop(0)


class _ErrorClient:
    def __init__(self, status_code: int, text: str) -> None:
        self.status_code = status_code
        self.text = text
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
            self.status_code, text=self.text, request=httpx.Request("POST", url)
        )


def _install(monkeypatch, client) -> None:
    monkeypatch.setattr(gw.httpx, "AsyncClient", client)
    monkeypatch.setattr(
        gw.model_config_manager,
        "get_config",
        lambda: SimpleNamespace(
            provider="local",
            base_url=LOCAL_URL,
            api_key="",
            timeout=30,
            temperature=0.7,
            max_tokens=8192,
            fallback_to_fake=False,
            thinking_mode="auto",
        ),
    )
    monkeypatch.setattr(gw.model_config_manager, "get_model_for_node", lambda node: MODEL)


@pytest.fixture(autouse=True)
def _isolated_logs(monkeypatch):
    """每个用例从空日志开始，并且不读真实 llm.jsonl（别的用例会写它）。"""
    applog._llm_buffer.clear()
    applog._llm_pending.clear()
    applog._llm_pending_started.clear()
    monkeypatch.setattr(applog, "_llm_jsonl_path", None)
    yield
    applog._llm_buffer.clear()
    applog._llm_pending.clear()
    applog._llm_pending_started.clear()


@pytest.mark.asyncio
async def test_truncated_attempt_is_recorded_then_retried(monkeypatch):
    client = _SequenceClient(
        [
            _resp(LOCAL_URL, content="{\"ok\": tru", finish_reason="length", out_tokens=32768),
            _resp(LOCAL_URL, content='{"ok": true}', finish_reason="stop", out_tokens=3),
        ]
    )
    _install(monkeypatch, client)

    await gw.model_gateway.invoke(
        node="onboarding",
        messages=[{"role": "system", "content": "你是策划师"}],
        response_format="json_object",
    )

    entries = [e for e in applog._llm_buffer if e.get("node") == "onboarding"]
    assert len(entries) == 2, "两次尝试必须各落一条"
    first, second = entries

    assert first["chain_id"] == second["chain_id"] == first["id"]
    assert (first["attempt"], second["attempt"]) == (1, 2)

    # 截断：只记状态/原因/用量，正文一律不落（32k 的输出是废的，且几十万字符）
    assert first["status"] == "TRUNCATED"
    assert first["output"]["raw_content"] == ""
    assert first["output"]["finish_reason"] == "length"
    assert first["metrics"]["output_tokens"] == 32768
    assert "截断" in (first["error"] or "")

    # 成功：完整输出照实记录
    assert second["status"] == "SUCCESS"
    assert second["output"]["raw_content"] == '{"ok": true}'


@pytest.mark.asyncio
async def test_log_list_shows_one_row_with_attempt_history(monkeypatch):
    client = _SequenceClient(
        [
            _resp(LOCAL_URL, content="", finish_reason="length", out_tokens=32768),
            _resp(LOCAL_URL, content='{"ok": true}', finish_reason="stop", out_tokens=3),
        ]
    )
    _install(monkeypatch, client)

    await gw.model_gateway.invoke(
        node="onboarding",
        messages=[{"role": "system", "content": "你是策划师"}],
        response_format="json_object",
    )

    rows = applog.get_recent_llm_logs(limit=10)
    assert len(rows) == 1, "两次尝试在面板上仍然是一行"

    row = rows[0]
    assert row["id"] == row["chain_id"]
    assert row["attempt"] == 2
    assert row["status"] == "SUCCESS"
    assert [a["attempt"] for a in row["attempts"]] == [1, 2]
    assert "截断" in (row["previous_error"] or "")
    # 行主体是最新一次尝试的数据
    assert row["output"]["raw_content"] == '{"ok": true}'


@pytest.mark.asyncio
async def test_status_filter_uses_the_latest_attempt(monkeypatch):
    """筛「输出被截断」不能把已经重试成功的链也筛出来。"""
    client = _SequenceClient(
        [
            _resp(LOCAL_URL, content="", finish_reason="length", out_tokens=32768),
            _resp(LOCAL_URL, content='{"ok": true}', finish_reason="stop", out_tokens=3),
        ]
    )
    _install(monkeypatch, client)

    await gw.model_gateway.invoke(
        node="onboarding",
        messages=[{"role": "system", "content": "你是策划师"}],
        response_format="json_object",
    )

    assert applog.get_recent_llm_logs(limit=10, status="TRUNCATED") == []
    assert len(applog.get_recent_llm_logs(limit=10, status="SUCCESS")) == 1


@pytest.mark.asyncio
async def test_exhausted_truncation_keeps_no_body_and_leaves_no_pending(monkeypatch):
    client = _SequenceClient(
        [_resp(LOCAL_URL, content="{\"ok\": tru", finish_reason="length", out_tokens=32768)]
    )
    _install(monkeypatch, client)

    with pytest.raises(RuntimeError, match="截断"):
        await gw.model_gateway.invoke(
            node="onboarding",
            messages=[{"role": "system", "content": "你是策划师"}],
            response_format="json_object",
            max_retries=0,
        )

    assert applog._llm_pending == {}, "失败的调用不能留下永远 PENDING 的记录"
    row = applog.get_recent_llm_logs(limit=10)[0]
    assert row["status"] == "TRUNCATED"
    assert row["output"]["raw_content"] == ""


@pytest.mark.asyncio
async def test_http_400_is_closed_instead_of_left_pending(monkeypatch):
    """旧实现直接 raise，绕过兜底写入，每次 400 都留一条永远 PENDING 的记录。"""
    _install(monkeypatch, _ErrorClient(400, "invalid parameter: temperature"))

    with pytest.raises(RuntimeError, match="HTTP 400"):
        await gw.model_gateway.invoke(
            node="onboarding",
            messages=[{"role": "system", "content": "你是策划师"}],
        )

    assert applog._llm_pending == {}
    assert applog.get_recent_llm_logs(limit=10)[0]["status"] == "ERROR"


@pytest.mark.asyncio
async def test_task_row_reports_attempt_and_last_error(monkeypatch):
    client = _SequenceClient(
        [
            _resp(LOCAL_URL, content="", finish_reason="length", out_tokens=32768),
            _resp(LOCAL_URL, content='{"ok": true}', finish_reason="stop", out_tokens=3),
        ]
    )
    _install(monkeypatch, client)

    await gw.model_gateway.invoke(
        node="onboarding",
        messages=[{"role": "system", "content": "你是策划师"}],
        response_format="json_object",
    )

    chain_id = applog._llm_buffer[0]["chain_id"]
    entry = task_registry.get(chain_id)
    assert entry is not None
    assert entry.attempt == 2
    assert "截断" in (entry.last_error or "")
    assert entry.status == "succeeded"


def test_cancel_marks_the_request_even_when_the_entry_already_finished():
    """「刚失败、下一次重试还没发出」的窗口里点终止，不能等于没点。"""
    request_id = "req-cancel-after-finish"
    entry = task_registry.ensure_task(
        "task-cancel-after-finish", "执笔", request_id=request_id
    )
    task_registry.end_task(entry, status="failed", error="输出被截断")

    task_registry.cancel("task-cancel-after-finish")
    try:
        assert task_registry.is_request_cancelled(request_id) is True
    finally:
        task_registry.clear_request(request_id)
