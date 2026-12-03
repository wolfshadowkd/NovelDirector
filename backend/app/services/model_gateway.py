from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import task_registry
from app.core.errors import TaskCancelled
from app.core.logging import begin_llm_call, is_pending, log_llm_interaction
from app.core.model_config import (
    endpoint_kind,
    endpoint_label,
    http_error_hint,
    model_config_manager,
    normalize_api_key,
)
from app.core.schema_repair import align_dict_to_schema
from app.services.prompt_format import estimate_tokens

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

#: 开启思考的调用**至少**使用的输出预算（`max_tokens` 下限）。
#:
#: 思考链和正文**共用**这一个上限：16384 时实测被思考吃光、正文零产出
#: （见 `resolve_thinking` 里 2026-11-24 那组对照日志）。各调用点原本各传
#: 8192 / 12288 / 16384，逐个改必然漏，所以在 `invoke()` 里兜底成下限。
#:
#: 为什么是下限而不是固定值：模型设置里 `max_tokens` 已经是可配置项，固定覆盖
#: 会让那个输入框变成摆设（填 65536 仍发 32768）。设得比这里大时按作者的来。
#:
#: 它同时也是 `_degrade_payload` 截断重试阶梯的封顶值：窗口已经 >= 这个数时
#: 不再翻倍——作者主动选的大预算不该被系统悄悄翻倍，直接降思考档位。
THINKING_MAX_TOKENS = 32768

#: 我们自己加的「思考扩展字段」。严格网关 HTTP 400 时逐个摘掉重试——
#: 别让"想少一点"变成"整次调用失败"。
#:
#: 这些字段都不是 OpenAI 协议的一部分：omlx / vLLM 认，别的网关未必认。
THINKING_EXTENSION_KEYS: tuple[str, ...] = (
    "enable_thinking",
    "thinking_budget",
    "chat_template_kwargs",
    "reasoning_effort",
)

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


#: 名称里出现这些词，就认为这个模型自带思考链（DeepSeek-R1 / QwQ / Inkling 等）。
_REASONING_NAME_HINTS: tuple[str, ...] = ("r1", "think", "reason", "qwq", "inkling")


def _is_reasoning_model(model_name: str) -> bool:
    """名称白名单：这个模型名看起来像不像思考模型。"""
    name = (model_name or "").lower()
    return any(kw in name for kw in _REASONING_NAME_HINTS)


@dataclass(frozen=True)
class ThinkingDecision:
    """一次调用「要不要按思考模型对待」的结论。

    三个开关必须分开，各自的风险不同：

    * `enabled`：注入思考收敛指令（纯提示词，发错也无害）；
    * `send_enable_thinking`：把 `enable_thinking` 写进 HTTP payload——远程端点
      不认识这个字段会直接 400，所以不能跟着 `enabled` 一起走；
    * `skip_grammar_mask`：是否跳过 `response_format` 的严格语法遮罩。
    """

    enabled: bool
    send_enable_thinking: bool
    #: 是否跳过 `response_format` 的严格语法遮罩。
    #:
    #: 只有**确认**是思考模型（名称白名单命中，或配置强制 on）才跳过——那是
    #: 原始注释里的事故场景（Inkling 被 BNF 语法锁掐掉思考链）。对「本地端点
    #: 的未知模型」只注入收敛指令，不动 response_format：那是基于假设的行为
    #: 变更，而 2026-11-24 的实测显示 `Qwen3.8-27B` 带 json_schema 仍能正常
    #: 思考并产出合规 JSON（5152 tokens / finish_reason=stop）。少一条结构化
    #: 约束换不来收益，就不换。
    skip_grammar_mask: bool
    #: 写进日志的判定来源，前端徽章直接读它，不再靠正则猜模型名。
    mode: str
    reason: str


