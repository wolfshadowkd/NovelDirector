"""Contract 编译器：把已确认的 Kernel / Genesis / Bible 编译成**创作规则**。

方案把 Contract 定为「创作约束的权威」，并规定它不复制上游正文、只记
`source_reference`。落地时必须回答方案没写清的两个问题：

1. **一条规则怎么被真正执行？** 方案只有 `validation.method: "semantic"`。
   纯语义校验既慢又不可复现，无法承担闸门。本模块给每条规则绑定判定器
   （`judge`），绑不上的显式标 `unverifiable`，绝不假装查过。
2. **契约里该有什么？** 只有跨章长期成立的规则。章节路标、钩子类型、伏笔
   窗口属于 Planning 与章蓝图；开局禁区、人物设定属于 Genesis 与 Bible。
   契约只记「依据哪条设定、约束成什么写法」。

产物同时写两份：
- `contract_documents`：作者读得懂的文档（`narrative_constraints` 八类）；
- `contract_clauses`：闸门读得懂的条款（带 judge / params）。
两份共用一个版本号，一起升、一起确认。
"""

from __future__ import annotations

import logging
import re
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import HardValidationFailed
from app.core.model_config import model_config_manager
from app.services.arch_v2 import authority, documents
from app.services.arch_v2 import context as context_service
from app.services.arch_v2.authority import STORY_BIBLE, STORY_KERNEL, STORY_PLANNING
from app.services.prompt_format import render_block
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
from app.schemas.contract_v2 import StyleAndToneGuard
from app.services.kernel import clean_novel_title
from app.services.model_gateway import GatewayResponse, model_gateway

logger = logging.getLogger("noveldirector.contract_constitution")

CONTRACT_VERSION = "1.0"

LEVELS = ("mandatory", "principle", "preference")
SEVERITIES = ("blocking", "warning", "advisory")
ENFORCEMENT_PHASES = ("planning", "director", "commit")
VALIDATION_METHODS = ("deterministic", "structural", "semantic")
RULE_STATUSES = ("proposed", "confirmed", "deprecated")
CONTRACT_SOURCES = ("kernel", "genesis", "bible", "inferred")

#: 八类约束，顺序即页面展示顺序（与 `schemas.contract_document` 同一份）。
CATEGORIES: tuple[str, ...] = (
    "identity",
    "character",
    "world_and_canon",
    "causality",
    "creative_authority",
    "narrative_expression",
    "pacing_and_experience",
    "content_and_quality",
)

CATEGORY_LABELS = {
    "identity": "叙事身份",
    "character": "角色塑造",
    "world_and_canon": "世界与事实",
    "causality": "因果与剧情",
    "creative_authority": "创作权责",
    "narrative_expression": "叙事表现",
    "pacing_and_experience": "节奏与阅读体验",
    "content_and_quality": "内容与质量",
}

