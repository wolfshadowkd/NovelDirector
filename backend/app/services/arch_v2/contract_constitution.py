"""Contract 编译器（两段编译）。

方案把 Contract 定为「创作约束的唯一权威」，并规定它不复制上游正文、只记
`source_refs`。落地时必须回答两个方案没写的问题：

1. **一条规则怎么被真正执行？** 方案只有 `validation.method: "semantic"`。
   纯语义校验既慢又不可复现，无法承担闸门。本模块给每条规则绑定判定器
   （`judge`），绑不上的显式标 `unverifiable`，绝不假装查过。
2. **Baseline 和 Structural 什么时候编译？** 方案只说「Planning 后编译完整
   契约」。这里拆成两段：
   - Baseline v0：Kernel + Bible + Genesis + Canon，Planning 之前，只读展示；
   - Structural v1：加入 Planning，与 Planning 同页确认。

产物同时写两份：
- `contract_documents`：作者读得懂的文档（带 source_refs）；
- `contract_clauses`：闸门读得懂的条款（带 judge / params）。
两份共用一个版本号，一起升、一起确认。
"""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.arch_v2 import authority, documents
from app.services.arch_v2 import context as context_service
from app.services.arch_v2.authority import STORY_BIBLE, STORY_KERNEL, STORY_PLANNING
from app.services.common import json_dumps
from app.services.contract import (
    ENTITY_PREFIX,
    HARD,
    JUDGE_NONE,
    PREFERENCE,
    SOFT,
    SOURCE_MODEL,
    STATUS_CONFIRMED,
    STRUCTURAL,
    STRUCTURAL_PREFIX,
)
from app.services.model_gateway import GatewayResponse, model_gateway

RULE_TYPES = ("hard", "structural", "soft", "preference")
SEVERITIES = ("blocking", "warning", "advisory")
ENFORCEMENT_PHASES = ("planning", "director", "commit")
VALIDATION_METHODS = ("deterministic", "structural", "semantic")
RULE_STATUSES = ("proposed", "confirmed", "deprecated")

#: rule_type -> 运行时闸门层。四类规则在闸门里只有三档强度：
#: hard 拦截、structural 需豁免、soft/preference 只记录。
LAYER_BY_TYPE = {
    "hard": HARD,
    "structural": STRUCTURAL,
    "soft": SOFT,
    "preference": PREFERENCE,
}

#: 关键词 -> 判定器。只做**保守**绑定：宁可不绑（unverifiable），
#: 也不要把「角色不能背叛」错绑成「角色必须活着」。
_JUDGE_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("死亡", "活着", "存活", "生死", "alive", "dead"), "character_alive"),
    (("知道", "认知", "信息", "情报", "knowledge", "aware"), "character_knows"),
    (("时间", "顺序", "先后", "timeline", "chronolog"), "timeline_order"),
    (("物品", "持有", "库存", "道具", "item", "inventory"), "item_available"),
    (("能力", "上限", "境界", "ceiling", "ability"), "ability_ceiling"),
    (("伏笔", "揭示", "揭露", "foreshadow", "reveal"), "foreshadow_window"),
    (("主线", "线索", "thread", "storyline"), "thread_open"),
    (("资源", "代价", "守恒", "等价交换", "resource", "conservation"), "resource_conservation"),
)

_STRUCTURAL_JUDGE_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("覆盖", "coverage", "spec"), "spec_coverage"),
    (("必须发生", "must", "关键事件"), "must_coverage"),
    (("钩子", "悬念", "hook"), "hook_planned"),
    (("完成度", "结构完整", "completion"), "structural_completion"),
)

#: 判定器 -> 闸门已有的 params 约定（knowledge 族需要在 params.check 区分）。
_JUDGE_PARAMS: dict[str, dict[str, Any]] = {
    "character_knows": {"check": "permission"},
}


# ---------------------------------------------------------------------------
# 字段路径与引用
# ---------------------------------------------------------------------------


def _kernel_paths(kernel: dict[str, Any]) -> set[str]:
    return {f"kernel.{key}" for key in (kernel or {})}


def _bible_paths(bible: dict[str, Any]) -> set[str]:
    # 用 `bible_store.flatten_paths`：它按字段名摊平（不含数组下标），
    # 与 `_normalize_ref` 剥掉下标后的形状一致，否则引用永远匹配不上。
    from app.services import bible_store

    return set(bible_store.flatten_paths(bible))


def _normalize_ref(ref: Any) -> str | None:
    """source_refs 允许字符串或对象，统一成 `kernel.x` / `bible.y`。"""
    if isinstance(ref, str):
        raw = ref.strip()
    elif isinstance(ref, dict):
        raw = str(
            ref.get("path")
            or ref.get("field_path")
            or ref.get("object_id")
            or ""
        ).strip()
        if not raw:
            object_type = str(ref.get("object_type") or "").strip()
            field_path = str(ref.get("field_path") or "").strip()
            if field_path:
                raw = f"{object_type}.{field_path}" if object_type else field_path
    else:
        return None
    if not raw:
        return None
    raw = raw.replace("[]", "")
    raw = re.sub(r"\.\d+\.", ".", raw)
    raw = re.sub(r"\.\d+$", "", raw)
    for prefix in ("kernel.", "bible."):
        if raw.startswith(prefix):
            return raw
    # 模型常给 `characters.0.identity` 这类缺前缀的路径：按 Bible 补。
    return f"bible.{raw}"


