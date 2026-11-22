"""Story Kernel 转为纯值结构

Revision ID: 0030
Revises: 0029
Create Date: 2026-11-16

§6.1 的 Kernel 文档不再给每个字段包 `{value, status, source}`：

- 每个字段直接是业务值，唯一的状态是文档级 `lifecycle_status`；
- `title` / `ending_direction` 允许为 null，并在 `pending_decisions` 登记原因；
- `core_payoffs` 嵌进 `reader_promise`，每条只剩 `{payoff, category}`；
- 新增 `commercial_positioning`、`protagonist_core.temperament`、
  `story_identity.tone_execution`、`reader_promise.emotional_arc`；
- 删除 `resolution_direction`、`open_questions`、`narrative_mechanisms`、
  `payoff_id`、`reader_expectation`、`completion_criteria`。

读取侧（`normalize_kernel`）本来就兼容旧文档；这个迁移把库里的历史行一次性
转干净，免得「当前内容」与「已确认快照」一直停留在两套形状上。

旧字段的去向：`emotional_experience` → `emotional_arc`；顶层 `core_payoffs` →
`reader_promise.core_payoffs`；`genre_experience` 没有对应字段，丢弃。

**补齐待决事项**：真实项目里有状态已 confirmed、`title` / `ending_direction` 却
还是 `null` 的行，且 `pending_decisions` 里一条都没有。纯值结构要求「留白必须
登记」，所以这里给这两项补上标准理由；其余还没填的字段（卖点、执行风险等）也
各补一条「仍在待定」，免得 `null` 在库里来历不明。已有的待决事项连同理由原样
保留。
"""

from __future__ import annotations

import json
from typing import Any

from alembic import op
from sqlalchemy import text

revision = "0030"
down_revision = "0029"
branch_labels = None
depends_on = None

_PAYOFF_CATEGORIES = ("emotional", "mystery", "dramatic", "genre")

#: 纯值文档里可能为空、且作者未必打算现在填的业务字段（结构取自 `StoryKernelV1_0`）。
_FORM_FIELDS = (
    "title",
    "primary_genre",
    "secondary_genres",
    "narrative_tone",
    "tone_execution",
    "story_premise",
    "role",
    "temperament",
    "primary_goal",
    "core_motivation",
    "stakes",
    "central_conflict",
    "dramatic_question",
    "core_mechanism",
    "progression_mechanism",
    "escalation_mechanism",
    "platform_fit",
    "target_audience",
    "selling_points",
    "execution_risks",
    "core_experience",
    "emotional_arc",
    "core_payoffs",
    "ending_direction",
    "must_preserve",
    "must_avoid",
)

#: 这两项哪怕其他内容都齐了，也可能永远不由模型填：用户没给就是没给。
_NEVER_GUESSED = {"title": "尚未确定书名", "ending_direction": "尚未确定结局走向"}


def _unwrap(raw: Any) -> Any:
    """旧三段式字段 → 纯值；unknown / rejected 视为没有值。"""
    if isinstance(raw, dict) and {"value", "status"} <= set(raw):
        if str(raw.get("status") or "").strip() in ("unknown", "rejected"):
            return None
        return raw.get("value")
    return raw


def _text(raw: Any) -> str:
    value = _unwrap(raw)
    if isinstance(value, (int, float, bool)):
        value = str(value)
    return value.strip() if isinstance(value, str) else ""


def _nullable(raw: Any) -> str | None:
    return _text(raw) or None


def _strings(raw: Any) -> list[str]:
    # 旧文档偶尔把整个列表包成 `{value: [...], status: ...}`。
    if isinstance(raw, dict):
        raw = _unwrap(raw)
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        body = _text(item)
        if body and body not in out:
            out.append(body)
    return out


def _payoffs(raw: Any) -> list[dict[str, str]]:
    if not isinstance(raw, list):
        return []
    out: list[dict[str, str]] = []
    for item in raw:
        if isinstance(item, str):
            body, category = item.strip(), ""
        elif isinstance(item, dict):
            body = _text(item.get("payoff"))
            category = _text(item.get("category"))
        else:
            continue
        if not body:
            continue
        if category not in _PAYOFF_CATEGORIES:
            category = "dramatic"
        out.append({"payoff": body, "category": category})
    return out


