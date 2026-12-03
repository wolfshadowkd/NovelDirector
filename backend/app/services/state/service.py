from __future__ import annotations

import json
import logging
import re
import uuid
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.errors import (
    Conflict,
    HardValidationFailed,
    IdempotencyMismatch,
    NotFound,
    RuleViolation,
    VersionConflict,
)
from app.db.session import fetch_all, fetch_one
from app.schemas.contracts import CommitResult, DeltaDraft
from app.services.analytics import record_event
from app.services.common import (
    checksum,
    coerce_progress,
    json_dumps,
    normalize_knowledge_value,
    payload_hash,
    transaction,
    uuid_or_none,
)
from app.services.drift import detect_drift
from app.services.state import field_dictionary, value_shape
from app.services.state.enums import normalize_enum
from app.services.state.presentation import assign_presentation
from app.services.state.projector import project_item
from app.services.state.rules import validate_action_contract, validate_items
from app.services.state.state_view import (
    goal_status_for,
    load_state,
    quantity_delta,
    structural_for,
)

logger = logging.getLogger("noveldirector.state.service")

# (table, id column) per entity type — derived from the field dictionary so an
# entity type is declared exactly once (P2-7).
ENTITY_LOOKUP: dict[str, tuple[str, str]] = {
    entity_type: (
        table,
        "project_id" if entity_type in field_dictionary.PROJECT_KEYED_ENTITIES else "id",
    )
    for entity_type, table in field_dictionary.ENTITY_TABLE.items()
}

SCALAR_CAS_FIELDS = {
    "character": {"status", "core_desire", "core_fear", "flaw", "speech_style"},
    "relationship": {"affinity", "relation_type"},
    "thread": {"state", "progress"},
    "item_holding": {"quantity"},
    "foreshadow": {"state"},
    "goal": {"structural_progress"},
}

#: Delta 字段名与列名不一致的少数几处。CAS 要比的是列上的当前值，
#: 不是 to_value：`goal.structural_progress` 落在 `goals.progress`。
CAS_COLUMN = {
    ("goal", "structural_progress"): "progress",
}


def _as_str(value: Any) -> str | None:
    if value is None:
        return None
    return str(value)


async def _owned_entity(
    session: AsyncSession, project_id: str, entity_type: str, entity_id: str
) -> dict[str, Any] | None:
    table, id_column = ENTITY_LOOKUP[entity_type]
    if entity_type == "world":
        # 运行时状态按 project_id 一行，跨项目裸查 `WHERE project_id = :pid`
        # 会变成回调不变量，查不到时 `_owned_entity` 会误报「不属于本项目」。
        row = await fetch_one(
            session,
            f"SELECT * FROM {table} WHERE project_id = :pid",
            pid=project_id,
        )
    else:
        row = await fetch_one(
            session,
            f"SELECT * FROM {table} WHERE project_id = :pid AND {id_column} = :eid",
            pid=project_id,
            eid=entity_id,
        )
    if not row:
        raise HardValidationFailed(
            f"{entity_type} {entity_id} does not belong to this project",
            details={"entity_type": entity_type, "entity_id": entity_id},
        )
    return row


def _auto_from_value(entity_type: str, row: dict[str, Any], field: str) -> Any:
    allowed = SCALAR_CAS_FIELDS.get(entity_type, set())
    if field not in allowed:
        return None
    column = CAS_COLUMN.get((entity_type, field), field)
    value = row.get(column)
    if column in {"progress", "quantity"} and value is not None:
        return float(value) if column == "progress" else int(value)
    return value


