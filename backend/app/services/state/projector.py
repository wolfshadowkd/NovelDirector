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
from app.services.state.row_ids import character_goal_row_id, knowledge_row_id
from app.services.state.state_view import (
    emotion_value,
    goal_status_for,
    quantity_delta,
    structural_for,
)
from app.services.state.value_shape import coerce_string_array, coerce_value


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _payload(to_value: Any) -> dict[str, Any]:
    """把 `to_value` 归一成 dict，供读取「可选参数」（chapter_no / level 等）。

    `to_value` 的合法形态随字段而变：`character.core_desire`、`foreshadow.plant`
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


def _cas(field_label: str, current: Any, expected: Any) -> None:
    if not _same(current, expected):
        raise StateDrift(
            f"CAS failed for {field_label}",
            details={"current": current, "expected": expected},
        )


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


async def _project_character(
    session: AsyncSession,
    project_id: str,
    entity_id: str,
    field: str,
    to_value: Any,
    from_value: Any,
) -> None:
    """character 的字段投影（文档 §6.7 口径）。

    `plugin_data.*` 是命名空间字段：投影成 `plugin_data || {key: value}`，
    只动那一把键。其余字段都是整列替换。
    """
    row = await _owned(session, "characters", project_id, entity_id)

    if field == "status":
        # characters.status 是原生枚举：模型给的「Early-Appearance (提前登场)」
        # 之类写法必须先归一化或拒绝，否则 UPDATE 会抛 DBAPIError（500）。
        to_value = normalize_enum("character", field, to_value)
        _cas("character.status", row.get("status"), from_value)
        await execute(
            session,
            "UPDATE characters SET status = :v, updated_at = now() "
            "WHERE project_id = :pid AND id = :eid",
            v=to_value, pid=project_id, eid=entity_id,
        )
        return

    if field.startswith("plugin_data."):
        key = field[len("plugin_data.") :]
        _cas(f"character.plugin_data.{key}", (row.get("plugin_data") or {}).get(key), from_value)
        await execute(
            session,
            "UPDATE characters SET plugin_data = plugin_data || CAST(:v AS JSONB), "
            "updated_at = now() WHERE project_id = :pid AND id = :eid",
            v=_json({key: to_value}), pid=project_id, eid=entity_id,
        )
        return

    if field == "current_emotion":
        try:
            value = emotion_value(to_value)
        except ValueError as exc:
            raise HardValidationFailed(
                str(exc), details={"entity_type": "character", "field": field}
            ) from exc
        _cas("character.current_emotion", row.get("current_emotion"), from_value)
        await execute(
            session,
            "UPDATE characters SET current_emotion = CAST(:v AS JSONB), updated_at = now() "
            "WHERE project_id = :pid AND id = :eid",
            v=_json(value), pid=project_id, eid=entity_id,
        )
        return

    if field == "arc":
        _cas("character.arc", row.get("arc"), from_value)
        await execute(
            session,
            "UPDATE characters SET arc = CAST(:v AS JSONB), updated_at = now() "
            "WHERE project_id = :pid AND id = :eid",
            v=_json(to_value or {}), pid=project_id, eid=entity_id,
        )
        return

    if field == "traits":
        if not isinstance(to_value, (list, tuple)):
            to_value = coerce_string_array(to_value)
        _cas("character.traits", row.get("traits"), from_value)
        # TEXT[] 不能直接把 JSON 绑进去；先落成 JSON 数组再展开成 text[]，
        # 这样中文与引号都由 JSON 层负责转义，不需要手拼数组字面量。
        await execute(
            session,
            "UPDATE characters SET traits = ARRAY(SELECT jsonb_array_elements_text("
            "CAST(:v AS JSONB))), updated_at = now() "
            "WHERE project_id = :pid AND id = :eid",
            v=_json([str(t) for t in to_value]), pid=project_id, eid=entity_id,
        )
        return

    if field in {"core_desire", "core_fear", "flaw", "speech_style"}:
        _cas(f"character.{field}", row.get(field), from_value)
        await execute(
            session,
            f"UPDATE characters SET {field} = :v, updated_at = now() "
            "WHERE project_id = :pid AND id = :eid",
            v=to_value, pid=project_id, eid=entity_id,
        )
        return

    # ---- 以下是 0016 之前的旧字段：只为重放旧明细 / 提交升级前的旧选项 ----
    if field == "power_state":
        _cas("character.power_state", row.get("power_state"), from_value)
        await execute(
            session,
            "UPDATE characters SET power_state = power_state || CAST(:v AS JSONB), "
            "updated_at = now() WHERE project_id = :pid AND id = :eid",
            v=_json(to_value or {}), pid=project_id, eid=entity_id,
        )
        return
    if field in {"emotion", "current_goal"}:
        _cas(f"character.{field}", row.get(field), from_value)
        await execute(
            session,
            f"UPDATE characters SET {field} = :v, updated_at = now() "
            "WHERE project_id = :pid AND id = :eid",
            v=to_value, pid=project_id, eid=entity_id,
        )
        return

    raise HardValidationFailed(f"unsupported character field: {field}")


async def _project_relationship(
    session: AsyncSession,
    project_id: str,
    entity_id: str,
    field: str,
    to_value: Any,
    from_value: Any,
) -> None:
    row = await _owned(session, "character_relationships", project_id, entity_id)
    _cas(f"relationship.{field}", row.get(field), from_value)
    if field == "secrets":
        await execute(
            session,
            "UPDATE character_relationships SET secrets = secrets || CAST(:v AS JSONB) "
            "WHERE project_id = :pid AND id = :eid",
            v=_json(to_value or {}), pid=project_id, eid=entity_id,
        )
        return
    if field in {"affinity", "relation_type", "trust", "stance"}:
        await execute(
            session,
            f"UPDATE character_relationships SET {field} = :v "
            "WHERE project_id = :pid AND id = :eid",
            v=to_value, pid=project_id, eid=entity_id,
        )
        return
    raise HardValidationFailed(f"unsupported relationship field: {field}")


async def _project_world(
    session: AsyncSession,
    project_id: str,
    field: str,
    to_value: Any,
) -> None:
    """world 的字段投影。

    `world_runtime_state` 没有 `rule_exceptions` 列，规则例外归 `plugin_state` 里的
    `rule_exceptions` 数组——它是世界级、无固定形状的状态，正好是 plugin_state
    的语义。文档 §6.7 的 `plugin_state.*` 也走同一列，两者靠键名区分。
    """
    if field == "rule_exception":
        entry = to_value if isinstance(to_value, Mapping) else {"text": to_value}
        await execute(
            session,
            """
            UPDATE world_runtime_state
            SET plugin_state = jsonb_set(
                    plugin_state,
                    '{rule_exceptions}',
                    COALESCE(plugin_state -> 'rule_exceptions', '[]'::jsonb)
                        || CAST(:v AS JSONB),
                    true),
                updated_at = now()
            WHERE project_id = :pid
            """,
            v=_json([entry]), pid=project_id,
        )
        return
    if field.startswith("plugin_state."):
        key = field[len("plugin_state.") :]
        payload = {key: to_value}
    elif field == "danger":  # 旧字段：danger 一直落在 plugin_state.danger_index
        payload = {"danger_index": to_value}
    elif field == "plugin_state":  # 旧字段：整体合并
        payload = dict(to_value or {})
    else:
        raise HardValidationFailed(f"unsupported world field: {field}")
    await execute(
        session,
        "UPDATE world_runtime_state SET plugin_state = plugin_state || CAST(:v AS JSONB), "
        "updated_at = now() WHERE project_id = :pid",
        v=_json(payload), pid=project_id,
    )


async def _project_goal(
    session: AsyncSession,
    project_id: str,
    entity_id: str,
    field: str,
    to_value: Any,
    from_value: Any,
) -> None:
    row = await _owned(session, "goals", project_id, entity_id)
    if field == "status":
        status = normalize_enum("goal", field, to_value)
        _cas("goal.status", row.get("status"), from_value)
        await execute(
            session,
            "UPDATE goals SET status = CAST(:status AS goal_status), updated_at = now() "
            "WHERE project_id = :pid AND id = :eid",
            status=status, pid=project_id, eid=entity_id,
        )
        return
    if field not in {"structural_progress", "progress"}:
        raise HardValidationFailed(f"unsupported goal field: {field}")
    _cas("goal.progress", row.get("progress"), from_value)
    progress = percent_0_100(to_value)
    if progress is None:
        # `float("高")` 会抛 ValueError，被事务包成 500；这里给一句可读的 422。
        raise HardValidationFailed("goal.structural_progress must be a number")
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


async def _project_character_goal(
    session: AsyncSession,
    project_id: str,
    entity_id: str | None,
    field: str,
    to_value: Any,
    from_value: Any,
) -> None:
    """人物目标栈：`add` 建条目，`achieve` / `abandon` / `update` 改已有条目。

    `add` 时 `entity_id` 为空——目标行还不存在，归属人物写在
    `to_value.character_id` 里。这一点与 `delta_items` 的归属校验一致：
    触发器对 `character_goal` 的 `entity_id` 解析的是 `character_goals.id`，
    把人物 id 塞进 `entity_id` 会被判成「实体不属于本项目」。
    """
    payload = _payload(to_value)

    if field == "add":
        character_id = str(payload.get("character_id") or "")
        if not character_id:
            raise HardValidationFailed("character_goal/add requires to_value.character_id")
        await _owned(session, "characters", project_id, character_id)
        content = payload.get("content")
        if not content:
            raise HardValidationFailed("character_goal/add requires to_value.content")
        horizon = str(payload.get("horizon") or "scene")
        if horizon not in {"long", "mid", "scene"}:
            raise HardValidationFailed(
                "character_goal.horizon 只能是 long / mid / scene",
                details={"horizon": horizon},
            )
        await execute(
            session,
            """
            INSERT INTO character_goals
                (id, project_id, character_id, horizon, content, status, priority, source)
            VALUES
                (:id, :pid, :cid, :horizon, :content, 'active', :priority, :source)
            ON CONFLICT (id) DO UPDATE SET priority = EXCLUDED.priority, updated_at = now()
            """,
            id=character_goal_row_id(project_id, character_id, str(content)[:500], horizon),
            pid=project_id,
            cid=character_id,
            horizon=horizon,
            content=str(content)[:500],
            priority=int(payload.get("priority") or 3),
            source=str(payload.get("source") or "author"),
        )
        return

    row = await _owned(session, "character_goals", project_id, str(entity_id or ""))
    if from_value is not None and row.get("status") != from_value:
        raise StateDrift(
            "CAS failed for character_goal.status",
            details={"current": row.get("status"), "expected": from_value},
        )
    if field == "achieve":
        await execute(
            session,
            "UPDATE character_goals SET status = 'achieved', updated_at = now() "
            "WHERE project_id = :pid AND id = :eid",
            pid=project_id, eid=str(entity_id),
        )
        return
    if field == "abandon":
        await execute(
            session,
            "UPDATE character_goals SET status = 'abandoned', updated_at = now() "
            "WHERE project_id = :pid AND id = :eid",
            pid=project_id, eid=str(entity_id),
        )
        return
    if field == "update":
        content = payload.get("content", row.get("content"))
        priority = int(payload.get("priority") or row.get("priority") or 3)
        horizon = str(payload.get("horizon") or row.get("horizon") or "scene")
        await execute(
            session,
            """
            UPDATE character_goals
            SET content = :content, priority = :priority, horizon = :horizon,
                updated_at = now()
            WHERE project_id = :pid AND id = :eid
            """,
            content=str(content)[:500], priority=priority, horizon=horizon,
            pid=project_id, eid=str(entity_id),
        )
        return
    raise HardValidationFailed(f"unsupported character_goal field: {field}")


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

    # 值形状契约的最后一层：提交边界（`state.service._validate_draft`）已经收敛过，
    # 但投影器还有别的入口（重放、修复脚本）。形状不合法时给 422 + 中文，
    # 而不是把值绑进 SQL 让 asyncpg 抛 `value too long` / `invalid input syntax`
    # 被包成 DBAPIError → 500。
    to_value, shape_problems = coerce_value(et, field, to_value)
    if shape_problems:
        problem = shape_problems[0]
        raise HardValidationFailed(
            problem["message"],
            details={"entity_type": et, "field": field, "value": problem.get("value")},
        )

    if et == "character":
        await _project_character(
            session, project_id, entity_id, field, to_value, from_value
        )
        return

    if et == "relationship":
        await _project_relationship(
            session, project_id, entity_id, field, to_value, from_value
        )
        return

    if et == "knowledge":
        character_id = entity_id
        await _owned(session, "characters", project_id, character_id)
        payload = _payload(to_value)
        fact_key = payload.get("fact_key")
        if not fact_key:
            raise HardValidationFailed("knowledge/add requires to_value.fact_key")
        if field == "remove":
            # 遗忘是有记录的变更，不是「没写过」：删掉这一条认知，账本里仍留着
            # 这次 remove 的明细。跨轮保留（persistent_across_loops）的事实同样
            # 按 fact_key 删——loop 维度只影响「什么时候知道」，不影响「还知不知道」。
            await execute(
                session,
                "DELETE FROM character_knowledge "
                "WHERE project_id = :pid AND character_id = :cid AND fact_key = :key",
                pid=project_id, cid=character_id, key=fact_key,
            )
            return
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
            "abandon": "abandoned",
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
        await _project_world(session, project_id, field, to_value)
        return

    if et == "goal":
        await _project_goal(
            session, project_id, entity_id, field, to_value, from_value
        )
        return

    if et == "character_goal":
        await _project_character_goal(
            session, project_id, entity_id, field, to_value, from_value
        )
        return

    raise HardValidationFailed(f"unsupported entity_type: {et}")