def _flat(document: dict[str, Any]) -> dict[str, Any]:
    """把嵌套文档摊平，方便按字段名看「空没空」。"""
    identity = document["story_identity"]
    core = document["protagonist_core"]
    engine = document["narrative_engine"]
    positioning = document["commercial_positioning"]
    promise = document["reader_promise"]
    boundaries = document["creative_boundaries"]
    return {
        "title": identity["title"],
        "primary_genre": identity["primary_genre"],
        "secondary_genres": identity["secondary_genres"],
        "narrative_tone": identity["narrative_tone"],
        "tone_execution": identity["tone_execution"],
        "story_premise": document["story_premise"],
        "role": core["role"],
        "temperament": core["temperament"],
        "primary_goal": core["primary_goal"],
        "core_motivation": core["core_motivation"],
        "stakes": core["stakes"],
        "central_conflict": document["central_conflict"],
        "dramatic_question": document["dramatic_question"],
        "core_mechanism": engine["core_mechanism"],
        "progression_mechanism": engine["progression_mechanism"],
        "escalation_mechanism": engine["escalation_mechanism"],
        "platform_fit": positioning["platform_fit"],
        "target_audience": positioning["target_audience"],
        "selling_points": positioning["selling_points"],
        "execution_risks": positioning["execution_risks"],
        "core_experience": promise["core_experience"],
        "emotional_arc": promise["emotional_arc"],
        "core_payoffs": promise["core_payoffs"],
        "ending_direction": document["ending_direction"],
        "must_preserve": boundaries["must_preserve"],
        "must_avoid": boundaries["must_avoid"],
    }


def _blank(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, list):
        return not value
    return False


def _is_blank(document: dict[str, Any], field: str, value: Any) -> bool:
    """这个字段在纯值结构里是不是空着。

    `title` / `ending_direction` 已经是 `None` 的，只会因为「现阶段不归模型拍板」
    而留白，和别的字段空着不是一回事：没有结局方向照样可以写，没有书名不行。
    """
    if field in _NEVER_GUESSED:
        return value is None
    return _blank(value)


def _pending(document: dict[str, Any], existing: Any) -> list[dict[str, Any]]:
    """保留库里原有的待决事项，再补上迁移必须登记的留白。"""
    merged = [
        dict(item)
        for item in (existing if isinstance(existing, list) else [])
        if isinstance(item, dict) and item.get("field") and item.get("reason")
    ]
    decided = {str(item.get("field")) for item in merged}
    flat = _flat(document)
    for field in _FORM_FIELDS:
        if field in ("must_avoid", "core_payoffs"):
            # 表单没有「不填」的语义：`must_avoid` 用户没给禁令是正常状态；
            # `core_payoffs` 不在摊平表里，拿不到就无从判断，别凭空值登记。
            continue
        if field in decided:
            continue
        if not _is_blank(document, field, flat.get(field)):
            continue
        reason = _NEVER_GUESSED.get(field) or f"尚未确定（{field}）"
        merged.append({"field": field, "reason": reason})
        decided.add(field)
    return merged


