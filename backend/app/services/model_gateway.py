from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import uuid
from collections.abc import Callable
from typing import Any
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import begin_llm_call, log_llm_interaction
from app.core.model_config import (
    endpoint_label,
    http_error_hint,
    model_config_manager,
    normalize_api_key,
)
from app.core.schema_repair import align_dict_to_schema

#: 本机地址不该走环境变量里的代理。
#: `httpx.AsyncClient` 默认 `trust_env=True`，会读 `HTTP_PROXY` / `ALL_PROXY`；
#: 于是「本地模型」（LM Studio / Ollama / vLLM，base_url 是 127.0.0.1）的请求
#: 会被转发到代理，代理再回头连本机时拿到的是 502 而不是连接成功——作者看到的
#: 是一句毫无线索的「Local model HTTP 502」。环回地址从定义上就不需要代理。
_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}

logger = logging.getLogger(__name__)

#: 不接受 `response_format={"type":"json_object"}` 的端点已经撞过的名单。
#:
#: OpenAI 的 `json_object` 只是「保证是 JSON」的软约束，但本机这台服务（实测
#: 报错 `'response_format.type' must be 'json_schema' or 'text'`）只认 `text`
#: 与 `json_schema`，传 `json_object` 直接 400 —— 整次调用随之失败，作者看到的
#: 是「本地模型端点 HTTP 400」。撞到一次就记住这个端点，后续直接不带该字段：
#: 提示词本来就要求输出 JSON，网关还有 `salvage_json` 兜截断，不值得每次先用
#: 一次 400 去试探。
_JSON_MODE_REJECTED: set[str] = set()

#: 标准 OpenAI Chat Completions 协议允许下发到底层 HTTP 载荷的参数白名单。
#: 过滤掉调用栈中意外泄露的 kwargs（如 json_mode=True、内部 session 或 user_id），防止严格网关返回 400。
ALLOWED_OPENAI_PAYLOAD_KEYS: set[str] = {
    "model",
    "messages",
    "temperature",
    "max_tokens",
    "max_completion_tokens",
    "stream",
    "top_p",
    "frequency_penalty",
    "presence_penalty",
    "stop",
    "seed",
    "chat_template_kwargs",
    "response_format",
    "tools",
    "tool_choice",
    "enable_thinking",
    "reasoning_effort",
    "thinking_budget",
    "structured_outputs",
    "guided_grammar",
}


def _rejects_json_mode(res: httpx.Response) -> bool:
    """这条 400/422 是在抱怨 `response_format`，而不是内容或鉴权。"""
    if res.status_code not in (400, 422):
        return False
    return "response_format" in (res.text or "")


def _is_reasoning_model(model_name: str) -> bool:
    """判断是否为带有思考链 (Thinking/Reasoning) 的推理模型（如 DeepSeek-R1, QwQ, Inkling 等）。"""
    name = (model_name or "").lower()
    return any(kw in name for kw in ("r1", "think", "reason", "qwq", "inkling"))


THINKING_CONVERGENCE_DIRECTIVE = """
【思考与推演收敛硬约束（Thinking Directive）】
1. 深度要点推演：思考过程紧扣核心因果推演、逻辑闭环与冲突设计，采用要点列举式展开（根据任务复杂度充分思考，篇幅精炼短小，上限控制在 2000~3500 字以内，推演清晰即定案收敛，严禁无意义的自我怀疑与车轱辘话）。
2. 严禁提前起草 JSON：严禁在思考过程中提前编写完整 JSON 草稿或伪代码，严禁大段逐条复述输入资料；想清核心决策后必须立即结束思考（输出 </think>），直接全力输出最终规范 JSON。
""".strip()


