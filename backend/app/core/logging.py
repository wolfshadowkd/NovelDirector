from __future__ import annotations

import collections
import json
import logging
import os
import sys
import time
import uuid
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

# In-memory ring buffer for the most recent LLM interactions and system log entries
MAX_LLM_BUFFER_SIZE = 300
MAX_SYSTEM_LOG_BUFFER = 500

_llm_buffer: collections.deque[dict[str, Any]] = collections.deque(maxlen=MAX_LLM_BUFFER_SIZE)
_system_buffer: collections.deque[dict[str, Any]] = collections.deque(maxlen=MAX_SYSTEM_LOG_BUFFER)

_llm_file_logger: logging.Logger | None = None
_llm_jsonl_path: Path | None = None
# 落盘 handler 的引用：清理日志时必须通过它们截断，不能直接 open(path, "w")。
_file_handlers: list[RotatingFileHandler] = []


class BufferLogHandler(logging.Handler):
    """Captures system log records into an in-memory buffer for REST API querying."""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            entry = {
                "id": str(uuid.uuid4()),
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(record.created)),
                "level": record.levelname,
                "name": record.name,
                "message": record.getMessage(),
            }
            if record.exc_info:
                entry["exception"] = self.format(record)
            _system_buffer.append(entry)
        except Exception:  # noqa: BLE001 - a logging handler must never raise
            self.handleError(record)


def configure_logging(level: str = "INFO", log_dir: str | Path | None = None) -> None:
    global _llm_file_logger, _llm_jsonl_path

    _file_handlers.clear()
    log_level = getattr(logging, level.upper(), logging.INFO)
    formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s", "%Y-%m-%dT%H:%M:%S"
    )

    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(log_level)

    # 1. Console Stream Handler
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(formatter)
    console_handler.setLevel(log_level)
    root.addHandler(console_handler)

    # 2. In-Memory Buffer Handler
    buffer_handler = BufferLogHandler()
    buffer_handler.setLevel(log_level)
    root.addHandler(buffer_handler)

    # 3. File Handlers (if log_dir is provided)
    if log_dir:
        dir_path = Path(log_dir)
        try:
            dir_path.mkdir(parents=True, exist_ok=True)

            # System log file
            app_log_file = dir_path / "noveldirector.log"
            file_handler = RotatingFileHandler(
                app_log_file, maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8"
            )
            file_handler.setFormatter(formatter)
            file_handler.setLevel(log_level)
            root.addHandler(file_handler)
            _file_handlers.append(file_handler)

            # Dedicated LLM human-readable text log
            _llm_jsonl_path = dir_path / "llm.jsonl"
            llm_text_file = dir_path / "llm.log"

            llm_logger = logging.getLogger("noveldirector.llm")
            llm_logger.handlers.clear()
            llm_logger.setLevel(logging.INFO)
            llm_logger.propagate = False  # Avoid duplicating in root logger console

            llm_file_handler = RotatingFileHandler(
                llm_text_file, maxBytes=20 * 1024 * 1024, backupCount=5, encoding="utf-8"
            )
            llm_file_handler.setFormatter(
                logging.Formatter("%(asctime)s %(message)s", "%Y-%m-%dT%H:%M:%S")
            )
            llm_logger.addHandler(llm_file_handler)
            _file_handlers.append(llm_file_handler)
            _llm_file_logger = llm_logger

        except Exception as exc:  # noqa: BLE001 - file logging is optional
            root.warning(f"Could not initialize file logging in {log_dir}: {exc}")


