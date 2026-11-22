"""Regression tests for the LLM log viewer.

Background: `GET /api/logs/llm` used to read only the in-process ring buffer.
`uvicorn --reload` restarts the worker on every file save, so the buffer was
empty while `logs/llm.jsonl` still held every call — the log viewer showed
"输入输出为空" even though the model had answered. These tests pin the fix:
the endpoint merges the buffer with the tail of the JSONL file, de-duplicates
by entry id, and a fake call with no fallback is labelled EMPTY instead of a
silent SUCCESS with an empty body.
"""

from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path

import httpx
import pytest

from app.core import logging as log_module
from app.core.logging import get_recent_llm_logs, log_llm_interaction
from app.services.model_gateway import ModelGateway


@pytest.fixture
def isolated_llm_log(monkeypatch: pytest.MonkeyPatch):
    """Points the LLM JSONL log at a temp file and empties the ring buffer.

    Restores both globals afterwards so other tests keep their own log state.
    """
    tmp_dir = Path(tempfile.mkdtemp(prefix="noveldirector-llm-log-"))
    jsonl_path = tmp_dir / "llm.jsonl"
    monkeypatch.setattr(log_module, "_llm_jsonl_path", jsonl_path)

    saved_buffer = list(log_module._llm_buffer)
    log_module._llm_buffer.clear()
    try:
        yield jsonl_path
    finally:
        log_module._llm_buffer.clear()
        log_module._llm_buffer.extend(saved_buffer)
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _log(node: str = "narrator", content: str = "输出文本", status: str = "SUCCESS", **kwargs):
    return log_llm_interaction(
        node=node,
        provider="local",
        model="qwen2.5:7b",
        project_id=kwargs.pop("project_id", None),
        messages=[{"role": "system", "content": "你是叙述者"}, {"role": "user", "content": "写一段"}],
        raw_content=content,
        latency_ms=42,
        input_tokens=11,
        output_tokens=len(content),
        status=status,
        **kwargs,
    )


def test_logs_survive_process_restart_via_jsonl(isolated_llm_log: Path):
    """The buffer is only a cache: after it is wiped the file must still answer."""
    _log(content="第一条输出")
    _log(content="第二条输出")

    assert len(isolated_llm_log.read_text(encoding="utf-8").strip().splitlines()) == 2

    # Simulates a `uvicorn --reload` worker restart.
    log_module._llm_buffer.clear()

    rows = get_recent_llm_logs(limit=10)
    assert [row["output"]["raw_content"] for row in rows] == ["第二条输出", "第一条输出"]
    assert rows[0]["input"]["messages"][1]["content"] == "写一段"
    assert rows[0]["metrics"]["input_tokens"] == 11


def test_duplicate_entry_in_buffer_and_file_is_returned_once(isolated_llm_log: Path):
    entry = _log(content="只应出现一次")
    # A restart re-reads the same line from disk while the buffer also holds it.
    with isolated_llm_log.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")

    rows = get_recent_llm_logs(limit=10)
    matching = [row for row in rows if row["id"] == entry["id"]]
    assert len(matching) == 1


def test_filters_apply_to_file_backed_rows(isolated_llm_log: Path):
    _log(node="actor", content="演员输出")
    _log(node="narrator", content="叙述输出")
    _log(node="narrator", content="失败输出", status="ERROR", error="boom")

    log_module._llm_buffer.clear()

    assert [r["node"] for r in get_recent_llm_logs(limit=10, node="actor")] == ["actor"]
    assert len(get_recent_llm_logs(limit=10, node="narrator")) == 2

    errors = get_recent_llm_logs(limit=10, status="ERROR")
    assert len(errors) == 1
    assert errors[0]["output"]["raw_content"] == "失败输出"
    assert errors[0]["error"] == "boom"

    assert get_recent_llm_logs(limit=10, project_id="does-not-exist") == []


def test_limit_returns_newest_first(isolated_llm_log: Path):
    for index in range(5):
        _log(content=f"第{index}条")
    log_module._llm_buffer.clear()

    rows = get_recent_llm_logs(limit=3)
    assert len(rows) == 3
    assert rows[0]["output"]["raw_content"] == "第4条"
    assert rows[-1]["output"]["raw_content"] == "第2条"


def test_jsonl_tail_handles_truncated_first_line(isolated_llm_log: Path):
    """A chunk boundary can cut the oldest line in half; it must be skipped."""
    for index in range(3):
        _log(content=f"完整{index}")
    with isolated_llm_log.open("a", encoding="utf-8") as handle:
        handle.write('{"id": "broken", "timestamp": "2026')  # no newline, invalid JSON

    log_module._llm_buffer.clear()

    rows = get_recent_llm_logs(limit=10)
    assert len(rows) == 3
    assert all(row["id"] != "broken" for row in rows)


