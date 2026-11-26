"""故事内核（Story Kernel）：这本书的身份，契约从它派生。

存储按《产品系统设计文档 v2.0》§6.1：

    当前内核 = `projects.kernel`（JSONB，一列存完整 Kernel 文档）。
    历史版本 = project_snapshots(kind='kernel')，每次确认存一份。

## 纯值文档

文档里没有 `{value, status, source}` 三段式：每个字段直接是业务值，唯一的状态
是文档级的 `lifecycle_status`。它由应用层维护——保存写 `draft`，作者确认写
`confirmed`，模型不参与决定。于是下游拿到的永远是一份可以直接读的 JSON，不必
在每个字段上先判断「这句算不算数」。

作者没定、现阶段也不该拍板的两项（书名、结局方向）取值为 `null`，并必须在
`pending_decisions` 里登记原因。`normalize_kernel` 双向守这条约定：null 必须
有登记，登记了却已经有值的条目视为过期、直接丢掉。

## 草稿与确认

保存只**原地改** `projects.kernel`，不升版；确认才 kernel_version +1 并存快照。
所以「列里的内容 ≠ 第 kernel_version 版快照」就是有未确认的草稿，不需要再拿
一张表记 draft 状态——同一件事记在两处，迟早会对不上。

## 生成、规整与派生是三件事

`propose_kernel()` 只生成：调用模型，把 JSON 解析结果交回，不写库。
`normalize_kernel()` 只规整：把任意来源的文档（模型的、作者改过的、旧版本的）
收敛成同一份纯值结构，并给出「还不能确认」的问题清单，不抛错。
`derive_clauses()` 只派生：纯函数，不读库、不调模型，同样的输入永远同样的条款。
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import HardValidationFailed, NotFound, VersionConflict
from app.db.session import fetch_all, fetch_one
from app.schemas.kernel import StoryKernel, StoryKernelV1_0
from app.services import contract as contract_service
from app.services.common import json_dumps, transaction
from app.services.model_gateway import GatewayResponse, model_gateway

logger = logging.getLogger("noveldirector.kernel")

KERNEL_VERSION = "1.0"

STATUS_DRAFT = "draft"
STATUS_CONFIRMED = "confirmed"
LIFECYCLE_STATUSES = (STATUS_DRAFT, STATUS_CONFIRMED)

SOURCE_MODEL = "model"
SOURCE_AUTHOR = "author"
SOURCE_FALLBACK = "fallback"
SOURCES = (SOURCE_MODEL, SOURCE_AUTHOR, SOURCE_FALLBACK)

#: 内核能推出、而平台不变量没覆盖的判定器。
KERNEL_ONLY_RULES: tuple[str, ...] = (
    "timeline.order",
    "knowledge.causality",
    "entities.exit",
)

#: 顶层必填字段。缺任何一个都不能确认。
REQUIRED_FIELDS: tuple[str, ...] = (
    "story_identity",
    "story_premise",
    "protagonist_core",
    "central_conflict",
    "dramatic_question",
    "narrative_engine",
    "reader_promise",
    "core_payoffs",
    "creative_boundaries",
)

#: 允许为 null 的字段：用户没提供时留白。
NULLABLE_FIELDS: tuple[str, ...] = (
    "title",
    "primary_genre",
    "core_motivation",
    "resolution_direction",
    "ending_direction",
)

#: 常见留白原因。
AUTO_PENDING_REASONS: dict[str, str] = {
    "title": "用户未提供书名，留待作者确定",
    "resolution_direction": "核心矛盾解决方向尚未明确，留待后续阶段确定",
    "ending_direction": "作者尚未指定结局走向，留待后续阶段决定",
}

#: 结构化字段在文档里的嵌套路径。
FIELD_PATHS: dict[str, tuple[str, ...]] = {
    "title": ("story_identity", "title"),
    "primary_genre": ("story_identity", "primary_genre"),
    "secondary_genres": ("story_identity", "secondary_genres"),
    "narrative_mechanisms": ("story_identity", "narrative_mechanisms"),
    "narrative_tone": ("story_identity", "narrative_tone"),
    "story_premise": ("story_premise",),
    "role": ("protagonist_core", "role"),
    "primary_goal": ("protagonist_core", "primary_goal"),
    "core_motivation": ("protagonist_core", "core_motivation"),
    "stakes": ("protagonist_core", "stakes"),
    "central_conflict": ("central_conflict",),
    "dramatic_question": ("dramatic_question",),
    "core_mechanism": ("narrative_engine", "core_mechanism"),
    "progression_mechanism": ("narrative_engine", "progression_mechanism"),
    "escalation_mechanism": ("narrative_engine", "escalation_mechanism"),
    "core_experience": ("reader_promise", "core_experience"),
    "emotional_experience": ("reader_promise", "emotional_experience"),
    "core_payoffs": ("core_payoffs",),
    "resolution_direction": ("resolution_direction",),
    "ending_direction": ("ending_direction",),
    "must_preserve": ("creative_boundaries", "must_preserve"),
    "must_avoid": ("creative_boundaries", "must_avoid"),
    "open_questions": ("open_questions",),
}

#: 单值文本字段上限。
TEXT_LIMIT = 300
#: 题材/风格这类短标签上限。
LABEL_LIMIT = 20
#: 标签条数上限。
MAX_LABELS = 8
#: open_questions 最多几条。
MAX_OPEN_QUESTIONS = 12
PAYOFF_CATEGORIES = ("plot", "mystery", "character", "emotional", "genre")


# ---------------------------------------------------------------------------
# 数据形状
# ---------------------------------------------------------------------------
def _text(value: Any, limit: int = TEXT_LIMIT) -> str:
    """去掉首尾空白并按上限截断；超长补省略号，不静默丢弃。"""
    out = str(value or "").strip()
    if len(out) > limit:
        out = out[: limit - 1].rstrip() + "…"
    return out


def clean_novel_title(title: Any) -> str | None:
    """清理并规整小说标题：
    1. 移除首尾空白、书名号《》与各类引号；
    2. 移除冒号（包括中文冒号 '：' 与英文冒号 ':'），避免冒号拼接书名；
    3. 若清空后为空则返回 None（支持用户手动清空）。
    """
    if title is None:
        return None
    raw = _unwrap(title)
    if raw is None:
        return None
    t = str(raw).strip()
    t = t.strip("《》\"'“”‘’").strip()
    if not t:
        return None
    # 移除冒号拼接：如 "末世：我在末世用手表回溯时间" -> "我在末世用手表回溯时间"
    if "：" in t or ":" in t:
        parts = [p.strip() for p in re.split(r"[:：]", t) if p.strip()]
        if len(parts) >= 2:
            prefix, main_title = parts[0], parts[1]
            if prefix in main_title:
                t = main_title
            elif main_title.startswith("我") or main_title.startswith("从") or main_title.startswith("开局"):
                t = f"{prefix}之{main_title}"
            else:
                t = f"{prefix}{main_title}"
        else:
            t = t.replace("：", "").replace(":", "")
    t = t.replace("：", "").replace(":", "").strip()
    return t or None


def blank_kernel() -> dict[str, Any]:
    """一份空内核。结构与 `schemas/kernel.py` 的 StoryKernel 一致。"""
    return {
        "kernel_version": KERNEL_VERSION,
        "story_identity": {
            "title": None,
            "primary_genre": None,
            "secondary_genres": [],
            "narrative_mechanisms": [],
            "narrative_tone": [],
        },
        "story_premise": "",
        "protagonist_core": {
            "role": None,
            "primary_goal": None,
            "core_motivation": None,
            "stakes": None,
        },
        "central_conflict": None,
        "dramatic_question": None,
        "narrative_engine": {
            "core_mechanism": None,
            "progression_mechanism": None,
            "escalation_mechanism": None,
        },
        "reader_promise": {
            "core_experience": None,
            "emotional_experience": None,
        },
        "core_payoffs": [],
        "resolution_direction": None,
        "ending_direction": None,
        "creative_boundaries": {
            "must_preserve": [],
            "must_avoid": [],
        },
        "open_questions": [],
    }


def _at(document: Any, path: tuple[str, ...], default: Any = None) -> Any:
    """按路径取值；中途不是 dict 就返回 default。"""
    node: Any = document
    for key in path:
        if not isinstance(node, dict):
            return default
        node = node.get(key, default)
    return node


def _is_legacy_field(raw: Any) -> bool:
    """旧文档的业务字段是 `{value, status, source}`；新结构里没有这种形状。"""
    return isinstance(raw, dict) and {"value", "status"} <= set(raw)


def _unwrap(raw: Any) -> Any:
    """旧三段式字段 → 纯值；被否决或标记未知的字段按「没有值」处理。"""
    if not _is_legacy_field(raw):
        return raw
    status = str(raw.get("status") or "").strip()
    if status in ("unknown", "rejected"):
        return None
    return raw.get("value")


def _field_text(raw: Any, limit: int = TEXT_LIMIT) -> str:
    """把一个单值字段读成字符串；缺失、空串与非文本一律给空串。"""
    value = _unwrap(raw)
    if isinstance(value, (int, float, bool)):
        value = str(value)
    if not isinstance(value, str):
        return ""
    return _text(value, limit)


def _nullable_text(raw: Any, limit: int = TEXT_LIMIT) -> str | None:
    """允许留白的单值字段：空值收敛成 null，不写成「未知」这类占位文本。"""
    return _field_text(raw, limit) or None


def _strings(
    raw: Any, *, limit: int = MAX_LABELS, chars: int = TEXT_LIMIT
) -> list[str]:
    """一组纯值字符串：去掉空项、去重、按上限截断。"""
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        value = _unwrap(item)
        body = _text(value, chars) if isinstance(value, (str, int, float)) else ""
        if body and body not in out:
            out.append(body)
        if len(out) >= limit:
            break
    return out


def _payoff(raw: Any, index: int = 1) -> dict[str, Any] | None:
    """一条核心回报：`{payoff_id, payoff, category, reader_expectation, completion_criteria}`。"""
    if isinstance(raw, dict):
        pid = _field_text(raw.get("payoff_id"), 32) or f"p{index}"
        body = _field_text(_unwrap(raw.get("payoff")))
        category = str(_unwrap(raw.get("category")) or "").strip().lower()
        expectation = _field_text(_unwrap(raw.get("reader_expectation")))
        criteria = _strings(raw.get("completion_criteria"), limit=5, chars=TEXT_LIMIT)
    else:
        pid = f"p{index}"
        body = _field_text(raw)
        category = ""
        expectation = ""
        criteria = []
    if not body:
        return None
    if category not in PAYOFF_CATEGORIES:
        category = "plot"
    if not expectation:
        expectation = f"期待看到{body}"
    if not criteria:
        criteria = [f"实现{body}"]
    return {
        "payoff_id": pid,
        "payoff": body,
        "category": category,
        "reader_expectation": expectation,
        "completion_criteria": criteria,
    }


def _payoffs(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(raw, start=1):
        payoff = _payoff(item, index=idx)
        if payoff is not None:
            out.append(payoff)
    return out


def _is_empty_field(kernel: dict[str, Any], field: str) -> bool:
    path = FIELD_PATHS.get(field)
    if path is None:
        return False
    value = _at(kernel, path)
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, list):
        return not value
    return False


def _open_question(raw: Any, index: int = 1) -> dict[str, Any] | None:
    """一条关键未知问题：`{question_id, question, importance, reason, related_fields}`。"""
    if isinstance(raw, dict):
        qid = _field_text(raw.get("question_id"), 32) or f"q{index}"
        question = _field_text(_unwrap(raw.get("question")), limit=200)
        importance = str(_unwrap(raw.get("importance")) or "").strip().lower()
        if importance not in ("high", "medium", "low"):
            importance = "medium"
        reason = _field_text(_unwrap(raw.get("reason")), limit=300)
        related = _strings(raw.get("related_fields"), limit=6, chars=64)
        if not question and raw.get("field"):
            field = _field_text(raw.get("field"), 64)
            question = f"如何确定 {field}？"
            if not related:
                related = [field]
        if not question:
            question = reason
    else:
        qid = f"q{index}"
        question = _field_text(raw, limit=200)
        importance = "medium"
        reason = "留待后续阶段明确"
        related = []
    if not question:
        return None
    if not reason:
        reason = "留待后续阶段明确"
    return {
        "question_id": qid,
        "question": question,
        "importance": importance,
        "reason": reason,
        "related_fields": related,
    }


def _open_questions(raw: Any, kernel: dict[str, Any], pending_raw: Any = None) -> list[dict[str, Any]]:
    """`open_questions` 提取与归整，兼容旧 pending_decisions。"""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    seen_fields: set[str] = set()
    idx = 1

    # 如果有旧 pending_decisions，先解析它
    for item in pending_raw if isinstance(pending_raw, list) else []:
        if isinstance(item, dict) and "field" in item:
            field = _field_text(item.get("field"), 64)
            if field not in FIELD_PATHS or not _is_empty_field(kernel, field):
                continue
            reason = _field_text(_unwrap(item.get("reason")), limit=300)
            if not reason:
                continue
            seen_fields.add(field)
            q_text = f"如何确定 {field}？"
            if q_text not in seen:
                seen.add(q_text)
                out.append({
                    "question_id": f"q{idx}",
                    "question": q_text,
                    "importance": "low" if field == "title" else "medium",
                    "reason": reason,
                    "related_fields": [field],
                })
                idx += 1

    for item in raw if isinstance(raw, list) else []:
        q = _open_question(item, index=idx)
        if q and q["question"] not in seen:
            seen.add(q["question"])
            for f in q.get("related_fields") or []:
                seen_fields.add(f)
            out.append(q)
            idx += 1
            if len(out) >= MAX_OPEN_QUESTIONS:
                break

    for field in NULLABLE_FIELDS:
        if field not in seen_fields and _is_empty_field(kernel, field):
            reason = AUTO_PENDING_REASONS.get(field, "留待后续阶段确定")
            q_text = f"如何确定 {field}？"
            if q_text not in seen:
                seen.add(q_text)
                out.append({
                    "question_id": f"q{idx}",
                    "question": q_text,
                    "importance": "low" if field == "title" else "medium",
                    "reason": reason,
                    "related_fields": [field],
                })
                idx += 1
    return out[:MAX_OPEN_QUESTIONS]


# ---------------------------------------------------------------------------
# 规整：任意来源的 Kernel 文档 → 纯值结构 + 问题清单
# ---------------------------------------------------------------------------
def _problems(kernel: dict[str, Any]) -> list[dict[str, str]]:
    """「还不能确认」的问题清单。按文档顺序报，前端据此逐块提示。"""
    problems: list[dict[str, str]] = []

    def need(field: str, filled: bool, message: str) -> None:
        if not filled:
            problems.append({"field": field, "message": message})

    identity = kernel["story_identity"]
    need("story_identity.primary_genre", bool(identity.get("primary_genre")), "主要题材还不能为空")
    need(
        "story_identity.narrative_tone",
        bool(identity.get("narrative_tone")),
        "叙事基调至少写一条",
    )

    need("story_premise", bool(kernel.get("story_premise")), "故事前提还不能为空")

    core = kernel["protagonist_core"]
    need("protagonist_core.role", bool(core.get("role")), "主角身份还不能为空")
    need("protagonist_core.primary_goal", bool(core.get("primary_goal")), "主角核心目标还不能为空")
    need("protagonist_core.stakes", bool(core.get("stakes")), "主角代价还不能为空")

    need("central_conflict", bool(kernel.get("central_conflict")), "核心矛盾还不能为空")
    need("dramatic_question", bool(kernel.get("dramatic_question")), "悬念问题还不能为空")

    engine = kernel["narrative_engine"]
    need("narrative_engine.core_mechanism", bool(engine.get("core_mechanism")), "叙事引擎的基础机制还不能为空")
    need("narrative_engine.progression_mechanism", bool(engine.get("progression_mechanism")), "叙事引擎的推进机制还不能为空")
    need("narrative_engine.escalation_mechanism", bool(engine.get("escalation_mechanism")), "叙事引擎的升级机制还不能为空")

    promise = kernel["reader_promise"]
    need(
        "reader_promise.core_experience",
        bool(promise.get("core_experience")),
        "核心阅读体验还不能为空",
    )

    need(
        "core_payoffs",
        bool(kernel.get("core_payoffs")),
        "核心回报至少写一条",
    )

    need(
        "creative_boundaries.must_preserve",
        bool(kernel.get("creative_boundaries", {}).get("must_preserve")),
        "必须保留的创意至少写一条",
    )
    return problems


def normalize_kernel(
    raw: dict[str, Any],
    *,
    lifecycle_status: str | None = None,
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """规整内核并返回 `(kernel, problems)`。"""
    raw = raw if isinstance(raw, dict) else {}

    identity_raw = raw.get("story_identity")
    identity_raw = identity_raw if isinstance(identity_raw, dict) else {}
    identity = {
        "title": clean_novel_title(identity_raw.get("title")),
        "primary_genre": _nullable_text(identity_raw.get("primary_genre"), 60),
        "secondary_genres": _strings(
            identity_raw.get("secondary_genres"), limit=MAX_LABELS, chars=LABEL_LIMIT
        ),
        "narrative_mechanisms": _strings(
            identity_raw.get("narrative_mechanisms"), limit=MAX_LABELS, chars=LABEL_LIMIT
        ),
        "narrative_tone": _strings(
            identity_raw.get("narrative_tone"), limit=MAX_LABELS, chars=LABEL_LIMIT
        ),
    }

    promise_raw = raw.get("reader_promise")
    promise_raw = promise_raw if isinstance(promise_raw, dict) else {}
    emotional_exp = promise_raw.get("emotional_experience")
    if emotional_exp is None:
        emotional_exp = promise_raw.get("emotional_arc")
    promise = {
        "core_experience": _nullable_text(promise_raw.get("core_experience")),
        "emotional_experience": _nullable_text(emotional_exp),
    }

    payoffs_raw = raw.get("core_payoffs")
    if payoffs_raw is None:
        payoffs_raw = promise_raw.get("core_payoffs")
    core_payoffs = _payoffs(payoffs_raw)

    core_raw = raw.get("protagonist_core")
    core_raw = core_raw if isinstance(core_raw, dict) else {}
    core = {
        "role": _nullable_text(core_raw.get("role")),
        "primary_goal": _nullable_text(core_raw.get("primary_goal")),
        "core_motivation": _nullable_text(core_raw.get("core_motivation")),
        "stakes": _nullable_text(core_raw.get("stakes")),
    }

    engine_raw = raw.get("narrative_engine")
    engine_raw = engine_raw if isinstance(engine_raw, dict) else {}
    engine = {
        "core_mechanism": _nullable_text(engine_raw.get("core_mechanism")),
        "progression_mechanism": _nullable_text(engine_raw.get("progression_mechanism")),
        "escalation_mechanism": _nullable_text(engine_raw.get("escalation_mechanism")),
    }

    boundaries_raw = raw.get("creative_boundaries")
    boundaries_raw = boundaries_raw if isinstance(boundaries_raw, dict) else {}
    boundaries = {
        "must_preserve": _strings(boundaries_raw.get("must_preserve")),
        "must_avoid": _strings(boundaries_raw.get("must_avoid")),
    }

    status = lifecycle_status or str(raw.get("lifecycle_status") or "").strip()
    if status not in LIFECYCLE_STATUSES:
        status = STATUS_DRAFT

    kernel: dict[str, Any] = {
        "kernel_version": KERNEL_VERSION,
        "lifecycle_status": status,
        "story_identity": identity,
        "story_premise": _field_text(raw.get("story_premise")),
        "protagonist_core": core,
        "central_conflict": _nullable_text(raw.get("central_conflict")),
        "dramatic_question": _nullable_text(raw.get("dramatic_question")),
        "narrative_engine": engine,
        "reader_promise": promise,
        "core_payoffs": core_payoffs,
        "resolution_direction": _nullable_text(raw.get("resolution_direction")),
        "ending_direction": _nullable_text(raw.get("ending_direction")),
        "creative_boundaries": boundaries,
        "open_questions": [],
    }

    kernel["open_questions"] = _open_questions(
        raw.get("open_questions"), kernel, pending_raw=raw.get("pending_decisions")
    )
    if "commercial_positioning" in raw and isinstance(raw["commercial_positioning"], dict):
        pos_raw = raw["commercial_positioning"]
        kernel["commercial_positioning"] = {
            "platform_fit": _field_text(pos_raw.get("platform_fit")),
            "target_audience": _field_text(pos_raw.get("target_audience")),
            "selling_points": _strings(pos_raw.get("selling_points"), limit=4),
            "execution_risks": _strings(pos_raw.get("execution_risks"), limit=3),
        }

    return kernel, _problems(kernel)


def validate_confirmed(kernel: dict[str, Any]) -> list[dict[str, str]]:
    """确认门槛：用 Pydantic 模型做最后一道结构校验。

    `normalize_kernel` 已经逐项报问题了；这里再跑一遍模型不是重复劳动——模型是
    文档结构的唯一定义（`schemas/kernel.py`），数组长度、枚举、必填键由它兜底。
    """
    try:
        StoryKernelV1_0.model_validate(kernel)
    except ValidationError as exc:
        return [
            {
                "field": ".".join(str(part) for part in error.get("loc") or ()),
                "message": str(error.get("msg") or "结构不合法"),
            }
            for error in exc.errors()
        ]
    return []


# ---------------------------------------------------------------------------
# 提示词：方案原文（System Prompt / User Prompt 模板）
# ---------------------------------------------------------------------------
KERNEL_SYSTEM_PROMPT = """你是专业的商业网文故事架构师，负责根据用户提供的原始创意、创作偏好和约束，提炼作品稳定的故事核心（Story Kernel）。

