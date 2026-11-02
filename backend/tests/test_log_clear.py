"""一键清理运行日志。

日志有三个存储位置，清理必须同时覆盖，否则作者会看到「清了但还在」：

1. `_llm_buffer` / `_system_buffer` 内存环形缓冲；
2. `logs/llm.jsonl`（durable，`get_recent_llm_logs` 每次都回读它）；
3. `logs/*.log`（RotatingFileHandler 持有打开的 fd）+ 轮转备份。

第 3 条容易被忽略：只清内存缓冲时界面看起来是空的，但文件里的历史一条没少，
下次重启就会全部「复活」——所以这里直接对文件内容断言。
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from app.core.config import settings


@pytest.mark.asyncio
async def test_clearing_logs_requires_explicit_confirmation(client):
    """不可撤销的操作不能一个手滑的 DELETE 就执行。"""
    res = await client.delete("/api/logs")
    assert res.status_code == 422, res.text
    assert res.json()["error"]["code"] == "HARD_VALIDATION_FAILED"


@pytest.mark.asyncio
async def test_clearing_logs_empties_both_tabs(client):
    # 先制造一些日志：每个请求都会被 log_requests 中间件记一条。
    for _ in range(3):
        await client.get("/api/projects")
    assert (await client.get("/api/logs/system")).json()

    res = await client.delete("/api/logs?confirm=true")
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["cleared"] is True
    assert body["system_memory_entries"] >= 1
    assert body["bytes_freed"] >= 0

    # LLM 标签页必须是空的（jsonl 也截断了，否则回读会把它捞回来）。
    assert (await client.get("/api/logs/llm")).json() == []

    # 系统标签页只剩清理之后发生的事：清理前的三条 GET 必须都不在了。
    remaining = (await client.get("/api/logs/system")).json()
    assert remaining, "清理后应当还能记录新的系统日志"
    assert not [row for row in remaining if "GET /api/projects" in row["message"]], (
        remaining
    )
    assert any("DELETE /api/logs" in row["message"] for row in remaining)


@pytest.mark.asyncio
async def test_clearing_logs_truncates_the_files_not_just_the_buffer(client):
    """回归：只清内存缓冲时，界面空了但文件里历史还在，重启就全回来。"""
    marker = "PRE_CLEAR_MARKER_7f3a"
    logging.getLogger("noveldirector.test").warning(marker)

    path = Path(settings.log_dir) / "noveldirector.log"
    assert path.exists(), f"测试环境的日志目录里没有 {path}"
    assert marker.encode() in path.read_bytes(), "标记没写进文件，测试前提不成立"

    assert (await client.delete("/api/logs?confirm=true")).status_code == 200

    data = path.read_bytes()
    assert marker.encode() not in data, "日志文件没有被截断，只清了内存缓冲"
    # 截断后 handler 仍要能继续写，否则日志从此静默。
    await client.get("/api/projects")
    assert b"GET /api/projects" in path.read_bytes()


@pytest.mark.asyncio
async def test_clearing_logs_also_removes_rotated_backups(client):
    """轮转备份往往才是磁盘占用的大头，不删就不算「清理所有日志」。"""
    from app.core import logging as app_logging

    if not app_logging._file_handlers:
        pytest.skip("测试环境没有配置文件日志 handler")

    base = Path(app_logging._file_handlers[0].baseFilename)
    backup = base.with_name(f"{base.name}.1")
    backup.write_text("old rotated log\n", encoding="utf-8")

    body = (await client.delete("/api/logs?confirm=true")).json()

    assert not backup.exists(), "轮转备份应当被删除"
    assert str(backup) in body["removed_backups"]