async def _validate_draft(
    session: AsyncSession,
    project_id: str,
    draft: DeltaDraft,
    chapter: dict[str, Any],
) -> list[dict[str, Any]]:
    if len(draft.items) > settings.max_delta_items:
        raise HardValidationFailed(
            "too many delta items",
            details={"max": settings.max_delta_items, "actual": len(draft.items)},
        )

    items: list[dict[str, Any]] = []
    for item in sorted(draft.items, key=lambda i: i.seq):
        try:
            # 提交边界放行旧字段名：升级前已生成、此刻正摆在作者眼前的选项带着
            # `emotion` / `trust` 这类名字，直接拒掉等于让按钮点不动。模型边界
            # （`director._normalize_items`）用的是严格模式，新选项只会用文档词表。
            field_dictionary.validate_shape(
                item.entity_type, item.field, legacy=True
            )
        except ValueError as exc:
            raise HardValidationFailed(str(exc)) from exc

        entity_id = _as_str(item.entity_id)
        is_creation = (item.entity_type, item.field) in field_dictionary.CREATION_FIELDS
        if item.entity_type == "world":
            entity_id = None
        if item.entity_type == "timeline" and item.field == "add_event":
            entity_id = entity_id or str(uuid.uuid4())

        # 智能实体 ID 自动兜底（仅针对系统选项，防模型漏传或已有选项缺失 entity_id）
        if not entity_id and (draft.source == "system_option" or draft.option_id):
            if item.entity_type in {"character", "knowledge"}:
                protagonist_row = await fetch_one(
                    session,
                    """
                    SELECT id FROM characters
                    WHERE project_id = :pid AND (role = 'protagonist' OR status = 'alive')
                    ORDER BY (role = 'protagonist') DESC, created_at ASC LIMIT 1
                    """,
                    pid=project_id,
                )
                if protagonist_row:
                    entity_id = str(protagonist_row["id"])
            elif item.entity_type == "goal":
                c_goal_id = chapter.get("goal_id")
                if c_goal_id:
                    entity_id = str(c_goal_id)
                else:
                    goal_row = await fetch_one(
                        session,
                        """
                        SELECT id FROM goals
                        WHERE project_id = :pid AND status = 'active'
                        ORDER BY (level = 'chapter' AND ref_no = :cno) DESC, (level = 'chapter') DESC, created_at ASC LIMIT 1
                        """,
                        pid=project_id,
                        cno=int(chapter.get("chapter_no") or 1),
                    )
                    if goal_row:
                        entity_id = str(goal_row["id"])
            elif item.entity_type == "thread":
                thread_row = await fetch_one(
                    session,
                    """
                    SELECT id FROM plot_threads
                    WHERE project_id = :pid AND state NOT IN ('closed', 'abandoned')
                    ORDER BY is_main DESC, created_at ASC LIMIT 1
                    """,
                    pid=project_id,
                )
                if thread_row:
                    entity_id = str(thread_row["id"])

        if entity_id and uuid_or_none(entity_id) is None:
            # 兼容模型误将角色名或剧情线名作为 entity_id 的情况
            if item.entity_type == "character":
                c_row = await fetch_one(
                    session,
                    "SELECT id FROM characters WHERE project_id = :pid AND name = :name LIMIT 1",
                    pid=project_id,
                    name=entity_id,
                )
                if c_row:
                    entity_id = str(c_row["id"])
            elif item.entity_type == "thread":
                t_row = await fetch_one(
                    session,
                    "SELECT id FROM plot_threads WHERE project_id = :pid AND name = :name LIMIT 1",
                    pid=project_id,
                    name=entity_id,
                )
                if t_row:
                    entity_id = str(t_row["id"])
            elif item.entity_type == "goal":
                g_row = await fetch_one(
                    session,
                    "SELECT id FROM goals WHERE project_id = :pid AND title = :title LIMIT 1",
                    pid=project_id,
                    title=entity_id,
                )
                if g_row:
                    entity_id = str(g_row["id"])

        if item.entity_type == "knowledge" and not entity_id:
            if draft.source == "system_option" or draft.option_id:
                logger.warning(
                    "Skipping orphan system_option item with missing entity_id: %s.%s",
                    item.entity_type,
                    item.field,
                )
                continue
            raise HardValidationFailed(
                "knowledge/add requires entity_id of the character",
                details={"entity_type": item.entity_type, "field": item.field},
            )
        if item.entity_type == "item_holding" and item.field in {
            "use",
            "lose",
            "destroy",
            "gain",
        }:
            # Validate here so a bad quantity is a 422 at the contract boundary
            # instead of a projection/replay divergence later.
            try:
                quantity_delta(item.to_value if isinstance(item.to_value, dict) else {})
            except ValueError as exc:
                raise HardValidationFailed(
                    "item_holding quantity delta is invalid",
                    details={
                        "entity_id": entity_id,
                        "field": item.field,
                        "to_value": item.to_value,
                        "reason": str(exc),
                    },
                ) from exc
        if not entity_id and not is_creation and item.entity_type != "world":
            if draft.source == "system_option" or draft.option_id:
                logger.warning(
                    "Skipping orphan system_option item with missing entity_id: %s.%s",
                    item.entity_type,
                    item.field,
                )
                continue
            raise HardValidationFailed(
                "entity_id is required for this field",
                details={"entity_type": item.entity_type, "field": item.field},
            )

        row: dict[str, Any] | None = None
        if entity_id and not is_creation:
            row = await _owned_entity(session, project_id, item.entity_type, entity_id)

        from_value = item.from_value
        if from_value is None and row is not None:
            from_value = _auto_from_value(item.entity_type, row, item.field)

        to_value = item.to_value
        if item.entity_type == "knowledge" and item.field == "add":
            # 兼容补丁：模型边界（`director._normalize_items`）已经会补形状，但
            # 修复之前生成、此刻正摆在作者眼前的选项里，`to_value` 还是一句裸
            # 字符串。提交是不可逆的那一步，不能因为服务端升级就让它变得不可提交。
            # 真正不可用的形态原样返回，由 `validate_items` 的 `knowledge_shape`
            # 用中文说清楚。
            to_value = normalize_knowledge_value(to_value)
        elif item.field in {"progress", "structural_progress"}:
            # 同理：`thread.progress` 是 0~1，`goals.progress` 是 0~100，模型写的
            # 百分数在修复前就已经落进选项里了。
            to_value = coerce_progress(item.entity_type, to_value)

        # 枚举字段在**这里**归一化，而不是等到投影时才做：重放读的是
        # `delta_items.to_value`，如果明细里存着「已放弃」而库里是 'abandoned'，
        # 对账会报一条永远修不掉的差异。归一化后的值同时进明细和库。
        to_value = normalize_enum(item.entity_type, item.field, to_value)

        # 值形状契约（`state/value_shape.py`）：长度、整数范围这类列限制。
        # 在这里收敛而不是留给 projector，是因为提交不可逆——截断一两个字符
        # 比让作者在最后一步吃 422/500 好；修不动的形状（`trust` 给了一句
        # 「高」）仍然拒绝，绝不猜一个数字写进去。
        to_value, shape_problems = value_shape.coerce_value(
            item.entity_type, item.field, to_value
        )
        if shape_problems:
            problem = shape_problems[0]
            raise HardValidationFailed(
                problem["message"],
                details={
                    "entity_type": item.entity_type,
                    "field": item.field,
                    "seq": item.seq,
                    "value": problem.get("value"),
                },
            )

        items.append(
            {
                "seq": item.seq,
                "entity_type": item.entity_type,
                "entity_id": entity_id,
                "entity_key": item.entity_key,
                "field": item.field,
                "from_value": from_value,
                "to_value": to_value,
                "reason": item.reason,
                "must_present": item.must_present,
            }
        )

    return items


