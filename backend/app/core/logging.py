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
#: 已经发出、还在等回应的调用：id -> 条目（同一个 dict 对象也挂在 `_llm_buffer` 上，
#: 收尾时原地补齐，面板里那一条从「等待中」直接变成结果，不会多出一条）。
_llm_pending: dict[str, dict[str, Any]] = {}
#: 同上，记的是发起时刻（monotonic），用来算「已经等了多久」。
_llm_pending_started: dict[str, float] = {}


def is_pending(entry_id: str | None) -> bool:
    """这条调用是否还在等回应。

    网关收尾时要先问一句：取消/中断可能发生在两次尝试之间，那时手里那个
    `entry_id` 已经补齐过了，再写一次会凭空多出一条记录（`log_llm_interaction`
    找不到 pending 就新建）。
    """
    return bool(entry_id) and entry_id in _llm_pending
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


def _jsonl_append(entry: dict[str, Any]) -> None:
    """Append one record to llm.jsonl; a write failure is reported, never swallowed."""
    if _llm_jsonl_path is None:
        return
    try:
        with open(_llm_jsonl_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError as exc:
        # The entry is still in the ring buffer; report instead of dropping
        # it silently, otherwise the log viewer goes blank with no clue why.
        logging.getLogger(__name__).warning(
            "Could not append to LLM JSONL log %s: %s", _llm_jsonl_path, exc
        )


NODE_DEFAULT_TASK_NAMES: dict[str, str] = {
    "onboarding": "建书阶段分析",
    "kernel": "构建故事核心 (Kernel)",
    "bible": "提炼世界设定 (Bible)",
    "genesis": "生成开篇基线 (Genesis)",
    "opening_conditions": "设计开局切入点",
    "opening_options": "设计开局切入点",
    "opening_pack": "生成开局舞台",
    "architecture": "构建叙事架构 (Architecture)",
    "contract": "立约叙事契约 (Contract)",
    "director": "构思剧情走向",
    "actor": "剧情走向试演",
    "delta_extractor": "自定义剧情抽取",
    "narrator": "正文分段渲染",
    "reviewer": "正文质量校审",
    "render": "正文渲染生成",
    "chapter_direction": "章级走向设计",
    "scene_design": "场次设计",
    "beat_design": "节拍设计",
    "delta": "状态增量分析",
    "validation": "一致性校验",
}


def _text_log(entry: dict[str, Any], *, phase: str, output_preview: str) -> None:
    """Write one human-readable block to llm.log.

    A call produces two blocks: one when the request goes out (`REQUEST`) and one
    when the answer lands (`RESPONSE`). Reading llm.log top to bottom is then the
    same story the log panel tells, instead of one block appearing 129 seconds
    after the request that caused it.
    """
    if not _llm_file_logger:
        return
    separator = "=" * 80
    sub_sep = "-" * 40
    input_preview = ""
    for idx, m in enumerate(entry["input"]["messages"] or []):
        role = str(m.get("role", "unknown")).upper()
        input_preview += f"[{role} #{idx + 1}]\n{m.get('content', '')}\n"

    metrics = entry.get("metrics") or {}
    task_str = (
        entry.get("task_name")
        or NODE_DEFAULT_TASK_NAMES.get(str(entry.get("node") or "").lower())
        or entry.get("node")
        or "unknown"
    )
    # 回应那一段不再重复贴输入：同一份提示词写两遍会把 llm.log 撑成两倍，
    # 而读的人刚在上面看过。请求段带着输入，回应段接着给结果。
    input_section = (
        f"{sub_sep} INPUT {sub_sep}\n{input_preview.strip()}\n" if phase == "REQUEST" else ""
    )
    params = entry.get("input", {}).get("parameters") or {}
    params_line = ""
    if params:
        p_temp = params.get("temperature", "-")
        p_max = params.get("max_tokens", "-")
        p_rf = params.get("response_format")
        if isinstance(p_rf, dict):
            p_rf_str = p_rf.get("type") or "dict"
        else:
            p_rf_str = str(p_rf or "none")
        p_think = params.get("enable_thinking")
        p_think_str = "true" if p_think is True else ("false" if p_think is False else "default")
        # 思考档位要单独看得见：它是截断重试时唯一被改动的旋钮，不记就没法复盘
        p_effort = params.get("reasoning_effort") or "-"
        params_line = (
            f"Params: temp={p_temp} max_tokens={p_max} response_format={p_rf_str} "
            f"enable_thinking={p_think_str} reasoning_effort={p_effort}\n"
        )

    r_tokens = metrics.get("reasoning_tokens")
    c_tokens = metrics.get("content_tokens")
    tokens_detail = ""
    if r_tokens or c_tokens:
        tokens_detail = f" (reasoning={r_tokens or 0}, content={c_tokens or 0})"

    # 重试的尝试要在文本日志里一眼看得出来：否则同一件事的 3 次请求在文件里
    # 长得一模一样，只能靠时间戳猜哪次是哪次。
    attempt_no = int(entry.get("attempt") or 1)
    attempt_tag = f" #{attempt_no}" if attempt_no > 1 else ""
    chain_tag = (
        f" chain={str(entry.get('chain_id') or '')[:8]}" if attempt_no > 1 else ""
    )

    formatted = (
        f"\n{separator}\n"
        f"[LLM CALL {str(entry['id'])[:8]}{attempt_tag}] {phase}{chain_tag} task=\"{task_str}\" node={entry['node']} "
        f"provider={entry['provider']} model={entry['model']} "
        f"latency={metrics.get('latency_ms', 0)}ms status={entry['status']}\n"
        f"Project: {entry.get('project_id') or '-'} | "
        f"Chapter: {entry.get('chapter_id') or '-'} | Beat: {entry.get('beat_id') or '-'}\n"
        f"{params_line}"
        f"{input_section}"
        f"{sub_sep} OUTPUT {sub_sep}\n"
        f"{output_preview.strip()}\n"
        f"{sub_sep} METRICS {sub_sep}\n"
        f"Tokens: in={metrics.get('input_tokens', 0)}, "
        f"out={metrics.get('output_tokens', 0)}{tokens_detail} | Status={entry['status']}\n"
        f"{separator}"
    )
    _llm_file_logger.info(formatted)


def begin_llm_call(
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
    task_name: str | None = None,
    chain_id: str | None = None,
    attempt: int = 1,
) -> str:
    """Record that a request has been sent; return the id used to finish it.

    The old flow only wrote a log line after the HTTP response came back. A local
    model call routinely takes tens of seconds (one real round took 129s before
    timing out), so for that whole window the log panel showed nothing at all and
    the only reasonable conclusion was "the backend is stuck".

    Now the request is visible the moment it leaves: `status="PENDING"`, input
    readable, and `latency_ms` re-computed on every read as the elapsed wait.
    When the answer arrives, `log_llm_interaction(..., entry_id=...)` fills in the
    same entry instead of adding a second one.

    `chain_id` / `attempt`：一次逻辑调用可能被重试，**每次尝试都落一条**（文件
    必须如实：哪一次截断了、烧了多少 token、花了多久），但任务与面板只显示一行
    ——读侧按 `chain_id` 聚合，见 `get_recent_llm_logs`。
    """
    now_str = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())
    assigned_task = task_name or NODE_DEFAULT_TASK_NAMES.get(node.lower(), node.upper())
    entry: dict[str, Any] = {
        "id": str(uuid.uuid4()),
        "timestamp": now_str,
        "started_at": now_str,
        "node": node,
        "task_name": assigned_task,
        "provider": provider,
        "model": model,
        "base_url": base_url or "",
        "project_id": project_id,
        "chapter_id": chapter_id,
        "beat_id": beat_id,
        "round_no": round_no,
        # 同一次逻辑调用的所有尝试共用一个 chain_id；第一次尝试的 chain_id 就是
        # 它自己的 id，于是「链」和「任务」共用同一个稳定标识，取消/轮询不会换 id。
        "chain_id": chain_id or "",
        "attempt": max(1, int(attempt or 1)),
        "input": {
            "messages": messages or [],
            "parameters": parameters or {},
        },
        "output": {"raw_content": "", "parsed_json": None},
        "metrics": {
            "latency_ms": 0,
            "input_tokens": sum(len(m.get("content", "")) for m in messages or []),
            "output_tokens": 0,
            "reasoning_tokens": 0,
            "content_tokens": 0,
        },
        "status": "PENDING",
        "error": None,
    }
    entry_id = entry["id"]
    entry["chain_id"] = entry["chain_id"] or entry_id
    _llm_pending[entry_id] = entry
    _llm_pending_started[entry_id] = time.monotonic()
    _llm_buffer.append(entry)
    _text_log(entry, phase="REQUEST", output_preview="（等待模型返回…）")
    _jsonl_append(entry)
    return entry_id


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
    finish_reason: str | None = None,
    latency_ms: int = 0,
    input_tokens: int = 0,
    output_tokens: int = 0,
    reasoning_tokens: int = 0,
    content_tokens: int = 0,
    status: str = "SUCCESS",  # "SUCCESS" | "ERROR" | "EMPTY" | "TRUNCATED" | "TIMEOUT" | "CANCELLED" | "ABANDONED" | "PENDING"
    error: str | None = None,
    entry_id: str | None = None,
    task_name: str | None = None,
) -> dict[str, Any]:
    """Records an LLM call: in-memory ring buffer, human-readable llm.log, and JSONL file.

    Pass `entry_id` (from `begin_llm_call`) to complete a call that is already on
    screen: the pending entry is filled in place, so the panel shows one row going
    from "等待中" to its result instead of a second row appearing out of nowhere.
    """
    pending = _llm_pending.pop(entry_id, None) if entry_id else None
    if entry_id:
        _llm_pending_started.pop(entry_id, None)

    assigned_task = (
        task_name
        or (pending.get("task_name") if pending else None)
        or NODE_DEFAULT_TASK_NAMES.get(node.lower(), node.upper())
    )

    if pending is not None:
        entry = pending
        entry["task_name"] = assigned_task
        entry["status"] = status
        entry["error"] = error
        entry["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())
        entry["output"] = {
            "raw_content": raw_content,
            "parsed_json": parsed_json,
            "finish_reason": finish_reason,
        }
        entry["metrics"] = {
            "latency_ms": latency_ms,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "reasoning_tokens": reasoning_tokens,
            "content_tokens": content_tokens,
        }
        # Keep whatever the caller actually sent; the model side may rewrite it.
        if messages:
            entry["input"]["messages"] = messages
        if parameters:
            entry["input"]["parameters"] = parameters

        output_preview = raw_content
        if error:
            output_preview += f"\n[ERROR]: {error}"
        _text_log(entry, phase="RESPONSE", output_preview=output_preview)
        # 第二行同 id 的完整记录：JSONL 是 append-only，就地改写要重写整个文件。
        # `get_recent_llm_logs` 按 id 取最新一行，所以读者只会看到补齐后的版本，
        # 而中途崩溃的调用会留下那行 PENDING，被标成「没等到回应」。
        _jsonl_append(entry)
        return entry

    record_id = str(uuid.uuid4())
    now_str = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())

    entry: dict[str, Any] = {
        "id": record_id,
        "timestamp": now_str,
        "node": node,
        "task_name": assigned_task,
        "provider": provider,
        "model": model,
        "base_url": base_url or "",
        "project_id": project_id,
        "chapter_id": chapter_id,
        "beat_id": beat_id,
        # 导演台的一「轮」可能触发多次调用（3 个选项 + 试演 + 抽取），成本要能
        # 按轮汇总，否则「生成次数」会被当成轮次成本（评审 D6）。
        "round_no": round_no,
        # 没有先 `begin_llm_call` 的记录（fake 兜底、补记）自成一条链。
        "chain_id": record_id,
        "attempt": 1,
        "input": {
            "messages": messages or [],
            "parameters": parameters or {},
        },
        "output": {
            "raw_content": raw_content,
            "parsed_json": parsed_json,
            "finish_reason": finish_reason,
        },
        "metrics": {
            "latency_ms": latency_ms,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "reasoning_tokens": reasoning_tokens,
            "content_tokens": content_tokens,
        },
        "status": status,
        "error": error,
    }

    # 1. In-memory buffer
    _llm_buffer.append(entry)

    # 2. Dedicated human-readable text log, 3. JSONL structured log
    output_preview = raw_content
    if error:
        output_preview += f"\n[ERROR]: {error}"
    _text_log(entry, phase="RESPONSE", output_preview=output_preview)
    _jsonl_append(entry)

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


