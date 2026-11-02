from __future__ import annotations

import json
import uuid
from collections.abc import Mapping
from decimal import Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import HardValidationFailed, StateDrift
from app.db.session import execute, fetch_one
from app.services.common import int_or_none, percent_0_100, ratio_0_1, uuid_or_none
from app.services.state.enums import normalize_enum
from app.services.state.row_ids import knowledge_row_id
from app.services.state.state_view import (
    goal_status_for,
    quantity_delta,
    structural_for,
)


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _payload(to_value: Any) -> dict[str, Any]:
    """把 `to_value` 归一成 dict，供读取「可选参数」（chapter_no / level 等）。

    `to_value` 的合法形态随字段而变：`character.current_goal`、`foreshadow.plant`
    这类字段的内容本身就是一段文本或一个数字，只有 `item_holding.quantity_delta`、
    `knowledge.fact_key` 这类才要求对象。早先直接 `dict(to_value or {})`，遇到字符串
    会按字符解包，抛 `ValueError: dictionary update sequence element #0 has length 1`，
    表现为提交推进时 500（2026-10-30 线上问题）。标量一律视为「没有可选参数」。
    """
    if isinstance(to_value, Mapping):
        return dict(to_value)
    return {}


def _same(current: Any, expected: Any) -> bool:
    if expected is None:
        return True
    if isinstance(current, (int, float, Decimal)) and isinstance(expected, (int, float, Decimal)):
        return float(current) == float(expected)
    if isinstance(current, dict) and isinstance(expected, dict):
        return current == expected
    if isinstance(current, list) and isinstance(expected, list):
        return current == expected
    return current == expected


async def _owned(
    session: AsyncSession,
    table: str,
    project_id: str,
    entity_id: str,
    *,
    id_column: str = "id",
) -> dict[str, Any]:
    # 非 UUID 在这里就拒绝，不要绑进 SQL。asyncpg 会在**绑定参数**阶段抛
    # `invalid UUID ...`，SQLAlchemy 包成 DBAPIError → 500，而这次 500 发生在
    # 「确认推进此步」的提交链路里，比生成选项时更难解释。模型给的 id 不可信
    # （见 `director_context._HANDLE_PREFIX`），统一在入口收敛。
    if uuid_or_none(entity_id) is None:
        raise HardValidationFailed(
            f"{table} 的 id 不是合法 UUID",
            details={"table": table, "entity_id": str(entity_id)},
        )
    row = await fetch_one(
        session,
        f"SELECT * FROM {table} WHERE project_id = :pid AND {id_column} = :eid",
        pid=project_id,
        eid=uuid_or_none(entity_id),
    )
    if not row:
        raise HardValidationFailed(
            f"{table} entity does not belong to this project",
            details={"table": table, "entity_id": str(entity_id)},
        )
    return row