def _ref_exists(ref: str, kernel_paths: set[str], bible_paths: set[str]) -> bool:
    """允许引到组：`bible.ability_systems` 是合法引用，`bible.nonsense` 不是。"""
    if ref in kernel_paths or ref in bible_paths:
        return True
    for path in kernel_paths | bible_paths:
        if path.startswith(ref + ".") or ref.startswith(path + "."):
            return True
    return False


# ---------------------------------------------------------------------------
# 判定器绑定
# ---------------------------------------------------------------------------


def _bind_judge(rule_type: str, text: str) -> tuple[str, dict[str, Any], bool]:
    """返回 `(judge, params, enforceable)`。

    `enforceable=False` 表示这条规则今天没有确定性检查：文档照存，闸门记
    `unverifiable`。把「没判」写成「通过」比漏一条规则更危险。
    """
    haystack = text.lower()
    table = _STRUCTURAL_JUDGE_RULES if rule_type == "structural" else _JUDGE_RULES
    for keywords, judge in table:
        if any(keyword in haystack for keyword in keywords):
            prefix = STRUCTURAL_PREFIX if rule_type == "structural" else ENTITY_PREFIX
            return prefix + judge, dict(_JUDGE_PARAMS.get(judge, {})), True
    return JUDGE_NONE, {}, False


# ---------------------------------------------------------------------------
# 规整
# ---------------------------------------------------------------------------


def normalize_rule(raw: Any, index: int) -> dict[str, Any]:
    """把一条模型规则收进方案 §9.4 的字段表，越界值退回安全默认。

    两种写法都收：编译形状（`rule_name` / `rule_description` /
    结构化 `scope`）与**文档形状**（`statement` / `scope` 字符串）。本地模型
    在长提示下经常直接抄提示词里的示例，或退化成一个顶层数组；能无损接住的
    就接住，别让它变成「模型没给规则」→ 静默换成确定性基线。
    """
    if isinstance(raw, str):
        raw = {"rule_description": raw}
    item = raw if isinstance(raw, dict) else {}
    rule_type = str(item.get("rule_type") or "soft").strip().lower()
    if rule_type not in RULE_TYPES:
        rule_type = "soft"

    severity = str(item.get("severity") or "").strip().lower()
    if severity not in SEVERITIES:
        severity = {
            "hard": "blocking",
            "structural": "warning",
            "soft": "warning",
            "preference": "advisory",
        }[rule_type]

    name = str(item.get("rule_name") or item.get("name") or "").strip()
    description = str(
        item.get("rule_description") or item.get("content") or item.get("statement") or ""
    ).strip()
    if not name:
        name = (description[:24] or f"约束 {index + 1}").rstrip("，。；")
    if not description:
        description = name

    validation = item.get("validation") if isinstance(item.get("validation"), dict) else {}
    method = str(validation.get("method") or "").strip().lower()
    if method not in VALIDATION_METHODS:
        method = "semantic" if rule_type in {"soft", "preference"} else "deterministic"

    judge, params, enforceable = _bind_judge(rule_type, f"{name} {description}")
    if method == "semantic":
        # 语义规则不绑确定性判定器：它的结论只能进 warning，不能进 blocking。
        judge, params, enforceable = JUDGE_NONE, {}, False

    phases = item.get("enforcement_phase")
    if isinstance(phases, str):
        phases = [phases]
    phases = [str(p).lower() for p in (phases or []) if str(p).lower() in ENFORCEMENT_PHASES]
    if not phases:
        phases = {"hard": ["planning", "director", "commit"]}.get(rule_type, ["director"])

    # 范围的两种写法：结构化对象（给闸门）与一句范围描述（给文档）。
    # 文档形状的规则只有后者，不能因为「不是 dict」就丢掉。
    scope_raw = item.get("scope")
    if isinstance(scope_raw, str):
        scope: dict[str, Any] = {}
        scope_text = scope_raw.strip()
    else:
        scope = scope_raw if isinstance(scope_raw, dict) else {}
        scope_text = str(scope.get("text") or "").strip()
    category = str(item.get("category") or "").strip()
    if category not in DOC_CATEGORIES:
        category = ""

    refs: list[str] = []
    for ref in item.get("source_refs") or []:
        normalized = _normalize_ref(ref)
        if normalized:
            refs.append(normalized)

    status = str(item.get("status") or "proposed").strip().lower()
    if status not in RULE_STATUSES:
        status = "proposed"

    return {
        "rule_id": str(item.get("rule_id") or f"rule_{index + 1}"),
        "rule_name": name[:80],
        "rule_description": description,
        "rule_type": rule_type,
        "severity": severity,
        "category": category,
        "enforcement_phase": phases,
        "scope": {
            "object_types": [str(v) for v in (scope.get("object_types") or [])][:20],
            "entity_ids": [str(v) for v in (scope.get("entity_ids") or [])][:50],
            "plan_node_ids": [str(v) for v in (scope.get("plan_node_ids") or [])][:50],
        },
        "scope_text": scope_text,
        "condition": str(item.get("condition") or "").strip(),
        "validation": {
            "method": method,
            "validation_description": str(
                validation.get("validation_description") or validation.get("criterion") or ""
            ).strip(),
        },
        "judge": judge,
        "params": params,
        "enforceable": enforceable,
        "source_refs": refs,
        "status": status,
        "source": str(item.get("source") or "derived"),
    }