def resolve_thinking(
    model_name: str,
    configured: str | None,
    *,
    base_url: str = "",
    no_think: bool = False,
) -> ThinkingDecision:
    """判定这次调用按不按思考模型处理。

    旧实现只认名称白名单 `("r1","think","reason","qwq","inkling")`。2026-11-24
    换成 `Qwen3.8-27B-TurboFCFusion-…` 后一个都不命中，于是被当成非思考模型：
    收敛指令不注入、json_schema 语法遮罩照发。而这个模型默认就在思考——没人
    约束它，16384 的预算被思考链吃光，四次调用零产出。

    现在 `auto` 的规则是「宁可多注入，也不要漏」：

    * 名称命中白名单 → 思考模型；
    * 端点是本地地址 → 也按思考模型处理（本地跑的 Qwen / DeepSeek 默认就思考，
      而本地服务对 `enable_thinking` 这类扩展字段是宽容的）；
    * 远程端点且名称不认识 → 仍按非思考处理（远程 API 有明确的模型语义，乱发
      非标准字段会 400，这里不能赌）。

    **只要按思考模型处理，就同时跳过 json_schema 语法遮罩**（2026-11-24 实测后改）：

    同一台 omlx 服务、同一个模型（Qwen3.6-35B-A3B），同一道题：

    | 请求 | reasoning_tokens | 结果 |
    |---|---|---|
    | 裸请求 | 1682 | 思考 + 正常作答 |
    | `enable_thinking=true` | 1668 | 思考 + 正常作答 |
    | `enable_thinking=true` + `response_format: json_schema` | **0** | 完全没思考，0.9 秒直出 |
    | `enable_thinking=true` + `response_format: json_object` | **0** | 同上 |

    也就是说这台服务上「语法约束」与「思考」是互斥的：一旦下发 response_format，
    思考通路被整个关掉，`enable_thinking=true` 变成一句空话。日志里那条
    「思考开启 / 0 reasoning token」就是这么来的——不是没记录，是真没思考。

    跳过遮罩后结构化输出靠三层兜底：提示词明确要求 JSON、`_clean_json_markdown`
    剥围栏、`schema_validator` 校验失败就带错误重试。实测（16384 预算）思考
    253~293 token 后能干净地交出 JSON，没有围栏。
    """
    if no_think:
        return ThinkingDecision(False, False, False, "disabled_via_no_think", "调用方要求关闭思考")
    mode = (configured or "auto").strip().lower()
    if mode == "off":
        return ThinkingDecision(False, False, False, "disabled_by_config", "配置里关闭了思考")
    if mode == "on":
        return ThinkingDecision(
            True, True, True, "enabled_by_config", "配置里强制开启思考"
        )
    if _is_reasoning_model(model_name):
        return ThinkingDecision(
            True, True, True, "enabled_whitelist", "模型名命中思考模型白名单"
        )
    if endpoint_kind(base_url) == "local":
        return ThinkingDecision(
            True,
            True,
            True,
            "enabled_local_default",
            "本地端点的未知模型按思考模型处理（注入收敛指令，并跳过语法遮罩以保留思考）",
        )
    return ThinkingDecision(
        False, False, False, "not_applicable", "远程端点且模型名未命中白名单，按非思考模型处理"
    )



THINKING_CONVERGENCE_DIRECTIVE = """
【思考与推演收敛硬约束（Thinking Directive）】
1. 深度要点推演：思考过程紧扣核心因果推演、逻辑闭环与冲突设计，采用要点列举式展开（根据任务复杂度充分思考，篇幅精炼短小，上限控制在 2000~3500 字以内，推演清晰即定案收敛，严禁无意义的自我怀疑与车轱辘话）。
2. 严禁提前起草 JSON：严禁在思考过程中提前编写完整 JSON 草稿或伪代码，严禁大段逐条复述输入资料；想清核心决策后必须立即结束思考（输出 </think>），直接全力输出最终规范 JSON。
3. 正文不得残留思考：需要输出 JSON 时，正文的第一个字符必须就是 `{` 或 `[`。任何自检、自我纠错、对指令的复述（例如「The directive says…」「*Self-Correction…*」）都必须留在思考通道里，一旦落到正文，整份输出即作废并触发重试。
""".strip()


#: 思考档位从深到浅。服务端认这四个值；`"none"` 不是合法值，
#: 传了会被静默当成默认档（实测与不传无异），所以不进这张表。
_EFFORT_LADDER: tuple[str, ...] = ("high", "medium", "low", "minimal")


def _downgrade_effort(current: str | None) -> str:
    """把思考档位往下挪一格，到底就停在 `minimal`。"""
    cur = (current or "high").strip().lower()
    if cur not in _EFFORT_LADDER:
        cur = "high"
    idx = _EFFORT_LADDER.index(cur)
    return _EFFORT_LADDER[min(idx + 1, len(_EFFORT_LADDER) - 1)]


def _cap_effort(configured: str | None, cap: str | None) -> str | None:
    """把思考强度**封顶**到某个档位（不是覆盖）。

    为什么需要：`medium` 在本地量化小模型上会把 32768 输出预算全烧在思考里
    （2026-11-26 日志：reviewer medium 2/2 截断、low 2/2 成功；narrator 同样
    32,766 思考 token 只写 2 个正文字）。逐处改调用点没用——那要十几处都记得改，
    而"这一处不需要深思考"只有调用点自己知道，所以由调用点声明上限。

    语义是**上限**：用户设 `minimal` 就还是 minimal（不升档）；设 `high` / `medium` /
    `auto` 才降到 cap。`auto`（不下发）遇到 cap 会变成显式下发 cap，因为
    "不下发"意味着交给服务端默认，而服务端默认恰好就是会爆的那一档。
    """
    if not cap:
        return configured if configured and configured != "auto" else None
    cap = cap.strip().lower()
    if cap not in _EFFORT_LADDER:
        return configured if configured and configured != "auto" else None
    if not configured or configured not in _EFFORT_LADDER:
        return cap
    # 索引越大档位越浅，取更浅的那个
    return configured if _EFFORT_LADDER.index(configured) > _EFFORT_LADDER.index(cap) else cap