async def project_item(
    session: AsyncSession,
    project_id: str,
    item: dict[str, Any],
    chapter_no: int,
) -> None:
    et = item["entity_type"]
    field = item["field"]
    entity_id = str(item["entity_id"]) if item.get("entity_id") else None
    to_value = item.get("to_value")
    from_value = item.get("from_value")

    if et == "character":
        row = await _owned(session, "characters", project_id, entity_id)
        if field == "status":
            # characters.status 是原生枚举：模型给的「Early-Appearance (提前登场)」
            # 之类写法必须先归一化或拒绝，否则 UPDATE 会抛 DBAPIError（500）。
            to_value = normalize_enum("character", field, to_value)
        if not _same(row.get(field), from_value):
            raise StateDrift(
                f"CAS failed for character.{field}",
                details={"current": row.get(field), "expected": from_value},
            )
        if field == "power_state":
            await execute(
                session,
                """
                UPDATE characters
                SET power_state = power_state || CAST(:v AS JSONB), updated_at = now()
                WHERE project_id = :pid AND id = :eid
                """,
                v=_json(to_value or {}), pid=project_id, eid=entity_id,
            )
        elif field in {"status", "core_fear", "current_goal", "emotion"}:
            await execute(
                session,
                f"UPDATE characters SET {field} = :v, updated_at = now() "
                "WHERE project_id = :pid AND id = :eid",
                v=to_value, pid=project_id, eid=entity_id,
            )
        else:
            raise HardValidationFailed(f"unsupported character field: {field}")
        return

    if et == "relationship":
        row = await _owned(session, "character_relationships", project_id, entity_id)
        if not _same(row.get(field), from_value):
            raise StateDrift(
                f"CAS failed for relationship.{field}",
                details={"current": row.get(field), "expected": from_value},
            )
        if field == "secrets":
            await execute(
                session,
                "UPDATE character_relationships SET secrets = secrets || CAST(:v AS JSONB) "
                "WHERE project_id = :pid AND id = :eid",
                v=_json(to_value or {}), pid=project_id, eid=entity_id,
            )
        elif field in {"affinity", "trust", "stance", "relation_type"}:
            await execute(
                session,
                f"UPDATE character_relationships SET {field} = :v "
                "WHERE project_id = :pid AND id = :eid",
                v=to_value, pid=project_id, eid=entity_id,
            )
        else:
            raise HardValidationFailed(f"unsupported relationship field: {field}")
        return

    if et == "knowledge":
        character_id = entity_id
        await _owned(session, "characters", project_id, character_id)
        payload = _payload(to_value)
        fact_key = payload.get("fact_key")
        if not fact_key:
            raise HardValidationFailed("knowledge/add requires to_value.fact_key")
        known_at_loop = int(payload.get("known_at_loop", 1))
        await execute(
            session,
            """
            INSERT INTO character_knowledge
                (id, project_id, character_id, fact, fact_key, known_at_chapter,
                 known_at_loop, retention, source)
            VALUES
                (:id, :pid, :cid, :fact, :fact_key, :chapter, :loop, :retention, :source)
            ON CONFLICT (project_id, character_id, fact_key, known_at_loop)
            DO UPDATE SET fact = EXCLUDED.fact, retention = EXCLUDED.retention
            """,
            id=str(
                payload.get("id")
                or knowledge_row_id(project_id, character_id, fact_key, known_at_loop)
            ),
            pid=project_id,
            cid=character_id,
            fact=payload.get("fact", fact_key),
            fact_key=fact_key,
            chapter=int(payload.get("known_at_chapter", chapter_no)),
            loop=known_at_loop,
            retention=payload.get("retention", "per_loop"),
            source=payload.get("source", "delta"),
        )
        return

    if et == "item_holding":
        row = await _owned(session, "item_holdings", project_id, entity_id)
        payload = _payload(to_value)
        try:
            qty = quantity_delta(payload)
        except ValueError as exc:
            raise HardValidationFailed(str(exc)) from exc
        current = int(row.get("quantity") or 0)
        if not _same(current, from_value):
            raise StateDrift(
                "CAS failed for item_holding.quantity",
                details={"current": current, "expected": from_value},
            )
        if field in {"lose", "use", "destroy"}:
            new_qty = current - qty
        elif field == "gain":
            new_qty = current + qty
        elif field == "transfer":
            new_qty = current
        else:
            raise HardValidationFailed(f"unsupported item_holding field: {field}")
        if new_qty < 0:
            raise HardValidationFailed("item quantity would become negative")
        holder = payload.get("holder_character", row.get("holder_character"))
        await execute(
            session,
            """
            UPDATE item_holdings
            SET quantity = :qty, holder_character = :holder
            WHERE project_id = :pid AND id = :eid
            """,
            qty=new_qty, holder=holder, pid=project_id, eid=entity_id,
        )
        return

    if et == "thread":
        row = await _owned(session, "plot_threads", project_id, entity_id)
        # state / type 都是原生枚举；progress 是数值，normalize_enum 原样放行。
        to_value = normalize_enum("thread", field, to_value)
        if field == "progress":
            # 最后一道防线：`plot_threads.progress` 是 NUMERIC(4,3)（上限 9.999）
            # 且 CHECK 0~1，绑定 25 会抛 `numeric field overflow` → DBAPIError → 500。
            # 边界与提交处已经换算过，这里只是不让「漏网的值」变成 500。
            ratio = ratio_0_1(to_value)
            if ratio is None:
                raise HardValidationFailed("thread.progress must be a number")
            to_value = ratio
        if not _same(row.get(field), from_value):
            raise StateDrift(
                f"CAS failed for thread.{field}",
                details={"current": row.get(field), "expected": from_value},
            )
        await execute(
            session,
            f"UPDATE plot_threads SET {field} = :v, updated_at = now() "
            "WHERE project_id = :pid AND id = :eid",
            v=to_value, pid=project_id, eid=entity_id,
        )
        return

    if et == "foreshadow":
        row = await _owned(session, "foreshadows", project_id, entity_id)
        payload = _payload(to_value)
        new_state = {
            "plant": "planted",
            "reinforce": "reinforced",
            "reveal": "revealed",
            "close": "closed",
        }.get(field)
        if not new_state:
            raise HardValidationFailed(f"unsupported foreshadow field: {field}")
        if from_value is not None and row.get("state") != from_value:
            raise StateDrift(
                "CAS failed for foreshadow.state",
                details={"current": row.get("state"), "expected": from_value},
            )
        await execute(
            session,
            """
            UPDATE foreshadows
            SET state = CAST(:state AS foreshadow_state),
                revealed_chapter = CASE WHEN :is_reveal
                    THEN COALESCE(:chapter, revealed_chapter) ELSE revealed_chapter END,
                updated_at = now()
            WHERE project_id = :pid AND id = :eid
            """,
            state=new_state,
            is_reveal=(new_state == "revealed"),
            chapter=payload.get("chapter_no"),
            pid=project_id,
            eid=entity_id,
        )
        return

    if et == "truth_fragment":
        row = await _owned(session, "truth_fragments", project_id, entity_id)
        payload = _payload(to_value)
        level = int_or_none(payload.get("level"))
        level = 2 if level is None else level
        if level < int(row.get("revealed_level") or 0):
            raise HardValidationFailed("truth fragment reveal level cannot decrease")
        await execute(
            session,
            """
            UPDATE truth_fragments
            SET revealed_level = GREATEST(revealed_level, :level),
                revealed_chapter = COALESCE(:chapter, revealed_chapter)
            WHERE project_id = :pid AND id = :eid
            """,
            level=level, chapter=payload.get("chapter_no"), pid=project_id, eid=entity_id,
        )
        return

    if et == "timeline":
        payload = _payload(to_value)
        event_id = entity_id or str(payload.get("id") or uuid.uuid4())
        await execute(
            session,
            """
            INSERT INTO timeline_events
                (id, project_id, story_time, story_time_sort, chapter_no, summary,
                 cause_event_id, loop_iteration)
            VALUES
                (:id, :pid, :story_time, :sort, :chapter, :summary, :cause, :loop)
            """,
            id=event_id,
            pid=project_id,
            story_time=payload.get("story_time"),
            sort=int_or_none(payload.get("story_time_sort")),
            chapter=payload.get("chapter_no", chapter_no),
            summary=payload.get("summary", "未命名事件"),
            cause=payload.get("cause_event_id"),
            loop=payload.get("loop_iteration", 1),
        )
        return

    if et == "world":
        await execute(
            session,
            """
            UPDATE world_bibles
            SET plugin_state = plugin_state || CAST(:v AS JSONB), updated_at = now()
            WHERE project_id = :pid
            """,
            v=_json({"danger_index": to_value} if field == "danger" else (to_value or {})),
            pid=project_id,
        )
        return

    if et == "goal":
        row = await _owned(session, "goals", project_id, entity_id)
        if not _same(float(row.get("progress") or 0), from_value):
            raise StateDrift(
                "CAS failed for goal.progress",
                details={"current": row.get("progress"), "expected": from_value},
            )
        progress = percent_0_100(to_value)
        if progress is None:
            # `float("高")` 会抛 ValueError，被事务包成 500；这里给一句可读的 422。
            raise HardValidationFailed("goal.progress must be a number")
        progress = round(progress, 2)
        await execute(
            session,
            """
            UPDATE goals
            SET progress = :progress,
                structural_completion = :structural,
                status = CAST(:status AS goal_status),
                updated_at = now()
            WHERE project_id = :pid AND id = :eid
            """,
            progress=progress,
            structural=structural_for(progress),
            status=goal_status_for(progress, row.get("status")),
            pid=project_id,
            eid=entity_id,
        )
        return

    raise HardValidationFailed(f"unsupported entity_type: {et}")
