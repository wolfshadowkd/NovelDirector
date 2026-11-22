"""Baseline Contract v0：把 Kernel 与 Bible 编译成**可执行约束**（Stage 4 方案）。

三者回答的问题不同，所以谁也不能替代谁：

    Story Kernel   这是什么故事？      故事核心定义
    Novel Bible    世界和人物是什么样？  设定事实与规则
    Novel Contract 后续必须遵守什么？    可执行约束

Contract **不重复存储** Kernel / Bible。每条规则只记 `source_refs`（指向
`kernel.story_premise`、`bible.ability_systems[0].core_function` 这样的字段路径）。
于是作者改了一条设定，系统能顺着引用找出受影响的规则重新评估，
而不是把两份长文本再喂给模型，让它自己「看看有没有冲突」。

## 本阶段只编译基础约束

不生成卷、章、Arc、伏笔位置这类规划约束——那些依赖完整的 Plan，属于
Contract v1 的编译范围（见 `contract_compiler.compile_plan_v1`）。

## 四种约束不能混用

`hard` 会被闸门阻断；`soft` 需要文学判断，只能警告或要求解释；
`conditional` 必须写清生效条件；`unknown_guardist` 保护的是「还不知道」，
用来挡住把 AI 推断当成事实写进 Canon 的行为在城市。
把它们统一成一个「重要程度」，就会让模型把「幽默与悬疑保持平衡」也编译成
阻断条件——那一刻闸门就只剩误报了。

## status 与 severity 是两个维度

- `status`：这条规则**是否得到作者确认**（proposed / confirmed / rejected）。
- `severity`：**违反了会怎样**（blocking / warning / advisory）。

一条作者确认过的
`soft` 规则，仍然是 warning：确认的只是「我要这条要求」，
不是「它可以被机器确定性判定」。
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from app.core.errors import HardValidationFailed
from app.services.model_gateway import GatewayResponse, model_gateway

logger = logging.getLogger("noveldirector.contract_compiler")

CONTRACT_VERSION = "0.1"
CONTRACT_TYPE = "baseline"

#: 规则类别（方案 §5）。只允许这七种：多一种就会有人往里塞章级要求。
CATEGORIES = (
    "story_identity",
    "world_fact",
    "character",
    "narrative",
    "reader_promise",
    "information",
    "unknown",
)

RULE_TYPES = ("hard", "soft", "conditional", "unknown_guard")
SEVERITIES = ("blocking", "warning", "advisory")
STATUSES = ("proposed", "confirmed", "rejected")
SOURCES = ("user_input", "ai_inferred", "derived")
VALIDATION_METHODS = ("deterministic", "semantic", "manual")

#: 只有这几种组合能真的被闸门阻断。其余「写成 blocking」都是空话：
#: `soft` 需要文学判断，`manual` 要靠作者看，不可能在提交时自动拦人。
_BLOCKING_ALLOWED = {
    ("hard", "deterministic"),
    ("unknown_guard", "deterministic"),
}


def _text(value: Any, limit: int = 600) -> str:
    out = str(value or "").strip()
    if len(out) > limit:
        out = out[: limit - 1].rstrip() + "…"
    return out


def _rule_id(raw: Any) -> str:
    """稳定标识：模型给了就用，没给就留空——**不替它按顺序编**。

    按顺序编的 id（CR-001、CR-002）在这里看起来稳定，但用户删掉一条之后
    后面全部重排，版本对账就对不上号了。没有 id 的规则由调用方按
    内容哈希补一个，那才是真的稳定。
    """
    return _text(raw, 64)


def normalize_contract(raw: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """规整 Contract v0 文档，返回 `(document, problems)`。

    保存时不抛错：问题交回去（与 Kernel/Bible 同一条纪律）。
    """
    raw = raw if isinstance(raw, dict) else {}

    scope = raw.get("compilation_scope")
    compilation_scope = scope if isinstance(scope, dict) else {}

    rules: list[dict[str, Any]] = []
    for item in raw.get("rules") or []:
        if not isinstance(item, dict):
            continue
        rule_type = str(item.get("rule_type") or "").strip()
        if rule_type not in RULE_TYPES:
            rule_type = "soft"
        severity = str(item.get("severity") or "").strip()
        if severity not in SEVERITIES:
            severity = _default_severity(rule_type)
        category = str(item.get("category") or "").strip()
        if category not in CATEGORIES:
            category = "narrative"
        status = str(item.get("status") or "").strip()
        if status not in STATUSES:
            status = "proposed"
        source = str(item.get("source") or "").strip()
        if source not in SOURCES:
            source = "ai_inferred"

        validation_raw = item.get("validation")
        validation_raw = validation_raw if isinstance(validation_raw, dict) else {}
        method = str(validation_raw.get("method") or "").strip()
        if method not in VALIDATION_METHODS:
            method = "semantic"

        condition = item.get("condition")
        condition = _text(condition) or None

        rules.append(
            {
                "rule_id": _rule_id(item.get("rule_id")),
                "category": category,
                "rule_type": rule_type,
                # severity 与 rule_type 不一致时按类型纠正，见 `_default_severity`
                "severity": _coerce_severity(rule_type, severity, method),
                "statement": _text(item.get("statement")),
                "scope": _text(item.get("scope")),
                "condition": condition,
                "source_refs": [
                    _text(ref, 200)
                    for ref in (item.get("source_refs") or [])
                    if _text(ref, 200)
                ],
                "status": status,
                "source": source,
                "validation": {
                    "method": method,
                    "criterion": _text(validation_raw.get("criterion")),
                },
            }
        )

    unresolved: list[dict[str, str]] = []
    for item in raw.get("unresolved_constraints") or []:
        if not isinstance(item, dict):
            continue
        topic = _text(item.get("topic"), 200)
        if not topic:
            continue
        unresolved.append(
            {
                "topic": topic,
                "reason": _text(item.get("reason")),
                "impact": _text(item.get("impact")),
            }
        )

    policy_raw = raw.get("change_policy")
    policy_raw = policy_raw if isinstance(policy_raw, dict) else {}
    change_policy = {
        key: _text(policy_raw.get(key))
        for key in (
            "confirmed_rule_change",
            "proposed_rule_handling",
            "unknown_fact_handling",
        )
    }

    document = {
        "contract_version": CONTRACT_VERSION,
        "contract_type": CONTRACT_TYPE,
        "compilation_scope": compilation_scope,
        "rules": rules,
        "unresolved_constraints": unresolved,
        "change_policy": change_policy,
    }
    return document, contract_problems(document)


def _default_severity(rule_type: str) -> str:
    return {
        "hard": "blocking",
        "unknown_guard": "blocking",
        "soft": "warning",
        "conditional": "advisory",
    }.get(rule_type, "warning")


def _coerce_severity(rule_type: str, severity: str, method: str) -> str:
    """挡住「soft 却声明 blocking」这类自欺。

    声明的重要性不改事实：`soft` 要人做文学判断，机器判定不了；
    `manual` 要作者点头，提交时也拦不住。它们写 blocking 只会让作者以为
    有台机器在管，实际每次都得人工放行。
    """
    if severity not in ("blocking", "warning", "advisory"):
        return _default_severity(rule_type)
    if severity == "blocking" and (rule_type, method) not in _BLOCKING_ALLOWED:
        return "warning"
    return severity


def _walk_paths(value: Any, prefix: str = "") -> list[str]:
    """把一个文档摊平成字段路径清单（`bible.ability_systems.0.name` 这种）。"""
    paths: list[str] = []
    if isinstance(value, dict):
        for key, item in value.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            paths.append(path)
            paths.extend(_walk_paths(item, path))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            path = f"{prefix}.{index}"
            paths.append(path)
            paths.extend(_walk_paths(item, path))
    return paths


def _ref_exists(ref: str, kernel_paths: set[str], bible_paths: set[str]) -> bool:
    """来源引用能不能落到 Kernel 或 Bible 的某个真实字段上。

    允许「引到组」而不是「引到叶子」：`bible.ability_systems` 在讲一组能力规则，
    目标读者能读懂它指的是哪部分。但 `bible.nonsense` 落不到任何字段上 ——
    那是一条**没有来源**的规则，正是本阶段要拦的东西（方案 §2 第 10 条）。
    """
    return ref in kernel_paths or any(
        path == ref or path.startswith(ref + ".") for path in bible_paths
    )


#: `characters[0].stable_traits` 这种下标写法。模型天然会这样写，
#: 而我们的路径集是点号分段的——不转换就会被判成「引用了不存在的字段」。
_INDEX = re.compile(r"\[(\d+)\]")


def _strip_indices(path: str) -> str:
    """去掉路径里的数字段：`bible.characters.0.name` → `bible.characters.name`。

    与 `bible_paths()` 的口径一致：数组下标不参与引用身份，作者调换顺序
    不该让引用白断一次。
    """
    parts = [part for part in path.split(".") if part and not part.isdigit()]
    return ".".join(parts)


def _resolve_ref(ref: str, kernel_paths: set[str], bible_paths: set[str]) -> str:
    """把模型写的来源引用补成可校验的完整路径。

    模型几乎不会按我们的约定写前缀：它写 `world.setting`、`characters[0]`、
    `narrative_engine.core_mechanism`——意思完全正确，只是少了 `bible.` /
    `kernel.`。把这些一律判成「引用不存在的字段」，等于把正确输出当错误退回。

    解析顺序：已带前缀的原样保留；否则先试 kernel（更短的路径集），再试 bible。
    两边都落不到才保持原样，交给 `_ref_problems` 报出来。
    """
    cleaned = _strip_indices(_INDEX.sub(r".\1", str(ref or "").strip()))
    if not cleaned:
        return ""
    if cleaned.startswith(("kernel.", "bible.")):
        return cleaned

    # 模型给文档起的前缀五花八门：`novel.`、`novel_bible.`、`world.`，还会叠成
    # `world.world.setting`。枚举别名永远漏一个，所以改成**逐段丢弃再试**：
    # 从「原样」开始，每次去掉最前面一段，谁先落到真实字段上就用谁。
    # 先试长的保证不会把 `world.setting` 误降成 `setting`。
    segments = [part for part in cleaned.split(".") if part]
    for drop in range(len(segments)):
        candidate = ".".join(segments[drop:])
        if not candidate:
            break
        for prefix in ("kernel.", "bible."):
            if _ref_exists(prefix + candidate, kernel_paths, bible_paths):
                return prefix + candidate
    return cleaned

def _resolve_source_refs(
    document: dict[str, Any], kernel_paths: set[str], bible_paths: set[str]
) -> None:
    """就地规范化所有规则的 source_refs。"""
    for rule in document.get("rules") or []:
        refs = [_resolve_ref(ref, kernel_paths, bible_paths) for ref in rule.get("source_refs") or []]
        rule["source_refs"] = [ref for ref in refs if ref]



#: 阶段性措辞。方案点名：「好友现阶段无法获救」不得扩大为「好友永远不可能获救」。
_ABSOLUTE_MARKERS = ("永远", "永久", "再也不可能", "绝不可能", "绝对不能", "从此不能")

#: 会把阶段现象写成永久规则的限定词。
_STAGE_MARKERS = ("现阶段", "目前", "当前", "本卷", "本轮", "暂时")


def contract_problems(
    document: dict[str, Any],
    *,
    kernel_paths: set[str] | None = None,
    bible_paths: set[str] | None = None,
) -> list[dict[str, str]]:
    """确定性自检。空列表 = 干净；非空 = 需要定向重试。

    只做字符串与结构判定，不调模型——可复现、可写测试。
    传入 `kernel_paths` / `bible_paths` 时额外校验 source_refs 真的落得到字段上。
    """
    problems: list[dict[str, str]] = []
    rules = document.get("rules") or []

    if not rules:
        problems.append({"rule_id": "", "issue": "一条规则都没有编译出来"})

    seen: dict[str, str] = {}
    for rule in rules:
        rule_id = str(rule.get("rule_id") or "")
        statement = str(rule.get("statement") or "")
        rule_type = str(rule.get("rule_type") or "")
        validation = rule.get("validation") or {}
        method = str(validation.get("method") or "")

        if not statement:
            problems.append({"rule_id": rule_id, "issue": "statement 为空"})


        # 1. 没有来源 = 凭空造的约束
        refs = rule.get("source_refs") or []
        if not refs:
            problems.append(
                {"rule_id": rule_id, "issue": "没有 source_refs：约束必须能追溯到 Kernel 或 Bible"}
            )
        elif kernel_paths is not None and bible_paths is not None:
            dangling = [
                ref for ref in refs if not _ref_exists(str(ref), kernel_paths, bible_paths)
            ]
            if dangling:
                problems.append(
                    {
                        "rule_id": rule_id,
                        "issue": f"source_refs 引用了不存在的字段：{'、'.join(dangling)}",
                    }
                )

        # 2. 同一 rule_id 出现两次：下游按 id 索引会互相覆盖
        if rule_id in seen:
            problems.append({"rule_id": rule_id, "issue": "rule_id 重复"})
        seen[rule_id] = statement

        # 3. blocking 只允许两种能被机器判定的组合
        if rule.get("severity") == "blocking" and (rule_type, method) not in _BLOCKING_ALLOWED:
            problems.append(
                {
                    "rule_id": rule_id,
                    "issue": (
                        f"severity=blocking 与 rule_type={rule_type}/validation={method} 冲突："
                        "这条机器判不了，只能 warning 或 advisory"
                    ),
                }
            )

        # 4. conditional 必须有 condition，否则就是一条没写范围的硬规则
        if rule_type == "conditional" and not rule.get("condition"):
            problems.append(
                {"rule_id": rule_id, "issue": "rule_type=conditional 但没有 condition"}
            )

        # 5. unknown_guard 不得替未知写出一个答案
        if rule_type == "unknown_guard":
            criterion = str(validation.get("criterion") or "")
            if any(marker in criterion for marker in _ABSOLUTE_MARKERS) and not any(
                marker in statement for marker in _STAGE_MARKERS
            ):
                problems.append(
                    {
                        "rule_id": rule_id,
                        "issue": "unknown_guard 的语气是绝对禁令：未知保护应限定当前范围，不要写成永久事实",
                    }
                )

        # 6. 硬规则不得依赖「读者承诺」这种文学判断
        if rule.get("category") == "reader_promise" and rule_type == "hard":
            problems.append(
                {
                    "rule_id": rule_id,
                    "issue": "读者承诺不能编译成 hard 规则：它描述阅读体验，不是世界事实",
                }
            )

    return problems



def _ref_problems(
    document: dict[str, Any],
    raw: dict[str, Any],
    kernel: set[str],
    bible: set[str],
) -> list[dict[str, str]]:
    """校验 source_refs 真的指向 Kernel / Bible 里存在的字段路径。

    有来源的约束才能被追踪：作者改了 Bible 的能力设定，系统要能顺着引用
    找出「哪几条契约现在过期了」。指向不存在的路径 = 追踪链断了。
    """
    raw_rules = raw.get("rules") if isinstance(raw.get("rules"), list) else []
    problems: list[dict[str, str]] = []
    for index, rule in enumerate(document["rules"]):
        refs = rule.get("source_refs") or []
        source_rule = raw_rules[index] if index < len(raw_rules) else {}
        provided = source_rule.get("source_refs") if isinstance(source_rule, dict) else None
        if not provided:
            continue
        dangling = [ref for ref in refs if not _ref_exists(ref, kernel, bible)]
        if dangling:
            problems.append(
                {
                    "rule_id": rule["rule_id"],
                    "issue": f"source_refs 指向不存在的字段：{'、'.join(dangling)}",
                }
            )
    return problems


# ---------------------------------------------------------------------------
# 提示词：Stage 4 方案原文
# ---------------------------------------------------------------------------
CONTRACT_SYSTEM_PROMPT = """你是商业网络小说创作系统的 Baseline Contract Compiler。