MUST_HAPPEN_SPLIT = re.compile(r"[，。、；：,.;:\s]+")
# 长的 must_happen 常被 Delta 用另一种措辞写成（“林昭在钟楼顶层找到铜钥匙”
# vs “林昭于钟楼顶层寻得铜钥匙”），纯子串匹配会漏；按二元组重合度兜底。
MUST_HAPPEN_MATCH_THRESHOLD = 0.75
MUST_HAPPEN_MIN_BIGRAMS = 3


def _normalize(value: str) -> str:
    """只保留文字与数字：标点、空格、引号都不该影响事实匹配。"""
    return "".join(ch for ch in value if ch.isalnum())


def _bigrams(text: str) -> set[str]:
    return {text[i : i + 2] for i in range(len(text) - 1)}


def _entry_text(entry: Any) -> str:
    if isinstance(entry, str):
        return entry
    if isinstance(entry, dict):
        for key in ("text", "item", "summary", "description"):
            if entry.get(key):
                return str(entry[key])
        return json_dumps(entry)
    return str(entry)


def _match_must_happen(text: str, items: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Deterministic evidence match: a Delta item that carries this promise.

    PRD 7.4 allows an LLM-assisted semantic match with the conclusion stored in
    `completion_detail`; the deterministic match is the first pass and is the
    only one used when no model is configured.

    The old implementation split the promise on punctuation and accepted *any*
    two-character token. A promise like「林昭受伤」therefore matched「林昭在码头
    卸货」, and one item could tick several promises at once, so coverage hit
    100% and `goal_reached` fired before the chapter had actually advanced.
    Matching is now whole-phrase: either the normalized promise appears in the
    evidence, or enough of its character bigrams do.
    """
    needle = _normalize(text)
    if not needle:
        return None

    best: dict[str, Any] | None = None
    best_score = 0.0
    for item in items:
        haystack = _normalize(
            " ".join(
                part
                for part in (
                    str(item.get("reason") or ""),
                    json_dumps(item.get("to_value")),
                    str(item.get("entity_type") or ""),
                    str(item.get("field") or ""),
                )
                if part
            )
        )
        if not haystack:
            continue
        if needle in haystack:
            return item
        if len(needle) < 4 or len(haystack) < 2:
            continue
        grams = _bigrams(needle)
        if len(grams) < MUST_HAPPEN_MIN_BIGRAMS:
            continue
        hits = sum(1 for gram in grams if gram in haystack)
        score = hits / len(grams)
        if score >= MUST_HAPPEN_MATCH_THRESHOLD and score > best_score:
            best, best_score = item, score
    return best



async def _chapter_delta_items(
    session: AsyncSession, project_id: str, chapter_id: str, branch_no: int
) -> list[dict[str, Any]]:
    return await fetch_all(
        session,
        """
        SELECT i.entity_type, i.field, i.reason, i.to_value
        FROM delta_items i
        JOIN state_deltas d ON d.id = i.delta_id
        WHERE d.project_id = :pid AND d.chapter_id = :cid
          AND d.branch_no = :branch AND d.status = 'committed'
        ORDER BY d.seq, i.seq
        """,
        pid=project_id,
        cid=chapter_id,
        branch=branch_no,
    )


async def _chapter_structural_completion(
    session: AsyncSession, project_id: str, chapter: dict[str, Any], branch_no: int
) -> tuple[float, dict[str, Any]]:
    """PRD 7.4: coverage*0.7 + scene structure*0.2 + hook planning*0.1."""
    goal_id = _as_str(chapter.get("goal_id"))
    if not goal_id:
        return 0.0, {"reason": "chapter has no goal"}

    goal = await fetch_one(
        session,
        "SELECT must_happen FROM goals WHERE project_id = :pid AND id = :gid",
        pid=project_id,
        gid=goal_id,
    )
    entries = (goal or {}).get("must_happen") or []
    if isinstance(entries, str):
        try:
            entries = json.loads(entries)
        except ValueError:
            entries = [entries]

    items = await _chapter_delta_items(session, project_id, str(chapter["id"]), branch_no)
    detail_items: list[dict[str, Any]] = []
    covered = 0
    for entry in entries:
        text_value = _entry_text(entry)
        hit = _match_must_happen(text_value, items)
        if hit:
            covered += 1
        detail_items.append(
            {
                "item": text_value,
                "covered": bool(hit),
                "evidence": (hit or {}).get("reason"),
            }
        )
    coverage = covered / len(entries) if entries else 1.0

    scenes = await fetch_one(
        session,
        """
        SELECT count(*) AS total,
               count(*) FILTER (
                   WHERE s.outcome IS NOT NULL
                      OR EXISTS (
                          SELECT 1 FROM beats b
                          JOIN beat_delta_items bdi ON bdi.beat_id = b.id
                          JOIN delta_items di ON di.id = bdi.delta_item_id
                          JOIN state_deltas sd ON sd.id = di.delta_id
                          WHERE b.scene_id = s.id
                            AND sd.status = 'committed'
                            AND sd.branch_no = :branch
                      )
               ) AS done
        FROM scenes s WHERE s.project_id = :pid AND s.chapter_id = :cid
        """,
        pid=project_id,
        cid=str(chapter["id"]),
        branch=branch_no,
    )
    total_scenes = int((scenes or {}).get("total") or 0)
    done_scenes = int((scenes or {}).get("done") or 0)
    # 场景「推进到位」的判定：有显式 outcome，或者它的 beat 上已经落了本分支
    # 已提交的 delta item。早先只看 outcome，而**没有任何代码写 scenes.outcome**
    # （onboarding / planning 都插入 NULL），于是 scene_ratio 恒为 0、完成度上限
    # 只有 0.8 < 闸门阈值 0.9 —— 章节永远进不了渲染条件（2026-10-31）。
    # 一章还没排场景时不算缺失。
    scene_ratio = (done_scenes / total_scenes) if total_scenes else 1.0

    hook = await fetch_one(
        session,
        """
        SELECT 1 FROM beats b
        WHERE b.project_id = :pid AND b.chapter_id = :cid
          AND b.beat_type = 'cliffhanger'
          AND EXISTS (
              SELECT 1 FROM beat_render_specs s
              WHERE s.beat_id = b.id AND s.is_current
          )
        LIMIT 1
        """,
        pid=project_id,
        cid=str(chapter["id"]),
    )
    hook_planned = 1.0 if hook else 0.0

    score = round(coverage * 0.7 + scene_ratio * 0.2 + hook_planned * 0.1, 3)
    detail = {
        "must_happen": detail_items,
        "must_happen_coverage": round(coverage, 3),
        "scene_structure": round(scene_ratio, 3),
        "hook_planned": bool(hook_planned),
        "score": score,
        "rule_version": "prd-7.4-v1",
    }
    return score, detail


async def _recompute_goals(
    session: AsyncSession, project_id: str, chapter: dict[str, Any]
) -> tuple[float | None, bool]:
    goal_id = _as_str(chapter.get("goal_id"))
    if not goal_id:
        return None, False

    goal = await fetch_one(
        session,
        "SELECT id, parent_id, progress, status, completion_detail FROM goals "
        "WHERE project_id = :pid AND id = :gid",
        pid=project_id,
        gid=goal_id,
    )
    if not goal:
        return None, False

    project = await fetch_one(
        session, "SELECT current_branch FROM projects WHERE id = :pid", pid=project_id
    )
    branch_no = int((project or {}).get("current_branch") or 1)
    structural, detail = await _chapter_structural_completion(
        session, project_id, chapter, branch_no
    )
    # 手动收束是作者的一次显式决定（`conclusion` 记在 completion_detail 里），
    # 重算完成度时必须原样带过去——否则每次重算都会把它擦掉、闸门重新锁上，
    # 作者会以为「我明明收束过了」（2026-10-31 实测踩到）。
    previous = goal.get("completion_detail")
    if isinstance(previous, dict) and previous.get("manual_conclude"):
        detail["manual_conclude"] = previous["manual_conclude"]
    await session.execute(
        text(
            "UPDATE goals SET structural_completion = :structural, "
            "completion_detail = CAST(:detail AS JSONB), updated_at = now() "
            "WHERE project_id = :pid AND id = :gid"
        ),
        {
            "structural": structural,
            "detail": json_dumps(detail),
            "pid": project_id,
            "gid": goal_id,
        },
    )

    # Two sufficient conditions, both documented:
    #  * M1 §5 step 11 — the author drove `progress` to 100;
    #  * PRD 7.4    — structural completion >= 0.9 with must_happen fully covered.
    progress = float(goal["progress"] or 0)
    chapter_goal_reached = progress >= 100.0 or (
        structural >= 0.9 and float(detail["must_happen_coverage"]) >= 1.0
    )

    # Roll child progress up to volume and book goals.
    parent_id = _as_str(goal.get("parent_id"))
    while parent_id:
        parent = await fetch_one(
            session,
            "SELECT id, parent_id, status FROM goals WHERE project_id = :pid AND id = :gid",
            pid=project_id,
            gid=parent_id,
        )
        if not parent:
            break
        avg = await fetch_one(
            session,
            "SELECT COALESCE(AVG(progress), 0) AS avg_progress FROM goals "
            "WHERE project_id = :pid AND parent_id = :gid",
            pid=project_id,
            gid=parent_id,
        )
        p = round(float((avg or {}).get("avg_progress") or 0), 2)
        await session.execute(
            text(
                """
                UPDATE goals
                SET progress = :p,
                    structural_completion = :structural,
                    status = CAST(:status AS goal_status),
                    updated_at = now()
                WHERE project_id = :pid AND id = :gid
                """
            ),
            {
                "p": p,
                "structural": structural_for(p),
                "status": goal_status_for(p, parent.get("status")),
                "pid": project_id,
                "gid": parent_id,
            },
        )
        parent_id = _as_str(parent.get("parent_id"))

    return structural, chapter_goal_reached


async def _assign_presentation(
    session: AsyncSession,
    project_id: str,
    chapter: dict[str, Any],
    items: list[dict[str, Any]],
    delta_id: str,
    state_version: int,
) -> list[str]:
    """Delegate to the presentation layer (see services/state/presentation.py)."""
    return await assign_presentation(
        session, project_id, chapter, items, delta_id, state_version
    )


async def _existing_result(
    session: AsyncSession, project_id: str, delta: dict[str, Any]
) -> CommitResult:
    project = await fetch_one(
        session, "SELECT state_version FROM projects WHERE id = :pid", pid=project_id
    )
    specs = await fetch_all(
        session,
        "SELECT id FROM beat_render_specs WHERE derived_from_delta_id = :id",
        id=delta["id"],
    )
    structural = None
    reached = False
    if delta.get("chapter_id"):
        chapter = await fetch_one(
            session,
            "SELECT id, goal_id FROM chapters WHERE project_id = :pid AND id = :cid",
            pid=project_id,
            cid=delta["chapter_id"],
        )
        if chapter and chapter.get("goal_id"):
            goal = await fetch_one(
                session,
                "SELECT progress FROM goals WHERE project_id = :pid AND id = :gid",
                pid=project_id,
                gid=chapter["goal_id"],
            )
            if goal:
                structural = float(goal["progress"] or 0) / 100.0
                reached = float(goal["progress"] or 0) >= 100
    return CommitResult(
        delta_id=delta["id"],
        state_version=int(project["state_version"]),
        structural_completion=structural,
        chapter_goal_reached=reached,
        spec_ids=[uuid.UUID(str(s["id"])) for s in specs],
        idempotent_replay=True,
    )


async def result_for_delta(
    session: AsyncSession, project_id: str, delta_id: str
) -> CommitResult:
    delta = await fetch_one(
        session,
        "SELECT * FROM state_deltas WHERE project_id = :pid AND id = :did",
        pid=project_id,
        did=delta_id,
    )
    if not delta:
        raise NotFound("delta not found", details={"delta_id": delta_id})
    return await _existing_result(session, project_id, delta)


async def commit_delta(
    session: AsyncSession,
    project_id: str,
    draft: DeltaDraft,
    *,
    user_id: str,
    expected_state_version: int | None = None,
    idempotency_key: str | None = None,
    event_kind: str = "fact",
    correction_of: str | None = None,
) -> CommitResult:
    key = idempotency_key or f"auto:{uuid.uuid4()}"
    draft_hash = payload_hash(draft.model_dump(mode="json"))

    async with transaction(session):
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:pid))"), {"pid": project_id}
        )

        existing = await fetch_one(
            session,
            "SELECT * FROM state_deltas WHERE project_id = :pid AND idempotency_key = :key",
            pid=project_id,
            key=key,
        )
        if existing:
            if existing.get("payload_hash") and existing["payload_hash"] != draft_hash:
                raise IdempotencyMismatch(
                    "idempotency key was already used with a different payload",
                    details={"delta_id": str(existing["id"])},
                )
            return await _existing_result(session, project_id, existing)

        project = await fetch_one(
            session,
            "SELECT id, state_version, current_branch, current_loop, status "
            "FROM projects WHERE id = :pid AND archived_at IS NULL FOR UPDATE",
            pid=project_id,
        )
        if not project:
            raise NotFound("project not found", details={"project_id": project_id})
        if expected_state_version is not None and int(project["state_version"]) != int(
            expected_state_version
        ):
            raise VersionConflict(
                "state version changed; reload before committing",
                details={
                    "expected": expected_state_version,
                    "current": int(project["state_version"]),
                },
            )

        chapter = await fetch_one(
            session,
            "SELECT id, chapter_no, title, status, goal_id FROM chapters "
            "WHERE project_id = :pid AND id = :cid",
            pid=project_id,
            cid=str(draft.chapter_id),
        )
        if not chapter:
            raise HardValidationFailed(
                "chapter does not belong to this project",
                details={"chapter_id": str(draft.chapter_id)},
            )
        if chapter["status"] in {"finalized", "published"}:
            raise Conflict(
                "finalized chapter is immutable; roll back or replan before changing state",
                details={"chapter_id": str(chapter["id"]), "status": chapter["status"]},
            )

        if event_kind not in {"fact", "correction", "branch"}:
            raise HardValidationFailed(
                "unknown event kind", details={"event_kind": event_kind}
            )
        if event_kind == "correction":
            if not correction_of:
                raise HardValidationFailed(
                    "correction event must reference the corrected event",
                    details={"event_kind": event_kind},
                )
            target = await fetch_one(
                session,
                "SELECT id, chapter_id FROM state_deltas WHERE project_id = :pid AND id = :did",
                pid=project_id,
                did=correction_of,
            )
            if not target:
                raise HardValidationFailed(
                    "correction target does not exist in this project",
                    details={"correction_of": correction_of},
                )
        elif correction_of:
            raise HardValidationFailed(
                "correction_of is only valid for event_kind=correction",
                details={"event_kind": event_kind},
            )

        scene = None
        if draft.scene_id:
            scene = await fetch_one(
                session,
                "SELECT id FROM scenes WHERE project_id = :pid AND chapter_id = :cid AND id = :sid",
                pid=project_id,
                cid=str(chapter["id"]),
                sid=str(draft.scene_id),
            )
            if not scene:
                raise HardValidationFailed(
                    "scene does not belong to this chapter",
                    details={"scene_id": str(draft.scene_id)},
                )

        if draft.option_id:
            option = await fetch_one(
                session,
                "SELECT id, action_contract FROM choice_options "
                "WHERE project_id = :pid AND id = :oid",
                pid=project_id,
                oid=str(draft.option_id),
            )
            if not option:
                raise HardValidationFailed(
                    "option does not belong to this project",
                    details={"option_id": str(draft.option_id)},
                )
            violations = await validate_action_contract(
                session, project_id, option.get("action_contract")
            )
            if violations:
                raise RuleViolation(
                    "action contract is not satisfied",
                    details={"violations": violations},
                )

        items = await _validate_draft(session, project_id, draft, chapter)
        item_violations = await validate_items(
            session, project_id, items, int(chapter["chapter_no"])
        )
        if item_violations:
            raise RuleViolation(
                "delta violates hard rules", details={"violations": item_violations}
            )

        new_version = int(project["state_version"]) + 1
        delta = await fetch_one(
            session,
            """
            INSERT INTO state_deltas
                (project_id, branch_no, chapter_id, scene_id, source, status,
                 changes, user_custom_input, idempotency_key, state_version,
                 actor_user_id, payload_hash, committed_at, event_kind, correction_of)
            VALUES
                (:pid, :branch, :cid, :sid, :source, 'committed',
                 CAST(:changes AS JSONB), :custom_text, :key, :version, :uid, :hash, now(),
                 :event_kind, :correction_of)
            RETURNING *
            """,
            pid=project_id,
            branch=int(project["current_branch"]),
            cid=str(chapter["id"]),
            sid=str(draft.scene_id) if draft.scene_id else None,
            source=draft.source,
            custom_text=draft.user_custom_input,
            changes=json_dumps(
                {
                    "summary": draft.summary,
                    "source": draft.source,
                    "item_count": len(items),
                    "option_id": _as_str(draft.option_id),
                }
            ),
            key=key,
            version=new_version,
            uid=user_id,
            hash=draft_hash,
            event_kind=event_kind,
            correction_of=correction_of,
        )
        delta_id = str(delta["id"])

        for item in items:
            inserted = await fetch_one(
                session,
                """
                INSERT INTO delta_items
                    (project_id, delta_id, seq, entity_type, entity_id, entity_key,
                     field, from_value, to_value, reason, must_present)
                VALUES
                    (:pid, :did, :seq, :etype, :eid, :ekey, :field,
                     CAST(:frm AS JSONB), CAST(:to AS JSONB), :reason, :must_present)
                RETURNING id
                """,
                pid=project_id,
                did=delta_id,
                seq=item["seq"],
                etype=item["entity_type"],
                eid=item["entity_id"],
                ekey=item["entity_key"],
                field=item["field"],
                frm=json_dumps(item["from_value"]) if item["from_value"] is not None else None,
                to=json_dumps(item["to_value"]) if item["to_value"] is not None else None,
                reason=item["reason"],
                must_present=item["must_present"],
            )
            item["id"] = str(inserted["id"])

        for item in items:
            await project_item(
                session,
                project_id,
                {
                    **item,
                    "from_value": item["from_value"],
                    "to_value": item["to_value"],
                },
                int(chapter["chapter_no"]),
            )

        await session.execute(
            text("UPDATE projects SET state_version = :v, updated_at = now() WHERE id = :pid"),
            {"v": new_version, "pid": project_id},
        )
        if draft.option_id:
            await session.execute(
                text(
                    "UPDATE choice_options SET is_chosen = TRUE, state_delta_id = :did "
                    "WHERE project_id = :pid AND id = :oid"
                ),
                {"did": delta_id, "pid": project_id, "oid": str(draft.option_id)},
            )

        chapter_for_goals = dict(chapter)
        chapter_for_goals["scene_id"] = str(draft.scene_id) if draft.scene_id else None
        spec_ids = await _assign_presentation(
            session, project_id, chapter_for_goals, items, delta_id, new_version
        )
        structural, reached = await _recompute_goals(session, project_id, chapter)

        # M1 §5 step 11: once the chapter goal is reached the progression entry
        # locks (Director stops offering options) and the chapter waits for
        # rendering. Anything already rendered/reviewing is left alone so a
        # late state correction cannot rewind the manuscript pipeline.
        await session.execute(
            text(
                """
                UPDATE chapters
                SET status = CASE
                        WHEN :reached AND status IN ('outlined', 'directing',
                                                     'ready_to_render', 'invalidated')
                        THEN 'goal_reached'::chapter_status
                        WHEN NOT :reached AND status IN ('outlined', 'ready_to_render',
                                                         'rendered', 'reviewing',
                                                         'fixing', 'invalidated',
                                                         'goal_reached')
                        THEN 'directing'::chapter_status
                        ELSE status
                    END,
                    goal_reached_at = CASE WHEN :reached
                        THEN COALESCE(goal_reached_at, now()) ELSE goal_reached_at END,
                    updated_at = now()
                WHERE project_id = :pid AND id = :cid
                """
            ),
            {"reached": bool(reached), "pid": project_id, "cid": str(chapter["id"])},
        )

        # Update session status based on whether goal is reached:
        if reached:
            if draft.option_id:
                await session.execute(
                    text(
                        "UPDATE director_sessions SET status = 'closed', closed_at = now() "
                        "WHERE project_id = :pid AND id = ("
                        "  SELECT session_id FROM choice_options WHERE id = :oid)"
                    ),
                    {"pid": project_id, "oid": str(draft.option_id)},
                )
            else:
                await session.execute(
                    text(
                        "UPDATE director_sessions SET status = 'closed', closed_at = now() "
                        "WHERE project_id = :pid AND chapter_id = :cid AND status = 'active'"
                    ),
                    {"pid": project_id, "cid": str(chapter["id"])},
                )
        else:
            # Advance base_state_version of active session so next turn's optimistic lock is synchronized
            if draft.option_id:
                await session.execute(
                    text(
                        "UPDATE director_sessions SET base_state_version = :v "
                        "WHERE project_id = :pid AND id = ("
                        "  SELECT session_id FROM choice_options WHERE id = :oid)"
                    ),
                    {"v": new_version, "pid": project_id, "oid": str(draft.option_id)},
                )
            else:
                await session.execute(
                    text(
                        "UPDATE director_sessions SET base_state_version = :v "
                        "WHERE project_id = :pid AND chapter_id = :cid AND status = 'active'"
                    ),
                    {"v": new_version, "pid": project_id, "cid": str(chapter["id"])},
                )

        # FR-DIR-14：本轮改动与本章规划比对，明显偏离时给可忽略的软提示。
        # 只提示不拦截——作者的判断优先于规划，但偏离必须留痕（analytics_events）。
        drift_hint = await detect_drift(
            session,
            project_id,
            str(chapter["id"]),
            items,
            draft.summary,
            str(draft.scene_id) if draft.scene_id else None,
        )
        if drift_hint:
            await record_event(
                session,
                event_type="drift_hint_shown",
                user_id=user_id,
                project_id=project_id,
                payload={
                    "chapter_id": str(chapter["id"]),
                    "state_version": new_version,
                    "delta_id": delta_id,
                    "off_plan_count": drift_hint["off_plan_count"],
                    "item_count": drift_hint["item_count"],
                    # 分母只算判得了的条目：数字类取值（progress 等）单列，
                    # 否则事后标定会把「量具判不了」误读成「作者在偏离」。
                    "judged_count": drift_hint["judged_count"],
                    "unverifiable_count": drift_hint["unverifiable_count"],
                    # 比值与阈值一起留痕：标定阈值时只需要这两个数，
                    # 缺了阈值就无法判断历史提示是按什么标准给的（ADR-018）。
                    "off_plan_ratio": drift_hint["off_plan_ratio"],
                    "threshold": drift_hint["threshold"],
                    "points": [
                        {
                            "entity_type": point["entity_type"],
                            "entity_label": point["entity_label"],
                            "field": point["field"],
                        }
                        for point in drift_hint["points"]
                    ],
                },
            )

        # 回边：return 发生在事务块内，`transaction()` 的 COMMIT 不会执行，
        # 所以这里必须显式提交，否则整份 Delta 静默回滚（旧代码同理）。
        await session.commit()

        if settings.snapshot_every_versions > 0 and new_version % settings.snapshot_every_versions == 0:
            state = await load_state(session, project_id)
            await session.execute(
                text(
                    """
                    INSERT INTO state_snapshots
                        (project_id, chapter_id, state_version, branch_no,
                         snapshot_schema_version, checksum, snapshot, kind, plan_version_id)
                    VALUES
                        (:pid, :cid, :version, :branch, 1, :checksum,
                         CAST(:snapshot AS JSONB), 'periodic',
                         (SELECT current_plan_version_id FROM projects WHERE id = :pid))
                    -- 唯一约束 0016 起含 kind：同一 state_version 允许并存
                    -- periodic / chapter_finalize / initial(Genesis) 多种快照。
                    ON CONFLICT (project_id, branch_no, state_version, kind) DO NOTHING
                    """
                ),
                {
                    "pid": project_id,
                    "cid": str(chapter["id"]),
                    "version": new_version,
                    "branch": int(project["current_branch"]),
                    "checksum": checksum(state),
                    "snapshot": json_dumps(state),
                },
            )

    return CommitResult(
        delta_id=uuid.UUID(delta_id),
        state_version=new_version,
        structural_completion=structural,
        chapter_goal_reached=reached,
        spec_ids=[uuid.UUID(str(s)) for s in spec_ids],
        drift_hint=drift_hint,
    )


async def list_deltas(
    session: AsyncSession,
    project_id: str,
    *,
    limit: int = 100,
    branch_no: int | None = None,
    include_superseded: bool = True,
) -> list[dict[str, Any]]:
    statuses = ["committed", "superseded"] if include_superseded else ["committed"]
    sql = """
        SELECT d.id, d.seq, d.branch_no, d.chapter_id, d.scene_id, d.source,
               d.status, d.state_version, d.changes, d.idempotency_key,
               d.created_at, d.committed_at, d.superseded_at,
               (SELECT count(*) FROM delta_items i WHERE i.delta_id = d.id) AS item_count
        FROM state_deltas d
        WHERE d.project_id = :pid AND d.status::text = ANY(CAST(:statuses AS TEXT[]))
    """
    params: dict[str, Any] = {"pid": project_id, "statuses": statuses, "limit": limit}
    if branch_no is not None:
        sql += " AND d.branch_no = :branch"
        params["branch"] = branch_no
    sql += " ORDER BY d.seq DESC LIMIT :limit"
    return await fetch_all(session, sql, **params)


async def get_delta(session: AsyncSession, project_id: str, delta_id: str) -> dict[str, Any]:
    delta = await fetch_one(
        session,
        "SELECT * FROM state_deltas WHERE project_id = :pid AND id = :did",
        pid=project_id,
        did=delta_id,
    )
    if not delta:
        raise NotFound("delta not found", details={"delta_id": delta_id})
    items = await fetch_all(
        session,
        """
        SELECT id, seq, entity_type, entity_id, entity_key, field,
               from_value, to_value, reason, must_present
        FROM delta_items WHERE delta_id = :did ORDER BY seq
        """,
        did=delta_id,
    )
    return {"delta": delta, "items": items}