def log_llm_interaction(
    *,
    node: str,
    provider: str,
    model: str,
    base_url: str | None = None,
    project_id: str | None = None,
    chapter_id: str | None = None,
    beat_id: str | None = None,
    round_no: int | None = None,
    messages: list[dict[str, str]] | None = None,
    parameters: dict[str, Any] | None = None,
    raw_content: str = "",
    parsed_json: Any | None = None,
    latency_ms: int = 0,
    input_tokens: int = 0,
    output_tokens: int = 0,
    status: str = "SUCCESS",  # "SUCCESS" | "FALLBACK" | "ERROR"
    error: str | None = None,
) -> dict[str, Any]:
    """Records an LLM call: in-memory ring buffer, human-readable llm.log, and JSONL file."""
    record_id = str(uuid.uuid4())
    now_str = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())

    entry: dict[str, Any] = {
        "id": record_id,
        "timestamp": now_str,
        "node": node,
        "provider": provider,
        "model": model,
        "base_url": base_url or "",
        "project_id": project_id,
        "chapter_id": chapter_id,
        "beat_id": beat_id,
        # 导演台的一「轮」可能触发多次调用（3 个选项 + 试演 + 抽取），成本要能
        # 按轮汇总，否则「生成次数」会被当成轮次成本（评审 D6）。
        "round_no": round_no,
        "input": {
            "messages": messages or [],
            "parameters": parameters or {},
        },
        "output": {
            "raw_content": raw_content,
            "parsed_json": parsed_json,
        },
        "metrics": {
            "latency_ms": latency_ms,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
        },
        "status": status,
        "error": error,
    }

    # 1. In-memory buffer
    _llm_buffer.append(entry)

    # 2. Dedicated human-readable text log
    if _llm_file_logger:
        separator = "=" * 80
        sub_sep = "-" * 40
        input_preview = ""
        for idx, m in enumerate(messages or []):
            role = m.get("role", "unknown").upper()
            content = m.get("content", "")
            input_preview += f"[{role} #{idx+1}]\n{content}\n"

        output_preview = raw_content
        if error:
            output_preview += f"\n[ERROR]: {error}"

        formatted = (
            f"\n{separator}\n"
            f"[LLM CALL {record_id[:8]}] node={node} provider={provider} model={model} "
            f"latency={latency_ms}ms status={status}\n"
            f"Project: {project_id or '-'} | Chapter: {chapter_id or '-'} | Beat: {beat_id or '-'}\n"
            f"{sub_sep} INPUT {sub_sep}\n"
            f"{input_preview.strip()}\n"
            f"{sub_sep} OUTPUT {sub_sep}\n"
            f"{output_preview.strip()}\n"
            f"{sub_sep} METRICS {sub_sep}\n"
            f"Tokens: in={input_tokens}, out={output_tokens} | Status={status}\n"
            f"{separator}"
        )
        _llm_file_logger.info(formatted)

    # 3. JSONL structured log
    if _llm_jsonl_path:
        try:
            with open(_llm_jsonl_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except OSError as exc:
            # The entry is still in the ring buffer; report instead of dropping
            # it silently, otherwise the log viewer goes blank with no clue why.
            logging.getLogger(__name__).warning(
                "Could not append to LLM JSONL log %s: %s", _llm_jsonl_path, exc
            )

    return entry


def _read_jsonl_tail(
    path: Path | None, max_lines: int = 200, max_bytes: int = 8 * 1024 * 1024
) -> list[dict[str, Any]]:
    """Reads the last `max_lines` JSON objects from an append-only JSONL file.

    Reads backwards in chunks so a multi-megabyte log costs one small seek
    instead of a full parse on every request.
    """
    if path is None or not path.exists() or max_lines <= 0:
        return []

    chunk_size = 64 * 1024
    try:
        with path.open("rb") as f:
            f.seek(0, os.SEEK_END)
            position = f.tell()
            data = b""
            read_bytes = 0
            while position > 0 and data.count(b"\n") <= max_lines and read_bytes < max_bytes:
                step = min(chunk_size, position)
                position -= step
                read_bytes += step
                f.seek(position)
                data = f.read(step) + data
    except OSError:
        return []

    lines = data.splitlines()
    if position > 0 and lines:
        # The first line is almost certainly cut in half by the chunk boundary.
        lines = lines[1:]
    lines = lines[-max_lines:]

    entries: list[dict[str, Any]] = []
    for raw in lines:
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue
        if isinstance(parsed, dict):
            entries.append(parsed)
    return entries


def get_recent_llm_logs(
    limit: int = 50,
    node: str | None = None,
    project_id: str | None = None,
    status: str | None = None,
) -> list[dict[str, Any]]:
    """Returns recent LLM interaction logs matching filters, newest first.

    The in-memory ring buffer is only a cache: it dies with the process, and in
    development `uvicorn --reload` restarts the worker on every file save, which
    used to make this endpoint return an empty list while `logs/llm.jsonl` still
    held every call. The JSONL file is the durable record, so the buffer is
    merged with its tail and de-duplicated by entry id.
    """
    # Order is preserved rather than re-sorted: timestamps only have second
    # resolution, so sorting on them would shuffle calls made in the same
    # second. The buffer is newest-first, and every entry it holds was also
    # appended to the file last, so buffer-then-file concatenation is already
    # newest-first.
    seen: set[str] = set()
    items: list[dict[str, Any]] = []

    for it in reversed(_llm_buffer):
        entry_id = str(it.get("id") or "")
        if entry_id and entry_id not in seen:
            seen.add(entry_id)
            items.append(it)

    for it in reversed(_read_jsonl_tail(_llm_jsonl_path, max_lines=limit * 4)):
        entry_id = str(it.get("id") or "")
        if entry_id and entry_id not in seen:
            seen.add(entry_id)
            items.append(it)

    filtered = []
    for it in items:
        if node and it.get("node") != node:
            continue
        if project_id and it.get("project_id") != project_id:
            continue
        if status and it.get("status") != status:
            continue
        filtered.append(it)
        if len(filtered) >= limit:
            break
    return filtered


def get_recent_system_logs(
    limit: int = 100,
    level: str | None = None,
    search: str | None = None,
) -> list[dict[str, Any]]:
    """Returns recent system logs matching filters, newest first."""
    items = list(_system_buffer)
    filtered = []
    level_filter = level.upper() if level else None
    search_lower = search.lower() if search else None

    for it in reversed(items):
        if level_filter and it.get("level") != level_filter:
            continue
        if search_lower and search_lower not in it.get("message", "").lower():
            continue
        filtered.append(it)
        if len(filtered) >= limit:
            break
    return filtered


def _truncate_handler(handler: RotatingFileHandler) -> int:
    """清空一个仍被 handler 持有的日志文件，返回释放的字节数。

    走 handler 自己的 stream 而不是 `open(path, "w")`：后者是另一条 fd，
    和 handler 里那条 append 流并行，截断可能正好落在一次 emit 的中间
    （uvicorn 的线程池会并发写日志），把一条记录切成两半。这里拿 handler
    的锁做 seek(0) + truncate(0)，与 emit 互斥。
    """
    handler.acquire()
    try:
        stream = getattr(handler, "stream", None)
        if stream is None:
            return 0
        stream.flush()
        stream.seek(0, os.SEEK_END)
        size = stream.tell()
        stream.seek(0)
        stream.truncate(0)
        stream.flush()
        return int(size)
    finally:
        handler.release()


def clear_all_logs() -> dict[str, Any]:
    """一键清理所有运行日志：内存环形缓冲 + 落盘文件 + 轮转备份。

    这里刻意**不**往 system buffer 写一条「日志已清理」：作者点清理就是想要
    干净的面板，留一条自指的记录会让人以为没清掉。清理结果通过返回值回传，
    由界面显示。（清理这个动作本身仍会被请求日志中间件记一条，
    那条是真实发生的 HTTP 请求，保留它是对的。）
    """
    llm_memory = len(_llm_buffer)
    system_memory = len(_system_buffer)
    _llm_buffer.clear()
    _system_buffer.clear()

    freed = 0
    files: list[dict[str, Any]] = []

    # 1. JSONL 结构化日志（每次 append 时 open，没有常驻 fd，可以直接截断）
    if _llm_jsonl_path and _llm_jsonl_path.exists():
        try:
            freed += _llm_jsonl_path.stat().st_size
            with _llm_jsonl_path.open("w", encoding="utf-8"):
                pass
            files.append({"path": str(_llm_jsonl_path), "action": "truncated"})
        except OSError as exc:
            files.append(
                {"path": str(_llm_jsonl_path), "action": "failed", "error": str(exc)}
            )

    # 2. 文本日志（noveldirector.log / llm.log）——必须走 handler
    for handler in _file_handlers:
        name = getattr(handler, "baseFilename", None) or "<unknown>"
        try:
            freed += _truncate_handler(handler)
            files.append({"path": name, "action": "truncated"})
        except (OSError, ValueError) as exc:
            files.append({"path": name, "action": "failed", "error": str(exc)})

    # 3. 轮转备份（.1 / .2 …）：不删这些就不算「清理所有日志」，
    #    10MB × 5 的备份往往才是磁盘占用的大头。
    removed_backups: list[str] = []
    for handler in _file_handlers:
        name = getattr(handler, "baseFilename", None)
        if not name:
            continue
        base = Path(name)
        for index in range(1, int(getattr(handler, "backupCount", 0) or 0) + 1):
            backup = base.with_name(f"{base.name}.{index}")
            if not backup.exists():
                continue
            try:
                freed += backup.stat().st_size
                backup.unlink()
                removed_backups.append(str(backup))
            except OSError:
                continue

    return {
        "llm_memory_entries": llm_memory,
        "system_memory_entries": system_memory,
        "bytes_freed": freed,
        "files": files,
        "removed_backups": removed_backups,
    }