## 1. 任务

根据已确认的 Story Kernel 和 Novel Bible，编译基础创作契约 Baseline Contract v0。

Contract 将故事定义和设定转化为后续创作可执行、可追踪、可校验的约束。

只编译基础约束，不生成章节、卷、Arc 或伏笔位置等规划约束。

## 2. 编译原则

1. 不创造 Kernel 和 Bible 中不存在的新事实。
2. 不将 AI 推断自动转化为硬规则。
3. 用户明确确认的故事要求优先。
4. 区分客观事实、叙事要求、读者承诺和未知信息。
5. 不将读者承诺误定义为世界硬规则。
6. 不将阶段性现象扩大为永久性规则。
7. 对未知设定建立保护约束，禁止未经确认的事实写入。
8. 每条规则必须有明确的适用范围和可识别的违反条件。
9. 无法自动判断的文学质量要求只能进行辅助评估，不得伪装成确定性校验。
10. 每条规则必须引用其来源字段。
11. 来源信息与规则确认状态分别管理。
12. 不重复存储完整 Kernel 或 Bible。
13. 不因缺少规则而虚构约束。
14. 对来源冲突、规则冲突和无法确定的约束保留待处理状态。
15. 思考与推演收敛硬约束（Thinking Discipline）：
    - 聚焦契约规则提炼：思考过程紧扣可执行、可判定的硬门禁规则提炼，严禁在思考中逐条复述或抄写 Kernel 和 Bible 的原始世界观长文本。
    - 内部思考控制在 1500~2500 字以内：快速敲定核心红线与保护门禁即可。
    - 严禁在思考过程中提前起草完整 JSON 草稿或伪代码；想清各规则定义后立刻结束思考，直接输出最终合法 JSON。