def _degrade_payload(payload: dict[str, Any], attempt: int, reason: str) -> dict[str, Any]:
    """重试时**改参数**，而不是原样再发一遍。

    日志里 `14_narrator` 用 12,315 思考 token 只写出 419 正文 token，三次重试全败——
    因为三次都在做同一件事。同一份 payload 发三次，只是把同一个失败等三遍。

    长度截断的阶梯（2026-11-24 对 `Inkling-2-Mini-oQ4e-mtp` 实测后重排）：

        先翻倍 max_tokens（封顶 32768），翻不动了才降 reasoning_effort 档位

    对 `architecture` 这种 16k 起步的节点，实际就是「16k → 32k → medium → low」，
    与作者定的规则一致；对 4k 起步的节点会先 4k→8k→16k→32k，把窗口用尽再动思考。

    **为什么不直接关掉思考**：`enable_thinking` 生效与否**取决于模型的 chat
    template**，不是网关能决定的（2026-11-28 同一台 omlx 实测：Qwen3.8-27B 上
    `enable_thinking=false` → 0 reasoning token，真的关掉了；而
    `Inkling-2-Mini-Unbound-v3` 上 107 / 114 / 117，关与不关一模一样）。
    在不认这个开关的模型上，`thinking_budget=0` 也四次里两次没生效，生效的两次
    答案全错。用一道需要多步推理的题做对照：自然思考 6/6 全对，闸压到自然值
    一半就出现 900 而不是 470 这种"带着半截推理下结论"的错误。截断思考会换来
    错误答案，所以这里只降档位、不设硬闸——档位是让模型"少想一点"，硬闸是
    "想到一半掐断"。
    """
    new = dict(payload)
    if reason == "length":
        current = int(new.get("max_tokens") or 4096)
        if current < THINKING_MAX_TOKENS:
            new["max_tokens"] = min(current * 2, THINKING_MAX_TOKENS)
        else:
            new["reasoning_effort"] = _downgrade_effort(new.get("reasoning_effort"))
    elif reason == "reasoning_heavy":
        # 想了一大堆、正文一个字没有——这种输出本来就不能用，压到最浅一档
        new["reasoning_effort"] = "minimal"
        new["chat_template_kwargs"] = {"enable_thinking": False}
        new["enable_thinking"] = False
        base = new.get("temperature")
        if isinstance(base, (int, float)):
            new["temperature"] = round(min(float(base) + 0.1, 1.5), 2)
    elif reason == "empty":
        new["chat_template_kwargs"] = {"enable_thinking": False}
        new["enable_thinking"] = False
        base = new.get("temperature")
        if isinstance(base, (int, float)):
            new["temperature"] = round(min(float(base) + 0.15, 1.5), 2)
    return new


def _is_reasoning_heavy(
    *, reasoning_tokens: int, content_tokens: int, content: str, min_chars: int = 200
) -> bool:
    """思考吃掉正文：思考 token 超过正文 3 倍，且正文没写够。

    这是"模型一直在想、就是不动笔"的可观测形态，不是偶发抖动——
    原样重试只会得到第三份同样长的思考。
    """
    if reasoning_tokens <= 0:
        return False
    return reasoning_tokens > 3 * max(1, content_tokens) and len(content) < min_chars


