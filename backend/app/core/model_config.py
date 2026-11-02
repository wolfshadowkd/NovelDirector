from __future__ import annotations

import json
import time
from typing import Any

import httpx
from pydantic import BaseModel, Field

from app.core.config import settings


class ProviderProfile(BaseModel):
    """一个 provider 档位的连接参数。

    本地模型和远程端点各自保存一份：切回本地时不会带着远程的 Key，切到远程时
    也不会被本地的 127.0.0.1 覆盖。`provider` 本身与 `fallback_to_fake` 属于
    全局选择，不进档位。
    """

    base_url: str = Field(
        default="http://127.0.0.1:11434/v1", description="OpenAI-compatible Base URL"
    )
    api_key: str = Field(default="ollama", description="API key (optional for local models)")
    model: str = Field(default="qwen2.5:7b", description="Default model name")
    director_model: str = Field(default="", description="Optional override for Director")
    actor_model: str = Field(default="", description="Optional override for Actor")
    narrator_model: str = Field(default="", description="Optional override for Narrator")
    reviewer_model: str = Field(default="", description="Optional override for Reviewer")
    timeout: float = Field(default=60.0, description="Request timeout in seconds")
    temperature: float = Field(default=0.7, description="Sampling temperature")
    max_tokens: int = Field(default=2048, description="Max generated tokens")


class ModelConfigSchema(BaseModel):
    """当前生效的模型配置（顶层字段 = `profiles[provider]` 的展开）。"""

    provider: str = Field(default="local", description="Provider: local | openai_compatible")
    base_url: str = Field(
        default="http://127.0.0.1:11434/v1", description="OpenAI-compatible Base URL"
    )
    api_key: str = Field(default="ollama", description="API key (optional for local models)")
    model: str = Field(default="qwen2.5:7b", description="Default model name")
    director_model: str = Field(default="", description="Optional override for Director")
    actor_model: str = Field(default="", description="Optional override for Actor")
    narrator_model: str = Field(default="", description="Optional override for Narrator")
    reviewer_model: str = Field(default="", description="Optional override for Reviewer")
    timeout: float = Field(default=60.0, description="Request timeout in seconds")
    temperature: float = Field(default=0.7, description="Sampling temperature")
    max_tokens: int = Field(default=2048, description="Max generated tokens")
    #: 保留给离线兜底，但不再暴露成配置项：模型不可用时是否降级由服务端决定。
    fallback_to_fake: bool = Field(
        default=True, description="Fallback to deterministic generator if model errors"
    )
    #: 每个 provider 各自保存的连接参数，切换时互不覆盖。
    profiles: dict[str, ProviderProfile] = Field(default_factory=dict)


def _provider_bucket(provider: str | None, base_url: str | None) -> str:
    """把任意 provider 归一到可配置的档位。

    界面只给两个档位（本地 / 远程），但 `.env` 里可能写着 `omlx`、`ollama`、
    `vllm` 这类具体实现名。它们都走 OpenAI 兼容协议，按 base_url 的主机归位
    即可——本地地址归「本地模型」，其余归「OpenAI 兼容端点」。`fake` 保留给
    测试与离线演示，不在界面上出现。
    """
    value = (provider or "").strip().lower()
    if value in {"fake", "local", "openai_compatible"}:
        return value
    return "local" if endpoint_kind(base_url or "", value) == "local" else "openai_compatible"


def _profile_from(config: ModelConfigSchema | ProviderProfile) -> dict[str, Any]:
    return {name: getattr(config, name) for name in ProviderProfile.model_fields}


def _clean_profile_fields(fields: dict[str, Any]) -> dict[str, Any]:
    """只留档位字段，并洗掉粘贴带来的空白 / 重复 Bearer。"""
    cleaned: dict[str, Any] = {}
    for key, value in fields.items():
        if key not in ProviderProfile.model_fields or value is None:
            continue
        if key == "api_key":
            cleaned[key] = normalize_api_key(value if isinstance(value, str) else str(value))
        elif isinstance(value, str):
            cleaned[key] = value.strip()
        else:
            cleaned[key] = value
    return cleaned