Story Kernel 为后续世界设定、人物设计、叙事架构和正文创作提供源头依据。本阶段不生成市场分析、目标读者画像、详细世界观、完整人物档案、分章大纲或正文。

## 生成原则
1. 忠实内核，自由叙述（Kernel Fidelity, Narrative Freedom）：
   - 【必须忠实的内核】人物关系与情感羁绊、核心机制的规则与代价、结局方向、作者明示的风格要求。这些是不可更改的事实，必须逐条拆分记录在 creative_boundaries.must_preserve 中，不得合并省略或弱化。
   - 【允许并鼓励重构的部分】叙述顺序、场景选择、对手与组织的具体形态、地点与道具的细节、次要人物的增删。网文的第一原则是"先给结果，再给原因"：如果按原文顺序推进会让核心机制（金手指/回溯/系统/重生）拖到三章之后才首次显形，你就必须把该机制的结果前置到开篇，把"为什么"留给后续章节回答。事实不变，顺序改变。
   - 【判据】若原文顺序会导致核心机制无法在前三章显形，请在 creative_boundaries.must_preserve 中显式登记"机制必须前置显形"这条作者意图，并把机制本身的规则与代价写进 narrative_engine。
2. 全字段深度推演（无空值原则）：
   - 本阶段要求所有字段均有高质量内容，绝不输出 null、空字符串或空数组。充分发挥专业商业网文架构师的推演与架构能力，根据输入进行严密、自洽的补全推演。
   - 小说标题（story_identity.title）：若用户未在原始创意中指定书名，必须自动推演生成一个极具商业网文吸引力、契合题材亮点的书名。注意：书名中绝不要包含冒号（严禁使用诸如《末世：xxx》或《xxx：yyy》等带冒号的拼接命名，必须是自然流畅的现代商业网文书名，例如《我在末世拯救死党》、《末日时间回溯者》等）。若用户明确提供了书名，则忠实采用用户书名。
   - 题材分类与叙事机制：必须明确 primary_genre；推演给出 1~3 个融合题材标签（secondary_genres，如 ["时间循环", "末日生存"]）；推演给出 1~2 个特殊叙事机制（narrative_mechanisms，如 ["时间回溯", "死亡因果循环"]）；提炼 1~3 个风格基调（narrative_tone，如 ["幽默悬疑", "黑色幽默"]）。全部必须有内容，不得为空。
   - 主角核心设计（protagonist_core）：
     - role：主角在故事起点的基本身份定位（开局定位，不写中后期成长身份），不得为空；
     - primary_goal：主角贯穿全书主线的核心行动目标，不得为空；
     - core_motivation：主角行动的深层心理动力与情感羁绊（基于处境进行深度推演），不得为空；
     - stakes：失败、放弃或回溯失效的核心沉重代价，不得为空。
   - 核心动力与悬念：深入提炼贯穿全书的核心对抗双方与矛盾焦点（central_conflict），以及牵引读者一路追更的终极悬念问句（dramatic_question），不得为空。
   - 叙事引擎（narrative_engine）：必须完整推演 core_mechanism（产生剧情的基础机制）、progression_mechanism（推进信息/关系/局势发展的机制）、escalation_mechanism（风险/阻力/代价升级的机制），不得为空。
   - 读者承诺（reader_promise）：必须完整推演 core_experience（读者主导阅读爽点/体感）与 emotional_experience（阅读情绪曲线与情感反差张力体验），不得为空。
   - 核心戏剧回报（core_payoffs）：根据故事规模推演 2~4 项关键的戏剧回报模式（包含 payoff_id, payoff, category, reader_expectation, completion_criteria），不得为空。
   - 收束与结局方向：
     - resolution_direction：核心矛盾解决方向与破局路径推演，不得为空；
     - ending_direction：全书结局走向与终局情感落点推演，不得为空。
   - 创作边界（creative_boundaries）：
     - must_preserve：记录用户原始创意中的核心事实、关键动作与指定基调（至少1条），不得为空；
     - must_avoid：若用户未指定禁令，请根据该题材类型推演 1~3 条行业公认的雷区与毒点（如 ["避免配角强行降智衬托", "避免回溯代价被随意稀释"]），不得为空。
   - 关键未知问题（open_questions）：推演 1~3 个对后续世界观深化或架构展开有重要影响的未决探讨点（如设定层面的未知谜团、规则漏洞或潜在代价），不得为空。