def _is_loopback(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host in _LOOPBACK_HOSTS or host.endswith(".localhost")


class GatewayResponse(BaseModel):
    content: str
    parsed_json: Any | None = None
    #: `parsed_json` 不是 `json.loads(content)` 的直出，而是修补/裁剪出来的：
    #: 模型交上来的原文不合法，网关救回了能用的部分。调用方据此说明「这批只
    #: 读到 N 条」，别让「模型只想了 1 个方案」和「模型想了 3 个、坏了 2 个」
    #: 在界面上长得一样。
    json_repaired: bool = False
    finish_reason: str | None = None
    node: str
    provider: str
    model: str
    latency_ms: int
    input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    content_tokens: int = 0
    fallback: bool = False
    error: str | None = None
    usage_record_id: int | None = None

    @property
    def model_used(self) -> str:
        return self.model



def _clean_json_markdown(text_content: str) -> str:
    """Extracts JSON substring if wrapped in markdown code fence, reasoning tags, or preambles."""
    if not text_content:
        return ""
    stripped = text_content.strip()
    # 1. 过滤思考模型特有的 <think>...</think> 推理标签
    stripped = re.sub(r"<think>[\s\S]*?</think>", "", stripped).strip()
    # 2. 若存在未闭合的 <think>，但后面出现有效 JSON 开始符 { 或 [，清除到首个开始符之前
    if "<think>" in stripped:
        idx_json = min((i for i in (stripped.find("{"), stripped.find("[")) if i >= 0), default=-1)
        if idx_json >= 0:
            stripped = stripped[idx_json:].strip()
        else:
            stripped = re.sub(r"<think>[\s\S]*$", "", stripped).strip()

    # 3. 匹配 markdown code fence (```json ... ```)，支持末尾三反引号缺失截断的情形
    match = re.search(r"```(?:json)?\s*([\s\S]*?)(?:```|$)", stripped)
    if match and match.group(1).strip():
        stripped = match.group(1).strip()

    # 4. 如果前后夹带解释性说明文字，尝试从第一个 { 或 [ 截取到最后一个 } 或 ]
    if stripped and not stripped.startswith(("{", "[")):
        starts = [i for i in (stripped.find("{"), stripped.find("[")) if i >= 0]
        ends = [i for i in (stripped.rfind("}"), stripped.rfind("]")) if i >= 0]
        if starts and ends and max(ends) > min(starts):
            stripped = stripped[min(starts) : max(ends) + 1].strip()
    return stripped


def _unclosed_containers(text: str) -> list[str]:
    """`text` 末尾还欠哪些收尾括号（按打开顺序）。字符串里的括号不算。"""
    stack: list[str] = []
    in_string = False
    escaped = False
    for char in text:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            stack.append("}")
        elif char == "[":
            stack.append("]")
        elif char in "}]" and stack and stack[-1] == char:
            stack.pop()
    return stack


def _ends_value(out: list[str]) -> bool:
    """`out` 末尾是不是一个**已经写完的值**（用来判断数组里漏了逗号）。"""
    tail = "".join(out).rstrip()
    if not tail:
        return False
    if tail[-1] in '}]"0123456789':
        return True
    return bool(re.search(r"(?:true|false|null)$", tail))


def _repair_json_structure(text: str) -> tuple[str, bool]:
    """修掉结构级的错：多余/错配的闭合符、数组元素之间漏掉的逗号。

    只增删 `{ } [ ] ,` 这几个符号，**一个键一个值都不动**；修完仍要过
    `json.loads`，过不了就当没修。这不是「猜测模型想说什么」，是「把括号
    摆回合法位置」。

    为什么需要：端点不接受 `response_format` 时（见 `_JSON_MODE_REJECTED`），
    模型是在无语法约束下自由写的，会把 `{"options": [...]}` 的外层对象在**每
    个非末项**后面都闭合一次：

        {"options": [{...}},{...}},{...}]}
                        ↑ 多出来    ↑ 多出来

    `json.loads` 在第一个多余 `}` 就报错，而后面两套其实写得完整。原来的
    `salvage_json` 只会**往回切前缀**，切点只要落在坏字符之后必然失败，于是
    一路退回第一套，3 条退化 1 条。
    """
    out: list[str] = []
    stack: list[str] = []
    in_string = False
    escaped = False
    changed = False

    for char in text:
        if in_string:
            out.append(char)
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
            out.append(char)
            continue
        if char in "}]":
            if stack and stack[-1] == char:
                stack.pop()
                out.append(char)
            else:
                # 栈顶是另一种容器（或栈已空）：这个闭合符在语法上无处可闭，
                # 留着只会让整段解析失败，删掉它不会丢任何内容。
                changed = True
            continue
        if char in "{[":
            if stack and stack[-1] == "]" and _ends_value(out):
                # 数组里两个元素挨在一起：`[{...}{...}]` → `[{...},{...}]`
                out.append(",")
                changed = True
            stack.append("}" if char == "{" else "]")
            out.append(char)
            continue
        out.append(char)

    return "".join(out), changed


def salvage_json(text_content: str) -> Any | None:
    """从被截断/结构损坏的输出里救回**已经写完整**的部分；救不回来返回 None。

    本地模型在长提示下常在对象中途停下，末尾留一个半截成员：

        {"options": [{"title": "甲"}, {"title": "乙"}, "to_valu

    `json.loads` 对整段只给一句 `JSONDecodeError`，调用方无从知道前两条
    其实完好——“失败”于是变成“一条都没有”。这里分两步、都由确定的结构
    规则驱动：

    1. `_repair_json_structure`：多余的闭合符、数组里漏的逗号，摆回去之后
       整段就能解析（模型把外层对象在每个非末项后面都闭合一次时走这条）；
    2. 仍然不行，才往回切：从尾部找最后一个闭合容器，补齐还欠的 `}` `]`，
       能解析就是一个合法前缀，半截的那个成员被丢掉。

    两步都**不猜内容**：只增删括号和逗号，键值一个不动。

    只用于**允许接受部分结果**的调用方（例如 3 个选项里救回 1 个），
    救回来的内容宁可少也不好伪造。
    """
    text = _clean_json_markdown(text_content or "").strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except (json.JSONDecodeError, TypeError, RecursionError):
        pass

    # 先修结构：多余闭合符、漏逗号这类错误在**中间**，往回切前缀够不到。
    repaired, structure_changed = _repair_json_structure(text)
    if structure_changed:
        try:
            return json.loads(repaired)
        except (json.JSONDecodeError, TypeError, RecursionError):
            text = repaired

    # 顶层必须是数组或对象；前面若混了解释文字，从第一个 { 或 [ 起算。
    starts = [index for index in (text.find("{"), text.find("[")) if index >= 0]
    if not starts:
        return None
    text = text[min(starts) :]

    # 截断点是**顶层**数组的最后一个已闭合成员（后面只剩垃圾）：能救回的
    # 就是那个数组本身。若继续往里补 `]`/`}`，会把 `[{...}, {...}]` 的第一层
    # 成员误读成「两条选项」——它们只是同一个选项的字段而已。
    top = text[0]
    closer = "]" if top == "[" else "}"
    depth = 0
    in_string = False
    escaped = False
    last_top_close = -1
    for index, char in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char in "[{":
            depth += 1
        elif char in "}]":
            depth -= 1
            if depth == 1 and char == closer:
                last_top_close = index
            elif depth == 0:
                last_top_close = -1  # 顶层已闭合，后面都是杂质
    if last_top_close > 0:
        try:
            return json.loads(text[: last_top_close + 1] + closer)
        except (json.JSONDecodeError, TypeError, RecursionError):
            pass

    # 截断点只可能落在最后一个**闭合的容器**之后：数组里多出来的 `"键": 值`
    # 不是成员（原样补全解析出来会是一个字符串），候选前缀以 `}` 或 `]` 收尾。
    for cut in range(len(text) - 1, 0, -1):
        if text[cut] not in "}]":
            continue
        prefix = text[: cut + 1]
        pending = _unclosed_containers(prefix)
        if len(pending) > 16:
            continue
        candidate = prefix + "".join(reversed(pending))
        try:
            return json.loads(candidate)
        except (json.JSONDecodeError, TypeError, RecursionError):
            continue
    return None


async def _record_usage(
    session: AsyncSession | None,
    *,
    user_id: str | None,
    project_id: str | None,
    node: str,
    model: str,
    provider: str,
    request_id: str,
    prompt_template: str,
    prompt_version: str,
    input_tokens: int,
    output_tokens: int,
    latency_ms: int,
    schema_ok: bool,
    idempotency_key: str | None = None,
    render_job_id: str | None = None,
    round_no: int | None = None,
) -> int | None:
    if not session or not user_id:
        return None
    try:
        result = await session.execute(
            text(
                """
                INSERT INTO usage_records
                    (user_id, project_id, node, model, provider, request_id,
                     prompt_template, prompt_version, input_tokens, output_tokens,
                     cost_micros, latency_ms, schema_ok, idempotency_key, render_job_id,
                     round_no, attempt)
                VALUES
                    (:uid, :pid, :node, :model, :provider, :request,
                     :template, :version, :input, :output, 0, :latency, :schema_ok,
                     :key, :job, :round_no, 1)
                ON CONFLICT (idempotency_key) WHERE idempotency_key IS NOT NULL DO NOTHING
                RETURNING id
                """
            ),
            {
                "uid": user_id,
                "pid": project_id,
                "node": node,
                "model": model,
                "provider": provider,
                "request": request_id,
                "template": prompt_template,
                "version": prompt_version,
                "input": input_tokens,
                "output": output_tokens,
                "latency": latency_ms,
                "schema_ok": schema_ok,
                "key": idempotency_key,
                "job": render_job_id,
                "round_no": round_no,
            },
        )
        row = result.first()
        return int(row[0]) if row else None
    except Exception:  # noqa: BLE001 - usage bookkeeping must not fail the call
        # Appending usage record should never crash the main operation
        return None


class ModelGateway:
    """Gateway for all LLM calls supporting local models (Ollama/vLLM), OpenAI-compatible, and fake fallback."""

    async def invoke(
        self,
        *,
        node: str,
        messages: list[dict[str, str]],
        project_id: str | None = None,
        chapter_id: str | None = None,
        beat_id: str | None = None,
        user_id: str | None = None,
        session: AsyncSession | None = None,
        prompt_template: str = "generic",
        prompt_version: str = "v1",
        response_format: str | dict[str, Any] | None = None,  # "json_object" | None
        temperature: float | None = None,
        max_tokens: int | None = None,
        fallback_fn: Callable[[], Any] | None = None,
        idempotency_key: str | None = None,
        render_job_id: str | None = None,
        round_no: int | None = None,
        json_repair: bool = False,
        task_name: str | None = None,
        no_think: bool = False,
        max_retries: int = 3,
        schema_validator: Callable[[Any], Any] | type[BaseModel] | None = None,
        **kwargs: Any,
    ) -> GatewayResponse:
        config = model_config_manager.get_config()
        model_name = model_config_manager.get_model_for_node(node)
        request_id = str(uuid.uuid4())

        # 调用方有的传 "json_object"、有的传 OpenAI 形状的 {"type": "json_object"}。
        # 不统一的话，dict 与字符串比较恒为 False：既不会发出约束，也不会走 JSON
        # 解析分支，模型包一层 ```json 就整段解析失败。
        if isinstance(response_format, dict):
            response_format = str(response_format.get("type") or "") or None

        # 1. Fake provider path
        if config.provider == "fake":
            start_time = time.perf_counter()
            content = ""
            parsed = None
            if fallback_fn:
                res = fallback_fn()
                if isinstance(res, str):
                    content = res
                elif isinstance(res, (dict, list)):
                    parsed = res
                    content = json.dumps(res, ensure_ascii=False)
                else:
                    content = str(res)
            latency_ms = int((time.perf_counter() - start_time) * 1000)
            tokens_approx = len(content)

            # A fake call with no fallback produces nothing. Logging that as
            # SUCCESS with an empty body is what made the log viewer look
            # broken ("输入输出为空" with no explanation), so flag it instead.
            fake_status = "SUCCESS"
            fake_error = None
            if not content and parsed is None:
                fake_status = "EMPTY"
                fake_error = (
                    f"provider=fake and node {node!r} passed no fallback_fn; "
                    "the call returned empty output. Pass fallback_fn or switch "
                    "to a real provider."
                )

            fake_params = {
                "temperature": temperature if temperature is not None else config.temperature,
                "max_tokens": max_tokens if max_tokens is not None else config.max_tokens,
                "response_format": response_format or "none",
                "enable_thinking": False,
            }

            log_llm_interaction(
                node=node,
                task_name=task_name,
                provider="fake",
                model=f"fake-{node}-v1",
                base_url=config.base_url,
                project_id=project_id,
                chapter_id=chapter_id,
                beat_id=beat_id,
                round_no=round_no,
                messages=messages,
                parameters=fake_params,
                raw_content=content,
                parsed_json=parsed,
                latency_ms=latency_ms,
                input_tokens=sum(len(m.get("content", "")) for m in messages),
                output_tokens=tokens_approx,
                status=fake_status,
                error=fake_error,
            )

            usage_id = await _record_usage(
                session,
                user_id=user_id,
                project_id=project_id,
                node=node,
                model=f"fake-{node}-v1",
                provider="fake",
                request_id=request_id,
                prompt_template=prompt_template,
                prompt_version=prompt_version,
                input_tokens=sum(len(m.get("content", "")) for m in messages),
                output_tokens=tokens_approx,
                latency_ms=latency_ms,
                schema_ok=fake_status == "SUCCESS",
                idempotency_key=idempotency_key,
                render_job_id=render_job_id,
                round_no=round_no,
            )

            return GatewayResponse(
                content=content,
                parsed_json=parsed,
                node=node,
                provider="fake",
                model=f"fake-{node}-v1",
                latency_ms=latency_ms,
                input_tokens=sum(len(m.get("content", "")) for m in messages),
                output_tokens=tokens_approx,
                fallback=False,
                usage_record_id=usage_id,
            )

        # 2. Local / OpenAI-compatible API path
        target_url = f"{config.base_url.rstrip('/')}/chat/completions"
        headers = {
            "Content-Type": "application/json",
        }
        api_key = normalize_api_key(config.api_key)
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        is_reasoning = _is_reasoning_model(model_name)
        outbound_messages = messages
        if is_reasoning and not no_think and messages:
            has_directive = any(
                "Thinking Directive" in str(m.get("content", ""))
                or "思考收敛硬约束" in str(m.get("content", ""))
                or "思考与推演收敛硬约束" in str(m.get("content", ""))
                for m in messages
            )
            if not has_directive:
                outbound_messages = []
                system_injected = False
                for m in messages:
                    if m.get("role") == "system" and not system_injected:
                        outbound_messages.append({
                            **m,
                            "content": f"{m.get('content', '')}\n\n{THINKING_CONVERGENCE_DIRECTIVE}",
                        })
                        system_injected = True
                    else:
                        outbound_messages.append(m)
                if not system_injected:
                    outbound_messages.insert(0, {
                        "role": "system",
                        "content": THINKING_CONVERGENCE_DIRECTIVE,
                    })

        payload: dict[str, Any] = {
            "model": model_name,
            "messages": outbound_messages,
            "temperature": temperature if temperature is not None else config.temperature,
            "max_tokens": max_tokens if max_tokens is not None else config.max_tokens,
            "stream": False,
        }
        if no_think:
            payload["chat_template_kwargs"] = {"enable_thinking": False}
            payload["enable_thinking"] = False
            payload["thinking_budget"] = 0
        elif is_reasoning:
            # 针对思考模型开启思考时，显式在 HTTP Payload 中注入 enable_thinking: True
            payload["enable_thinking"] = True
        if kwargs:
            for k, v in kwargs.items():
                if k in ALLOWED_OPENAI_PAYLOAD_KEYS and k not in payload and v is not None:
                    payload[k] = v
        wants_json = response_format == "json_object"
        # 关键机制：对于带有 Thinking/Reasoning 机制的思考模型（如 Inkling, DeepSeek-R1, QwQ 等），
        # 下发 response_format 会激活推理引擎底层的 BNF Grammar 语法遮罩，强制第 1 个 token 必须是 '{'，
        # 从而强行剥夺/截断模型的 <think> 思考链，导致模型在未经思考的情况下发生幻觉崩溃或胡言乱语。
        # 提示词已明确要求 JSON，且网关具备 _clean_json_markdown 与 schema_validator
        # 后验校验自愈能力，思考模型不注入底层语法锁，以完整保留模型的 Thinking 深度思考能力。
        if target_url not in _JSON_MODE_REJECTED and not is_reasoning:
            if schema_validator and hasattr(schema_validator, "model_json_schema"):
                s_name = getattr(schema_validator, "__name__", "StructuredOutput")
                payload["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {
                        "name": s_name,
                        "strict": True,
                        "schema": schema_validator.model_json_schema(),
                    },
                }
            elif wants_json:
                payload["response_format"] = {"type": "json_object"}

        # 构建供日志记录的参数明细：清晰区隔「真实下发的 HTTP Payload」与「网关运行时诊断」
        http_payload_params = {k: v for k, v in payload.items() if k != "messages"}
        diagnostics = {
            "is_reasoning_model": is_reasoning,
            "thinking_mode": (
                "disabled_via_no_think"
                if no_think
                else ("enabled_model_default" if is_reasoning else "not_applicable")
            ),
            "grammar_mask": (
                "skipped_to_preserve_thinking"
                if is_reasoning and not no_think
                else ("applied" if "response_format" in payload else "none")
            ),
        }
        logged_params: dict[str, Any] = {
            "http_payload": http_payload_params,
            "diagnostics": diagnostics,
            # 供文本单行日志与历史断言兼容读取
            "temperature": payload.get("temperature"),
            "max_tokens": payload.get("max_tokens"),
            "response_format": payload.get("response_format") or "none",
            "enable_thinking": payload.get("enable_thinking"),
            "is_reasoning_model": is_reasoning,
        }

        start_time = time.perf_counter()
        # 请求一发出就要在日志里看得见：本地模型一次调用常常几十秒，等回应回来
        # 才落盘的话，面板上这几十秒是彻底空白的，只能被当成「后端卡死」。
        log_entry_id = begin_llm_call(
            node=node,
            task_name=task_name,
            provider=config.provider,
            model=model_name,
            base_url=config.base_url,
            project_id=project_id,
            chapter_id=chapter_id,
            beat_id=beat_id,
            round_no=round_no,
            messages=outbound_messages,
            parameters=logged_params,
        )

        total_attempts = 1 + max(0, max_retries)
        last_exception: Exception | None = None
        last_content = ""

        for attempt in range(total_attempts):
            try:
                # 环回地址绕过环境代理：本地模型跑在同一台机器上，走代理只会得到 502。
                async with httpx.AsyncClient(
                    timeout=config.timeout, trust_env=not _is_loopback(target_url)
                ) as client:
                    res = await client.post(target_url, headers=headers, json=payload)
                    if _rejects_json_mode(res) and "response_format" in payload:
                        current_fmt = payload["response_format"]
                        # 如果不接受 json_schema，尝试降级为 json_object
                        if isinstance(current_fmt, dict) and current_fmt.get("type") == "json_schema":
                            payload["response_format"] = {"type": "json_object"}
                            res = await client.post(target_url, headers=headers, json=payload)
                        if _rejects_json_mode(res) and "response_format" in payload:
                            payload.pop("response_format", None)
                            _JSON_MODE_REJECTED.add(target_url)
                            logger.warning(
                                "%s 不接受结构化 response_format，已去掉该字段重发，"
                                "并记住这个端点（后续调用直接不带）",
                                endpoint_label(config.base_url, config.provider),
                            )
                            res = await client.post(target_url, headers=headers, json=payload)
                    latency_ms = int((time.perf_counter() - start_time) * 1000)

                    if res.status_code != 200:
                        # 「Local model HTTP 401」会把远程端点的鉴权失败说成本地问题，
                        # 作者会被指引去启动一个和他无关的本地服务。
                        raise RuntimeError(
                            f"{endpoint_label(config.base_url, config.provider)} "
                            f"HTTP {res.status_code}"
                            f"{http_error_hint(res.status_code)}：{res.text[:400]}"
                        )

                    try:
                        data = res.json()
                    except Exception as json_err:
                        raise RuntimeError(
                            f"HTTP 响应非合法 JSON：{json_err}：{res.text[:200]}"
                        ) from json_err

                    choice = (data.get("choices") or [{}])[0]
                    content = (choice.get("message") or {}).get("content") or ""
                    finish_reason_raw = (
                        choice.get("finish_reason")
                        or data.get("done_reason")
                        or choice.get("done_reason")
                        or data.get("finish_reason")
                    )
                    finish_reason = (
                        str(finish_reason_raw).lower().strip()
                        if finish_reason_raw is not None
                        else None
                    )
                    last_content = content
                    usage = data.get("usage") or {}
                    input_tokens = int(
                        usage.get("prompt_tokens")
                        or sum(len(m.get("content", "")) for m in messages)
                    )
                    output_tokens = int(usage.get("completion_tokens") or len(content))

                    # 提取 reasoning_tokens 与 content_tokens
                    completion_details = usage.get("completion_tokens_details") or {}
                    reasoning_tokens_raw = completion_details.get("reasoning_tokens")
                    if reasoning_tokens_raw is not None:
                        reasoning_tokens = int(reasoning_tokens_raw)
                    else:
                        msg_choice = choice.get("message") or {}
                        reasoning_text = msg_choice.get("reasoning_content") or ""
                        reasoning_tokens = len(reasoning_text) if reasoning_text else 0
                    content_tokens = max(0, output_tokens - reasoning_tokens)

                    # 1. 检测是否被最大长度限制截断 (finish_reason 为 length 或 max_tokens)
                    is_length_truncated = finish_reason in ("length", "max_tokens")
                    if is_length_truncated:
                        trunc_err = RuntimeError(
                            f"LLM 输出被最大长度截断 (finish_reason={finish_reason}, output_tokens={output_tokens})"
                        )
                        if attempt < max_retries:
                            logger.warning(
                                "[ModelGateway] %s 输出被截断 (finish_reason=%s, output_tokens=%d, 第 %d 次，最多重试 %d 次)。正在自动重试...",
                                node,
                                finish_reason,
                                output_tokens,
                                attempt + 1,
                                max_retries,
                            )
                            await asyncio.sleep(0.5)
                            continue
                        # 所有重试均耗尽且仍被截断：若未显式开启 json_repair，严禁当作成功返回
                        if not json_repair:
                            raise trunc_err

                    # 2. 检测空内容
                    if not content.strip():
                        empty_err = RuntimeError(
                            f"LLM 响应内容为空 (finish_reason={finish_reason})"
                        )
                        if attempt < max_retries:
                            logger.warning(
                                "[ModelGateway] %s 响应内容为空 (第 %d 次，最多重试 %d 次)。正在自动重试...",
                                node,
                                attempt + 1,
                                max_retries,
                            )
                            await asyncio.sleep(0.5)
                            continue
                        raise empty_err

                    parsed = None
                    schema_ok = True
                    json_repaired = False

                    is_json_expected = (
                        response_format == "json_object"
                        or wants_json
                        or "```json" in content
                        or schema_validator is not None
                    )

                    if is_json_expected:
                        parse_err: Exception | None = None
                        try:
                            clean_text = _clean_json_markdown(content)
                            parsed = json.loads(clean_text)
                        except Exception as err:
                            parse_err = err
                            # 关键规则：只有明确开启 json_repair 且在未截断或重试耗尽时，才允许打捞残缺结构；
                            # 在重试次数未耗尽 (attempt < max_retries) 时，绝不静默打捞并冒充成功，必须触发重试！
                            if json_repair and (attempt >= max_retries or not is_length_truncated):
                                parsed = salvage_json(content)
                                if parsed is not None:
                                    json_repaired = True
                                else:
                                    schema_ok = False
                            else:
                                schema_ok = False

                        # 强化结构校验：当要求 json_object 时，必须是字典 (dict)。
                        # 若模型返回了数组 (如 [1]) 或基元标量，视为未满足 JSON Object 协议，触发重试。
                        is_json_object_expected = (
                            isinstance(response_format, dict)
                            and response_format.get("type") == "json_object"
                        ) or response_format == "json_object"

                        if is_json_object_expected and parsed is not None and not isinstance(parsed, dict):
                            parse_err = ValueError(
                                f"Expected JSON object (dict) for response_format='json_object', but received {type(parsed).__name__}: {content[:100]!r}"
                            )
                            parsed = None
                            schema_ok = False

                        # 若提供了额外的 Schema 校验器（如 Pydantic 类或校验函数）
                        if parsed is not None and schema_validator is not None:
                            try:
                                if isinstance(schema_validator, type) and issubclass(
                                    schema_validator, BaseModel
                                ):
                                    try:
                                        parsed = schema_validator.model_validate(parsed)
                                    except Exception as first_val_err:
                                        # 针对模型输出键名漂移（如 _reflect 代替 must_reflect），
                                        # 基于目标 Schema 进行拓扑与相似度自动对比自愈，无需硬编码别名
                                        repaired_parsed, changes = align_dict_to_schema(
                                            parsed, schema_validator
                                        )
                                        if changes:
                                            logger.info(
                                                "[ModelGateway] %s 对比 Schema 自动对齐修复了 %d 处字段键名漂移: %s",
                                                node,
                                                len(changes),
                                                ", ".join(changes),
                                            )
                                            parsed = schema_validator.model_validate(repaired_parsed)
                                            json_repaired = True
                                        else:
                                            raise first_val_err
                                elif callable(schema_validator):
                                    parsed = schema_validator(parsed)
                            except Exception as val_err:
                                parsed = None
                                schema_ok = False
                                parse_err = val_err

                        # 数据解析与修复均失败
                        if parsed is None:
                            err_to_raise = parse_err or json.JSONDecodeError(
                                "Expecting value", content, 0
                            )
                            if attempt < max_retries:
                                logger.warning(
                                    "[ModelGateway] %s 数据解析和修复出错 (第 %d 次，最多重试 %d 次): %s。正文前150字: %r。正在自动重试...",
                                    node,
                                    attempt + 1,
                                    max_retries,
                                    err_to_raise,
                                    content[:150],
                                )
                                await asyncio.sleep(0.5)
                                continue
                            else:
                                raise err_to_raise

                    # 解析成功（或纯文本无需结构化解析）
                    parsed_to_return = (
                        parsed.model_dump(mode="json")
                        if isinstance(parsed, BaseModel)
                        else parsed
                    )

                    log_llm_interaction(
                        node=node,
                        task_name=task_name,
                        provider=config.provider,
                        model=model_name,
                        base_url=config.base_url,
                        project_id=project_id,
                        chapter_id=chapter_id,
                        beat_id=beat_id,
                        round_no=round_no,
                        messages=messages,
                        parameters=logged_params,
                        raw_content=content,
                        parsed_json=parsed_to_return,
                        finish_reason=finish_reason,
                        latency_ms=latency_ms,
                        input_tokens=input_tokens,
                        output_tokens=output_tokens,
                        reasoning_tokens=reasoning_tokens,
                        content_tokens=content_tokens,
                        status="SUCCESS" if not is_length_truncated else "TRUNCATED",
                        entry_id=log_entry_id,
                    )

                    usage_id = await _record_usage(
                        session,
                        user_id=user_id,
                        project_id=project_id,
                        node=node,
                        model=model_name,
                        provider=config.provider,
                        request_id=request_id,
                        prompt_template=prompt_template,
                        prompt_version=prompt_version,
                        input_tokens=input_tokens,
                        output_tokens=output_tokens,
                        latency_ms=latency_ms,
                        schema_ok=schema_ok,
                        idempotency_key=idempotency_key,
                        render_job_id=render_job_id,
                        round_no=round_no,
                    )

                    return GatewayResponse(
                        content=content,
                        parsed_json=parsed_to_return,
                        json_repaired=json_repaired,
                        finish_reason=finish_reason,
                        node=node,
                        provider=config.provider,
                        model=model_name,
                        latency_ms=latency_ms,
                        input_tokens=input_tokens,
                        output_tokens=output_tokens,
                        reasoning_tokens=reasoning_tokens,
                        content_tokens=content_tokens,
                        fallback=False,
                        usage_record_id=usage_id,
                    )

            except Exception as exc:
                last_exception = exc
                # 只有与 response_format 无关的 HTTP 400（例如传参非法）不重试，直接抛出
                if (
                    isinstance(exc, RuntimeError)
                    and "HTTP 400" in str(exc)
                    and "response_format" not in str(exc)
                ):
                    raise
                if attempt < max_retries:
                    logger.warning(
                        "[ModelGateway] %s 请求或解析异常 (第 %d 次，最多重试 %d 次): %s。正在自动重试...",
                        node,
                        attempt + 1,
                        max_retries,
                        exc,
                    )
                    await asyncio.sleep(0.5)
                    continue
                break

        # 所有重试均耗尽后的兜底处理
        latency_ms = int((time.perf_counter() - start_time) * 1000)
        exc = last_exception or RuntimeError(
            f"ModelGateway failed on {node} after {max_retries} retries"
        )
        err_msg = f"{type(exc).__name__}: {exc!s}"

        if (config.fallback_to_fake or fallback_fn) and fallback_fn:
            fallback_res = fallback_fn()
            fb_content = ""
            fb_parsed = None
            if isinstance(fallback_res, str):
                fb_content = fallback_res
            elif isinstance(fallback_res, (dict, list)):
                fb_parsed = fallback_res
                fb_content = json.dumps(fallback_res, ensure_ascii=False)
            else:
                fb_content = str(fallback_res)

            log_llm_interaction(
                node=node,
                task_name=task_name,
                provider=f"{config.provider}_fallback",
                model=model_name,
                base_url=config.base_url,
                project_id=project_id,
                chapter_id=chapter_id,
                beat_id=beat_id,
                round_no=round_no,
                messages=outbound_messages,
                parameters=logged_params,
                raw_content=fb_content or last_content,
                parsed_json=fb_parsed,
                latency_ms=latency_ms,
                input_tokens=sum(len(m.get("content", "")) for m in messages),
                output_tokens=len(fb_content),
                status="FALLBACK",
                error=err_msg,
                entry_id=log_entry_id,
            )

            usage_id = await _record_usage(
                session,
                user_id=user_id,
                project_id=project_id,
                node=node,
                model=f"{model_name}(fallback)",
                provider=config.provider,
                request_id=request_id,
                prompt_template=prompt_template,
                prompt_version=prompt_version,
                input_tokens=sum(len(m.get("content", "")) for m in messages),
                output_tokens=len(fb_content),
                latency_ms=latency_ms,
                # The model failed; the text is a deterministic stand-in, so
                # a cost report must not count this row as a clean call.
                schema_ok=False,
                idempotency_key=idempotency_key,
                render_job_id=render_job_id,
                round_no=round_no,
            )

            return GatewayResponse(
                content=fb_content,
                parsed_json=fb_parsed,
                node=node,
                provider=config.provider,
                model=model_name,
                latency_ms=latency_ms,
                input_tokens=sum(len(m.get("content", "")) for m in messages),
                output_tokens=len(fb_content),
                fallback=True,
                error=err_msg,
                usage_record_id=usage_id,
            )

        # Re-raise if no fallback configured
        log_llm_interaction(
            node=node,
            task_name=task_name,
            provider=config.provider,
            model=model_name,
            base_url=config.base_url,
            project_id=project_id,
            chapter_id=chapter_id,
            beat_id=beat_id,
            round_no=round_no,
            messages=outbound_messages,
            parameters=logged_params,
            raw_content=last_content,
            latency_ms=latency_ms,
            status="ERROR",
            error=err_msg,
            entry_id=log_entry_id,
        )
        # A failed call still burned prompt tokens and latency. Record it
        # with schema_ok=False and zero output so failure rate and wasted
        # prompt cost are visible, instead of the call disappearing.
        await _record_usage(
            session,
            user_id=user_id,
            project_id=project_id,
            node=node,
            model=model_name,
            provider=config.provider,
            request_id=request_id,
            prompt_template=prompt_template,
            prompt_version=prompt_version,
            input_tokens=sum(len(m.get("content", "")) for m in messages),
            output_tokens=0,
            latency_ms=latency_ms,
            schema_ok=False,
            render_job_id=render_job_id,
            round_no=round_no,
        )
        raise exc

    async def chat_completion(
        self,
        *,
        node: str = "director",
        messages: list[dict[str, str]],
        temperature: float | None = None,
        max_tokens: int | None = None,
        response_format: dict[str, str] | str | None = None,
        fallback_fn: Callable[[], Any] | None = None,
        json_repair: bool = False,
        max_retries: int = 3,
        schema_validator: Callable[[Any], Any] | type[BaseModel] | None = None,
        **kwargs: Any,
    ) -> GatewayResponse:
        fmt = None
        if isinstance(response_format, dict):
            fmt = response_format.get("type")
        elif isinstance(response_format, str):
            fmt = response_format
        return await self.invoke(
            node=node,
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            response_format=fmt,
            fallback_fn=fallback_fn,
            json_repair=json_repair,
            max_retries=max_retries,
            schema_validator=schema_validator,
            **kwargs,
        )


model_gateway = ModelGateway()