def normalize_contract(
    raw: dict[str, Any],
    *,
    contract_type: str,
    scope: dict[str, Any] | None = None,
    kernel: dict[str, Any] | None = None,
    bible: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """返回 `(document, problems)`；不抛错，问题交给作者看。"""
    problems: list[str] = []
    kernel_paths = _kernel_paths(kernel or {})
    bible_paths = _bible_paths(bible or {})

    rules: list[dict[str, Any]] = []
    for index, raw_rule in enumerate(raw.get("rules") or []):
        rule = normalize_rule(raw_rule, index)
        if not rule["source_refs"]:
            problems.append(f"「{rule['rule_name']}」没有 source_refs：约束必须能追溯来源")
        dangling = [
            ref for ref in rule["source_refs"] if not _ref_exists(ref, kernel_paths, bible_paths)
        ]
        if dangling:
            problems.append(
                f"「{rule['rule_name']}」引用了不存在的字段：{'、'.join(dangling)}"
            )
            rule["source_refs"] = [r for r in rule["source_refs"] if r not in dangling]
        if rule["rule_type"] == "hard" and not rule["enforceable"]:
            problems.append(
                f"「{rule['rule_name']}」是硬约束但没有确定性判定器：闸门只能标记 unverifiable"
            )
        rules.append(rule)

    unresolved: list[dict[str, Any]] = []
    for index, item in enumerate(raw.get("unresolved_constraints") or []):
        if isinstance(item, str):
            item = {"question": item}
        if not isinstance(item, dict):
            continue
        unresolved.append(
            {
                "key": str(item.get("key") or f"unresolved_{index + 1}"),
                # 模型有时直接写文档形状的 `topic`：两者取到同一个语义位置，
                # 别让它落到 `unresolved_1` 这种占位名上。
                "question": str(item.get("question") or item.get("topic") or "").strip(),
                "reason": str(item.get("reason") or "").strip(),
                "impact": str(item.get("impact") or "").strip(),
                "severity": (
                    str(item.get("severity"))
                    if str(item.get("severity")) in SEVERITIES
                    else "warning"
                ),
            }
        )

    document = {
        "contract_version": str(raw.get("contract_version") or "v1"),
        "contract_type": contract_type,
        "compilation_scope": scope or {},
        "rules": rules,
        "unresolved_constraints": unresolved,
        "change_policy": raw.get("change_policy")
        if isinstance(raw.get("change_policy"), dict)
        else {
            "on_upstream_change": "recompile_required",
            "author_edit": "new_version",
        },
    }
    return document, problems


# ---------------------------------------------------------------------------
# 对外形状：ContractDocument
# ---------------------------------------------------------------------------
#
# 编译期的规则是「闸门读得懂」的形状（`rule_name` / `judge` / `params` /
# `enforceable`），契约文档是「作者读得懂」的形状（`statement` / `scope: str` /
# `category` / `validation.criterion`）。两者是同一批规则的两种投影，不能混用：
# 前端 `ContractCard` 与 `contract_documents` 只认后者，而闸门只认前者。
#
# 混用的代价不是报错而是**静默丢内容**：`contract_document.validate_document`
# 走的是文档规整器，遇到 `rule_description` 只会把 `statement` 写成空串，
# 于是一份看起来「已确认」的契约里每条规则都没有正文。

#: 文档的规则分类（与 `schemas/contract_document.py` 的 ContractCategory 一致）。
DOC_CATEGORIES = (
    "story_identity",
    "world_fact",
    "character",
    "narrative",
    "reader_promise",
    "information",
    "unknown",
)

#: 编译期 rule_type -> 文档 rule_type。文档四类只表达「怎么处理违反」，
#: 闸门的三档强度由 `runtime_clauses` 另行映射。
_DOC_RULE_TYPE = {
    "hard": "hard",
    "structural": "hard",
    "soft": "soft",
    "preference": "soft",
}

#: 编译期 validation.method -> 文档 method（文档只认机器可判 / 语义 / 人工）。
_DOC_METHOD = {
    "deterministic": "deterministic",
    "structural": "deterministic",
    "semantic": "semantic",
    "manual": "manual",
}

_CATEGORY_BY_JUDGE = {
    "character_alive": "character",
    "character_knows": "information",
    "timeline_order": "world_fact",
    "item_available": "world_fact",
    "ability_ceiling": "world_fact",
    "resource_conservation": "world_fact",
    "foreshadow_window": "narrative",
    "thread_open": "narrative",
}

#: 判定器绑不上时按 source_refs 前缀猜分类（只按已确认的字段名，不猜内容）。
_CATEGORY_BY_REF = (
    ("kernel.story_identity", "story_identity"),
    ("kernel.protagonist_core", "character"),
    ("kernel.reader_promise", "reader_promise"),
    ("kernel.core_payoffs", "reader_promise"),
    ("bible.characters", "character"),
    ("bible.world_rules", "world_fact"),
    ("bible.ability_systems", "world_fact"),
    ("bible.information", "information"),
    ("bible.unknowns", "information"),
)


def _category_for(rule: dict[str, Any]) -> str:
    """规则分类只从模型给的分类、判定器、来源字段推，不按正文猜。"""
    explicit = str(rule.get("category") or "").strip()
    if explicit in DOC_CATEGORIES:
        return explicit
    judge = str(rule.get("judge") or "")
    if judge in _CATEGORY_BY_JUDGE:
        return _CATEGORY_BY_JUDGE[judge]
    for ref in rule.get("source_refs") or []:
        for prefix, category in _CATEGORY_BY_REF:
            if str(ref).startswith(prefix):
                return category
    return "narrative"


def _scope_text(rule: dict[str, Any]) -> str:
    """把适用范围收成一句作者看得懂的话。

    优先用模型自己写的范围描述（文档形状的 `scope`），其次把结构化的
    `{object_types, entity_ids, plan_node_ids}` 翻成人话。空串按「全书」读
    （文档约定），所以没有范围信息时返回空串，不编「全书」二字。
    """
    declared = str(rule.get("scope_text") or "").strip()
    if declared:
        return declared
    scope = rule.get("scope")
    if isinstance(scope, str):
        return scope.strip()
    if not isinstance(scope, dict):
        return ""
    parts: list[str] = []
    object_types = [str(item).strip() for item in scope.get("object_types") or [] if str(item).strip()]
    if object_types:
        parts.append("、".join(object_types))
    entity_ids = [str(item).strip() for item in scope.get("entity_ids") or [] if str(item).strip()]
    if entity_ids:
        parts.append(f"{len(entity_ids)} 个实体")
    plan_nodes = [str(item).strip() for item in scope.get("plan_node_ids") or [] if str(item).strip()]
    if plan_nodes:
        parts.append(f"{len(plan_nodes)} 个规划节点")
    return "；".join(parts)


def _change_policy_text(raw: Any) -> dict[str, str]:
    """改规则的三句话。模型给文档键就直接用，给编译期两键就翻成句子。"""
    policy = raw if isinstance(raw, dict) else {}

    def text(key: str) -> str:
        value = policy.get(key)
        return value.strip() if isinstance(value, str) else ""

    confirmed = text("confirmed_rule_change")
    proposed = text("proposed_rule_handling")
    unknown = text("unknown_fact_handling")
    if not (confirmed or proposed or unknown):
        # 旧编译器的两键写法：只有模型确实给了这两个键，才翻成句子；
        # 什么都没给就留空（卡片不显示），不替它编一段「约定」。
        if str(policy.get("author_edit") or "") == "new_version":
            confirmed = "已确认的规则只能通过新建版本修改"
        if str(policy.get("on_upstream_change") or "") == "recompile_required":
            proposed = "内核或圣经变更后需要重新编译，未确认的规则不参与闸门"
        if confirmed or proposed:
            unknown = "尚未确定的事实只能留在待处理项里，不得写成已确认规则"
    return {
        "confirmed_rule_change": confirmed,
        "proposed_rule_handling": proposed,
        "unknown_fact_handling": unknown,
    }


def _effective_severity(rule_type: str, declared: str, enforceable: bool) -> str:
    """一条规则**实际**有多硬：只有带确定性判定器的硬约束才配叫 blocking。

    模型常写 `soft + blocking`（听起来很硬，其实没人能判）；照抄会让
    文档、条款、闸门三方各说一套。这里统一按「闸门能做什么」收口。
    """
    if enforceable and rule_type in {"hard", "structural", "unknown_guard"}:
        return "blocking"
    if declared == "advisory":
        return "advisory"
    return "warning"


def as_contract_document(document: dict[str, Any]) -> dict[str, Any]:
    """把编译期文档投影成 `ContractDocument`（前端与 `contract_documents`）。

    投影是**有损**的：`judge` / `params` / `enforceable` 不进文档，它们属于
    `contract_clauses` 的条款。调用方要条款就继续用 `runtime_clauses()`。
    """
    rules: list[dict[str, Any]] = []
    for rule in document.get("rules") or []:
        if not isinstance(rule, dict):
            continue
        validation = rule.get("validation") if isinstance(rule.get("validation"), dict) else {}
        condition = rule.get("condition")
        condition = condition.strip() if isinstance(condition, str) else ""
        rule_type = _DOC_RULE_TYPE.get(str(rule.get("rule_type") or "soft"), "soft")

        # 强度与判定方式按**闸门实际能做什么**写，而不是照抄模型的自述：
        # 模型很爱给 `soft + blocking + semantic`（听起来很硬，实际没人能判）。
        # 文档若照抄，卡片上会出现「阻断」配「不阻断」，而落库经文档规整器时
        # 又会被降成 warning——预览、落库、闸门三方说法不一致。
        enforceable = bool(rule.get("enforceable"))
        declared_type = str(rule.get("rule_type") or "soft")
        doc_method = "semantic" if not enforceable else "deterministic"
        if not enforceable and _DOC_METHOD.get(
            str(validation.get("method") or "").strip().lower()
        ) == "manual":
            doc_method = "manual"
        doc_severity = _effective_severity(
            declared_type, str(rule.get("severity") or ""), enforceable
        )

        rules.append(
            {
                "rule_id": str(rule.get("rule_id") or ""),
                "category": _category_for(rule),
                "rule_type": rule_type,
                "severity": doc_severity,
                "statement": str(
                    rule.get("rule_description") or rule.get("rule_name") or ""
                ).strip(),
                "scope": _scope_text(rule),
                "condition": condition or None,
                "source_refs": [str(ref) for ref in rule.get("source_refs") or [] if str(ref)],
                "status": (
                    str(rule.get("status"))
                    if str(rule.get("status")) in {"proposed", "confirmed", "rejected"}
                    else "proposed"
                ),
                "source": (
                    str(rule.get("source"))
                    if str(rule.get("source")) in {"user_input", "ai_inferred", "derived"}
                    else "derived"
                ),
                "validation": {
                    "method": doc_method,
                    "criterion": str(validation.get("validation_description") or "").strip(),
                },
            }
        )

    unresolved: list[dict[str, str]] = []
    for item in document.get("unresolved_constraints") or []:
        if not isinstance(item, dict):
            continue
        topic = str(item.get("question") or item.get("topic") or item.get("key") or "").strip()
        if not topic:
            continue
        unresolved.append(
            {
                "topic": topic,
                "reason": str(item.get("reason") or "").strip(),
                "impact": str(item.get("impact") or "").strip(),
            }
        )

    version = str(document.get("contract_version") or "").strip().lstrip("vV") or "1.0"
    return {
        "contract_version": version,
        "contract_type": str(document.get("contract_type") or "baseline"),
        "compilation_scope": (
            document.get("compilation_scope")
            if isinstance(document.get("compilation_scope"), dict)
            else {}
        ),
        "rules": rules,
        "unresolved_constraints": unresolved,
        "change_policy": _change_policy_text(document.get("change_policy")),
    }


def runtime_clauses(document: dict[str, Any]) -> list[dict[str, Any]]:
    """文档规则 -> 闸门条款。

    只把**已绑定判定器**的规则交给闸门；语义规则进 `soft`/`preference` 层
    （只记录不拦截），`unverifiable` 那部分由 `evaluate_gate` 自己报。
    """
    clauses: list[dict[str, Any]] = []
    for rule in document.get("rules") or []:
        if not rule.get("enforceable"):
            layer = SOFT if rule["rule_type"] in {"hard", "soft"} else PREFERENCE
            judge = JUDGE_NONE
            params: dict[str, Any] = {}
        else:
            layer = LAYER_BY_TYPE[rule["rule_type"]]
            judge = rule["judge"]
            params = dict(rule.get("params") or {})
        clauses.append(
            {
                "id": rule["rule_id"],
                "name": rule["rule_name"],
                "content": rule["rule_description"],
                "layer": layer,
                "judge": judge,
                "params": params,
                "source": SOURCE_MODEL,
                "status": STATUS_CONFIRMED if rule.get("status") == "confirmed" else "proposed",
                "scope": rule.get("scope") or {},
                # 条款与文档必须报同一个强度：软约束挂个 blocking 会让
                # 闸门报告与作者看到的契约卡对不上。
                "severity": _effective_severity(
                    str(rule.get("rule_type") or "soft"),
                    str(rule.get("severity") or ""),
                    bool(rule.get("enforceable")),
                ),
                "source_refs": rule.get("source_refs") or [],
            }
        )
    return clauses


# ---------------------------------------------------------------------------
# Prompt
# ---------------------------------------------------------------------------

SYSTEM_PROMPT = """你是一名故事约束编译专家。

任务：

根据已确认的 Story Kernel、Story Bible、Genesis 与（Structural 阶段的）
Story Planning，编译一份 Story Contract。

规则：

1. 每条规则必须能追溯到 Kernel 或 Bible 的具体字段（source_refs）。
2. 不得复制上游正文；规则描述的是「怎样算违反」，不是「设定是什么」。
3. hard：违反即必须修复；structural：违反需要作者豁免；soft：只提示；
   preference：风格偏好。
4. hard 规则必须给出可判定的条件（确定性优先）。无法判定的写 semantic，
   并把它降级为 soft。
5. 不得把人物错误认知写成世界事实错误。
6. 不得把未来事件写成已发生事实。
7. 不确定的约束写入 unresolved_constraints，不要编造。
8. 不得新增顶层字段。

输出 JSON：

{
  "contract_version": "v1",
  "contract_type": "baseline",
  "compilation_scope": {"includes": ["kernel", "bible"]},
  "rules": [
    {
      "rule_id": "rule_1",
      "rule_name": "",
      "rule_description": "",
      "rule_type": "hard",
      "severity": "blocking",
      "enforcement_phase": ["planning", "director", "commit"],
      "scope": {"object_types": [], "entity_ids": [], "plan_node_ids": []},
      "condition": "",
      "validation": {"method": "deterministic", "validation_description": ""},
      "source_refs": ["kernel.story_premise"],
      "status": "confirmed",
      "source": "derived"
    }
  ],
  "unresolved_constraints": [
    {"key": "u1", "question": "", "reason": "", "impact": "", "severity": "warning"}
  ],
  "change_policy": {
    "confirmed_rule_change": "已确认的规则怎么改",
    "proposed_rule_handling": "未确认的规则怎么处理",
    "unknown_fact_handling": "尚未确定的事实怎么处理"
  }
}

输出只包含 JSON。"""


def _fallback_document(
    *,
    contract_type: str,
    kernel: dict[str, Any],
    bible: dict[str, Any],
    planning: dict[str, Any] | None,
) -> dict[str, Any]:
    """没有模型时的确定性基线：从内核十项与 Bible 规则派生。

    provider=fake 就是「没有模型」：这里不替作者编约束，只把已经确认的
    意图翻成最小可执行集合，保证后续闸门不是空转。
    """
    rules: list[dict[str, Any]] = []

    def text_of(value: Any) -> str:
        """Bible / 内核的字段是 `{value,status,source}`；别把整个 dict 当正文。

        四道门之后 Bible 的 `world_rules[].rule` 就是这个形状，直接 `str()`
        会把 `{'value': '信息增量推动剧情', ...}` 写进契约条款里。
        未确认与已否决的字段不参与编译：作者否掉的方向不该变成约束。
        """
        if isinstance(value, dict):
            if str(value.get("status") or "").strip() in ("unknown", "rejected"):
                return ""
            return text_of(value.get("value"))
        if isinstance(value, list):
            return "、".join(filter(None, (text_of(item) for item in value)))
        return str(value).strip() if value is not None else ""

    premise = text_of((kernel or {}).get("story_premise"))
    if premise:
        rules.append(
            {
                "rule_id": "rule_premise",
                "rule_name": "不得偏离故事前提",
                "rule_description": f"每一章都必须服务于：{premise}",
                "rule_type": "soft",
                "severity": "warning",
                "enforcement_phase": ["director"],
                "validation": {"method": "semantic", "validation_description": "章节方向复核"},
                "source_refs": ["kernel.story_premise"],
                "status": "confirmed",
            }
        )

    # `creative_boundaries` 是 `{must_preserve, must_avoid}` 两组，不是单值；
    # 早先按标量取，取到空串就等于悄悄丢了这条硬约束。
    raw_boundaries = (kernel or {}).get("creative_boundaries")
    boundaries = ""
    if isinstance(raw_boundaries, dict):
        parts = []
        must_preserve = text_of(raw_boundaries.get("must_preserve"))
        must_avoid = text_of(raw_boundaries.get("must_avoid"))
        if must_preserve:
            parts.append(f"必须保留：{must_preserve}")
        if must_avoid:
            parts.append(f"必须避免：{must_avoid}")
        boundaries = "；".join(parts)
    else:
        boundaries = text_of(raw_boundaries)
    if boundaries:
        rules.append(
            {
                "rule_id": "rule_boundaries",
                "rule_name": "不得越过创作边界",
                "rule_description": boundaries,
                "rule_type": "hard",
                "severity": "blocking",
                "enforcement_phase": ["planning", "director", "commit"],
                "validation": {"method": "semantic", "validation_description": "作者边界复核"},
                "source_refs": ["kernel.creative_boundaries"],
                "status": "confirmed",
            }
        )

    ending = text_of((kernel or {}).get("ending_direction"))
    if ending:
        rules.append(
            {
                "rule_id": "rule_ending",
                "rule_name": "结局方向不可改写",
                "rule_description": f"故事必须朝这个方向收束：{ending}",
                "rule_type": "structural",
                "severity": "warning",
                "enforcement_phase": ["planning"],
                "validation": {"method": "structural", "validation_description": "规划收束检查"},
                "source_refs": ["kernel.ending_direction"],
                "status": "confirmed",
            }
        )

    for index, item in enumerate((bible or {}).get("world_rules") or []):
        if isinstance(item, str):
            text = item.strip()
        elif isinstance(item, dict):
            text = text_of(item.get("rule")) or text_of(item.get("value"))
        else:
            continue
        if not text:
            continue
        rules.append(
            {
                "rule_id": f"rule_world_{index + 1}",
                "rule_name": f"世界规则 {index + 1}",
                "rule_description": text,
                "rule_type": "hard",
                "severity": "blocking",
                "enforcement_phase": ["director", "commit"],
                "validation": {"method": "semantic", "validation_description": "世界规则一致性"},
                "source_refs": [f"bible.world_rules.{index + 1}"],
                "status": "confirmed",
            }
        )

    if contract_type == "structural" and (planning or {}).get("snapshot"):
        plan = planning["snapshot"]
        for index, node in enumerate((plan.get("milestones") or [])[:12]):
            if not isinstance(node, dict):
                continue
            title = str(node.get("title") or node.get("content") or "").strip()
            if not title:
                continue
            rules.append(
                {
                    "rule_id": f"rule_milestone_{index + 1}",
                    "rule_name": f"里程碑 {index + 1}",
                    "rule_description": f"不得跳过已确认的里程碑：{title}",
                    "rule_type": "structural",
                    "severity": "warning",
                    "enforcement_phase": ["planning", "director"],
                    "scope": {"plan_node_ids": [str(node.get("id") or "")]},
                    "validation": {"method": "structural", "validation_description": "规划节点覆盖"},
                    "source_refs": ["kernel.story_premise"],
                    "status": "confirmed",
                }
            )

    return {
        "contract_version": "v1",
        "contract_type": contract_type,
        "compilation_scope": {
            "includes": ["kernel", "bible"]
            + (["genesis", "canon"] if contract_type == "baseline" else ["planning"]),
        },
        "rules": rules,
        "unresolved_constraints": [],
        "change_policy": {
            "on_upstream_change": "recompile_required",
            "author_edit": "new_version",
        },
    }


def _user_prompt(
    *,
    contract_type: str,
    kernel: dict[str, Any],
    bible: dict[str, Any],
    genesis: dict[str, Any],
    canon: list[dict[str, Any]],
    planning: dict[str, Any] | None,
) -> str:
    parts = [
        f"请编译 {contract_type} 阶段的 Story Contract。",
        f"【Story Kernel】\n{json_dumps(kernel)[:12000]}",
        f"【Story Bible】\n{json_dumps(bible)[:16000]}",
    ]
    if contract_type == "baseline":
        parts.append(f"【Genesis】\n{json_dumps(genesis)[:6000]}")
        parts.append(f"【Canon Events】\n{json_dumps(canon)[:8000]}")
    else:
        parts.append(f"【Story Planning】\n{json_dumps((planning or {}).get('snapshot') or {})[:20000]}")
    parts.append("要求：只输出 JSON；每条规则必须能被 source_refs 追溯。")
    return "\n\n".join(parts)


# ---------------------------------------------------------------------------
# 编译入口
# ---------------------------------------------------------------------------


#: 一条规则至少得有一个「我是规则」的字段。本地模型退化出的工具调用痕迹是
#: `{name, input, output}`，一个都不含——这种数组不能当规则收下。
_RULE_MARKERS = (
    "rule_id",
    "rule_name",
    "rule_description",
    "statement",
    "content",
    "rule_type",
    "severity",
    "source_refs",
    "validation",
)


def _looks_like_rules(items: list[Any]) -> bool:
    """顶层数组是「规则列表」还是「模型自言自语」，按形状判，不按内容猜。"""
    if not items:
        return False
    for item in items:
        if isinstance(item, str):
            if not item.strip():
                return False
            continue
        if isinstance(item, dict) and any(key in item for key in _RULE_MARKERS):
            continue
        return False
    return True


async def compile_contract(
    session: AsyncSession,
    project_id: str,
    *,
    contract_type: str = "baseline",
    persist: bool = False,
    user_id: str | None = None,
    kernel: dict[str, Any] | None = None,
    bible: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """编译一份契约。`persist=False` 时只返回草案（开书阶段用）。"""
    if contract_type not in {"baseline", "structural"}:
        raise ValueError(f"未知的契约阶段：{contract_type}")

    kernel = kernel if kernel is not None else await context_service.load_kernel(session, project_id)
    bible = bible if bible is not None else await documents.bible_for_compile(session, project_id)
    genesis = await context_service.load_genesis(session, project_id)
    canon = await context_service.load_recent_canon(
        session, project_id, chapter_no=10_000, limit=20
    )
    planning = await context_service.load_planning(session, project_id)

    fallback = _fallback_document(
        contract_type=contract_type, kernel=kernel, bible=bible, planning=planning
    )
    response: GatewayResponse | None = None
    try:
        response = await model_gateway.chat_completion(
            node="contract",
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": _user_prompt(
                        contract_type=contract_type,
                        kernel=kernel,
                        bible=bible,
                        genesis=genesis,
                        canon=canon,
                        planning=planning,
                    ),
                },
            ],
            session=session,
            user_id=user_id,
            prompt_template="architecture_contract",
            prompt_version="v1",
            temperature=0.2,
            max_tokens=16384,
            response_format={"type": "json_object"},
            fallback_fn=lambda: fallback,
        )
    except Exception:  # noqa: BLE001 - 模型层失败退回确定性基线，不阻断作者
        response = None

    raw: Any = (response.parsed_json if response and response.parsed_json else None) or fallback
    # 本地模型在长提示下有两种退化输出，都必须当「没编译出」处理：
    # - 顶层数组：可能是规则列表，也可能是一段工具调用痕迹
    #   （`[{"name": ..., "input": ..., "output": ...}]`）；
    # - 非对象、非数组。
    # 前者只有形状像规则时才收下——把工具调用当规则，会在页面上凭空多出一条
    # 叫 `compile_structural_contract` 的「约束」。
    junk_payload = False
    if isinstance(raw, list):
        if _looks_like_rules(raw):
            raw = {"rules": raw}
        else:
            raw = {}
            junk_payload = True
    elif not isinstance(raw, dict):
        raw = {}
        junk_payload = True
    scope = {
        "includes": ["kernel", "bible"]
        + (["genesis", "canon"] if contract_type == "baseline" else ["planning"]),
        "bible_version": (await documents.current_bible(session, project_id) or {}).get("version", 0),
        "plan_version": planning.get("version", 0),
    }
    document, problems = normalize_contract(
        raw,
        contract_type=contract_type,
        scope=scope,
        kernel=kernel,
        bible=bible,
    )

    # 模型给了 JSON 却一条规则都没有（或规则全被丢掉）：这不是「本书没有约束」，
    # 而是「这次编译没产出」。空契约拦不住任何东西，落到建书最后一步才以 422
    # 打回，作者已经等了两轮模型调用。这里直接用确定性基线兜底，并把原因
    # 作为 problem 交给作者看——基线只复述已确认的内核与 Bible，不替他编。
    # 垃圾载荷（工具调用痕迹）即使碰巧产出一条形状能过的规则，也不算模型编译的：
    # 那条规则的正文是从 `name` 字段编出来的，来源必须标 fallback 才能审计。
    used_fallback = junk_payload
    if not document["rules"]:
        baseline, baseline_problems = normalize_contract(
            fallback,
            contract_type=contract_type,
            scope=scope,
            kernel=kernel,
            bible=bible,
        )
        if baseline["rules"]:
            document = baseline
            used_fallback = True
            reason = (
                "模型这次返回的不是契约对象（像是数组或工具调用痕迹）"
                if junk_payload
                else "本次没有编译出任何规则"
            )
            problems = [
                *baseline_problems,
                f"{reason}：已按已确认的内核与 Bible 回落到确定性基线，请复核后确认",
            ]
        else:
            problems = [*problems, "本次没有编译出任何规则，且内核与 Bible 也派生不出基线"]

    # 确认态由调用方决定；编译产物默认是 proposed，作者点头后才 confirmed。
    for rule in document["rules"]:
        rule["status"] = "proposed"

    if persist and not problems:
        await _persist(session, project_id, document, user_id=user_id)

    return {
        "contract": as_contract_document(document),
        # 只要落了确定性基线，来源就不能写 model：页面/审计要靠这个字段
        # 分清「模型编译的」与「代码按已确认文档派生的」。
        "source": (
            "model"
            if response and response.provider != "fake" and not used_fallback
            else "fallback"
        ),
        "problems": problems,
        "clauses": runtime_clauses(document),
        "unverifiable": [
            rule["rule_id"] for rule in document["rules"] if not rule["enforceable"]
        ],
    }


async def _persist(
    session: AsyncSession,
    project_id: str,
    document: dict[str, Any],
    *,
    user_id: str | None,
) -> None:
    """落库：条款 + 文档 + 版本，三件事同一个事务由调用方保证。"""
    from app.services import contract as contract_service
    from app.services import contract_document as document_service

    confirmed = {
        **document,
        "rules": [{**rule, "status": "confirmed"} for rule in document["rules"]],
    }
    clauses = runtime_clauses(confirmed)
    await contract_service.insert_contract(
        session,
        project_id,
        clauses,
        source=SOURCE_MODEL,
        status=STATUS_CONFIRMED,
        user_id=user_id,
        mode="derived",
        change_reason=f"{document['contract_type']} 契约编译",
    )
    await document_service.write_contract_document(
        session, project_id, as_contract_document(confirmed)
    )


def authority_notes() -> dict[str, Any]:
    """给前端「权威归属」页用的静态说明，避免前端自己编一套。"""
    return {
        "authority": authority.AUTHORITY,
        "forbidden": authority.FORBIDDEN,
        "kernel": STORY_KERNEL,
        "bible": STORY_BIBLE,
        "planning": STORY_PLANNING,
    }