def _is_loopback(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host in _LOOPBACK_HOSTS or host.endswith(".localhost")


def _summarize_response_format(rf: Any) -> Any:
    """把 `response_format` 压成一行摘要，不记整棵 JSON Schema。

    `json_schema` 分支里装的是 Pydantic 生成的完整 schema（真实样本 4833 字符，
    大头是 `$defs` 与每个字段的 description）。每次调用都抄一遍只会让日志膨胀：
    schema 本身随代码版本走，要复现直接看那个模型类；而排查「为什么没按结构输出」
    真正需要的是「用了哪个 schema、严不严格、有多少字段、多大」。
    """
    if not isinstance(rf, dict):
        return rf
    if rf.get("type") != "json_schema":
        return rf
    js = rf.get("json_schema") or {}
    schema = js.get("schema") or {}
    props = schema.get("properties") if isinstance(schema, dict) else None
    return {
        "type": "json_schema",
        "name": js.get("name"),
        "strict": js.get("strict"),
        "fields": len(props) if isinstance(props, dict) else None,
        "schema_chars": len(json.dumps(schema, ensure_ascii=False)) if schema else 0,
    }


def _summarize_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """日志里那份「实际下发的请求参数」：去掉 messages，压缩 response_format。

    messages 单独存在 `input.messages`（面板下方有专门的「消息」区），
    response_format 的 schema 正文只留摘要——两者合起来是日志体积的九成。
    """
    out = {k: v for k, v in payload.items() if k != "messages"}
    if "response_format" in out:
        out["response_format"] = _summarize_response_format(out["response_format"])
    return out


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
        reasoning_effort_cap: str | None = None,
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

        decision = resolve_thinking(
            model_name,
            getattr(config, "thinking_mode", "auto"),
            base_url=config.base_url,
            no_think=no_think,
        )
        is_reasoning = decision.enabled
        # 开启思考的调用**至少**给 32768，不管调用方传了什么。
        #
        # 逐处改调用点是错的方向：`director_v3` / `reviewer_v2` / `actor_v2` /
        # `volume_plan` 等十几处各传各的（8192~16384），漏掉一处就还是会被思考
        # 链吃光。判断「这次到底开不开思考」只有网关知道（`resolve_thinking`
        # 要看模型名、端点、`no_think` 与配置），所以兜底也必须在这里做。
        #
        # 为什么是**下限**而不是固定值：`max_tokens` 已经是模型设置里的可配置项。
        # 固定覆盖会让那个输入框变成摆设（作者填 65536，实际仍发 32768），
        # 而下限既保住「不被思考链吃光」，又尊重作者调大预算的意图。
        #
        # `no_think=True` 的调用 decision.enabled 为 False，预算保持调用方给的值
        # ——它们本来就不需要为思考留余量。
        if is_reasoning:
            base_budget = int(
                max_tokens if max_tokens is not None else config.max_tokens
            )
            max_tokens = max(base_budget, THINKING_MAX_TOKENS)
        outbound_messages = messages
        if is_reasoning and messages:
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
            # 这三个字段**发得出去**，但生不生效取决于模型的 chat template：
            #
            #   2026-11-28 对 omlx 实测（同一道题）：
            #   Qwen3.8-27B      enable_thinking=false → 0 reasoning token（生效）
            #   Inkling-Unbound  enable_thinking=false → 107（裸请求 117，等于没管）
            #
            # 也就是说"关了还在想"不是网关漏发，是那个模型压根没有这个开关。
            payload["chat_template_kwargs"] = {"enable_thinking": False}
            payload["enable_thinking"] = False
            payload["thinking_budget"] = 0
        elif decision.send_enable_thinking:
            # 针对思考模型开启思考时，显式在 HTTP Payload 中注入 enable_thinking: True
            payload["enable_thinking"] = True
            # 思考强度只在**确认是思考模型**时下发，和 enable_thinking 同一个条件：
            # 远程端点上的非思考模型收到 reasoning_effort 可能直接 400。
            # `auto` 表示「不发送」，交给服务端默认。
            configured_effort = getattr(config, "reasoning_effort", "auto")
            effort = _cap_effort(configured_effort, reasoning_effort_cap)
            if effort:
                payload["reasoning_effort"] = effort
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
        if target_url not in _JSON_MODE_REJECTED and not decision.skip_grammar_mask:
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
        def _params_now() -> dict[str, Any]:
            """按**当前** payload 生成参数记录。

            重试会改 `max_tokens` / `reasoning_effort`，如果只记第一次的参数，
            事后复盘看到的就是一份从未成功过的配置——日志里那条 18 分钟的架构
            调用写着 `max_tokens=16384 enable_thinking=true`，而实际成功的是一次
            抬高预算后的请求，两者对不上，调优只能靠猜。
            """
            return {
                "http_payload": _summarize_payload(payload),
                "diagnostics": {
                    "is_reasoning_model": is_reasoning,
                    # 前端徽章直接读这个字段，不再靠正则猜模型名。
                    # 取值：disabled_via_no_think / disabled_by_config /
                    # enabled_by_config / enabled_whitelist /
                    # enabled_local_default / not_applicable
                    "thinking_mode": decision.mode,
                    "thinking_reason": decision.reason,
                    "thinking_configured": getattr(config, "thinking_mode", "auto"),
                    # 配置里选的档位。和 payload 里的 `reasoning_effort` 分开记：
                    # 后者可能已被截断降级改过，两个值不同正是「这次降过档」的证据。
                    "reasoning_effort_configured": getattr(
                        config, "reasoning_effort", "auto"
                    ),
                    "grammar_mask": (
                        "skipped_to_preserve_thinking"
                        if decision.skip_grammar_mask
                        else ("applied" if "response_format" in payload else "none")
                    ),
                },
                # 供文本单行日志与历史断言兼容读取
                "temperature": payload.get("temperature"),
                "max_tokens": payload.get("max_tokens"),
                "reasoning_effort": payload.get("reasoning_effort"),
                "response_format": _summarize_response_format(
                    payload.get("response_format")
                )
                or "none",
                "enable_thinking": payload.get("enable_thinking"),
                "is_reasoning_model": is_reasoning,
            }

        start_time = time.perf_counter()
        total_attempts = 1 + max(0, max_retries)
        last_exception: Exception | None = None
        last_content = ""
        # 上一次失败的类型，决定这一次怎么改参数（见 `_degrade_payload`）
        last_failure = ""
        # 上一次失败的原因，给作者看（任务行「上次失败：…」），与 `last_failure`
        # 分开：前者是文案，后者是降级策略的键。
        last_error_text = ""
        # 最后一次尝试的终态。收尾时用它落盘，而不是一律写 ERROR——
        # 「输出被截断」和「请求超时」对作者意味着不同的下一步。
        last_status = "ERROR"

        # 一次逻辑调用 = 一条链。链上的**每次尝试各落一条日志**（文件必须如实），
        # 但任务与面板只显示一行：任务 id 固定为 chain_id，重试不换 id，
        # 于是取消、轮询、右下角弹窗都不会在第 2 次尝试时失联。
        chain_id = ""
        attempt_entry_id = ""
        attempt_no = 0

        # 作者在页面上点了「终止」时，真正被打断的是**这一层**：每一次 HTTP 调用
        # 都包成一个可取消的子任务，取消时 CancelledError 会在 httpx 的 await 点上
        # 抛出，连接真的断开，模型端也会收到断开。
        #
        # 为什么不直接掐整个请求：请求里除了模型调用还有写库，从中间撕开会留下
        # 半截状态；只掐调用则能让调用栈正常收尾（见 task_registry 的说明）。
        _task_label = task_name or node
        _request_id = task_registry.current_task_id.get()

        def _finish_task(status: str, error: str | None = None) -> None:
            """落任务终态。幂等：已经被取消的不会被改写（见 `finish_by_id`）。"""
            task_registry.finish_by_id(chain_id, status=status, error=error)

        async def _post(client, url, headers, payload_body):
            call = client.post(url, headers=headers, json=payload_body)
            return await task_registry.run_cancellable(
                call,
                task_id=chain_id,
                label=_task_label,
                request_id=_request_id,
            )

        # 每次尝试的输入估算：服务端没回 usage 时（超时/连接失败）用它，
        # 免得把 PENDING 行里已经算好的输入量刷成 0。
        #
        # 以前这里是 `sum(len(content))` —— 数的是**字符**，却写进 `input_tokens`。
        # 中文场景下这让记录值虚高约 1.7 倍（日志里"估 21k~27k / 实际 12.7k~15.6k"
        # 就是这个原因），成本核算和"prompt 到底多长"的判断全跟着偏。
        # 改用 CJK 感知的估算，量级正确；真实值仍以服务端 `usage.prompt_tokens` 为准。
        est_input_tokens = sum(
            estimate_tokens(str(m.get("content", ""))) for m in outbound_messages
        )

        def _close_attempt(
            status: str,
            error: str,
            *,
            content: str = "",
            finish_reason: str | None = None,
            input_tokens: int | None = None,
            output_tokens: int = 0,
            reasoning_tokens: int = 0,
            content_tokens: int = 0,
        ) -> None:
            """给**这一次尝试**落终态。

            截断的输出是废的（既不能解析，也不值得占几十万字符的日志），所以
            `content` 传空——只记「哪次、什么结果、烧了多少、为什么失败」。
            模型完整吐出的数据（哪怕 JSON 格式不对）才整段记录。

            没有先 `begin_llm_call` 的路径（理论上不存在）不写，避免凭空多一条。
            """
            if not attempt_entry_id or not is_pending(attempt_entry_id):
                return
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
                parameters=_params_now(),
                raw_content=content,
                finish_reason=finish_reason,
                latency_ms=int((time.perf_counter() - attempt_start) * 1000),
                input_tokens=est_input_tokens if input_tokens is None else input_tokens,
                output_tokens=output_tokens,
                reasoning_tokens=reasoning_tokens,
                content_tokens=content_tokens,
                status=status,
                error=error,
                entry_id=attempt_entry_id,
            )

        for attempt in range(total_attempts):
            if attempt > 0 and last_failure:
                payload = _degrade_payload(payload, attempt, last_failure)
                logger.info(
                    "[ModelGateway] %s 第 %d 次重试，按 %s 降级参数（thinking=%s, max_tokens=%s, temp=%s）",
                    node,
                    attempt + 1,
                    last_failure,
                    payload.get("enable_thinking"),
                    payload.get("max_tokens"),
                    payload.get("temperature"),
                )
            # 请求一发出就要在日志里看得见：本地模型一次调用常常几十秒，等回应回来
            # 才落盘的话，面板上这几十秒是彻底空白的，只能被当成「后端卡死」。
            #
            # 每次尝试各开一条：参数是这一轮真实的（可能已降档），重试之间不会
            # 共用一条 PENDING 记录。
            attempt_no += 1
            attempt_start = time.perf_counter()
            # 这次尝试的失败类型是否已经在分支里判过（截断 / 空内容）。
            # 截断是**抛出去**的（重试耗尽时 raise trunc_err），会被下面的
            # `except Exception` 接住；没有这个标记，收尾时会把 TRUNCATED
            # 盖成 ERROR，作者就分不清「预算不够」和「请求出错」。
            attempt_classified = False
            attempt_entry_id = begin_llm_call(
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
                parameters=_params_now(),
                chain_id=chain_id or None,
                attempt=attempt_no,
            )
            if not chain_id:
                chain_id = attempt_entry_id
                task_registry.ensure_task(
                    chain_id, _task_label, request_id=_request_id or ""
                )
            task_registry.update_attempt(
                chain_id,
                attempt=attempt_no,
                last_error=last_error_text or None,
            )
            try:
                # 环回地址绕过环境代理：本地模型跑在同一台机器上，走代理只会得到 502。
                async with httpx.AsyncClient(
                    timeout=config.timeout, trust_env=not _is_loopback(target_url)
                ) as client:
                    res = await _post(client, target_url, headers, payload)
                    if _rejects_json_mode(res) and "response_format" in payload:
                        current_fmt = payload["response_format"]
                        # 如果不接受 json_schema，尝试降级为 json_object
                        if isinstance(current_fmt, dict) and current_fmt.get("type") == "json_schema":
                            payload["response_format"] = {"type": "json_object"}
                            res = await _post(client, target_url, headers, payload)
                        if _rejects_json_mode(res) and "response_format" in payload:
                            payload.pop("response_format", None)
                            _JSON_MODE_REJECTED.add(target_url)
                            logger.warning(
                                "%s 不接受结构化 response_format，已去掉该字段重发，"
                                "并记住这个端点（后续调用直接不带）",
                                endpoint_label(config.base_url, config.provider),
                            )
                            res = await _post(client, target_url, headers, payload)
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
                        # 字符数不是 token 数：实测同一段思考 365 字符 = 107 token
                        # （约 3.4 倍）。旧写法 `len()` 直出会把日志虚高 3 倍，
                        # 并且 `content_tokens = output - reasoning` 被压成 0，
                        # `_is_reasoning_heavy` 于是误判"想了一大堆、正文没写"。
                        reasoning_tokens = estimate_tokens(reasoning_text)
                    content_tokens = max(0, output_tokens - reasoning_tokens)

                    if no_think and reasoning_tokens > 0:
                        # 请求里明确关了思考，模型还是想了：它的 chat template 不认
                        # `enable_thinking` / `chat_template_kwargs`。
                        # 实测（2026-11-29，审计同一道题）：Inkling-Unbound 654 token、
                        # Qwen3.8-27B 0 token。这条日志必须留——否则"已关闭思考"
                        # 只是一句自我安慰，作者只看到审计慢了 14 秒却不知道为什么。
                        logger.info(
                            "[ModelGateway] %s 已请求 no_think，模型仍产生 %d 思考 token（%s 不认 enable_thinking）",
                            node,
                            reasoning_tokens,
                            model_name,
                        )

                    # 1. 检测是否被最大长度限制截断 (finish_reason 为 length 或 max_tokens)
                    is_length_truncated = finish_reason in ("length", "max_tokens")
                    if is_length_truncated:
                        trunc_err = RuntimeError(
                            f"LLM 输出被最大长度截断 (finish_reason={finish_reason}, output_tokens={output_tokens})"
                        )
                        trunc_reason = (
                            f"输出被截断：{output_tokens} tokens 用尽"
                            f"（finish_reason={finish_reason}，思考占 {reasoning_tokens}）"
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
                            last_failure = "length"
                            last_status = "TRUNCATED"
                            last_error_text = trunc_reason
                            # 截断的输出是废的：只落「哪次、为什么失败、烧了多少」，
                            # 不落正文（一次 32k 的输出是几十万字符，且不可用）。
                            _close_attempt(
                                "TRUNCATED",
                                trunc_reason,
                                finish_reason=finish_reason,
                                input_tokens=input_tokens,
                                output_tokens=output_tokens,
                                reasoning_tokens=reasoning_tokens,
                                content_tokens=content_tokens,
                            )
                            await asyncio.sleep(0.5)
                            continue
                        last_status = "TRUNCATED"
                        last_error_text = trunc_reason
                        attempt_classified = True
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
                            last_failure = "empty"
                            last_status = "EMPTY"
                            last_error_text = "模型返回空内容"
                            _close_attempt(
                                "EMPTY",
                                last_error_text,
                                finish_reason=finish_reason,
                                input_tokens=input_tokens,
                                output_tokens=output_tokens,
                                reasoning_tokens=reasoning_tokens,
                                content_tokens=content_tokens,
                            )
                            await asyncio.sleep(0.5)
                            continue
                        last_status = "EMPTY"
                        last_error_text = "模型返回空内容"
                        attempt_classified = True
                        raise empty_err

                    # 思考吃掉正文：12k 思考 token 换 419 正文 token，原样重试只是再想一遍
                    if _is_reasoning_heavy(
                        reasoning_tokens=reasoning_tokens,
                        content_tokens=content_tokens,
                        content=content,
                    ):
                        if attempt < max_retries:
                            logger.warning(
                                "[ModelGateway] %s 思考过重 (reasoning=%d, content=%d, 第 %d 次)，"
                                "关闭 thinking 后重试",
                                node,
                                reasoning_tokens,
                                content_tokens,
                                attempt + 1,
                            )
                            last_failure = "reasoning_heavy"
                            last_status = "ERROR"
                            last_error_text = (
                                f"思考过重：思考 {reasoning_tokens} tokens，正文只有 "
                                f"{content_tokens} tokens"
                            )
                            # 这一次的输出是完整的（没被截断），照实记录。
                            _close_attempt(
                                "ERROR",
                                last_error_text,
                                content=content,
                                finish_reason=finish_reason,
                                input_tokens=input_tokens,
                                output_tokens=output_tokens,
                                reasoning_tokens=reasoning_tokens,
                                content_tokens=content_tokens,
                            )
                            await asyncio.sleep(0.3)
                            continue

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
                                last_status = "ERROR"
                                last_error_text = f"输出无法解析：{err_to_raise}"
                                # 模型是完整吐完了的（没被截断），照实记录——哪怕
                                # 格式错了，那也是排查的原始证据。
                                _close_attempt(
                                    "ERROR",
                                    last_error_text,
                                    content="" if is_length_truncated else content,
                                    finish_reason=finish_reason,
                                    input_tokens=input_tokens,
                                    output_tokens=output_tokens,
                                    reasoning_tokens=reasoning_tokens,
                                    content_tokens=content_tokens,
                                )
                                await asyncio.sleep(0.5)
                                continue
                            else:
                                last_status = "ERROR"
                                last_error_text = f"输出无法解析：{err_to_raise}"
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
                        # 与 `begin_llm_call()` 保持一致：日志里应该是**真正发出去**
                        # 的 messages（含网关注入的思考收敛指令）。两处不一致时，
                        # 同一 entry_id 的 PENDING 记录和完成记录会显示不同的输入。
                        messages=outbound_messages,
                        parameters=_params_now(),
                        raw_content=content,
                        parsed_json=parsed_to_return,
                        finish_reason=finish_reason,
                        # 记**这一次尝试**的耗时：整次调用的总耗时在任务行（elapsed_ms）
                        # 上，日志行若写总数，第 2 次尝试会显示成第 1、2 次之和。
                        latency_ms=int((time.perf_counter() - attempt_start) * 1000),
                        input_tokens=input_tokens,
                        output_tokens=output_tokens,
                        reasoning_tokens=reasoning_tokens,
                        content_tokens=content_tokens,
                        status="SUCCESS" if not is_length_truncated else "TRUNCATED",
                        entry_id=attempt_entry_id,
                    )
                    _finish_task("succeeded")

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

            except TaskCancelled:
                # 作者终止：这次调用必须以「已终止」收尾，而不是永远停在 PENDING。
                # 任务行就是日志行——状态不落终态的话，列表里会一直显示
                # 「进行中 / 已等待 N 秒」，N 还会一直涨。
                #
                # 为什么单独写一个 `except TaskCancelled`：它继承 BaseException
                # （见 `errors.py`，为了让全项目 100 多处 `except Exception` 放过它），
                # 所以下面的 `except Exception` 根本不会接住它。这里接一次不是为了
                # 拦住取消，而是为了在抛出去之前把记录落完整。
                #
                # 输入输出照旧完整落盘：终止的只是模型调用，不是记录。
                # `messages` 是真正发出去的那份（含网关收敛指令），
                # `raw_content` 是断线前已经收到的部分（通常为空）。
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
                    parameters=_params_now(),
                    raw_content=last_content,
                    latency_ms=int((time.perf_counter() - attempt_start) * 1000),
                    status="CANCELLED",
                    error="作者终止了本次任务",
                    entry_id=attempt_entry_id,
                )
                _finish_task("cancelled")
                raise

            except asyncio.CancelledError:
                # 客户端断开 / 进程退出：不是作者点的终止，但这次尝试同样必须有
                # 终态——否则文件里那行 PENDING 会永远是最后一行，面板只能靠
                # 「进程里查不到这个 id」推断成 ABANDONED。
                #
                # `CancelledError` 继承 BaseException，下面的 `except Exception`
                # 接不住它。这里不能 await（再被取消一次会把记录也丢掉），
                # 所以只写日志、不记 usage。
                if attempt_entry_id and is_pending(attempt_entry_id):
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
                        parameters=_params_now(),
                        raw_content=last_content,
                        latency_ms=int((time.perf_counter() - attempt_start) * 1000),
                        status="ABANDONED",
                        error="请求被中断（客户端断开或进程退出）",
                        entry_id=attempt_entry_id,
                    )
                _finish_task("failed", "请求被中断（客户端断开或进程退出）")
                raise

            except Exception as exc:
                last_exception = exc
                # 只有与 response_format 无关的 HTTP 400（例如传参非法）不重试，直接抛出。
                # 抛之前必须把这次尝试收尾：旧实现直接 raise，绕过了下面的兜底写入，
                # 于是每次 400 都会在日志里留下一条永远 PENDING 的记录。
                if (
                    isinstance(exc, RuntimeError)
                    and "HTTP 400" in str(exc)
                    and "response_format" not in str(exc)
                ):
                    last_error_text = f"{type(exc).__name__}: {exc!s}"[:300]
                    # 400 有可能是在抱怨**我们自己加的**思考扩展字段（换一台网关就
                    # 可能不认 `reasoning_effort` / `thinking_budget`）。这些字段全
                    # 是锦上添花，摘掉它们重试一次，比让整次调用失败好。
                    stripped = [k for k in THINKING_EXTENSION_KEYS if k in payload]
                    if stripped and attempt < max_retries:
                        for k in stripped:
                            payload.pop(k, None)
                        # 必须清掉 last_failure：下一轮开头的 `_degrade_payload()`
                        # 会按上一次的失败类型把 `reasoning_effort` / `enable_thinking`
                        # 重新塞回去，刚摘掉的字段立刻又回来了。
                        last_failure = ""
                        logger.warning(
                            "[ModelGateway] %s HTTP 400，摘掉思考扩展字段后重试：%s",
                            node,
                            ", ".join(stripped),
                        )
                        _close_attempt("ERROR", last_error_text)
                        await asyncio.sleep(0.5)
                        continue
                    _close_attempt("ERROR", last_error_text)
                    _finish_task("failed", last_error_text)
                    raise
                if attempt < max_retries:
                    logger.warning(
                        "[ModelGateway] %s 请求或解析异常 (第 %d 次，最多重试 %d 次): %s。正在自动重试...",
                        node,
                        attempt + 1,
                        max_retries,
                        exc,
                    )
                    if not attempt_classified:
                        # 超时与其它异常分开记：超时该重试或换端点，截断该降档。
                        last_status = (
                            "TIMEOUT" if isinstance(exc, httpx.TimeoutException) else "ERROR"
                        )
                        last_error_text = f"{type(exc).__name__}: {exc!s}"[:300]
                    _close_attempt(last_status, last_error_text)
                    await asyncio.sleep(0.5)
                    continue
                if not attempt_classified:
                    last_status = (
                        "TIMEOUT" if isinstance(exc, httpx.TimeoutException) else "ERROR"
                    )
                    last_error_text = f"{type(exc).__name__}: {exc!s}"[:300]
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
                parameters=_params_now(),
                raw_content=fb_content or last_content,
                parsed_json=fb_parsed,
                latency_ms=latency_ms,
                input_tokens=sum(len(m.get("content", "")) for m in messages),
                output_tokens=len(fb_content),
                status="FALLBACK",
                error=err_msg,
                entry_id=attempt_entry_id,
            )
            # 兜底也是「跑完了」：作者能拿到结果，任务不该挂在运行中。
            _finish_task("succeeded", err_msg)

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
            parameters=_params_now(),
            # 截断的输出是废的，不落正文；其它失败（格式不对、超时）照实记录。
            raw_content="" if last_status == "TRUNCATED" else last_content,
            latency_ms=int((time.perf_counter() - attempt_start) * 1000),
            status=last_status or "ERROR",
            error=err_msg,
            entry_id=attempt_entry_id,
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
        _finish_task("failed", err_msg)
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
        reasoning_effort_cap: str | None = None,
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
            reasoning_effort_cap=reasoning_effort_cap,
            **kwargs,
        )


model_gateway = ModelGateway()