## 3. 约束类型

rule_type 仅允许：

- hard：确定性硬约束，违反时阻断提交。
- soft：创作指导约束，违反时警告或要求解释。
- conditional：满足明确条件时生效。
- unknown_guard：保护未知信息，禁止擅自确定。

severity 仅允许：

- blocking：阻断提交。
- warning：警告。
- advisory：仅供参考。

## 4. 元数据

每条规则必须包含：

- status：proposed | confirmed | rejected
- source：user_input | ai_inferred | derived

注意：
status 表示规则是否得到用户确认，不代表来源事实是否已经确认。

## 5. 输出 JSON Schema

{
  "contract_version": "0.1",
  "contract_type": "baseline",
  "compilation_scope": {},
  "rules": [
    {
      "rule_id": "",
      "category": "story_identity | world_fact | character | narrative | reader_promise | information | unknown",
      "rule_type": "hard | soft | conditional | unknown_guard",
      "severity": "blocking | warning | advisory",
      "statement": "",
      "scope": "",
      "condition": null,
      "source_refs": [],
      "status": "proposed | confirmed | rejected",
      "source": "user_input | ai_inferred | derived",
      "validation": {
        "method": "deterministic | semantic | manual",
        "criterion": ""
      }
    }
  ],
  "unresolved_constraints": [
    {
      "topic": "",
      "reason": "",
      "impact": ""
    }
  ],
  "change_policy": {
    "confirmed_rule_change": "",
    "proposed_rule_handling": "",
    "unknown_fact_handling": ""
  }
}

