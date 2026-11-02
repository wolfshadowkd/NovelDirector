from __future__ import annotations

import json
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

from app.core.logging import log_llm_interaction
from app.core.model_config import (
    endpoint_label,
    http_error_hint,
    model_config_manager,
    normalize_api_key,
)

#: 本机地址不该走环境变量里的代理。
#: `httpx.AsyncClient` 默认 `trust_env=True`，会读 `HTTP_PROXY` / `ALL_PROXY`；
#: 于是「本地模型」（LM Studio / Ollama / vLLM，base_url 是 127.0.0.1）的请求
#: 会被转发到代理，代理再回头连本机时拿到的是 502 而不是连接成功——作者看到的
#: 是一句毫无线索的「Local model HTTP 502」。环回地址从定义上就不需要代理。
_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}


def _is_loopback(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host in _LOOPBACK_HOSTS or host.endswith(".localhost")


class GatewayResponse(BaseModel):
    content: str
    parsed_json: Any | None = None
    node: str
    provider: str
    model: str
    latency_ms: int
    input_tokens: int = 0
    output_tokens: int = 0
    fallback: bool = False
    error: str | None = None
    usage_record_id: int | None = None

    @property
    def model_used(self) -> str:
        return self.model



def _clean_json_markdown(text_content: str) -> str:
    """Extracts JSON substring if wrapped in markdown code fence."""
    stripped = text_content.strip()
    match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", stripped)
    if match:
        return match.group(1).strip()
    return stripped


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
        response_format: str | None = None,  # "json_object" | None
        temperature: float | None = None,
        max_tokens: int | None = None,
        fallback_fn: Callable[[], Any] | None = None,
        idempotency_key: str | None = None,
        render_job_id: str | None = None,
        round_no: int | None = None,
    ) -> GatewayResponse:
        config = model_config_manager.get_config()
        model_name = model_config_manager.get_model_for_node(node)
        request_id = str(uuid.uuid4())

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

            log_llm_interaction(
                node=node,
                provider="fake",
                model=f"fake-{node}-v1",
                base_url=config.base_url,
                project_id=project_id,
                chapter_id=chapter_id,
                beat_id=beat_id,
                round_no=round_no,
                messages=messages,
                parameters={"temperature": temperature or config.temperature},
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

        payload: dict[str, Any] = {
            "model": model_name,
            "messages": messages,
            "temperature": temperature if temperature is not None else config.temperature,
            "max_tokens": max_tokens if max_tokens is not None else config.max_tokens,
            "stream": False,
        }
        if response_format == "json_object":
            payload["response_format"] = {"type": "json_object"}

        start_time = time.perf_counter()
        try:
            # 环回地址绕过环境代理：本地模型跑在同一台机器上，走代理只会得到 502。
            async with httpx.AsyncClient(
                timeout=config.timeout, trust_env=not _is_loopback(target_url)
            ) as client:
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

                data = res.json()
                choice = (data.get("choices") or [{}])[0]
                content = (choice.get("message") or {}).get("content") or ""
                usage = data.get("usage") or {}
                input_tokens = int(usage.get("prompt_tokens") or sum(len(m.get("content", "")) for m in messages))
                output_tokens = int(usage.get("completion_tokens") or len(content))

                parsed = None
                schema_ok = True
                if response_format == "json_object" or "```json" in content:
                    try:
                        clean_text = _clean_json_markdown(content)
                        parsed = json.loads(clean_text)
                    except Exception:
                        schema_ok = False
                        if not config.fallback_to_fake:
                            raise

                log_llm_interaction(
                    node=node,
                    provider=config.provider,
                    model=model_name,
                    base_url=config.base_url,
                    project_id=project_id,
                    chapter_id=chapter_id,
                    beat_id=beat_id,
                    round_no=round_no,
                    messages=messages,
                    parameters=payload,
                    raw_content=content,
                    parsed_json=parsed,
                    latency_ms=latency_ms,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    status="SUCCESS",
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
                    parsed_json=parsed,
                    node=node,
                    provider=config.provider,
                    model=model_name,
                    latency_ms=latency_ms,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    fallback=False,
                    usage_record_id=usage_id,
                )

        except Exception as exc:
            latency_ms = int((time.perf_counter() - start_time) * 1000)
            err_msg = f"{type(exc).__name__}: {exc!s}"

            if config.fallback_to_fake and fallback_fn:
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
                    provider=f"{config.provider}_fallback",
                    model=model_name,
                    base_url=config.base_url,
                    project_id=project_id,
                    chapter_id=chapter_id,
                    beat_id=beat_id,
                    round_no=round_no,
                    messages=messages,
                    parameters=payload,
                    raw_content=fb_content,
                    parsed_json=fb_parsed,
                    latency_ms=latency_ms,
                    input_tokens=sum(len(m.get("content", "")) for m in messages),
                    output_tokens=len(fb_content),
                    status="FALLBACK",
                    error=err_msg,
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
                provider=config.provider,
                model=model_name,
                base_url=config.base_url,
                project_id=project_id,
                chapter_id=chapter_id,
                beat_id=beat_id,
                round_no=round_no,
                messages=messages,
                parameters=payload,
                latency_ms=latency_ms,
                status="ERROR",
                error=err_msg,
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
            raise

    async def chat_completion(
        self,
        *,
        node: str = "director",
        messages: list[dict[str, str]],
        temperature: float | None = None,
        max_tokens: int | None = None,
        response_format: dict[str, str] | str | None = None,
        fallback_fn: Callable[[], Any] | None = None,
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
            **kwargs,
        )


model_gateway = ModelGateway()