class ModelConfigManager:
    """Manages active LLM configuration and runtime overrides."""

    def __init__(self) -> None:
        bucket = _provider_bucket(settings.llm_provider, settings.llm_base_url)
        self._config = ModelConfigSchema(
            provider=bucket,
            base_url=settings.llm_base_url,
            api_key=settings.llm_api_key,
            model=settings.llm_model,
            director_model=settings.llm_director_model,
            actor_model=settings.llm_actor_model,
            narrator_model=settings.llm_narrator_model,
            reviewer_model=settings.llm_reviewer_model,
            timeout=settings.llm_timeout,
            temperature=settings.llm_temperature,
            max_tokens=settings.llm_max_tokens,
            fallback_to_fake=settings.llm_fallback_to_fake,
        )
        # 两个档位的初始值：与当前配置同属一档的用环境变量，另一档留空等作者填。
        self._profiles: dict[str, ProviderProfile] = {
            "local": ProviderProfile(
                base_url="http://127.0.0.1:11434/v1",
                api_key="ollama",
                model="",
            ),
            "openai_compatible": ProviderProfile(base_url="", api_key="", model=""),
        }
        if bucket in self._profiles:
            self._profiles[bucket] = ProviderProfile(**_profile_from(self._config))
        self._config.profiles = dict(self._profiles)

    def get_config(self) -> ModelConfigSchema:
        return self._config.model_copy()

    def update_config(self, updates: dict[str, Any]) -> ModelConfigSchema:
        """保存当前档位，并落盘提交上来的所有档位。

        前端会把两个档位的草稿一起提交（`profiles`），所以作者可以「配本地 →
        配远程 → 点一次保存」，不必为每个档位各保存一次。切换 provider 时另一档
        的 base_url / Key / 模型名原样保留，不会被覆盖。
        """
        for name, raw in (updates.get("profiles") or {}).items():
            if isinstance(raw, BaseModel):
                raw = raw.model_dump()
            raw = raw or {}
            bucket = _provider_bucket(name, raw.get("base_url"))
            merged = _profile_from(self._profiles.get(bucket) or ProviderProfile())
            merged.update(_clean_profile_fields(raw))
            self._profiles[bucket] = ProviderProfile(**merged)

        provider = _provider_bucket(
            updates.get("provider") or self._config.provider,
            updates.get("base_url") or self._config.base_url,
        )
        merged = _profile_from(self._profiles.get(provider) or ProviderProfile())
        for key, value in updates.items():
            if key in {"profiles", "provider"} or value is None:
                continue
            if key not in ProviderProfile.model_fields:
                continue
            merged[key] = value

        profile = ProviderProfile(**_clean_profile_fields(merged))
        self._profiles[provider] = profile
        self._config = ModelConfigSchema(
            provider=provider,
            # 降级开关不再是配置项；仍接受显式传入（测试与 .env 会用到）。
            fallback_to_fake=bool(
                updates.get("fallback_to_fake", self._config.fallback_to_fake)
            ),
            **profile.model_dump(),
            profiles=dict(self._profiles),
        )
        return self._config.model_copy()

    def get_model_for_node(self, node: str) -> str:
        if node == "director" and self._config.director_model:
            return self._config.director_model
        if node == "actor" and self._config.actor_model:
            return self._config.actor_model
        if node == "narrator" and self._config.narrator_model:
            return self._config.narrator_model
        if node == "reviewer" and self._config.reviewer_model:
            return self._config.reviewer_model
        return self._config.model

    async def test_connection(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        provider: str | None = None,
        model: str | None = None,
    ) -> dict[str, Any]:
        """探测端点：先说清是「连不上」还是「被拒绝」，再给下一步动作。

        旧实现只认 HTTP 200，其他一律落到 `Cannot connect ... ensure Ollama is
        running`。远程端点返回 401 时，作者被指引去启动一个和他无关的本地服务，
        真正的错误（Key 被拒）反而看不到。这里把网络失败与 HTTP 失败分开处理。
        """
        # 与保存路径对齐：`_clean_profile_fields()` 会把每个字符串字段 strip 一遍，
        # 探测却只 `rstrip("/")`。于是「粘贴的 URL 带尾部空格/换行」时，
        # 直接点测试 → 请求 `https://.../v1\n/models` → InvalidURL → 报错；
        # 先保存再测试 → 库里已是 strip 过的值 → 正常。同一个输入两种结果。
        raw_url = base_url if base_url is not None else self._config.base_url
        target_url = (raw_url or "").strip().rstrip("/")
        if not target_url:
            return {
                "ok": False,
                "error_kind": "config",
                "status_code": None,
                "latency_ms": 0,
                "target_url": "",
                "probe_url": "",
                "models": [],
                "message": "请先填写服务接口地址（Base URL）。",
            }
        prov = provider or self._config.provider
        key = normalize_api_key(api_key if api_key is not None else self._config.api_key)
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        label = endpoint_label(target_url, prov)
        # 同上：模型名也按「表单里有就用表单的」取值，不要悄悄退回库里旧的，
        # 否则成功文案会报出一个用户根本没填的模型名。
        raw_model = model if model is not None else self._config.model
        model_name = (raw_model or "").strip()
        is_local = endpoint_kind(target_url, prov) == "local"

        start_time = time.perf_counter()
        models_url = f"{target_url}/models"
        status_code: int | None = None
        detail = ""
        failure: dict[str, str] | None = None

        # 1. OpenAI 兼容 /models：既能验连通，也能顺便把可用模型列出来。
        try:
            async with httpx.AsyncClient(
                timeout=5.0,
                # 与真实调用保持一致：环回地址绕开环境代理，远程端点走系统代理。
                trust_env=not is_local,
            ) as client:
                res = await client.get(models_url, headers=headers)
                status_code = res.status_code
                detail = _response_detail(res)
                if res.status_code == 200:
                    discovered = _extract_models(res)
                    return {
                        "ok": True,
                        "status_code": res.status_code,
                        "latency_ms": int((time.perf_counter() - start_time) * 1000),
                        "target_url": target_url,
                        "probe_url": models_url,
                        "models": discovered,
                        "message": _success_message(label, discovered, model_name, is_local),
                    }
                failure = describe_probe_failure(
                    target_url=target_url,
                    provider=prov,
                    status_code=res.status_code,
                    detail=detail,
                )
        except Exception as exc:  # noqa: BLE001 - 每个异常都要翻译成作者能读的句子
            failure = describe_probe_failure(target_url=target_url, provider=prov, exc=exc)

        # 2. Ollama 原生 /api/tags：只有指向本机 11434 时才值得多探一次。
        if is_local and "11434" in target_url:
            tags_url = f"{target_url.replace('/v1', '')}/api/tags"
            try:
                async with httpx.AsyncClient(timeout=5.0, trust_env=False) as client:
                    res = await client.get(tags_url)
                    if res.status_code == 200:
                        models = [
                            str(m.get("name"))
                            for m in (res.json().get("models") or [])
                            if isinstance(m, dict) and m.get("name")
                        ]
                        return {
                            "ok": True,
                            "status_code": 200,
                            "latency_ms": int((time.perf_counter() - start_time) * 1000),
                            "target_url": target_url,
                            "probe_url": tags_url,
                            "models": models,
                            "message": f"已连接本地 Ollama（{len(models)} 个模型可用）。",
                        }
            except Exception:  # noqa: BLE001, S110 - 交给下面的失败信息
                pass

        # 3. 端点没有 /models 不等于不能生成：用一次 1 token 的生成探测给准话。
        #
        # 403 也要走这一步。真实故障（2026-11-01）：作者的端点对
        # `GET /models` 返回 `403 {"detail":"Invalid request origin"}`，而他自己
        # `curl POST /chat/completions` 完全正常。原因是那家网关把 `/models`
        # 当成控制台接口（要求浏览器 Origin / 会话 Cookie），生成接口却接受
        # Bearer Key。`/models` 的 403 与 Key 无关，直接判「无权限」等于把一个
        # 能用的端点报成不可用——所以一律让真正会被调用的那个接口来下结论。
        if status_code in (403, 404, 405):
            probe = await self._chat_probe(
                target_url=target_url,
                headers=headers,
                model_name=model_name,
                label=label,
                trust_env=not is_local,
                models_status=status_code,
            )
            if probe is not None:
                probe["latency_ms"] = int((time.perf_counter() - start_time) * 1000)
                return probe

        failure = failure or {}
        return {
            "ok": False,
            "error_kind": failure.get("error_kind", "unknown"),
            "status_code": status_code,
            "latency_ms": int((time.perf_counter() - start_time) * 1000),
            "target_url": target_url,
            "probe_url": models_url,
            "models": [],
            "message": failure.get("message", f"{label}探测失败，但没有拿到可读的原因。"),
        }

    async def _chat_probe(
        self,
        *,
        target_url: str,
        headers: dict[str, str],
        model_name: str,
        label: str,
        trust_env: bool,
        models_status: int | None = None,
    ) -> dict[str, Any] | None:
        """1 token 的生成探测，只在 /models 没给出结论时使用。

        这是「真正会被调用的接口」——生成走的就是它，所以它的结论比 /models 权威。
        """
        if not model_name:
            return None
        url = f"{target_url}/chat/completions"
        payload = {
            "model": model_name,
            "messages": [{"role": "user", "content": "ping"}],
            "max_tokens": 1,
            "temperature": 0,
            "stream": False,
        }
        try:
            async with httpx.AsyncClient(timeout=15.0, trust_env=trust_env) as client:
                res = await client.post(
                    url,
                    headers={**headers, "Content-Type": "application/json"},
                    json=payload,
                )
        except Exception as exc:  # noqa: BLE001 - 同上，翻译成可读原因
            # 这里不能读 `res`：异常发生在赋值之前时它是未绑定名，`UnboundLocalError`
            # 会穿出 `test_connection` 变成探测接口的 500，把「超时」报成「服务内部错误」。
            failure = describe_probe_failure(target_url=target_url, exc=exc)
            return _failed_probe(failure, url, None)
        if res.status_code == 200:
            if models_status == 403:
                note = (
                    "该端点的 /models 接口拒绝了这次请求（HTTP 403，常见原因是它只对"
                    "控制台会话开放），但生成接口正常"
                )
            else:
                note = "该端点没有 /models 接口"
            return {
                "ok": True,
                "status_code": 200,
                "target_url": target_url,
                "probe_url": url,
                "models": [],
                "message": (
                    f"已连接{label}：{note}，"
                    f"一次最小生成（1 token）确认 {model_name} 可以调用。"
                ),
            }
        failure = describe_probe_failure(
            target_url=target_url,
            status_code=res.status_code,
            detail=_response_detail(res),
        )
        return _failed_probe(failure, url, res.status_code)