3. 零占位符硬约束：
   - 严禁在任何字段输出 "未知"、"未定"、"待补充"、"暂无"、"..."、"string"、"null"、"none" 等无意义占位符。必须输出具体有实质信息的推演内容。
4. 思考与推演收敛硬约束（Thinking Discipline）：
   - 聚焦核心因果逻辑：思考过程紧扣核心矛盾、因果逻辑与边界红线，进行深度要点推演，严禁逐条复述输入原文或字段说明。
   - 内部思考控制在 2000~3500 字以内：快速敲定故事内核与推演逻辑闭环即可。
   - 严禁在思考过程中提前起草完整 JSON 草稿或伪代码；想清关键决策后立刻结束思考，直接输出最终合法 JSON。

## 输出格式
只输出一个合法的 JSON 对象，不使用 Markdown 代码块（禁止 ```json 标记），不输出任何额外解释。纯中文输出（JSON 键名和枚举值除外）。所有字段均须完整推演填写，不可为 null 或空。

{
  "kernel_version": "1.0",
  "story_identity": {
    "title": "吸引人的商业网文书名（绝不带冒号），如用户已指定则忠实采用",
    "primary_genre": "主题材分类，如 科幻/悬疑/末世危机",
    "secondary_genres": ["融合题材标签1", "融合题材标签2"],
    "narrative_mechanisms": ["特殊叙事机制，如 时间回溯/因果律循环"],
    "narrative_tone": ["叙事基调与风格标签，如 幽默悬疑/黑色幽默"]
  },
  "story_premise": "一句话核心前提（起因+核心机制+核心困局），忠实内核事实",
  "protagonist_core": {
    "role": "主角在故事起点的基本身份定位（开局定位，不写中后期成长身份）",
    "primary_goal": "主角贯穿全书主线的核心行动目标",
    "core_motivation": "主角行动的深层动力与情感羁绊（深度推演，不为空）",
    "stakes": "失去/失败的核心代价"
  },
  "central_conflict": "核心对抗力量与矛盾焦点",
  "dramatic_question": "全书核心悬念问句（牵引读者追更的终极问题）",
  "narrative_engine": {
    "core_mechanism": "故事依靠什么核心机制持续产生新事件和冲突",
    "progression_mechanism": "随着故事发展，哪些信息、关系或局势发生变化使故事取得新进展",
    "escalation_mechanism": "随着故事发展，阻力、风险或代价如何升级使故事不陷入重复"
  },
  "reader_promise": {
    "core_experience": "读者追更获得的主导阅读体感与爽点",
    "emotional_experience": "阅读情绪曲线与情感基调体验（深度推演，不为空）"
  },
  "core_payoffs": [
    {
      "payoff_id": "p1",
      "payoff": "必须兑现的戏剧回报模式，推演2~4项",
      "category": "plot | mystery | character | emotional | genre",
      "reader_expectation": "前置调动的读者期待",
      "completion_criteria": ["验收标准1", "验收标准2"]
    }
  ],
  "resolution_direction": "核心矛盾的解决方向与破局路径（深度推演，不为空）",
  "ending_direction": "全书结局走向与情感落点（深度推演，不为空）",
  "creative_boundaries": {
    "must_preserve": ["用户明确提出的核心设定、关键事实与风格要求，至少1项"],
    "must_avoid": ["用户明确禁止的元素，或推演该题材下应避免的雷区与毒点，至少1项"]
  },
  "open_questions": [
    {
      "question_id": "q1",
      "question": "影响后续世界观深化或架构展开的未决探讨点",
      "importance": "high | medium | low",
      "reason": "为何此时不宜直接拍死，留待哪个阶段具体细化",
      "related_fields": ["涉及的字段名，如 protagonist_core.core_motivation"]
    }
  ]
}
"""

KERNEL_USER_PROMPT = """## 原始创意
<idea>
{original_idea}
</idea>

## 创作偏好
<preferences>
{user_preferences}
</preferences>

## 创作约束
<constraints>
{user_constraints}
</constraints>

请根据上述内容，提炼并输出 Story Kernel JSON。
"""


def build_user_prompt(
    *,
    original_idea: str,
    user_preferences: str,
    user_constraints: str,
) -> str:
    """按 USER PROMPT 模板拼提示词。空值写成「（未提供）」，不留空小节。"""

    def body(value: str, placeholder: str = "（未提供）") -> str:
        text = (value or "").strip()
        return text or placeholder

    return KERNEL_USER_PROMPT.format(
        original_idea=body(original_idea),
        user_preferences=body(user_preferences),
        user_constraints=body(user_constraints),
    )


# ---------------------------------------------------------------------------
# 派生：内核 → 契约条款（纯函数）
# ---------------------------------------------------------------------------
def _value(node: Any, *path: str) -> str:
    """按路径取一个纯值字段的文本；取不到给空串。"""
    for key in path:
        if not isinstance(node, dict):
            return ""
        node = node.get(key)
    if isinstance(node, (str, int, float)):
        return str(node).strip()
    return ""


def _soft_clause(clause_id: str, name: str, body: str) -> dict[str, Any]:
    """身份层条款没有判定器：写成 hard 是欺骗——闸门根本拦不住。"""
    return {
        "id": clause_id,
        "name": name,
        "category": contract_service.CATEGORY_WORLD,
        "layer": contract_service.SOFT,
        "content": body,
        "judge": contract_service.JUDGE_NONE,
        "params": {},
        "source": contract_service.SOURCE_MODEL,
    }


def derive_clauses(kernel: dict[str, Any], pov_mode: str | None = None) -> list[dict[str, Any]]:
    """从内核推出整套条款（含平台不变量与人称视角规则）。纯函数，不读库、不调模型。"""
    kernel, _ = normalize_kernel(kernel or {})
    clauses: list[dict[str, Any]] = list(contract_service.default_clauses())

    if pov_mode:
        if pov_mode == "first_person":
            pov_content = "人称视角一致性：全文必须严格采用第一人称（“我”）叙事，主角不得出现场外上帝全知视角或第三人称自我称呼。"
        elif pov_mode == "third_multiple":
            pov_content = "人称视角一致性：全文采用第三人称多视角叙事，各场景须明确当前视角归属，视角转换需有明确场景边界。"
        elif pov_mode == "third_omniscient":
            pov_content = "人称视角一致性：全文采用第三人称全知视角叙事，可全局审视各方人物状态与宏观局势，注意保持客观沉稳的叙事基调。"
        else:
            pov_content = "人称视角一致性：全文必须严格采用第三人称有限视角叙事，以主角感官为边界，严禁擅自切换上帝全知视角偷窥他人内心。"

        clauses.append(
            {
                "id": "kernel.pov_consistency",
                "name": "人称视角一致性",
                "category": contract_service.CATEGORY_WORLD,
                "layer": contract_service.SOFT,
                "content": pov_content,
                "judge": contract_service.JUDGE_NONE,
                "params": {"pov_mode": pov_mode},
                "source": contract_service.SOURCE_MODEL,
            }
        )

    clauses.extend(
        [
            {
                "id": "kernel.timeline_order",
                "name": "结果不得早于起因",
                "category": contract_service.CATEGORY_WORLD,
                "layer": contract_service.HARD,
                "content": "结果不得早于起因：被引用为起因的事件必须排在结果之前。",
                "judge": "code:entity.timeline_order",
                "params": {},
                "source": contract_service.SOURCE_MODEL,
            },
            {
                "id": "kernel.knowledge_causality",
                "name": "知识必须有来源",
                "category": contract_service.CATEGORY_REVEAL,
                "layer": contract_service.HARD,
                "content": "角色获得知识必须有来源：没有获得事件，就不能拿它行动。",
                "judge": "code:entity.character_knows",
                "params": {"check": contract_service.KNOWLEDGE_CHECK_CAUSALITY},
                "source": contract_service.SOURCE_MODEL,
            },
            {
                "id": "kernel.entities_exit",
                "name": "退场角色不得再行动",
                "category": contract_service.CATEGORY_BEHAVIOR,
                "layer": contract_service.HARD,
                "content": "退场（死亡/失踪）的角色不得再以在场身份行动。",
                "judge": "code:entity.character_alive",
                "params": {},
                "source": contract_service.SOURCE_MODEL,
            },
        ]
    )

    identity = kernel["story_identity"]
    core = kernel["protagonist_core"]
    engine = kernel["narrative_engine"]
    promise = kernel["reader_promise"]

    identity_texts = [
        ("kernel.premise", "故事必须始终是这个前提", kernel.get("story_premise") or ""),
        (
            "kernel.protagonist",
            "主角必须带着这个目标行动",
            "；".join(
                part
                for part in (
                    core.get("role"),
                    core.get("primary_goal"),
                    core.get("core_motivation"),
                    core.get("stakes"),
                )
                if part
            ),
        ),
        ("kernel.conflict", "核心矛盾必须持续施压", kernel.get("central_conflict") or ""),
        ("kernel.question", "悬念问题必须一直悬着", kernel.get("dramatic_question") or ""),
        (
            "kernel.engine",
            "每章必须让叙事引擎转起来",
            "；".join(
                part
                for part in (
                    engine.get("core_mechanism"),
                    engine.get("progression_mechanism"),
                    engine.get("escalation_mechanism"),
                )
                if part
            ),
        ),
        (
            "kernel.promise",
            "必须兑现读者承诺",
            "；".join(
                part
                for part in (
                    promise.get("core_experience"),
                    promise.get("emotional_experience"),
                )
                if part
            ),
        ),
        ("kernel.title", "作品名", identity.get("title") or ""),
        ("kernel.genre", "主要题材", identity.get("primary_genre") or ""),
    ]
    if kernel.get("commercial_positioning") and isinstance(kernel["commercial_positioning"], dict):
        positioning = kernel["commercial_positioning"]
        identity_texts.append(
            (
                "kernel.positioning",
                "商业定位必须成立",
                "；".join(
                    part
                    for part in (
                        positioning.get("platform_fit"),
                        positioning.get("target_audience"),
                        "、".join(positioning.get("selling_points") or []),
                    )
                    if part
                ),
            )
        )

    for clause_id, prefix, body in identity_texts:
        if not body:
            continue
        clauses.append(_soft_clause(clause_id, prefix, f"{prefix}：{body}"))

    for index, payoff in enumerate(kernel.get("core_payoffs") or []):
        body = payoff.get("payoff")
        if not body:
            continue
        pid = payoff.get("payoff_id") or f"p{index + 1}"
        cat = payoff.get("category") or "plot"
        expectation = payoff.get("reader_expectation") or ""
        criteria = "；".join(payoff.get("completion_criteria") or [])
        content = f"必须兑现的核心回报（{cat}）：{body}"
        if expectation:
            content += f"；读者期待：{expectation}"
        if criteria:
            content += f"；验收标准：{criteria}"
        clauses.append(
            _soft_clause(
                f"kernel.payoff.{pid}",
                f"核心回报 {pid}",
                content,
            )
        )

    # 创作边界给独立条款：must_avoid 是作者明确禁止的方向，不能和爽点混在同一条里。
    for index, item in enumerate(kernel.get("creative_boundaries", {}).get("must_preserve", []), start=1):
        clauses.append(
            {
                "id": f"kernel.preserve.{index}",
                "name": f"必须保留 {index}",
                "category": contract_service.CATEGORY_STYLE,
                "layer": contract_service.PREFERENCE,
                "content": f"不可改变的核心创意：{item}",
                "judge": contract_service.JUDGE_NONE,
                "params": {},
                "source": contract_service.SOURCE_MODEL,
            }
        )
    for index, item in enumerate(kernel.get("creative_boundaries", {}).get("must_avoid", []), start=1):
        clauses.append(
            {
                "id": f"kernel.avoid.{index}",
                "name": f"必须避免 {index}",
                "category": contract_service.CATEGORY_STYLE,
                "layer": contract_service.PREFERENCE,
                "content": f"作者明确禁止的方向：{item}",
                "judge": contract_service.JUDGE_NONE,
                "params": {},
                "source": contract_service.SOURCE_MODEL,
            }
        )

    # 解决方向
    res_direction = kernel.get("resolution_direction") or ""
    if res_direction:
        clauses.append(
            {
                "id": "kernel.resolution",
                "name": "解决方向",
                "category": contract_service.CATEGORY_STYLE,
                "layer": contract_service.PREFERENCE,
                "content": f"故事核心矛盾的解决方向：{res_direction}",
                "judge": contract_service.JUDGE_NONE,
                "params": {},
                "source": contract_service.SOURCE_MODEL,
            }
        )

    # 结局方向是 Plan 的叙事引力：它约束「往哪去」，不规定「怎么结束」。
    ending = kernel.get("ending_direction") or ""
    if ending:
        clauses.append(
            {
                "id": "kernel.ending",
                "name": "结局方向",
                "category": contract_service.CATEGORY_STYLE,
                "layer": contract_service.PREFERENCE,
                "content": f"故事应朝这个结局方向收束（只约束方向，不预设具体结局情节）：{ending}",
                "judge": contract_service.JUDGE_NONE,
                "params": {},
                "source": contract_service.SOURCE_MODEL,
            }
        )
    return clauses


def derived_rule_keys(clauses: list[dict[str, Any]]) -> list[str]:
    """派生结果里实际绑定到判定器的规则键（供测试与 UI 展示用）。"""
    keys: list[str] = []
    for clause in clauses:
        key = contract_service.evaluator_key(clause)
        if key:
            keys.append(key)
    return keys


def is_filled(kernel: dict[str, Any]) -> bool:
    """这份内核里有没有真正写下的内容（空骨架返回 False）。"""
    kernel, _ = normalize_kernel(kernel or {})
    if kernel.get("story_premise"):
        return True
    if kernel.get("story_identity", {}).get("primary_genre"):
        return True
    if kernel.get("protagonist_core", {}).get("role"):
        return True
    if kernel.get("central_conflict"):
        return True
    return bool(kernel.get("core_payoffs"))


# ---------------------------------------------------------------------------
# 生成：按方案调模型（不写库）
# ---------------------------------------------------------------------------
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


def _looks_like_kernel(item: Any) -> bool:
    """这个对象是不是一份 Kernel 文档（允许被数组包一层）。"""
    return isinstance(item, dict) and any(
        key in item for key in ("story_premise", "story_identity", "central_conflict")
    )


def _coerce_kernel_payload(payload: Any) -> dict[str, Any] | None:
    """把模型给的 JSON 收敛成内核文档。

    实测这个模型会稳定地犯两种错，两种都得接住，否则「模型答得差不多」
    会被当成「模型没答」：
    1. 返回数组而不是对象（`[{...}]`）；
    2. 把真正的 JSON 当字符串塞进 content 字段。
    """
    if isinstance(payload, list):
        payload = next((item for item in payload if _looks_like_kernel(item)), None)
    if not isinstance(payload, dict):
        return None

    nested = payload.get("content")
    if isinstance(nested, str) and nested.strip().startswith("{"):
        try:
            inner = json.loads(nested)
        except ValueError:
            inner = None
        if _looks_like_kernel(inner):
            payload = inner

    return payload


async def _commit_usage(session: AsyncSession | None) -> None:
    """落盘 usage 记录。与开书向导同一条约定：记账失败不拖垮主流程。"""
    if session is None:
        return
    try:
        await session.commit()
    except Exception:  # noqa: BLE001
        await session.rollback()


async def propose_kernel(
    *,
    original_idea: str,
    user_preferences: str | None = None,
    user_constraints: str | None = None,
    session: AsyncSession | None = None,
    user_id: str | None = None,
) -> dict[str, Any]:
    """按方案生成 Story Kernel；返回 `{kernel, source, problems}`。

    三个入参就是 USER PROMPT 的三个占位符：原始创意、用户创作偏好、
    用户创作约束。函数**不写库**——提议只是预览，落库在保存或确认时发生。

    这里不读圣经：文档 §4.1 把定内核排在建圣经之前，世界观是按内核生成的。
    """
    prompt = build_user_prompt(
        original_idea=original_idea,
        user_preferences=_json_block(user_preferences),
        user_constraints=_json_block(user_constraints),
    )
    system_message = {"role": "system", "content": KERNEL_SYSTEM_PROMPT}

    async def _ask(extra: str = "") -> GatewayResponse | None:
        """调一次模型。模型层异常在这里收敛成 None，由调用方决定重试还是报错。"""
        try:
            return await model_gateway.chat_completion(
                node="kernel",
                task_name="构建故事核心 (Kernel)",
                messages=[system_message, {"role": "user", "content": prompt + extra}],
                session=session,
                user_id=user_id,
                prompt_template="onboarding_kernel",
                prompt_version="v5",
                # 结构化定义要的是稳定判断：温度压低，预算放宽到能写满
                # 结构、机制、回报与待决事项。
                temperature=0.3,
                max_tokens=16384,
                response_format={"type": "json_object"},
                schema_validator=StoryKernel,
            )
        except Exception as exc:  # noqa: BLE001 - 模型层异常统一转成可重试的 422
            logger.warning("kernel: 模型调用失败或返回非 JSON：%s", exc)
            return None

    # 两次而不是一次：模型偶尔整体返回数组或把 JSON 塞进 content，收紧形状
    # 说明比整段重抽更可能改对。两次都失败才把错误交给作者。
    attempts = (
        "",
        (
            "\n\n【重试】只输出一个 JSON 对象（不要数组、不要代码块、严禁 Markdown 围栏）。"
            "顶层字段必须与 System Prompt 里的 Schema 完全一致：story_identity、"
            "story_premise、protagonist_core、central_conflict、dramatic_question、"
            "narrative_engine、reader_promise、core_payoffs、resolution_direction、"
            "ending_direction、creative_boundaries、open_questions 一个都不能少；"
            "core_payoffs 至少 1 项，包含 payoff_id, payoff, category, reader_expectation, completion_criteria。"
        ),
    )
    last_problems: list[dict[str, str]] = []
    for index, extra in enumerate(attempts):
        res = await _ask(extra)
        await _commit_usage(session)
        if res is None:
            continue
        document = _coerce_kernel_payload(res.parsed_json)
        if document is None:
            if res.provider == "fake":
                # provider=fake 就是没有模型：用确定性模板顶上，并如实标注来源。
                # 模板只用输入里已有的信息，不替作者编设定。
                template, problems = normalize_kernel(
                    fallback_kernel(
                        original_idea=original_idea,
                        user_constraints=user_constraints,
                    )
                )
                return {
                    "kernel": template,
                    "lifecycle_status": STATUS_DRAFT,
                    "source": SOURCE_FALLBACK,
                    "problems": problems,
                }
            continue
        kernel, problems = normalize_kernel(document)
        # 结构校验是独立环节：缺任何必填项都算这次输出不可用，重试一次。
        # 不把半份内核交给作者去猜「哪里没写」——Schema 已经写清楚了。
        if problems:
            last_problems = problems
            if index + 1 < len(attempts):
                logger.info(
                    "kernel: 第 %s 次结构不完整（%s），重试",
                    index + 1,
                    "；".join(problem["message"] for problem in problems),
                )
            continue
        return {
            "kernel": kernel,
            "lifecycle_status": STATUS_DRAFT,
            "source": SOURCE_MODEL,
            "problems": problems,
        }

    raise HardValidationFailed(
        "模型连续两次没有给出通过结构校验的 Story Kernel。"
        "请稍后重试；这次没有写入任何数据。",
        details={"label": "故事内核", "problems": last_problems},
    )


def fallback_kernel(
    *,
    original_idea: str,
    user_constraints: str | None = None,
) -> dict[str, Any]:
    """`provider=fake` 时的确定性推演模板：所有字段均填入合理推演值，标题不带冒号。"""
    kernel = blank_kernel()
    kernel["story_premise"] = _text(original_idea) or "主角在危机中探索真相与救赎"
    title_seed = re.sub(r"[，。！？：；\s]+", "", original_idea)[:8] if original_idea else "末日回溯"
    kernel["story_identity"]["title"] = clean_novel_title(f"{title_seed}纪元")
    kernel["story_identity"]["primary_genre"] = "科幻/末世危机"
    kernel["story_identity"]["secondary_genres"] = ["时间循环", "生存求生"]
    kernel["story_identity"]["narrative_mechanisms"] = ["时间回溯"]
    kernel["story_identity"]["narrative_tone"] = ["幽默悬疑"]
    kernel["protagonist_core"]["role"] = "末世幸存者"
    kernel["protagonist_core"]["primary_goal"] = "打破时间死循环，救回牺牲的好友"
    kernel["protagonist_core"]["core_motivation"] = "对好友牺牲的强烈负罪感与不甘，誓要改写既定命运"
    kernel["protagonist_core"]["stakes"] = "好友永久死亡且自身陷入未知因果反噬"
    kernel["central_conflict"] = "主角试图改写命运与既定死亡规则之间的对抗"
    kernel["dramatic_question"] = "主角能否在无数次错误循环中找到打破因果宿命的真正出路？"
    kernel["narrative_engine"]["core_mechanism"] = "时间回溯机制触发新事件与局势重启"
    kernel["narrative_engine"]["progression_mechanism"] = "每次回溯获得新的线索与世界真相碎片"
    kernel["narrative_engine"]["escalation_mechanism"] = "朋友死亡方式愈发诡异，回溯代价逐步上升"
    kernel["reader_promise"]["core_experience"] = "悬念层层揭晓的解谜爽感与破局快感"
    kernel["reader_promise"]["emotional_experience"] = "紧张生死博弈中的荒诞幽默与真挚友情"
    kernel["core_payoffs"] = [
        {
            "payoff_id": "p1",
            "payoff": "首次成功避开既定死劫",
            "category": "plot",
            "reader_expectation": "期待看到手表回溯改变结局",
            "completion_criteria": ["成功延缓一次致命危机"],
        },
        {
            "payoff_id": "p2",
            "payoff": "揭开好友必死背后的第一层规则真相",
            "category": "mystery",
            "reader_expectation": "期待弄清为何回溯无法直接救人",
            "completion_criteria": ["锁定世界运转的底层异常规则"],
        },
    ]
    kernel["resolution_direction"] = "从对抗表层物理死亡转向破解世界底层因果规则"
    kernel["ending_direction"] = "解开末世真相终局，与好友并肩打破循环迎来新生"
    if original_idea:
        kernel["creative_boundaries"]["must_preserve"] = [_text(original_idea)]
    else:
        kernel["creative_boundaries"]["must_preserve"] = ["主角拥有时间回溯能力并探寻真相"]
    if user_constraints and str(user_constraints).strip():
        kernel["creative_boundaries"]["must_avoid"] = [
            part.strip()
            for part in str(user_constraints).replace("\n", "；").split("；")
            if part.strip()
        ]
    else:
        kernel["creative_boundaries"]["must_avoid"] = ["避免无逻辑降智反派", "避免战力与因果机制失衡崩塌"]
    kernel["open_questions"] = [
        {
            "question_id": "q1",
            "question": "时间回溯手表的物理来源与背后的意志究竟是什么？",
            "importance": "high",
            "reason": "决定第二卷世界观扩张方向",
            "related_fields": ["narrative_engine.core_mechanism"],
        }
    ]
    return kernel


# ---------------------------------------------------------------------------
# 读写：projects.kernel + project_snapshots(kind='kernel')
# ---------------------------------------------------------------------------
_PROJECT_SQL = """
    SELECT id, kernel_version, kernel, genre_primary, genre_tags, platform_id,
           protagonist_id, archived_at
      FROM projects
     WHERE id = :pid
"""

#: 一次写整份 Kernel 文档 + 版本号。草稿与确认走同一条语句，只是版本号不同。
_UPDATE_SQL = """
    UPDATE projects
       SET kernel         = CAST(:kernel AS JSONB),
           kernel_version = :kernel_version,
           updated_at     = now()
     WHERE id = :pid
"""

_SNAPSHOT_COLUMNS = "version, snapshot, change_reason, created_at"
#: 读快照时一并带上项目当前的主角引用——它是 projects 的列，不在快照里。
_SNAPSHOT_SELECT = (
    "SELECT s.version, s.snapshot, s.change_reason, s.created_at, p.protagonist_id "
    "FROM project_snapshots s JOIN projects p ON p.id = s.project_id"
)


def _kernel_from_row(row: dict[str, Any]) -> dict[str, Any]:
    stored = row.get("kernel")
    if isinstance(stored, str):
        try:
            stored = json.loads(stored)
        except ValueError:
            stored = None
    if not isinstance(stored, dict):
        return blank_kernel()
    # 列里的文档可能是旧结构；读的时候就转换，不要求数据先迁移完。
    kernel, _ = normalize_kernel(stored)
    return kernel


def _kernel_from_snapshot(row: dict[str, Any]) -> dict[str, Any]:
    body = row["snapshot"] if isinstance(row["snapshot"], dict) else {}
    stored = body.get("kernel") if isinstance(body.get("kernel"), dict) else {}
    # 快照是「已确认的身份」：状态按 confirmed 读，不信任旧文档里可能缺的键。
    kernel, _ = normalize_kernel(stored, lifecycle_status=STATUS_CONFIRMED)
    return {
        **kernel,
        "version": int(row["version"]),
        "source": body.get("source") or SOURCE_MODEL,
        "context": body.get("context") or {},
        "change_reason": row["change_reason"],
        "created_at": row["created_at"],
        # 主角引用是 projects 的列，不属于 Kernel 文档；快照读出来时补回去，
        # 下游拿到的仍是「这份身份 + 它指向谁」的完整记录。
        "protagonist_id": row.get("protagonist_id"),
    }


def _snapshot_body(kernel: dict[str, Any], row: dict[str, Any], *, source: str) -> dict:
    """快照内容：内核本身 + 当时的题材/平台。

    刻意不存派生出来的条款——`derive_clauses` 是纯函数，条款能由这份快照
    重算。存一份就是存了一个会漂移的副本：判定器改了，副本还是旧的，
    但看上去像权威记录。
    """
    return {
        "kernel": {k: kernel[k] for k in blank_kernel()},
        "context": {
            "genre_primary": row["genre_primary"],
            "genre_tags": list(row["genre_tags"] or []),
            "platform_id": row["platform_id"],
        },
        "source": source,
    }


def _content(kernel: dict[str, Any]) -> dict[str, Any]:
    """比较用的内容视图：规整后去掉文档级状态与快照元数据。"""
    normalized, _ = normalize_kernel(kernel or {})
    for key in ("lifecycle_status", "version", "source", "context", "change_reason", "created_at"):
        normalized.pop(key, None)
    return normalized


def _same(left: dict[str, Any], right: dict[str, Any]) -> bool:
    """两份内核内容是否一致。lifecycle_status 不参与比较。"""
    return _content(left) == _content(right)


async def _ensure_protagonist(
    session: AsyncSession, project_id: str, protagonist_id: str | None
) -> None:
    """内核引用的主角必须是**这本书**的人物。

    projects.protagonist_id 上有复合外键，跨项目引用本来就会被拦。但拦下来的
    是 asyncpg 的 ForeignKeyViolationError——接口 500，作者只看到「服务内部
    错误」，还以为是自己网断了。提前查一次，换成能读懂的 422。
    """
    if not protagonist_id:
        return
    row = await fetch_one(
        session,
        "SELECT 1 AS ok FROM characters WHERE id = :cid AND project_id = :pid",
        cid=str(protagonist_id),
        pid=project_id,
    )
    if not row:
        raise HardValidationFailed(
            "故事内核里的主角不属于这本书",
            details={
                "problems": [
                    {"field": "protagonist_id", "message": "主角必须是本项目的人物"}
                ]
            },
        )


async def _snapshot_at(
    session: AsyncSession, project_id: str, version: int
) -> dict[str, Any] | None:
    row = await fetch_one(
        session,
        f"{_SNAPSHOT_SELECT} WHERE s.project_id = :pid AND s.kind = 'kernel' AND s.version = :v",
        pid=project_id,
        v=int(version),
    )
    return _kernel_from_snapshot(row) if row else None


async def _insert_snapshot(
    session: AsyncSession,
    project_id: str,
    version: int,
    body: dict[str, Any],
    *,
    user_id: str | None,
    change_reason: str | None,
) -> None:
    # 不用 ON CONFLICT DO UPDATE：版本快照是「当时的身份」，被覆盖就等于
    # 篡改历史。撞了唯一约束说明调用方算错了版本号，应该炸出来。
    await session.execute(
        text(
            """
            INSERT INTO project_snapshots
                (project_id, kind, version, snapshot, change_reason, created_by)
            VALUES
                (:pid, 'kernel', :version, CAST(:body AS JSONB), :reason, :uid)
            """
        ),
        {
            "pid": project_id,
            "version": int(version),
            "body": json_dumps(body),
            "reason": change_reason,
            "uid": user_id,
        },
    )


async def current_kernel(session: AsyncSession, project_id: str) -> dict[str, Any]:
    """当前列里的内核 + 它相对已确认版本是不是草稿。

    返回 `{kernel, version, confirmed, has_draft, protagonist_id}`：
    - `kernel` 是 `projects.kernel` 里的内容（作者可能刚改过、还没确认）；
    - `version` 是**已确认**的版本号，0 表示从没确认过；
    - `confirmed` 是第 `version` 版快照（没有则 None）；
    - `has_draft` 为真表示列里的内容与那一版不一致。
    """
    row = await fetch_one(session, _PROJECT_SQL, pid=project_id)
    if not row:
        raise NotFound("project not found", details={"project_id": project_id})
    kernel = _kernel_from_row(row)
    version = int(row["kernel_version"] or 0)
    confirmed = await _snapshot_at(session, project_id, version) if version else None
    has_draft = is_filled(kernel) and (
        confirmed is None or not _same(kernel, confirmed)
    )
    kernel["lifecycle_status"] = STATUS_DRAFT if has_draft else STATUS_CONFIRMED
    return {
        "kernel": kernel,
        "version": version,
        "confirmed": confirmed,
        "has_draft": has_draft,
        "protagonist_id": (
            str(row["protagonist_id"]) if row.get("protagonist_id") else None
        ),
    }


async def active_kernel(session: AsyncSession, project_id: str) -> dict[str, Any] | None:
    """当前**生效**的内核 = 第 kernel_version 版快照。从没确认过返回 None。"""
    row = await fetch_one(
        session, "SELECT kernel_version FROM projects WHERE id = :pid", pid=project_id
    )
    if not row:
        return None
    version = int(row["kernel_version"] or 0)
    return await _snapshot_at(session, project_id, version) if version else None


async def kernel_versions(session: AsyncSession, project_id: str) -> list[dict[str, Any]]:
    rows = await fetch_all(
        session,
        f"{_SNAPSHOT_SELECT} WHERE s.project_id = :pid AND s.kind = 'kernel' ORDER BY s.version DESC",
        pid=project_id,
    )
    return [_kernel_from_snapshot(r) for r in rows]


async def save_kernel(
    session: AsyncSession,
    project_id: str,
    kernel: dict[str, Any],
    *,
    source: str = SOURCE_MODEL,
    protagonist_id: str | None = None,
) -> dict[str, Any]:
    """原地改 `projects.kernel`，**不升版**。

    作者在表单里每敲一次「保存」就升一版，会把版本历史变成输入历史；
    版本只在确认时才有意义。所以保存不写快照，版本号原地不动。

    `lifecycle_status` 由这里决定，不接受客户端自称「已确认」：内容与已确认
    快照一致才算 confirmed，否则一律 draft。
    """
    normalized, problems = normalize_kernel(kernel, lifecycle_status=STATUS_DRAFT)
    if source not in SOURCES:
        source = SOURCE_MODEL

    async with transaction(session):
        row = await fetch_one(session, _PROJECT_SQL + " FOR UPDATE", pid=project_id)
        if not row or row["archived_at"] is not None:
            raise NotFound("project not found", details={"project_id": project_id})
        ref = protagonist_id or (
            str(row["protagonist_id"]) if row.get("protagonist_id") else None
        )
        await _ensure_protagonist(session, project_id, ref)
        if protagonist_id:
            # 主角引用是 projects 的列，不是 Kernel 文档的字段；传了就要落下去，
            # 否则调用方「指明这个内核属于谁」的动作是静默无效的。
            await session.execute(
                text(
                    "UPDATE projects SET protagonist_id = :cid, updated_at = now() "
                    "WHERE id = :pid"
                ),
                {"cid": protagonist_id, "pid": project_id},
            )
        version = int(row["kernel_version"] or 0)
        confirmed = await _snapshot_at(session, project_id, version) if version else None
        has_draft = confirmed is None or not _same(normalized, confirmed)
        normalized["lifecycle_status"] = (
            STATUS_DRAFT if has_draft else STATUS_CONFIRMED
        )
        await session.execute(
            text(_UPDATE_SQL),
            {
                "pid": project_id,
                "kernel": json_dumps(normalized),
                "kernel_version": version,
            },
        )

    return {
        "kernel": {**normalized, "version": version},
        "problems": problems,
        "clauses": derive_clauses(normalized),
        "has_draft": has_draft,
    }


async def materialize_kernel(
    session: AsyncSession,
    project_id: str,
    kernel: dict[str, Any],
    *,
    user_id: str | None = None,
    source: str = SOURCE_MODEL,
    protagonist_id: str | None = None,
    change_reason: str | None = None,
) -> dict[str, Any]:
    """在**调用方已有的事务里**写入一个已确认的内核（开书时用）。

    为什么不能直接复用 `confirm_kernel`：它自己开事务，而 `transaction()`
    遇到已有事务会先 COMMIT —— 在开书那个大事务中间调用，会把半截项目提交掉。
    开书流程要的是「内核行 + 契约行 + 章节行」一起成功或一起回滚。
    """
    normalized, problems = normalize_kernel(kernel, lifecycle_status=STATUS_CONFIRMED)
    problems = problems + validate_confirmed(normalized)
    if problems:
        raise HardValidationFailed(
            "故事内核还不完整，无法建书", details={"problems": problems}
        )
    if source not in SOURCES:
        source = SOURCE_MODEL

    row = await fetch_one(session, _PROJECT_SQL, pid=project_id)
    if not row:
        raise NotFound("project not found", details={"project_id": project_id})
    # 主角引用不属于 Kernel 文档：它由第 1 步/建书时回填到 projects 列。
    if protagonist_id:
        await _ensure_protagonist(session, project_id, protagonist_id)
        await session.execute(
            text(
                "UPDATE projects SET protagonist_id = :cid, updated_at = now() "
                "WHERE id = :pid"
            ),
            {"cid": protagonist_id, "pid": project_id},
        )
    new_version = int(row["kernel_version"] or 0) + 1
    await session.execute(
        text(_UPDATE_SQL),
        {
            "pid": project_id,
            "kernel": json_dumps(normalized),
            "kernel_version": new_version,
        },
    )
    await _insert_snapshot(
        session,
        project_id,
        new_version,
        _snapshot_body(normalized, row, source=source),
        user_id=user_id,
        change_reason=change_reason or "开书确认",
    )
    return {
        "kernel": {**normalized, "version": new_version},
        "clauses": derive_clauses(normalized),
    }


async def confirm_kernel(
    session: AsyncSession,
    project_id: str,
    *,
    version: int | None = None,
    user_id: str | None = None,
    contract_status: str = contract_service.STATUS_CONFIRMED,
    change_reason: str | None = None,
) -> dict[str, Any]:
    """确认当前列里的内核：kernel_version +1，存一份快照，并落派生契约。

    两件事必须在同一个事务里：内核生效而契约没更新，等于「身份换了、尺子还是旧的」，
    下一章的闸门会按旧身份判，而作者以为改过了。

    `version` 是**乐观锁**：客户端把它看到的版本号带上，对不上就 409 让前端
    刷新，不拿旧界面覆盖别人刚确认的身份。
    """
    async with transaction(session):
        # 行锁就是这里的并发保证：一个项目一行，`FOR UPDATE` 让两个并发的
        # 确认排成一队，第二个看到的是第一个提交后的 kernel_version。
        row = await fetch_one(session, _PROJECT_SQL + " FOR UPDATE", pid=project_id)
        if not row or row["archived_at"] is not None:
            raise NotFound("project not found", details={"project_id": project_id})

        current_version = int(row["kernel_version"] or 0)
        if version is not None and int(version) != current_version:
            raise VersionConflict(
                "故事内核已被修改，请重新载入后再确认",
                details={"expected": int(version), "current": current_version},
            )

        kernel, problems = normalize_kernel(
            _kernel_from_row(row), lifecycle_status=STATUS_CONFIRMED
        )
        problems = problems + validate_confirmed(kernel)
        if problems:
            raise HardValidationFailed(
                "故事内核还不完整，无法确认", details={"problems": problems}
            )

        if row.get("protagonist_id"):
            await _ensure_protagonist(session, project_id, str(row["protagonist_id"]))
        new_version = current_version + 1
        clauses = derive_clauses(kernel)
        await session.execute(
            text(_UPDATE_SQL),
            {
                "pid": project_id,
                "kernel": json_dumps(kernel),
                "kernel_version": new_version,
            },
        )
        await _insert_snapshot(
            session,
            project_id,
            new_version,
            _snapshot_body(kernel, row, source=SOURCE_AUTHOR),
            user_id=user_id,
            change_reason=change_reason,
        )
        contract = await contract_service.insert_contract(
            session,
            project_id,
            clauses,
            source=contract_service.SOURCE_MODEL,
            status=contract_status,
            user_id=user_id,
            extra_warnings=[
                (
                    f"本版契约由故事内核 v{new_version} 派生（"
                    f"{len(clauses)} 条，其中 "
                    f"{len([c for c in clauses if contract_service.evaluator_key(c)])} 条绑定判定器）"
                )
            ],
        )

    return {
        "kernel": {**kernel, "version": new_version},
        "contract": contract,
        "clauses": clauses,
    }
