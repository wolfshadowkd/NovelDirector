"""A request must be visible in the LLM log the moment it is sent.

The old flow wrote one entry *after* the HTTP response came back. A local model
call routinely takes tens of seconds (one real round took 129s before timing
out), so for that whole window the panel showed nothing and the only reasonable
reading was "the backend hung".

`begin_llm_call()` now records the request immediately as `status="PENDING"`;
`log_llm_interaction(entry_id=...)` fills the same entry in when the answer
lands, so the row goes from "waiting" to its result instead of a second row
appearing out of nowhere.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import tempfile
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from app.core import logging as log_module
from app.core.logging import begin_llm_call, get_recent_llm_logs, log_llm_interaction

PROJECT = "log-pending-test"


@pytest.fixture
def isolated_llm_log(monkeypatch: pytest.MonkeyPatch):
    """Point the JSONL log at a temp file and empty every in-memory structure."""
    tmp_dir = Path(tempfile.mkdtemp(prefix="noveldirector-llm-pending-"))
    monkeypatch.setattr(log_module, "_llm_jsonl_path", tmp_dir / "llm.jsonl")

    saved_buffer = list(log_module._llm_buffer)
    log_module._llm_buffer.clear()
    log_module._llm_pending.clear()
    log_module._llm_pending_started.clear()
    try:
        yield log_module._llm_jsonl_path
    finally:
        log_module._llm_buffer.clear()
        log_module._llm_buffer.extend(saved_buffer)
        log_module._llm_pending.clear()
        log_module._llm_pending_started.clear()
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _start(prompt: str = "写一段") -> str:
    return begin_llm_call(
        node="director",
        provider="openai_compatible",
        model="local-model",
        base_url="http://127.0.0.1:8888/v1",
        project_id=PROJECT,
        messages=[{"role": "system", "content": "你是导演"}, {"role": "user", "content": prompt}],
        parameters={"temperature": 0.7},
    )


def test_request_is_readable_before_the_model_answers(isolated_llm_log: Path):
    entry_id = _start()

    rows = get_recent_llm_logs(limit=5, project_id=PROJECT)

    assert len(rows) == 1
    assert rows[0]["id"] == entry_id
    assert rows[0]["status"] == "PENDING"
    assert rows[0]["input"]["messages"][1]["content"] == "写一段"
    assert rows[0]["output"]["raw_content"] == ""
    # 磁盘上也要有：后端重启后这条「发出去过」的记录不能凭空消失。
    assert entry_id in isolated_llm_log.read_text(encoding="utf-8")


def test_completion_fills_the_same_entry_instead_of_adding_a_second(isolated_llm_log: Path):
    entry_id = _start()

    log_llm_interaction(
        node="director",
        provider="openai_compatible",
        model="local-model",
        project_id=PROJECT,
        raw_content="模型终于写完了",
        parsed_json={"options": []},
        latency_ms=129049,
        input_tokens=120,
        output_tokens=34,
        status="SUCCESS",
        entry_id=entry_id,
    )

    rows = get_recent_llm_logs(limit=5, project_id=PROJECT)

    assert len(rows) == 1, "同一次调用不能在面板里变成两条"
    assert rows[0]["id"] == entry_id
    assert rows[0]["status"] == "SUCCESS"
    assert rows[0]["output"]["raw_content"] == "模型终于写完了"
    assert rows[0]["metrics"]["latency_ms"] == 129049
    # JSONL 里是「请求行 + 结果行」，按 id 取最新一行。
    lines = isolated_llm_log.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 2
    assert {json.loads(line)["status"] for line in lines} == {"PENDING", "SUCCESS"}


def test_waiting_time_is_computed_by_the_server(isolated_llm_log: Path, monkeypatch):
    entry_id = _start()
    # 把发起时刻往前拨 5 秒：等待时长由服务端算，浏览器时钟差不会把它变成负数。
    log_module._llm_pending_started[entry_id] -= 5.0

    row = get_recent_llm_logs(limit=5, project_id=PROJECT)[0]

    assert row["status"] == "PENDING"
    assert 4_500 <= row["metrics"]["latency_ms"] <= 6_000


def test_pending_left_in_the_file_is_not_shown_as_still_running(isolated_llm_log: Path):
    """A PENDING line with no live request means the wait ended badly, not that
    it is still going: the backend restarted or the connection dropped."""
    entry_id = _start()
    # 模拟「进程重启」：内存里没了，文件里那一行还在。
    log_module._llm_buffer.clear()
    log_module._llm_pending.clear()
    log_module._llm_pending_started.clear()

    row = get_recent_llm_logs(limit=5, project_id=PROJECT)[0]

    assert row["id"] == entry_id
    assert row["status"] == "ABANDONED"
    assert "没有等到模型回应" in row["error"]


def test_error_completion_also_reuses_the_pending_entry(isolated_llm_log: Path):
    entry_id = _start()

    log_llm_interaction(
        node="director",
        provider="openai_compatible",
        model="local-model",
        project_id=PROJECT,
        latency_ms=60_000,
        status="ERROR",
        error="ReadTimeout: 60s",
        entry_id=entry_id,
    )

    rows = get_recent_llm_logs(limit=5, project_id=PROJECT)

    assert len(rows) == 1
    assert rows[0]["status"] == "ERROR"
    assert rows[0]["error"] == "ReadTimeout: 60s"
    assert rows[0]["output"]["raw_content"] == ""


def test_clearing_the_log_forgets_in_flight_calls(isolated_llm_log: Path):
    _start()

    log_module.clear_all_logs()

    assert get_recent_llm_logs(limit=5, project_id=PROJECT) == []
    assert log_module._llm_pending == {}


@pytest.mark.asyncio
async def test_endpoint_returns_the_in_flight_call(client, isolated_llm_log: Path):
    """面板读的就是这个接口：请求还在飞的时候它就得把这条给出去。"""
    entry_id = _start()

    res = await client.get(f"/api/logs/llm?project_id={PROJECT}")

    assert res.status_code == 200
    rows = res.json()
    assert rows[0]["id"] == entry_id
    assert rows[0]["status"] == "PENDING"
    assert rows[0]["input"]["messages"][1]["content"] == "写一段"


@pytest.mark.asyncio
async def test_gateway_shows_the_request_while_it_waits(isolated_llm_log: Path, monkeypatch):
    """端到端：`invoke` 发请求的那一刻面板就有东西，不用等 HTTP 回来。"""
    from app.services import model_gateway as gw

    release = asyncio.Event()
    answered = asyncio.Event()

    class SlowClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, url, headers=None, json=None):
            answered.set()
            await release.wait()
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": '{"options": []}'}}],
                    "usage": {"prompt_tokens": 30, "completion_tokens": 6},
                },
                request=httpx.Request("POST", url),
            )

    monkeypatch.setattr(gw.httpx, "AsyncClient", SlowClient)
    monkeypatch.setattr(
        gw.model_config_manager,
        "get_config",
        lambda: SimpleNamespace(
            provider="openai_compatible",
            base_url="http://127.0.0.1:8888/v1",
            api_key="",
            timeout=180,
            temperature=0.7,
            max_tokens=8192,
            fallback_to_fake=False,
            # 本用例只关心「请求一发出日志里就有这条记录」。默认 auto 会把本地
            # 端点的未知模型当思考模型，从而往 system 位置注入收敛指令，把
            # messages[0] 换掉；关掉思考才能断言「原样记下调用方的 messages」。
            thinking_mode="off",
        ),
    )
    monkeypatch.setattr(
        gw.model_config_manager, "get_model_for_node", lambda node: "local-model"
    )

    task = asyncio.create_task(
        gw.model_gateway.invoke(
            node="director",
            messages=[{"role": "user", "content": "给三个选项"}],
            project_id=PROJECT,
            response_format="json_object",
        )
    )
    await asyncio.wait_for(answered.wait(), timeout=5)

    rows = get_recent_llm_logs(limit=5, project_id=PROJECT)
    assert len(rows) == 1, "请求已发出，日志里必须已经有这一条"
    assert rows[0]["status"] == "PENDING"
    assert rows[0]["input"]["messages"][0]["content"] == "给三个选项"
    assert not task.done()

    release.set()
    response = await asyncio.wait_for(task, timeout=5)

    rows = get_recent_llm_logs(limit=5, project_id=PROJECT)
    assert len(rows) == 1
    assert rows[0]["status"] == "SUCCESS"
    assert rows[0]["output"]["raw_content"] == '{"options": []}'
    assert rows[0]["output"]["parsed_json"] == {"options": []}
    assert response.parsed_json == {"options": []}