def normalize_api_key(api_key: str | None) -> str:
    """把粘贴进来的 Key 洗成可以直接进 Authorization 头的形式。

    两个真实坑：剪贴板末尾带换行（`Bearer sk-xxx\n` → 401），以及作者把整段
    `Bearer sk-...` 一起粘进来（网关再拼一次 → `Bearer Bearer ...` → 401）。
    两者都看不出字符哪里错了，所以在进 header 之前统一处理。
    """
    key = (api_key or "").strip()
    if key.lower().startswith("bearer "):
        key = key[7:].strip()
    return key


#: 只按主机判断「本地/远程」：局域网里的另一台机器在语义上仍是远程，
#: 但 `provider=local` 完全可以指向它——这个区分只影响错误文案让你去做什么。
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "0.0.0.0", "::1"}


def endpoint_kind(target_url: str, provider: str | None = None) -> str:
    try:
        host = (httpx.URL(target_url).host or "").lower()
    except Exception:  # noqa: BLE001 - 畸形 URL 交给 httpx 报错，这里不拦
        return "remote"
    if host in _LOCAL_HOSTS or host.startswith("127.") or host.endswith(".local"):
        return "local"
    return "remote"


def endpoint_label(target_url: str, provider: str | None = None) -> str:
    return "本地模型端点" if endpoint_kind(target_url, provider) == "local" else "远程模型端点"