def _convert(stored: Any, *, lifecycle: str) -> dict[str, Any]:
    raw = stored if isinstance(stored, dict) else {}
    identity = raw.get("story_identity") if isinstance(raw.get("story_identity"), dict) else {}
    core = (
        raw.get("protagonist_core")
        if isinstance(raw.get("protagonist_core"), dict)
        else {}
    )
    engine = (
        raw.get("narrative_engine")
        if isinstance(raw.get("narrative_engine"), dict)
        else {}
    )
    promise = raw.get("reader_promise") if isinstance(raw.get("reader_promise"), dict) else {}
    positioning = (
        raw.get("commercial_positioning")
        if isinstance(raw.get("commercial_positioning"), dict)
        else {}
    )
    boundaries = (
        raw.get("creative_boundaries")
        if isinstance(raw.get("creative_boundaries"), dict)
        else {}
    )

    payoffs_raw = promise.get("core_payoffs")
    if payoffs_raw is None:
        payoffs_raw = raw.get("core_payoffs")
    emotional_arc = promise.get("emotional_arc")
    if emotional_arc is None:
        emotional_arc = promise.get("emotional_experience")

    document = {
        "kernel_version": "1.0",
        "lifecycle_status": lifecycle,
        "story_identity": {
            "title": _nullable(identity.get("title")),
            "primary_genre": _text(identity.get("primary_genre")),
            "secondary_genres": _strings(identity.get("secondary_genres")),
            "narrative_tone": _strings(identity.get("narrative_tone")),
            "tone_execution": _text(identity.get("tone_execution")),
        },
        "story_premise": _text(raw.get("story_premise")),
        "protagonist_core": {
            "role": _text(core.get("role")),
            "temperament": _text(core.get("temperament")),
            "primary_goal": _text(core.get("primary_goal")),
            "core_motivation": _text(core.get("core_motivation")),
            "stakes": _text(core.get("stakes")),
        },
        "central_conflict": _text(raw.get("central_conflict")),
        "dramatic_question": _text(raw.get("dramatic_question")),
        "narrative_engine": {
            "core_mechanism": _text(engine.get("core_mechanism")),
            "progression_mechanism": _text(engine.get("progression_mechanism")),
            "escalation_mechanism": _text(engine.get("escalation_mechanism")),
        },
        "commercial_positioning": {
            "platform_fit": _text(positioning.get("platform_fit")),
            "target_audience": _text(positioning.get("target_audience")),
            "selling_points": _strings(positioning.get("selling_points")),
            "execution_risks": _strings(positioning.get("execution_risks")),
        },
        "reader_promise": {
            "core_experience": _text(promise.get("core_experience")),
            "emotional_arc": _text(emotional_arc),
            "core_payoffs": _payoffs(payoffs_raw),
        },
        "ending_direction": _nullable(raw.get("ending_direction")),
        "creative_boundaries": {
            "must_preserve": _strings(boundaries.get("must_preserve")),
            "must_avoid": _strings(boundaries.get("must_avoid")),
        },
    }
    document["pending_decisions"] = _pending(
        document, raw.get("pending_decisions")
    )
    return document


def _load(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return None
    return value


def upgrade() -> None:
    conn = op.get_bind()

    # 当前内核：草稿状态跟着 kernel_version 走——确认过（version>0）的快照，
    # 列里的内容在保存时被当成 confirmed；其余按 draft 读。
    rows = conn.execute(
        text("SELECT id, kernel_version, kernel FROM projects")
    ).mappings().all()
    for row in rows:
        version = int(row["kernel_version"] or 0)
        document = _convert(
            _load(row["kernel"]),
            lifecycle="confirmed" if version > 0 else "draft",
        )
        conn.execute(
            text("UPDATE projects SET kernel = CAST(:body AS JSONB) WHERE id = :pid"),
            {
                "pid": row["id"],
                "body": json.dumps(document, ensure_ascii=False),
            },
        )

    # 历史快照：快照本身就是「已确认的身份」。
    snapshots = conn.execute(
        text("SELECT id, snapshot FROM project_snapshots WHERE kind = 'kernel'")
    ).mappings().all()
    for row in snapshots:
        body = _load(row["snapshot"])
        body = body if isinstance(body, dict) else {}
        body["kernel"] = _convert(body.get("kernel"), lifecycle="confirmed")
        conn.execute(
            text("UPDATE project_snapshots SET snapshot = CAST(:body AS JSONB) WHERE id = :sid"),
            {
                "sid": row["id"],
                "body": json.dumps(body, ensure_ascii=False),
            },
        )


def downgrade() -> None:
    """不回退数据：旧结构需要为每个字段编造 status/source。

    读路径（`normalize_kernel`）仍兼容旧文档，所以真正需要回退版本时，代码
    回退即可正常读取；把纯值重新包成 `{value, status, source}` 只会制造
    「这批来源是谁」的假记录。
    """