def _attempt_summary(entry: dict[str, Any]) -> dict[str, Any]:
    """一次尝试的压缩摘要：哪一次、什么结果、烧了多少、为什么失败。

    面板上「第 2 次重试」那一行需要的就是这几个数——正文不必进摘要，正文在
    行主体里（最新那次尝试的 `output`）。
    """
    metrics = entry.get("metrics") or {}
    output = entry.get("output") or {}
    return {
        "attempt": int(entry.get("attempt") or 1),
        "status": entry.get("status"),
        "timestamp": entry.get("timestamp"),
        "finish_reason": output.get("finish_reason"),
        "input_tokens": metrics.get("input_tokens", 0),
        "output_tokens": metrics.get("output_tokens", 0),
        "reasoning_tokens": metrics.get("reasoning_tokens", 0),
        "content_tokens": metrics.get("content_tokens", 0),
        "latency_ms": metrics.get("latency_ms", 0),
        "error": entry.get("error"),
    }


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

    **一行 = 一次逻辑调用，不是一次 HTTP 请求。** 重试会落多条记录（文件必须
    如实：哪次截断、烧了多少 token、花了多久），这里按 `chain_id` 折成一行，
    并把每次尝试压成 `attempts` 摘要。行 `id` 用 `chain_id`——它同时也是任务
    的 id，所以第 2 次尝试开始时「终止」按钮不会指向一个不存在的任务。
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

    # 一条链最多 4 次尝试（1 + max_retries），读窗口按这个倍数放宽，
    # 否则尾部读到的可能只有半条链。
    for it in reversed(_read_jsonl_tail(_llm_jsonl_path, max_lines=limit * 8)):
        entry_id = str(it.get("id") or "")
        if entry_id and entry_id not in seen:
            seen.add(entry_id)
            items.append(it)

    # 第一遍：区分「还在等」和「等不到了」，并补上已等待时长。
    # 必须用**尝试级** id：下面聚合时行 id 会改写成 chain_id，
    # 而 `_llm_pending` 里存的是尝试级 id。
    now_monotonic = time.monotonic()
    enriched: list[dict[str, Any]] = []
    for it in items:
        raw_id = str(it.get("id") or "")
        # 落在文件里、进程里却已经没有对应请求的 PENDING：后端在等待期间被
        # 重启了，或者连接断在半路。它永远不会自己变绿，所以不能继续显示
        # 「进行中」——那会让人一直等一个已经死掉的调用。
        if it.get("status") == "PENDING" and raw_id not in _llm_pending:
            it = {
                **it,
                "status": "ABANDONED",
                "error": (
                    "请求已发出，但没有等到模型回应：连接中断，或后端在等待期间重启。"
                ),
            }
        elif it.get("status") == "PENDING":
            started = _llm_pending_started.get(raw_id)
            if started is not None:
                # 用服务端时钟算等待时长：浏览器与本机的时钟差会让「已等待 3 秒」
                # 变成负数或几小时，而这里每次刷新都是同一个口径。
                it = {
                    **it,
                    "metrics": {
                        **(it.get("metrics") or {}),
                        "latency_ms": int((now_monotonic - started) * 1000),
                    },
                }
        enriched.append(it)

    # 第二遍：按 chain_id 聚合。新到旧遍历，第一条即该链最新的一次尝试。
    rows: list[dict[str, Any]] = []
    by_chain: dict[str, dict[str, Any]] = {}
    for it in enriched:
        chain = str(it.get("chain_id") or it.get("id") or "")
        if not chain:
            continue
        summary = _attempt_summary(it)
        row = by_chain.get(chain)
        if row is None:
            row = {
                **it,
                "id": chain,
                "chain_id": chain,
                "attempt": summary["attempt"],
                "attempts": [summary],
                "previous_error": None,
            }
            by_chain[chain] = row
            rows.append(row)
            continue
        row["attempts"].append(summary)
        row["attempt"] = max(int(row.get("attempt") or 1), summary["attempt"])
        # 第一次遇到「更旧的那次尝试」就是上一次失败：它的 error 正是作者在
        # 「正在进行第 N 次重试」时要看的原因。
        if row["previous_error"] is None and len(row["attempts"]) == 2:
            row["previous_error"] = summary.get("error")

    filtered = []
    for row in rows:
        # 更旧的尝试是倒着收集的，展示要按时间正序
        row["attempts"].reverse()
        if node and row.get("node") != node:
            continue
        if project_id and row.get("project_id") != project_id:
            continue
        # 过滤按**最新一次**的状态（也就是行上显示的那个），不是「任一次命中」：
        # 否则筛「输出被截断」会把已经重试成功的链也筛出来。
        if status and row.get("status") != status:
            continue
        task_name = row.get("task_name") or NODE_DEFAULT_TASK_NAMES.get(
            str(row.get("node") or "").lower(), row.get("node") or "未知任务"
        )
        if row.get("task_name") != task_name:
            row = {**row, "task_name": task_name}
        filtered.append(row)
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
    # 进行中的调用也清掉：作者点「清理」就是想要空面板；这些请求完成时会作为
    # 一条新记录重新出现——那本来就是清理之后发生的事。
    _llm_pending.clear()
    _llm_pending_started.clear()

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