#: level -> 闸门层。inferred 的 mandatory 会被降到 principle（见 `_effective_level`）。
LAYER_BY_LEVEL = {
    "mandatory": HARD,
    "principle": STRUCTURAL,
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

#: 判定器 -> 闸门已有的 params 约定（knowledge 族需要在 params.check 区分）。
_JUDGE_PARAMS: dict[str, dict[str, Any]] = {
    "character_knows": {"check": "permission"},
}


# ---------------------------------------------------------------------------
# 字段路径与引用
# ---------------------------------------------------------------------------

#: 契约断言「哪一节会约束到这门课」时，允许引用到段。只认可信的三个来源。
_SOURCE_ROOTS = ("kernel", "genesis", "bible")


def _flatten_paths(value: Any, prefix: str) -> set[str]:
    """按字段名摊平 JSON，不保留数组下标。

    摊平而不是下标：作者调换 `world_rules` 的顺序不该让一条规则断引用；
    同一类设定引用第 0 条还是第 1 条，对契约的含义相同。
    """
    paths: set[str] = set()

    def walk(node: Any, path: str) -> None:
        if isinstance(node, dict):
            for key, child in node.items():
                child_path = f"{path}.{key}"
                paths.add(child_path)
                walk(child, child_path)
        elif isinstance(node, list):
            for child in node:
                walk(child, path)

    walk(value, prefix)
    # 根路径本身不是「组」：每条路径都以 `bible.` 开头，留着它会让
    # `bible.nonsense` 也被当成真实字段。
    paths.discard(prefix)
    return paths


def _source_paths(
    kernel: dict[str, Any] | None,
    genesis: dict[str, Any] | None,
    bible: dict[str, Any] | None,
) -> set[str]:
    paths: set[str] = set()
    if kernel:
        paths |= _flatten_paths(kernel, "kernel")
    if genesis:
        paths |= _flatten_paths(genesis, "genesis")
    if bible:
        # 用 `bible_store.flatten_paths`：它已经按字段名摊平，
        # 与写入 Bible 的路径形状一致，否则引用永远匹配不上。
        from app.services import bible_store

        paths |= {path for path in bible_store.flatten_paths(bible) if path and path != "bible"}
        paths |= _flatten_paths(bible, "bible")
    return paths


def _normalize_ref(ref: Any) -> str | None:
    """source_reference 允许字符串或对象，统一成 `<root>.<path>`。"""
    if isinstance(ref, str):
        raw = ref.strip()
    elif isinstance(ref, dict):
        raw = str(
            ref.get("path")
            or ref.get("field_path")
            or ref.get("object_id")
            or ""
        ).strip()
    else:
        return None
    if not raw:
        return None
    raw = raw.replace("[]", "")
    raw = re.sub(r"\.\d+\.", ".", raw)
    raw = re.sub(r"\.\d+$", "", raw)
    root = raw.split(".", 1)[0]
    if root in _SOURCE_ROOTS:
        return raw
    # 模型常给 `characters.0.identity` 这类缺前缀的路径：按 Bible 补。
    return f"bible.{raw}"


def _ref_exists(ref: str, paths: set[str]) -> bool:
    """允许引到组：`bible.world_rules` 是合法引用，`bible.nonsense` 不是。"""
    if ref in paths:
        return True
    for path in paths:
        if path.startswith(ref + ".") or ref.startswith(path + "."):
            return True
    return False


# ---------------------------------------------------------------------------
# 判定器绑定与等级收口
# ---------------------------------------------------------------------------


def _bind_judge(level: str, text: str) -> tuple[str, dict[str, Any], bool]:
    """返回 `(judge, params, enforceable)`。

    `enforceable=False` 表示这条规则今天没有确定性检查：文档照存，闸门记
    `unverifiable`。把「没判」写成「通过」比漏一条规则更危险。
    """
    haystack = text.lower()
    for keywords, judge in _JUDGE_RULES:
        if any(keyword in haystack for keyword in keywords):
            prefix = STRUCTURAL_PREFIX if level == "principle" else ENTITY_PREFIX
            return prefix + judge, dict(_JUDGE_PARAMS.get(judge, {})), True
    return JUDGE_NONE, {}, False


def _effective_level(level: str, source: str) -> str:
    """AI 推断的规则不能是 mandatory：降成 principle，并把原因交回作者。

    `source` 为空（模型根本没写依据）同样按推断处理：要变得更硬，先得说清
    依据来自哪份已确认的资料。
    """
    if source in ("", "inferred") and level == "mandatory":
        return "principle"
    return level


def _effective_severity(level: str, enforceable: bool) -> str:
    """一条规则**实际**有多硬：只有带确定性判定器的强制规则才配叫 blocking。"""
    if level == "mandatory":
        return "blocking" if enforceable else "warning"
    if level == "preference":
        return "advisory"
    return "warning"


# ---------------------------------------------------------------------------
# 规整
# ---------------------------------------------------------------------------


def _category_of(raw: str, index: int = 0) -> str:
    """分类只认八个域；不认识的一律落到「叙事表现」。

    没落成空分类是刻意的：模型漏写分类时，规则仍要被看见、被作者改，
    而不是因为分类不合法就整条消失。

    唯一的例外是模型明知分类在当前结构里不存在（旧版 `world_fact` 等）：
    那说明它没按新结构写，把规则塞进「叙事表现」等于替它猜意图，
    还会让作者以为规则本来就归这一类。这种情况只告警、不收规则。
    """
    value = str(raw or "").strip().lower()
    if value in CATEGORIES:
        return value
    return "narrative_expression"


def normalize_rule(
    raw: Any,
    index: int,
    *,
    category: str | None = None,
    paths: set[str] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """把一条模型规则收进契约字段表，越界值退回安全默认。

    返回 `(rule, problems)`：问题交给作者看，不抛错——一条坏规则不该让整份
    契约编译失败，但也不能悄悄变成一条没人知道来源的硬约束。
    """
    problems: list[str] = []
    item: dict[str, Any] = raw if isinstance(raw, dict) else {"rule": str(raw or "")}

    body = str(
        item.get("rule") or item.get("statement") or item.get("rule_description") or ""
    ).strip()
    if not body:
        body = str(item.get("rule_name") or item.get("name") or "").strip()

    source = str(item.get("source") or "").strip().lower()
    if source not in CONTRACT_SOURCES:
        source = ""

    level = str(item.get("level") or "principle").strip().lower()
    if level not in LEVELS:
        level = "principle"
    effective_level = _effective_level(level, source)
    if effective_level != level:
        problems.append(
            f"「{body[:24] or f'规则 {index + 1}'}」没有可追溯的已确认依据，"
            "已从 mandatory 降为 principle，需作者确认后才能成为强制规则"
        )
        level = effective_level

    # 确定性判定器是唯一能真正拦稿的东西。语义规则不能挂着「强制」名义：
    # 它只能提示，不能阻断，否则文档、条款、闸门三方各说一套。
    # preference 按定义不参与闸门求值，不去猜它的判定器。
    if level == "preference":
        judge, params, enforceable = JUDGE_NONE, {}, False
    else:
        judge, params, enforceable = _bind_judge(level, body)
    if level == "mandatory" and not enforceable:
        problems.append(
            f"「{body[:24] or f'规则 {index + 1}'}」是强制规则但没有确定性判定器，"
            "闸门只能标记 unverifiable"
        )

    criterion = str(
        item.get("validation_criterion")
        or (
            item.get("validation", {}).get("criterion")
            if isinstance(item.get("validation"), dict)
            else ""
        )
        or ""
    ).strip()
    method = "deterministic" if enforceable else "semantic"

    refs: list[str] = []
    raw_refs = item.get("source_reference") or item.get("source_refs") or []
    if isinstance(raw_refs, str):
        raw_refs = [raw_refs]
    for ref in raw_refs:
        normalized = _normalize_ref(ref)
        if normalized and normalized not in refs:
            refs.append(normalized)

    if source in ("kernel", "genesis", "bible") and paths:
        dangling = [ref for ref in refs if not _ref_exists(ref, paths)]
        if dangling:
            problems.append(
                f"「{body[:24] or f'规则 {index + 1}'}」引用了不存在的字段：{'、'.join(dangling)}"
            )
            refs = [ref for ref in refs if ref not in dangling]

    return (
        {
            "rule_id": str(item.get("id") or item.get("rule_id") or f"rule_{index + 1}")[:64],
            # `category` 是分组键（调用方已归好类），不能被模型自填的分类顶掉：
            # 否则规整后规则会出现在和调用方期望不同的类别里。
            "category": _category_of(category or "", index),
            "rule": body,
            "level": level,
            "rationale": str(item.get("rationale") or "").strip(),
            "source": source,
            "source_reference": refs,
            "override_policy": str(item.get("override_policy") or "").strip(),
            "layer": LAYER_BY_LEVEL[level],
            "severity": _effective_severity(level, enforceable),
            "validation": {"method": method, "criterion": criterion},
            "judge": judge,
            "params": params,
            "enforceable": enforceable,
            "status": "proposed",
        },
        problems,
    )


def normalize_contract(
    raw: dict[str, Any],
    *,
    contract_type: str = "baseline",
    scope: dict[str, Any] | None = None,
    kernel: dict[str, Any] | None = None,
    genesis: dict[str, Any] | None = None,
    bible: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """返回 `(document, problems)`；不抛错，问题交给作者看。"""
    item = raw if isinstance(raw, dict) else {}
    paths = _source_paths(kernel, genesis, bible)
    problems: list[str] = []

    grouped: dict[str, list[dict[str, Any]]] = {key: [] for key in CATEGORIES}
    seen: set[str] = set()
    index = 0
    constraints = item.get("narrative_constraints")
    constraints = constraints if isinstance(constraints, dict) else {}
    for key, entries in constraints.items():
        if not isinstance(entries, list):
            continue
        for entry in entries:
            rule, rule_problems = normalize_rule(entry, index, category=key, paths=paths)
            index += 1
            problems.extend(rule_problems)
            # 八类之间不得重复：同一句规则出现在两类里，作者会以为要满足两次。
            fingerprint = re.sub(r"\s+", "", rule["rule"])
            if fingerprint and fingerprint in seen:
                continue
            seen.add(fingerprint)
            if not rule["rule"]:
                continue
            grouped[rule["category"]].append(rule)

    unresolved: list[dict[str, Any]] = []
    raw_unresolved = item.get("unresolved_constraints")
    if isinstance(raw_unresolved, list):
        for position, entry in enumerate(raw_unresolved):
            if isinstance(entry, str):
                entry = {"question": entry}
            if not isinstance(entry, dict):
                continue
            topic = str(entry.get("question") or entry.get("topic") or "").strip()
            if not topic:
                continue
            unresolved.append(
                {
                    "key": str(entry.get("key") or f"unresolved_{position + 1}"),
                    "topic": topic,
                    "reason": str(entry.get("reason") or "").strip(),
                    "impact": str(entry.get("impact") or "").strip(),
                }
            )

    document = {
        "contract_version": str(item.get("contract_version") or CONTRACT_VERSION),
        "contract_type": contract_type,
        "lifecycle_status": "draft",
        "contract_purpose": str(item.get("contract_purpose") or "").strip(),
        "compilation_scope": scope or {},
        "narrative_constraints": {
            key: entries for key, entries in grouped.items() if entries
        },
        "conflict_resolution": _conflict_resolution(item.get("conflict_resolution")),
        "unresolved_constraints": unresolved,
        "change_policy": _change_policy(item.get("change_policy")),
    }
    # 项目级文风护栏：模型给了就原样保留（形状交给 StyleAndToneGuard 校验），
    # 不给就留空——由 `contract_style_guard_problems` / 编译闸门报出来。
    # 以前这里整块丢掉了：模型交上来就算有，进库与下游谁都看不到。
    guard = item.get("style_and_tone_guard")
    if guard is not None:
        document["style_and_tone_guard"] = guard
    return document, problems


#: 冲突处理的三句话。来自代码里的冲突矩阵，不是模型写的自由文本：
#: 下一轮生成不该把「人物错误认知不是事实错误」改写成别的话。
_PRIORITY_PRINCIPLES = (
    "已确认的故事事实（Canon / Genesis）高于任何规则：规则不能要求正文写出与已提交事实矛盾的内容。",
    "作者的明确指令高于 AI 推断的规则；冲突时保留作者的意见，把推断规则降级或删除。",
    "同一等级内，越具体、越后期确认的规则优先；同等级规则互相矛盾时交作者裁决，AI 不得自行取舍。",
)

_EXCEPTION_RULES = (
    "mandatory 规则未经作者明确授权不得突破；一旦突破，必须在正文或修订记录里留下授权痕迹。",
    "principle 规则在剧情需要时可以调整，但调整后必须说明理由，且不得损害更高等级的规则。",
    "preference 只影响表达，任何时候都不得为满足它而牺牲事实一致性与因果合理性。",
    "人物错误认知与读者信息差不属于事实错误，不得按「设定矛盾」处理。",
)

_AUTH_REQUIRED = (
    "改动已确认的 mandatory 规则",
    "让 AI 推断的规则升级为 mandatory",
    "写入与已提交事实矛盾的内容并保留为正式版本",
    "突破平台级内容与质量底线",
)


def _conflict_resolution(raw: Any) -> dict[str, Any]:
    """模型给的是「本故事额外需要说明的冲突处理」，三组基线由代码补齐。"""
    extra = raw if isinstance(raw, dict) else {}

    def merge(key: str, base: tuple[str, ...]) -> list[str]:
        items = extra.get(key)
        values = [str(v).strip() for v in items if str(v).strip()] if isinstance(items, list) else []
        out = list(base)
        for value in values:
            if value not in out:
                out.append(value)
        return out

    return {
        "priority_principles": merge("priority_principles", _PRIORITY_PRINCIPLES),
        "exception_rules": merge("exception_rules", _EXCEPTION_RULES),
        "user_authorization_required": merge(
            "user_authorization_required", _AUTH_REQUIRED
        ),
    }


def _change_policy(raw: Any) -> dict[str, str]:
    item = raw if isinstance(raw, dict) else {}

    def text(key: str, default: str) -> str:
        value = item.get(key)
        value = value.strip() if isinstance(value, str) else ""
        return value or default

    return {
        "confirmed_rule_change": text(
            "confirmed_rule_change",
            "已确认的规则只能通过新建契约版本修改；mandatory 的改动需要作者显式授权。",
        ),
        "proposed_rule_handling": text(
            "proposed_rule_handling",
            "未确认的规则只做提示，不参与闸门拦截。",
        ),
        "unknown_fact_handling": text(
            "unknown_fact_handling",
            "尚未确定的事实只能留在待处理项里，不得写成已确认规则。",
        ),
    }


# ---------------------------------------------------------------------------
# 对外形状：ContractDocument / 闸门条款
# ---------------------------------------------------------------------------
#
# 编译期的规则是「闸门读得懂」的形状（`judge` / `params` / `layer` /
# `enforceable`），契约文档是「作者读得懂」的形状（`rule` / `level` /
# `rationale` / `source` / `source_reference` / `override_policy`）。
# 两者是同一批规则的两种投影，不能混用：闸门只认前者，作者只读后者。


def as_contract_document(document: dict[str, Any]) -> dict[str, Any]:
    """把编译期文档投影成 `ContractDocument` 的纯 JSON（前端与 `contract_documents`）。

    投影是**有损**的：`judge` / `params` / `enforceable` 不进文档，它们属于
    `contract_clauses` 的条款。调用方要条款就继续用 `runtime_clauses()`。
    """
    grouped: dict[str, list[dict[str, Any]]] = {}
    for key, entries in (document.get("narrative_constraints") or {}).items():
        category = _category_of(key)
        rules = []
        for rule in entries or []:
            if not isinstance(rule, dict):
                continue
            rules.append(
                {
                    "rule_id": str(rule.get("rule_id") or ""),
                    "category": category,
                    "rule": str(rule.get("rule") or "").strip(),
                    "level": (
                        str(rule.get("level"))
                        if str(rule.get("level")) in LEVELS
                        else "principle"
                    ),
                    "rationale": str(rule.get("rationale") or "").strip(),
                    "source": (
                        str(rule.get("source"))
                        if str(rule.get("source")) in CONTRACT_SOURCES
                        else ""
                    ),
                    "source_reference": [
                        str(ref) for ref in rule.get("source_reference") or [] if str(ref)
                    ],
                    "override_policy": str(rule.get("override_policy") or "").strip(),
                    "layer": str(rule.get("layer") or SOFT),
                    "severity": str(rule.get("severity") or "warning"),
                    "validation": {
                        "method": str((rule.get("validation") or {}).get("method") or "semantic"),
                        "criterion": str(
                            (rule.get("validation") or {}).get("criterion") or ""
                        ).strip(),
                    },
                    "status": (
                        str(rule.get("status"))
                        if str(rule.get("status")) in RULE_STATUSES
                        else "proposed"
                    ),
                }
            )
        if rules:
            grouped[category] = [*(grouped.get(category) or []), *rules]

    unresolved: list[dict[str, str]] = []
    for item in document.get("unresolved_constraints") or []:
        if not isinstance(item, dict):
            continue
        topic = str(item.get("topic") or item.get("question") or "").strip()
        if not topic:
            continue
        unresolved.append(
            {
                "topic": topic,
                "reason": str(item.get("reason") or "").strip(),
                "impact": str(item.get("impact") or "").strip(),
            }
        )

    return {
        "contract_version": str(document.get("contract_version") or CONTRACT_VERSION),
        "contract_type": str(document.get("contract_type") or "baseline"),
        "lifecycle_status": (
            "confirmed"
            if str(document.get("lifecycle_status")) == "confirmed"
            else "draft"
        ),
        "contract_purpose": str(document.get("contract_purpose") or "").strip(),
        "compilation_scope": (
            document.get("compilation_scope")
            if isinstance(document.get("compilation_scope"), dict)
            else {}
        ),
        "narrative_constraints": {
            key: grouped[key] for key in CATEGORIES if grouped.get(key)
        },
        "conflict_resolution": _conflict_resolution(document.get("conflict_resolution")),
        "unresolved_constraints": unresolved,
        "change_policy": _change_policy(document.get("change_policy")),
        # 文风护栏原样透传：它是 Project StyleAndToneGuard 的唯一权威，
        # 丢了它整本书的运行时就没有文风约束（style_context 会报解析失败）。
        **(
            {"style_and_tone_guard": document["style_and_tone_guard"]}
            if document.get("style_and_tone_guard") is not None
            else {}
        ),
    }


def runtime_clauses(document: dict[str, Any]) -> list[dict[str, Any]]:
    """文档规则 -> 闸门条款。

    只把**已绑定判定器**的规则交给闸门；语义规则进 `soft`/`preference` 层
    （只记录不拦截），`unverifiable` 那部分由 `evaluate_gate` 自己报。
    """
    clauses: list[dict[str, Any]] = []
    for entries in (document.get("narrative_constraints") or {}).values():
        for rule in entries or []:
            if not isinstance(rule, dict) or not rule.get("rule"):
                continue
            level = str(rule.get("level") or "principle")
            if not rule.get("enforceable"):
                layer = SOFT if level == "mandatory" else PREFERENCE
                judge = JUDGE_NONE
                params: dict[str, Any] = {}
            else:
                layer = LAYER_BY_LEVEL.get(level, SOFT)
                judge = rule.get("judge") or JUDGE_NONE
                params = dict(rule.get("params") or {})
            clauses.append(
                {
                    "id": rule.get("rule_id") or "",
                    "name": str(rule.get("rule") or "")[:40],
                    "content": rule.get("rule") or "",
                    "layer": layer,
                    "judge": judge,
                    "params": params,
                    "source": SOURCE_MODEL,
                    "status": (
                        STATUS_CONFIRMED
                        if str(rule.get("status")) == "confirmed"
                        else "proposed"
                    ),
                    "scope": {"category": rule.get("category") or ""},
                    # 条款与文档必须报同一个强度：软约束挂个 blocking 会让
                    # 闸门报告与作者看到的契约卡对不上。
                    "severity": _effective_severity(
                        level, bool(rule.get("enforceable"))
                    ),
                    "source_refs": rule.get("source_reference") or [],
                }
            )
    return clauses


# ---------------------------------------------------------------------------
# 编译
# ---------------------------------------------------------------------------


SYSTEM_PROMPT = """你是一名专业的互动叙事架构师，负责为 AI 与用户共同创作的长篇故事建立 Narrative Contract（故事契约）。

你的任务是根据输入的 Story Kernel、Genesis 和 Story Bible，生成一份明确、稳定、可执行的故事创作契约。

## 一、设计原则

1. Contract 定义创作规则，不定义故事事实或未来剧情。
2. 不得重复 Kernel、Genesis、Bible 中已经存在的具体设定，只能引用其内容并将其转化为创作约束。
3. 不得擅自增加人物、世界规则、剧情事件、结局或用户未确认的创作意图。
4. 不得将一般性的创作建议设定为不可违反的硬性规则。
5. 规则应当具体、可执行，避免空泛描述，例如「保持剧情精彩」「人物必须合理」。
6. 允许故事在互动中自然演化，但不得无依据地破坏已经确立的故事事实和核心身份。
7. 不得通过契约提前限制用户尚未决定的剧情发展。

## 二、契约内容范围

Contract 按需覆盖以下八类，某一类在本故事里没有特殊要求就不要写：

- identity（叙事身份）：核心定位、类型特征与核心吸引力的维护原则
- character（角色塑造）：行为逻辑、性格一致性、成长变化、关系演化、认知边界
- world_and_canon（世界与事实）：世界规则遵循、事实一致性、新设定引入及未知信息处理
- causality（因果与剧情）：事件因果、行动结果、成功与失败、代价、巧合及推进合理性
- creative_authority（创作权责）：用户与 AI 的控制权、决策权、AI 自主创作范围
- narrative_expression（叙事表现）：视角、叙事方式、语言风格、对白、描写与信息揭示
- pacing_and_experience（节奏与阅读体验）：冲突、悬念、伏笔、信息密度、章节节奏
- content_and_quality（内容与质量）：允许与禁止的内容、表现尺度、正文质量与一致性

## 三、约束等级

每条约束必须声明 level：

- mandatory：不可违反，未经作者明确授权不得突破
- principle：通常应当遵守，特殊情况下可基于剧情合理调整
- preference：表现偏好，不得为了它损害更高等级的要求

`source` 为 inferred 的规则不得设为 mandatory（这类规则会被系统强制降为 principle）。

## 四、输出要求

只输出合法 JSON 对象，不得包含 Markdown、解释文字或代码围栏。

{
  "contract_version": "1.0",
  "lifecycle_status": "draft",
  "contract_purpose": "故事契约的总体目的",
  "narrative_constraints": {
    "identity": [],
    "character": [],
    "world_and_canon": [],
    "causality": [],
    "creative_authority": [],
    "narrative_expression": [],
    "pacing_and_experience": [],
    "content_and_quality": []
  },
  "style_and_tone_guard": {
    "tone_rules": ["1~4 条可执行的写法要求，不能为空"],
    "banned_jargon_or_cliches": ["破坏本书基调的禁词 / 套话"],
    "narrative_voice": {
      "narrative_tone": "本书的叙事基调",
      "narrative_distance": "close | medium | far",
      "narrator_personality": "叙述者的态度与性格",
      "emotional_attitude": "情绪处理方式"
    },
    "prose_style": {
      "sentence_rhythm": "句式节奏",
      "paragraph_rhythm": "段落节奏",
      "description_density": "sparse | moderate | dense",
      "figurative_language": "比喻使用习惯",
      "language_preference": "用词偏好"
    },
    "dialogue_style": {
      "naturalness": "对白自然度",
      "character_distinction": "不同人物说话的区分度",
      "exposition": "设定信息怎么交代",
      "dialogue_rhythm": "对白节奏"
    },
    "emotional_expression": {
      "preferred_methods": ["action", "dialogue", "specific_details", "internal_thought"],
      "principle": "情绪表达原则",
      "psychological_description": "心理描写尺度"
    },
    "pacing_style": {
      "description": "节奏总述",
      "dialogue": "对白节奏",
      "suspense": "悬念处理"
    },
    "genre_expression": {
      "humor": "幽默方式",
      "horror": "惊悚 / 恐怖手法",
      "notes": []
    },
    "project_specific_avoidances": [],
    "baseline_exceptions": [],
    "thresholds": {"mixed": {"simile_per_500": 2.5, "dialogue_ratio": 0.2, "min_events": 3}},
    "provenance": {"source": "kernel+bible", "status": "pending_author"}
  },
  "conflict_resolution": {
    "priority_principles": [],
    "exception_rules": [],
    "user_authorization_required": []
  },
  "unresolved_constraints": [],
  "change_policy": {
    "confirmed_rule_change": "",
    "proposed_rule_handling": "",
    "unknown_fact_handling": ""
  }
}

**`style_and_tone_guard` 是必填字段**，它定义这本书「该写成什么样」，是后续每一章正文渲染都会读的文风护栏：

- `tone_rules`（**必填，1~4 条，不能为空**）：从已确认内核的 `narrative_tone` 与 Bible 的基调提炼的可执行写法要求。
- 其余子块按本书实际需要填写；没有特殊要求时给空对象 / 空数组，但 **`style_and_tone_guard` 本身与 `tone_rules` 不能缺**。

每条约束使用以下结构：

{
  "id": "唯一标识",
  "rule": "明确、具体的约束内容",
  "level": "mandatory | principle | preference",
  "rationale": "设置该约束的原因",
  "source": "kernel | genesis | bible | inferred",
  "source_reference": ["对应的输入字段路径，如 kernel.story_premise"],
  "override_policy": "是否允许修改，以及需要满足的条件"
}

`source_reference` 只能引用输入里真实存在的字段路径（kernel.* / genesis.* / bible.*），不能抄写字段内容；`source` 为 inferred 的规则可以不引用字段。

## 五、质量要求

1. 每条规则必须能够指导 AI 的实际创作或审核行为。
2. 同一规则不得出现在两个类别里。
3. 不得为了填满类别而生成没有实际意义的规则。
4. 输入资料没有明确支持的内容，不得伪装成用户已经确认的要求。
5. 对于必要但尚未明确的创作规则，可以提出合理建议，并标记为 inferred。
6. 不得将 inferred 规则设置为 mandatory。
7. 不得把用户未明确禁止的内容擅自定义为禁止内容。
8. 规则应尽可能精简，保留 AI 的叙事自由。
9. conflict_resolution 只写本故事额外需要说明的冲突处理；通用优先级由系统补齐。
10. unresolved_constraints 写你判断该书必须确定、但输入资料里还没定的规则。

最终目标：建立一份能约束 AI、保护用户创作权、维护故事一致性、同时保留剧情自然演化空间的创作契约。"""


def _excerpt(value: Any, limit: int = 6000) -> str:
    """输入用紧凑 DSL 给，不用缩进 JSON：同样的信息，token 少一半。

    契约只需要「依了哪条设定」，不需要原样抄；紧凑格式也让模型少一个
    顺手复述长段落的理由。
    """
    if not value:
        return "（未提供）"
    if isinstance(value, str):
        return value.strip() or "（未提供）"
    text = render_block(value)
    return text[:limit] if len(text) > limit else text


def _user_prompt(
    *,
    kernel: dict[str, Any],
    bible: dict[str, Any],
    genesis: dict[str, Any],
) -> str:
    return (
        "请根据以下资料生成本故事的 Narrative Contract。\n\n"
        f"### 1. Story Kernel\n{_excerpt(kernel)}\n\n"
        f"### 2. Genesis（开局状态）\n{_excerpt(genesis)}\n\n"
        f"### 3. Story Bible\n{_excerpt(bible, 16000)}\n\n"
        "请严格遵循 System Prompt 的设计原则、内容范围和 JSON 输出结构。\n"
        "重点识别本故事真正需要的创作约束，不要机械套用通用规则，"
        "不要重复输入资料中的具体设定，也不要预设未来剧情。\n"
        "只输出最终 JSON。"
    )


#: 一条规则至少得有一个「我是规则」的字段。本地模型退化出的工具调用痕迹是
#: `{name, input, output}`，一个都不含——这种数组不能当规则收下。
_RULE_MARKERS = (
    "rule",
    "rule_id",
    "statement",
    "rule_description",
    "level",
    "source_reference",
    "source_refs",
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


def _derive_identity(kernel: dict[str, Any]) -> list[dict[str, Any]]:
    """确定性基线：从内核的身份与创作边界派生最小规则集。

    provider=fake 就是「没有模型」：这里不替作者编约束，只把已经确认的
    意图翻成最小可执行集合，保证后续闸门不是空转。
    """
    rules: list[dict[str, Any]] = []
    identity = kernel.get("story_identity") if isinstance(kernel, dict) else None
    identity = identity if isinstance(identity, dict) else {}
    genre = str(identity.get("primary_genre") or "").strip()
    tones = identity.get("narrative_tone")
    tone_text = (
        "、".join(str(t).strip() for t in tones if str(t).strip())
        if isinstance(tones, list)
        else str(tones or "").strip()
    )
    if genre or tone_text:
        parts = []
        if genre:
            parts.append(f"类型定位是{genre}")
        if tone_text:
            parts.append(f"基调是{tone_text}")
        rules.append(
            {
                "category": "identity",
                "rule": "；".join(parts) + "。后续章节不得偏离这一类型与基调，换方向需要作者授权。",
                "level": "principle",
                "rationale": "来自已确认的故事内核，是作者对读者做出的承诺。",
                "source": "kernel",
                "source_reference": ["kernel.story_identity"],
                "override_policy": "作者可在内核中修订类型与基调；契约需随之重新编译。",
            }
        )

    boundaries = kernel.get("creative_boundaries") if isinstance(kernel, dict) else None
    boundaries = boundaries if isinstance(boundaries, dict) else {}
    preserve = [str(v).strip() for v in boundaries.get("must_preserve") or [] if str(v).strip()]
    avoid = [str(v).strip() for v in boundaries.get("must_avoid") or [] if str(v).strip()]
    if preserve:
        rules.append(
            {
                "category": "creative_authority",
                "rule": "正文必须始终保留：" + "；".join(preserve) + "。",
                "level": "mandatory",
                "rationale": "作者在建书时明确要求保留的核心要素。",
                "source": "kernel",
                "source_reference": ["kernel.creative_boundaries.must_preserve"],
                "override_policy": "需要作者在内核中修改创作边界，不能在线绕过。",
            }
        )
    if avoid:
        rules.append(
            {
                "category": "content_and_quality",
                "rule": "正文不得出现：" + "；".join(avoid) + "。",
                "level": "mandatory",
                "rationale": "作者在建书时明确禁止的内容。",
                "source": "kernel",
                "source_reference": ["kernel.creative_boundaries.must_avoid"],
                "override_policy": "需要作者在内核中修改创作边界，不能在线绕过。",
            }
        )
    return rules


def _fallback_document(
    *,
    contract_type: str,
    kernel: dict[str, Any],
    planning: dict[str, Any] | None,
) -> dict[str, Any]:
    """没有模型时的确定性基线。刻意不读 Planning：章节义务不属于契约。"""
    rules = _derive_identity(kernel or {})
    grouped: dict[str, list[dict[str, Any]]] = {}
    for index, raw in enumerate(rules):
        rule, _problems = normalize_rule(raw, index, category=raw["category"])
        grouped.setdefault(rule["category"], []).append(rule)
    title = clean_novel_title(
        str(((kernel or {}).get("story_identity") or {}).get("title") or "")
    )
    return {
        "contract_version": CONTRACT_VERSION,
        "contract_type": contract_type,
        "lifecycle_status": "draft",
        "contract_purpose": (
            f"约束《{title}》的后续创作：保持已确认的类型与基调，"
            "守住创作边界，同时给剧情留出自然演化的空间。"
            if title
            else "约束后续创作的行为规范：保持已确认的设定一致，同时给剧情留出自然演化的空间。"
        ),
        "narrative_constraints": grouped,
        "unresolved_constraints": [],
        "change_policy": {},
        "style_and_tone_guard": guard_from_kernel(kernel or {}),
    }


def guard_from_kernel(kernel: dict[str, Any]) -> dict[str, Any]:
    """从已确认的内核派一份最小文风护栏。

    两个用途：fake provider 的确定性基线；以及给旧契约补齐缺失的护栏
    （`contract_document.repair_style_guard`——与运行时 `style_context`
    的兜底同源：已确认内核的 `story_identity.narrative_tone`）。
    """
    identity = kernel.get("story_identity") if isinstance(kernel, dict) else None
    identity = identity if isinstance(identity, dict) else {}
    tones = identity.get("narrative_tone")
    tone_list = (
        [str(t).strip() for t in tones if str(t).strip()]
        if isinstance(tones, list)
        else [str(tones).strip()] if str(tones or "").strip() else []
    )
    if not tone_list:
        tone_list = ["保持已确认的叙事基调与类型一致性"]
    return StyleAndToneGuard(
        tone_rules=tone_list[:4],
        provenance={"source": "kernel.story_identity.narrative_tone", "status": "derived"},
    ).model_dump(mode="json")


def contract_style_guard_problems(raw: Any) -> list[str]:
    """契约里的 `style_and_tone_guard` 是否齐备（缺失 / 缺 tone_rules）。

    它必须是 **Pydantic 强校验** 而不是 `align_dict_to_schema` 的相似度对齐：
    「整块缺失的嵌套对象」相似度对齐补不出来，于是一份没有文风约束的契约
    就这么过了编译和确认，运行时只打一条 WARNING 就放行。
    """
    guard = raw.get("style_and_tone_guard") if isinstance(raw, dict) else None
    if not isinstance(guard, dict) or not guard:
        return ["契约缺少 style_and_tone_guard（全书文风护栏），请补齐"]
    try:
        StyleAndToneGuard.model_validate(guard)
    except Exception as exc:  # noqa: BLE001
        return [f"style_and_tone_guard 不合法：{exc}"]
    return []


async def compile_contract(
    session: AsyncSession,
    project_id: str,
    *,
    contract_type: str = "baseline",
    persist: bool = False,
    user_id: str | None = None,
    kernel: dict[str, Any] | None = None,
    bible: dict[str, Any] | None = None,
    genesis: dict[str, Any] | None = None,
    planning: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """编译一份契约。`persist=False` 时只返回草案（开书阶段用）。

    `planning` 参数保留兼容，但**不再参与编译**：契约不写剧情规划。
    """
    kernel = kernel if kernel is not None else await context_service.load_kernel(session, project_id)
    bible = bible if bible is not None else await documents.bible_for_compile(session, project_id)
    if genesis is None:
        genesis = await context_service.load_genesis(session, project_id)

    scope = {
        "includes": ["kernel", "genesis", "bible"],
        "bible_version": (await documents.current_bible(session, project_id) or {}).get("version", 0),
        "constraints_only": True,
    }

    fallback = _fallback_document(
        contract_type=contract_type, kernel=kernel, planning=planning
    )
    response: GatewayResponse | None = None
    try:
        response = await model_gateway.chat_completion(
            node="contract",
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": _user_prompt(kernel=kernel, bible=bible, genesis=genesis),
                },
            ],
            session=session,
            user_id=user_id,
            prompt_template="architecture_contract",
            prompt_version="v2",
            temperature=0.2,
            max_tokens=16384,
            response_format={"type": "json_object"},
            # 真实模型失败就抛错（网关已重试）：契约是硬红线，不能静默换成一份
            # 只有身份规则的空基线让作者以为编译成功。fallback 只留给 fake provider。
            fallback_fn=(
                (lambda: fallback)
                if model_config_manager.get_config().provider == "fake"
                else None
            ),
        )
    except Exception as exc:  # noqa: BLE001
        if model_config_manager.get_config().provider != "fake":
            raise HardValidationFailed(f"契约编译失败：{exc}，请重试") from exc
        response = None

    raw: Any = (response.parsed_json if response and response.parsed_json else None)
    if not raw and model_config_manager.get_config().provider == "fake":
        raw = fallback
    # 本地模型在长提示下有两种退化输出，都必须当「没编译出」处理：
    # - 顶层数组：可能是规则列表，也可能是一段工具调用痕迹
    #   （`[{"name": ..., "input": ..., "output": ...}]`）；
    # - 非对象、非数组。
    junk_payload = False
    if isinstance(raw, list):
        if _looks_like_rules(raw):
            raw = {"narrative_constraints": {"narrative_expression": raw}}
        else:
            raw = {}
            junk_payload = True
    elif not isinstance(raw, dict):
        raw = {}
        junk_payload = True

    document, problems = normalize_contract(
        raw,
        contract_type=contract_type,
        scope=scope,
        kernel=kernel,
        genesis=genesis,
        bible=bible,
    )

    # 只要结果里有任何一段不是模型给的（数组/工具痕迹被判废），来源就不能写 model。
    used_fallback = junk_payload
    if not any(document["narrative_constraints"].values()):
        reason = (
            "模型这次返回的不是契约对象（像是数组或工具调用痕迹）"
            if junk_payload
            else "本次没有编译出任何规则"
        )
        # fake provider 才允许拿确定性基线继续跑测试；真实模型必须报错重试。
        # 一份「只有身份规则」的基线看起来像编译成功，作者会照着它往下写。
        if model_config_manager.get_config().provider != "fake":
            raise HardValidationFailed(f"契约编译失败：{reason}，请重试")
        baseline, baseline_problems = normalize_contract(
            fallback,
            contract_type=contract_type,
            scope=scope,
            kernel=kernel,
            genesis=genesis,
            bible=bible,
        )
        if any(baseline["narrative_constraints"].values()):
            document = baseline
            used_fallback = True
            problems = [*baseline_problems, f"{reason}：已按已确认的内核回落到确定性基线"]
        else:
            problems = [*problems, "本次没有编译出任何规则，且内核也派生不出基线"]

    # 文风护栏闸：缺 style_and_tone_guard / tone_rules 是硬缺陷。
    # 真实模型第一次缺了就带明确指令重试一次；两次都缺 → 报错，
    # 绝不让一份没有文风约束的契约流到确认与运行时。
    guard_errors = contract_style_guard_problems(document)
    if guard_errors and not used_fallback:
        if model_config_manager.get_config().provider == "fake":
            problems = [*problems, *guard_errors]
        else:
            retry_response: GatewayResponse | None = None
            try:
                retry_response = await model_gateway.chat_completion(
                    node="contract",
                    messages=[
                        {"role": "system", "content": SYSTEM_PROMPT},
                        {
                            "role": "user",
                            "content": _user_prompt(
                                kernel=kernel, bible=bible, genesis=genesis
                            )
                            + "\n\n【重试】上一次输出缺少 `style_and_tone_guard`（全书文风护栏）。"
                            "请在顶层补上 `style_and_tone_guard` 对象，其中 `tone_rules` 是 1~4 条"
                            "可执行的写法要求（字符串数组），`banned_jargon_or_cliches` 是禁用的"
                            "套话/八股（字符串数组）。其余内容保持不变，重新输出**完整** JSON：",
                        },
                    ],
                    session=session,
                    user_id=user_id,
                    prompt_template="architecture_contract_guard_retry",
                    prompt_version="v2",
                    temperature=0.2,
                    max_tokens=16384,
                    response_format={"type": "json_object"},
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("contract: 补齐文风护栏的重试调用失败：%s", exc)
            retry_raw: Any = (
                retry_response.parsed_json
                if retry_response and retry_response.parsed_json
                else None
            )
            retry_doc: dict[str, Any] | None = None
            if isinstance(retry_raw, dict):
                retry_doc, retry_problems = normalize_contract(
                    retry_raw,
                    contract_type=contract_type,
                    scope=scope,
                    kernel=kernel,
                    genesis=genesis,
                    bible=bible,
                )
            if (
                retry_doc is not None
                and not contract_style_guard_problems(retry_doc)
                and any(retry_doc["narrative_constraints"].values())
            ):
                document = retry_doc
                problems = retry_problems
                guard_errors = []
            else:
                raise HardValidationFailed(
                    "契约编译失败：模型两次都没有给出 style_and_tone_guard.tone_rules"
                    "（全书文风护栏），不能确认一份没有文风约束的契约。请重试。",
                    details={"label": "叙事契约", "errors": guard_errors},
                )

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
            rule["rule_id"]
            for entries in document["narrative_constraints"].values()
            for rule in entries
            if not rule["enforceable"]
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
        "lifecycle_status": "confirmed",
        "narrative_constraints": {
            key: [{**rule, "status": "confirmed"} for rule in entries]
            for key, entries in document["narrative_constraints"].items()
        },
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