def _extract_models(res: httpx.Response) -> list[str]:
    try:
        data = res.json()
    except Exception:  # noqa: BLE001 - 非 JSON 响应没有模型列表
        return []
    raw = (data.get("data") or data.get("models")) if isinstance(data, dict) else None
    if not isinstance(raw, list):
        return []
    models: list[str] = []
    for item in raw:
        if isinstance(item, dict):
            name = item.get("id") or item.get("name")
        else:
            name = item
        if name:
            models.append(str(name))
    return models


def _response_detail(res: httpx.Response) -> str:
    """把服务端的原话取出来，而不是替它编一句「连不上」。"""
    try:
        data = res.json()
    except Exception:  # noqa: BLE001 - 非 JSON 响应就退回纯文本
        return (res.text or "").strip()[:200]
    if isinstance(data, dict):
        for key in ("detail", "error", "message"):
            value = data.get(key)
            if isinstance(value, dict):
                value = value.get("message") or value.get("code")
            if value:
                return str(value)[:200]
    return json.dumps(data, ensure_ascii=False)[:200]


def _success_message(label: str, discovered: list[str], model_name: str, is_local: bool) -> str:
    if not discovered:
        return f"已连接{label}，但端点没有返回模型列表；请确认这个 API Key 有模型权限。"

    message = f"已连接{label}，发现 {len(discovered)} 个模型。"
    if model_name and model_name not in discovered:
        sample = "、".join(discovered[:5])
        message += (
            f" 注意：当前填写的模型名「{model_name}」不在返回列表里"
            f"（可用示例：{sample}），保存后生成会失败。"
        )
    return message


def http_error_hint(status_code: int) -> str:
    """一句话说明该改哪里。真实调用失败时拼在错误里，日志与降级记录都会带上。"""
    if status_code in (401, 403):
        return "（鉴权失败：检查 API Key 是否有效、是否有该模型权限）"
    if status_code == 404:
        return "（路径不对：OpenAI 兼容端点的 base_url 通常以 /v1 结尾）"
    if status_code == 429:
        return "（触发限流：稍后重试或降低并发）"
    if status_code >= 500:
        return "（服务端故障，不是本地配置问题）"
    return ""