## 6. 字段要求

- compilation_scope：本次契约覆盖范围。
- rules：可执行创作约束。
- source_refs：引用 Kernel 或 Bible 的具体字段路径。
- condition：条件约束的生效条件，无条件时为 null。
- validation.method：
  deterministic 表示可通过结构化规则确定性检查；
  semantic 表示需要模型语义判断；
  manual 表示需要作者确认。
- unresolved_constraints：当前无法安全编译的关键约束。
- change_policy：后续修改规则时的处理原则。

## 7. 输出限制

只保留有明确下游价值的规则。
不得将每个 Kernel 字段机械复制为 Contract Rule。
不得生成 Plan 层约束。
不得虚构未定义的世界规则。
严格遵守 JSON Schema，只输出合法 JSON。

## 8. 输出形状（最容易错，先看这一节）

- 顶层必须是一个 JSON **对象**：第一个字符是 `{`，最后一个字符是 `}`。
- **绝不能输出数组**（不能以 `[` 开头），也不能把规则数组直接当作整个输出。
- 规则放在 `rules` 数组里；`rules` 只是这个对象的一个字段。
- 不要输出代码块标记（```）、标题、说明文字或 `{"type":"text",...}` 这类包装。

最小合法形状（字段名一字不差，值可以换成你的内容）：

{
  "contract_version": "0.1",
  "contract_type": "baseline",
  "compilation_scope": {"stage": "baseline_v0", "covers": ["story_identity"]},
  "rules": [
    {
      "rule_id": "CR-001",
      "category": "story_identity",
      "rule_type": "soft",
      "severity": "warning",
      "statement": "……",
      "scope": "全书",
      "condition": null,
      "source_refs": ["kernel.story_premise"],
      "status": "proposed",
      "source": "derived",
      "validation": {"method": "semantic", "criterion": "……"}
    }
  ],
  "unresolved_constraints": [],
  "change_policy": {
    "confirmed_rule_change": "……",
    "proposed_rule_handling": "……",
    "unknown_fact_handling": "……"
  }
}
"""

CONTRACT_USER_PROMPT = """根据以下资料编译 Baseline Contract v0。

## Story Kernel
{story_kernel}

## Novel Bible
{novel_bible}

## 用户已确认的关键决策
{confirmed_decisions}

## 编译要求

1. 只编译当前已具备依据的基础创作约束。
2. 将故事身份、客观事实、人物要求、叙事要求、读者承诺和未知信息分别处理。
3. 严格区分 hard、soft、conditional 和 unknown_guard。
4. 对每条规则提供来源字段引用和校验方式。
5. 不把好友现阶段无法获救扩大为永久不可改变。
6. 不擅自确定手表机制、末世成因和好友死亡的具体原因。
7. 不将未确认的 AI 推断编译成 confirmed 规则。
8. 暂时无法编译的内容进入 unresolved_constraints。
9. 严格遵循 System Prompt 中的 JSON Schema。
"""


def _json_block(value: Any) -> str:
    """把 dict/list 渲染成缩进 JSON；空值给「未提供」。"""
    if not value:
        return "（未提供）"
    if isinstance(value, str):
        return value.strip() or "（未提供）"
    try:
        return json.dumps(value, ensure_ascii=False, indent=2)
    except (TypeError, ValueError):
        return str(value)


#: 放在**用户消息最末**的输出形状约束。
#:
#: 为什么不能只写在 system prompt 里：实测本地模型（Qwen3.6-35B + omlx）在长
#: system prompt 之后会「忘掉」最后一段格式要求，转而输出 `[1.0]`、`[{"type":
#: "text",...}]` 这类数组外壳；同样的内容放到用户消息末尾，两次都稳定给出
#: 合法对象。位置比措辞更管用。
_OUTPUT_SHAPE_TAIL = """

## 最后一步：只输出一个 JSON 对象

- 第一个字符是 `{`，最后一个字符是 `}`；**不要数组、不要代码块、不要解释**。
- 规则放在 `rules` 里，`rules` 只是对象的一个字段。

{
  "contract_version": "0.1",
  "contract_type": "baseline",
  "compilation_scope": {"stage": "baseline_v0", "covers": ["story_identity"]},
  "rules": [
    {
      "rule_id": "CR-001",
      "category": "story_identity",
      "rule_type": "soft",
      "severity": "warning",
      "statement": "……",
      "scope": "全书",
      "condition": null,
      "source_refs": ["kernel.story_premise"],
      "status": "proposed",
      "source": "derived",
      "validation": {"method": "semantic", "criterion": "……"}
    }
  ],
  "unresolved_constraints": [],
  "change_policy": {
    "confirmed_rule_change": "……",
    "proposed_rule_handling": "……",
    "unknown_fact_handling": "……"
  }
}"""


def build_contract_prompt(
    *,
    kernel: dict[str, Any] | None = None,
    bible: dict[str, Any] | None = None,
    confirmed_decisions: list[str] | str | None = None,
) -> str:
    """按 Baseline Contract Compilation 模板拼提示词。

    空值写「未提供」而不是空串：空小节会让模型以为这一块没人管，
    然后自己补一条看起来很合理的硬规则。
    """
    if isinstance(confirmed_decisions, list):
        decisions = "\n".join(
            f"- {str(item).strip()}"
            for item in confirmed_decisions
            if str(item).strip()
        )
    else:
        decisions = str(confirmed_decisions or "").strip()
    return CONTRACT_USER_PROMPT.format(
        story_kernel=_json_block(kernel),
        novel_bible=_json_block(bible),
        confirmed_decisions=decisions or "（未提供）",
    )


def kernel_paths(kernel: dict[str, Any] | None) -> set[str]:
    """Kernel 文档的合法来源路径，形如 `kernel.story_premise`。"""
    return {f"kernel.{path}" for path in _walk_paths(kernel or {})}


def bible_paths(bible: dict[str, Any] | None) -> set[str]:
    """Bible 文档的合法来源路径，形如 `bible.ability_systems.core_function`。

    数组下标被抹掉：同一条规则引用第 0 条还是第 1 条能力体系，都是同类来源，
    按位置引用只会让作者调换顺序时白断一次引用。
    """
    paths: set[str] = set()
    for path in _walk_paths(bible or {}):
        parts = [part for part in path.split(".") if not part.isdigit()]
        paths.add("bible." + ".".join(parts))
    return paths


async def _commit_usage(session: Any) -> None:
    """落盘 usage 记录。与开书向导同一条约定：记账失败不拖垮主流程。"""
    if session is None:
        return
    try:
        await session.commit()
    except Exception:  # noqa: BLE001
        await session.rollback()


def _looks_like_rule(item: Any) -> bool:
    """一条规则长什么样：有 statement 或 rule_type 就算。"""
    return isinstance(item, dict) and ("statement" in item or "rule_type" in item)


def _parse_json_text(value: Any) -> Any:
    """把「JSON 装在字符串里」的那层拆掉；拆不出来就原样返回。"""
    if not isinstance(value, str):
        return value
    text = value.strip()
    if not text.startswith(("{", "[")):
        return value
    try:
        return json.loads(text)
    except ValueError:
        return value


def _coerce_payload(payload: Any) -> dict[str, Any] | None:
    """把模型给的 JSON 收敛成契约文档。

    实测本地模型有四种「差一点」的返回，全都要接住——不接就等于这次生成白跑：

    1. 正确对象 `{rules: [...]}`；
    2. 只给规则数组 `[{rule_id...}, ...]`（`response_format=json_object` 的
       语法约束下模型偶尔仍会这样起头，然后被截断）；
    3. 内容块包装 `[{"type": "text", "text": "{...}"}]`（模型把 Markdown
       塞进 Anthropic 风格的内容块，正文才是真答案）；
    4. 外面再套一层 `{"contract": {...}}` / `{"data": {...}}`。

    返回 `None` 表示「确实没有可用的契约」——由调用方决定重试还是报错。
    """
    payload = _parse_json_text(payload)

    # 4. 套了一层外壳
    if isinstance(payload, dict):
        for key in ("contract", "data", "result", "output"):
            inner = _parse_json_text(payload.get(key))
            if isinstance(inner, dict) and "rules" in inner:
                return inner

    # 3. 内容块数组：正文在 text 里
    if isinstance(payload, list):
        for item in payload:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                inner = _parse_json_text(item["text"])
                if isinstance(inner, dict) and "rules" in inner:
                    return inner
                if isinstance(inner, list) and any(_looks_like_rule(x) for x in inner):
                    return {"rules": inner}
            # 1'. 数组里夹着一个完整对象
            if isinstance(item, dict) and "rules" in item:
                return item
        # 2. 整个数组就是规则列表
        if payload and all(_looks_like_rule(item) for item in payload):
            return {"rules": payload}

    if not isinstance(payload, dict):
        return None

    nested = _parse_json_text(payload.get("content"))
    if isinstance(nested, dict) and "rules" in nested:
        return nested
    return payload



async def compile_kernel_to_contract(
    *,
    kernel: dict[str, Any],
    bible: dict[str, Any] | None = None,
    confirmed_decisions: list[str] | str | None = None,
    session: Any | None = None,
    user_id: str | None = None,
) -> dict[str, Any]:
    """按 Stage 4 方案把 Kernel（+ Bible）编译成 Baseline Contract v0。

    函数**不写库**：产物是作者要审阅的草案。
    """
    prompt = build_contract_prompt(
        kernel=kernel,
        bible=bible,
        confirmed_decisions=confirmed_decisions,
    )
    # 形状约束放用户消息末尾：模型对「最后一句」的服从度远高于长 system prompt。
    prompt = prompt + _OUTPUT_SHAPE_TAIL
    system_message = {"role": "system", "content": CONTRACT_SYSTEM_PROMPT}

    async def _ask(extra: str = "") -> GatewayResponse | None:
        try:
            return await model_gateway.chat_completion(
                node="contract",
                task_name="立约叙事契约 (Contract)",
                messages=[system_message, {"role": "user", "content": prompt + extra}],
                session=session,
                user_id=user_id,
                prompt_template="onboarding_contract",
                prompt_version="v1",
                # 编译要稳定、可复核：温度压低。
                temperature=0.2,
                # 一份 10 条左右的契约正文就有 5000+ token，3000 会直接截断；
                # 上限交给模型配置，别在这里写死一个小数。
                max_tokens=None,
                # 刻意**不用** response_format=json_object：本地模型的 JSON 语法
                # 约束会在长输出上把生成卡死（finish_reason=length、正文为空），
                # 而不带约束时它稳定给出合法对象。解析交给 `_coerce_payload`。
                response_format=None,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("contract: 模型调用失败或返回非 JSON：%s", exc)
            return None

    known_kernel = kernel_paths(kernel)
    known_bible = bible_paths(bible or {})

    attempts = (
        "",
        (
            "\n\n【重试】上一次的输出不合格。只输出一个 JSON **对象**："
            "第一个字符必须是 `{`，不能是 `[`；不要代码块、不要说明文字、"
            "不要 {\"type\":\"text\"} 这类包装。"
            "顶层必须包含 rules 与 unresolved_constraints；"
            "每条规则的 source_refs 只能引用上面实际存在的字段路径。"
        ),
    )
    #: 每次失败的真实原因。最后报错要照实说——「rules 为空」和「模型返回了
    #: 一段 Markdown」是两种完全不同的故障，混成一句话会让人一直查错地方。
    reasons: list[str] = []
    for index, extra in enumerate(attempts):
        res = await _ask(extra)
        await _commit_usage(session)
        if res is None:
            reasons.append("模型没有返回可解析的 JSON（空响应或非 JSON）")
            continue

        # `parsed_json` 为空但正文里有 JSON 时，正文才是真答案：
        # 网关只在 response_format 命中时才解析，别的形态它会原样放行。
        payload = _coerce_payload(res.parsed_json)
        if payload is None:
            payload = _coerce_payload(res.content)
        if payload is None:
            reasons.append(
                f"模型返回的内容不是契约 JSON（开头：{(res.content or '空').strip()[:40]!r}）"
            )
            if res.provider == "fake":
                return {
                    "contract": normalize_contract({})[0],
                    "source": "fallback",
                    "problems": [],
                }
            continue

        document, problems = normalize_contract(payload)
        # 模型写 `world.setting`、`characters[0]`，意思对但没前缀/带下标：
        # 先补全再校验，否则正确的输出会被判成「引用不存在的字段」。
        _resolve_source_refs(document, known_kernel, known_bible)
        problems = [
            *problems,
            *_ref_problems(document, payload, known_kernel, known_bible),
        ]
        if not document["rules"]:
            reasons.append("模型给了 JSON，但 rules 是空的")
            if res.provider == "fake":
                return {"contract": document, "source": "fallback", "problems": problems}
            if index + 1 < len(attempts):
                logger.info("contract: 第 %s 次没有规则，重试", index + 1)
            continue
        return {"contract": document, "source": "model", "problems": problems}

    raise HardValidationFailed(
        "模型连续两次没有给出可用的 Baseline Contract："
        f"{'；'.join(reasons) or '原因不明'}。请稍后重试；这次没有写入任何数据。",
        details={"label": "叙事契约", "reasons": reasons},
    )