@pytest.mark.asyncio
async def test_fake_call_without_fallback_is_logged_as_empty(isolated_llm_log: Path):
    """An empty fake call is a real defect, not a silent SUCCESS."""
    gateway = ModelGateway()
    response = await gateway.invoke(
        node="onboarding",
        messages=[{"role": "user", "content": "拆解一下题材"}],
    )
    assert response.content == ""

    rows = get_recent_llm_logs(limit=10, status="EMPTY")
    assert len(rows) == 1
    row = rows[0]
    assert row["node"] == "onboarding"
    assert row["output"]["raw_content"] == ""
    assert row["error"] and "fallback_fn" in row["error"]
    # The input is still recorded, so the operator can see what was asked.
    assert row["input"]["messages"][0]["content"] == "拆解一下题材"


@pytest.mark.asyncio
async def test_fake_call_with_fallback_stays_success(isolated_llm_log: Path):
    gateway = ModelGateway()
    response = await gateway.invoke(
        node="actor",
        messages=[{"role": "user", "content": "试演"}],
        fallback_fn=lambda: "假试演文本",
    )
    assert response.content == "假试演文本"

    rows = get_recent_llm_logs(limit=10)
    assert rows[0]["status"] == "SUCCESS"
    assert rows[0]["output"]["raw_content"] == "假试演文本"
    assert get_recent_llm_logs(limit=10, status="EMPTY") == []


@pytest.mark.asyncio
async def test_log_endpoint_still_serves_after_buffer_is_cleared(
    client: httpx.AsyncClient, project: dict
):
    """End-to-end version of the reported bug: reload the page, logs must show."""
    pid = project["project"]["id"]

    res = await client.get(f"/api/projects/{pid}/chapters")
    chapter_id = res.json()[0]["id"]
    res = await client.post(f"/api/projects/{pid}/chapters/{chapter_id}/sessions")
    session_id = res.json()["id"]
    res = await client.post(f"/api/projects/{pid}/sessions/{session_id}/options")
    option_id = res.json()["options"][0]["id"]
    res = await client.post(f"/api/projects/{pid}/options/{option_id}/preview")
    assert res.status_code == 200, res.text
    preview_text = res.json()["text"]

    # The worker restarts (uvicorn --reload) right after the call was made.
    saved_buffer = list(log_module._llm_buffer)
    log_module._llm_buffer.clear()
    try:
        res = await client.get(f"/api/logs/llm?node=actor&project_id={pid}")
        assert res.status_code == 200
        rows = res.json()
    finally:
        log_module._llm_buffer.extend(saved_buffer)

    assert rows, "log endpoint returned nothing although llm.jsonl has the call"
    assert rows[0]["output"]["raw_content"] == preview_text
    assert rows[0]["input"]["messages"], "input messages must not be empty"


def test_task_name_preservation_and_fallback(isolated_llm_log: Path):
    """LLM logs must include human-readable task_name, with sensible fallback."""
    # 1. Explicit task_name
    _log(node="kernel", task_name="构建故事核心 (Kernel)", content="核心设定")
    # 2. Implicit task_name from known node
    _log(node="onboarding", content="建书分析")
    # 3. Legacy entry with no task_name on disk
    legacy_entry = {
        "id": "legacy-entry-123",
        "timestamp": "2026-11-15T12:00:00",
        "node": "narrator",
        "provider": "local",
        "model": "qwen2.5:7b",
        "metrics": {"latency_ms": 100, "input_tokens": 10, "output_tokens": 10},
        "status": "SUCCESS",
        "input": {"messages": [], "parameters": {}},
        "output": {"raw_content": "历史记录", "parsed_json": None},
    }
    with isolated_llm_log.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(legacy_entry, ensure_ascii=False) + "\n")

    log_module._llm_buffer.clear()
    rows = get_recent_llm_logs(limit=10)

    by_node = {r["node"]: r for r in rows}
    assert by_node["kernel"]["task_name"] == "构建故事核心 (Kernel)"
    assert by_node["onboarding"]["task_name"] == "建书阶段分析"
    assert by_node["narrator"]["task_name"] == "正文分段渲染"


@pytest.mark.asyncio
async def test_gateway_invoke_records_task_name(isolated_llm_log: Path):
    gateway = ModelGateway()
    await gateway.invoke(
        node="director",
        task_name="构思剧情走向 (Director)",
        messages=[{"role": "user", "content": "发散走向"}],
        fallback_fn=lambda: "走向预演",
    )
    rows = get_recent_llm_logs(limit=5)
    assert len(rows) == 1
    assert rows[0]["node"] == "director"
    assert rows[0]["task_name"] == "构思剧情走向 (Director)"


@pytest.mark.asyncio
async def test_gateway_invoke_records_parameters(isolated_llm_log: Path):
    gateway = ModelGateway()
    await gateway.invoke(
        node="director",
        task_name="构思剧情走向 (Director)",
        messages=[{"role": "user", "content": "发散走向"}],
        temperature=0.7,
        max_tokens=4096,
        response_format="json_object",
        fallback_fn=lambda: "走向预演",
    )
    rows = get_recent_llm_logs(limit=5)
    assert len(rows) == 1
    params = rows[0]["input"]["parameters"]
    assert params["temperature"] == 0.7
    assert params["max_tokens"] == 4096
    assert "response_format" in params
    assert "enable_thinking" in params