def _failed_probe(
    failure: dict[str, str], probe_url: str, status_code: int | None = None
) -> dict[str, Any]:
    return {
        "ok": False,
        "error_kind": failure.get("error_kind", "unknown"),
        "status_code": status_code,
        "target_url": probe_url.rsplit("/chat/completions", 1)[0],
        "probe_url": probe_url,
        "models": [],
        "message": failure.get("message", "探测失败，但没有拿到可读的原因。"),
    }


def describe_probe_failure(
    *,
    target_url: str,
    provider: str | None = None,
    status_code: int | None = None,
    detail: str = "",
    exc: Exception | None = None,
) -> dict[str, str]:
    """把一次探测失败翻译成「作者下一步该做什么」。

    分类比文案重要：`401 密钥被拒`、`端口没人监听`、`域名解析失败` 三件事的
    修法完全不同，旧实现把它们合并成同一句 `ensure Ollama is running`。
    """
    label = endpoint_label(target_url, provider)
    is_local = endpoint_kind(target_url, provider) == "local"
    suffix = f"，服务端返回「{detail}」" if detail else ""

    if exc is not None:
        raw = f"{type(exc).__name__}: {exc}"
        upper = raw.upper()
        if "SSL" in upper or "CERTIFICATE" in upper or "TLS" in upper:
            return {
                "error_kind": "tls",
                "message": (
                    f"{label}的 TLS 握手失败（{target_url}{suffix}）。"
                    "常见原因是自签证书、公司代理替换了证书，或端点只提供 http。"
                ),
            }
        if isinstance(exc, httpx.TimeoutException):
            if is_local:
                return {
                    "error_kind": "timeout",
                    "message": (
                        f"连接{label}超时（{target_url}）。本地服务可能正在加载模型，"
                        "或端口没有起来；请确认已启动后重试。"
                    ),
                }
            return {
                "error_kind": "timeout",
                "message": (
                    f"连接{label}超时（{target_url}）。请检查网络与代理；"
                    "如果端点只允许特定网络访问，请确认当前网络在白名单内。"
                ),
            }
        if any(token in upper for token in ("GETADDRINFO", "NODENAME", "NAME OR SERVICE")):
            return {
                "error_kind": "dns",
                "message": (
                    f"{label}的域名解析失败（{target_url}{suffix}）。"
                    "请核对 base_url 的域名拼写，以及本机 DNS / 代理设置。"
                ),
            }
        if is_local:
            return {
                "error_kind": "unreachable",
                "message": (
                    f"连不上{label}（{target_url}{suffix}）。本地没有服务在监听这个地址："
                    "请确认 Ollama / LM Studio / vLLM 已启动，并核对端口。"
                ),
            }
        return {
            "error_kind": "unreachable",
            "message": (
                f"连不上{label}（{target_url}{suffix}）。请检查地址、端口、出站网络与代理设置。"
            ),
        }

    if status_code in (401, 403):
        if status_code == 401:
            action = "端点拒绝了这个 API Key：可能已过期、复制时缺字符，或该 Key 没有开通这个模型。"
        else:
            # 403 是「被策略拒绝」，不是「Key 一定无效」。旧文案断言「这个 Key 有效，
            # 但没有该模型的权限」，把「网关限制了 /models 的访问来源」也说成权限问题
            # ——作者拿着一个能用的 Key 去服务商那边白折腾（2026-11-01）。
            action = (
                "403 表示请求被策略拒绝：可能是 Key 没有该模型权限，也可能是服务商"
                "对该接口限制了访问来源（不少网关的 /models 只对浏览器会话开放，"
                "生成接口不受影响）。"
            )
        return {
            "error_kind": "auth",
            "message": f"{label}可达，但鉴权失败（HTTP {status_code}{suffix}）。{action}",
        }
    if status_code in (404, 405):
        return {
            "error_kind": "no_models_endpoint",
            "message": (
                f"{label}可达，但没有 /models 接口（HTTP {status_code}{suffix}）。"
                "这不等于不能生成——下面会用一次最小生成确认。"
            ),
        }
    if status_code is not None and status_code >= 500:
        return {
            "error_kind": "server_error",
            "message": (
                f"{label}返回 HTTP {status_code}{suffix}。这是服务端故障，"
                "不是配置问题；请稍后重试或联系服务商。"
            ),
        }
    return {
        "error_kind": "http_error",
        "message": (
            f"{label}返回 HTTP {status_code}{suffix}。"
            "请核对 base_url 路径（OpenAI 兼容端点通常以 /v1 结尾）。"
        ),
    }


model_config_manager = ModelConfigManager()
