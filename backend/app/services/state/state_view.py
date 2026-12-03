from __future__ import annotations

import copy
import uuid
from collections.abc import Mapping
from decimal import Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import fetch_all, fetch_one
from app.services.state.enums import normalize_enum
from app.services.state.row_ids import character_goal_row_id, knowledge_row_id

STATE_TABLES = [
    "characters",
    "relationships",
    "knowledge",
    "holdings",
    "threads",
    "foreshadows",
    "truth_fragments",
    "timeline",
    "world",
    "goal_progress",
    "character_goals",
]


BEHAVIOR_KEYS = (
    "characters",
    "relationships",
    "knowledge",
    "holdings",
    "threads",
    "foreshadows",
    "truth_fragments",
    "timeline",
    "goal_progress",
    "character_goals",
)


def empty_state(project_id: str) -> dict[str, Any]:
    return {
        "project_id": project_id,
        "state_version": 0,
        "branch_no": 1,
        "characters": [],
        "relationships": [],
        "knowledge": [],
        "holdings": [],
        "threads": [],
        "foreshadows": [],
        "truth_fragments": [],
        "timeline": [],
        "world": {},
        "goal_progress": [],
        "character_goals": [],
    }


async def load_state(session: AsyncSession, project_id: str) -> dict[str, Any]:
    project = await fetch_one(
        session,
        "SELECT id, state_version, current_branch FROM projects WHERE id = :pid",
        pid=project_id,
    )
    if not project:
        raise LookupError("project not found")

    characters = await fetch_all(
        session,
        """
        SELECT id, name, role, core_desire, core_fear, flaw, arc, traits, speech_style,
               status, persona, agent_tier, current_emotion, first_chapter, plugin_data,
               current_goal, emotion, power_state
        FROM characters WHERE project_id = :pid ORDER BY created_at, name
        """,
        pid=project_id,
    )
    relationships = await fetch_all(
        session,
        """
        SELECT id, from_character, to_character, relation_type, affinity, trust,
               stance, secrets, note
        FROM character_relationships WHERE project_id = :pid ORDER BY from_character, to_character
        """,
        pid=project_id,
    )
    knowledge = await fetch_all(
        session,
        """
        SELECT id, character_id, fact, fact_key, known_at_chapter, known_at_loop, retention
        FROM character_knowledge WHERE project_id = :pid ORDER BY known_at_chapter, fact_key
        """,
        pid=project_id,
    )
    holdings = await fetch_all(
        session,
        """
        SELECT h.id, h.item_id, i.name AS item_name, h.holder_character, h.location_note,
               h.quantity, h.since_chapter, h.since_loop
        FROM item_holdings h JOIN items i ON i.id = h.item_id
        WHERE h.project_id = :pid ORDER BY i.name
        """,
        pid=project_id,
    )
    threads = await fetch_all(
        session,
        """
        SELECT id, name, type, state, progress, opened_chapter, promised_payoff_chapter
        FROM plot_threads WHERE project_id = :pid ORDER BY created_at
        """,
        pid=project_id,
    )
    foreshadows = await fetch_all(
        session,
        """
        SELECT id, content, state, importance, planted_chapter, reveal_plan_chapter,
               reveal_window_start, reveal_window_end, revealed_chapter,
               related_thread_id, alert_level
        FROM foreshadows WHERE project_id = :pid ORDER BY planted_chapter, content
        """,
        pid=project_id,
    )
    truth_fragments = await fetch_all(
        session,
        """
        SELECT id, seq, content, revealed_level, revealed_chapter, reveal_window_start,
               reveal_window_end, required_foreshadow_ids
        FROM truth_fragments WHERE project_id = :pid ORDER BY seq
        """,
        pid=project_id,
    )
    timeline = await fetch_all(
        session,
        """
        SELECT id, story_time, story_time_sort, chapter_no, summary, cause_event_id,
               loop_iteration
        FROM timeline_events WHERE project_id = :pid
        ORDER BY loop_iteration, story_time_sort NULLS LAST, created_at
        """,
        pid=project_id,
    )
    # 运行时列（plugin_state / loop_policy）都在 world_runtime_state，不再拼 Bible
    # rules / power_system 已经是 Bible 内容，从 v3 聚合投影取。
    runtime = await fetch_one(
        session,
        "SELECT plugin_state, loop_policy FROM world_runtime_state WHERE project_id = :pid",
        pid=project_id,
    )
    from app.services import bible_store

    aggregate = await bible_store.current_bible(session, project_id)
    document = aggregate.to_legacy_dict() if aggregate is not None else {}
    systems = [s for s in (document.get("power_systems") or []) if isinstance(s, dict)]
    world = {
        "current_version": aggregate.version if aggregate is not None else 0,
        "rules": (document.get("world") or {}).get("world_rules")
        or document.get("world_rules")
        or [],
        "power_system": {"systems": systems} if systems else {},
        "plugin_state": (runtime or {}).get("plugin_state") or {},
        "loop_policy": (runtime or {}).get("loop_policy"),
    }
    goals = await fetch_all(
        session,
        """
        SELECT id, parent_id, level, ref_no, title, status, progress,
               structural_completion, must_happen
        FROM goals WHERE project_id = :pid ORDER BY level, ref_no
        """,
        pid=project_id,
    )
    character_goals = await fetch_all(
        session,
        """
        SELECT id, character_id, horizon, content, status, priority, source
        FROM character_goals WHERE project_id = :pid ORDER BY created_at, id
        """,
        pid=project_id,
    )

    return {
        "project_id": str(project["id"]),
        "state_version": int(project["state_version"]),
        "branch_no": int(project["current_branch"]),
        "characters": _jsonable(characters),
        "relationships": _jsonable(relationships),
        "knowledge": _jsonable(knowledge),
        "holdings": _jsonable(holdings),
        "threads": _jsonable(threads),
        "foreshadows": _jsonable(foreshadows),
        "truth_fragments": _jsonable(truth_fragments),
        "timeline": _jsonable(timeline),
        "world": _jsonable_dict(world or {}),
        "goal_progress": _jsonable(goals),
        "character_goals": _jsonable(character_goals),
    }


def _jsonable(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for row in rows:
        item = {}
        for key, value in row.items():
            if isinstance(value, uuid.UUID):
                item[key] = str(value)
            elif isinstance(value, Decimal):
                item[key] = float(value)
            elif hasattr(value, "isoformat"):
                item[key] = value.isoformat()
            else:
                item[key] = value
        out.append(item)
    return out


def _jsonable_dict(row: dict[str, Any]) -> dict[str, Any]:
    item: dict[str, Any] = {}
    for key, value in row.items():
        if isinstance(value, uuid.UUID):
            item[key] = str(value)
        elif isinstance(value, Decimal):
            item[key] = float(value)
        elif hasattr(value, "isoformat"):
            item[key] = value.isoformat()
        else:
            item[key] = value
    return item


def clone_state(state: dict[str, Any]) -> dict[str, Any]:
    return copy.deepcopy(state)


def _find(rows: list[dict[str, Any]], entity_id: str | None) -> dict[str, Any] | None:
    if not entity_id:
        return None
    for row in rows:
        if str(row.get("id")) == str(entity_id):
            return row
    return None


def quantity_delta(payload: dict[str, Any] | None) -> int:
    """Single definition of the `item_holding` quantity delta.

    A missing `quantity` means one unit (kept for Delta records written before
    the field became mandatory). The DB projector and the pure replay path must
    both call this function: two different defaults here is exactly what makes
    `reconcile()` report phantom drift on `holdings.quantity`.
    """
    payload = payload or {}
    try:
        qty = int(payload.get("quantity", 1))
    except (TypeError, ValueError) as exc:
        raise ValueError("item_holding quantity must be an integer") from exc
    if qty <= 0:
        raise ValueError("item_holding quantity delta must be positive")
    return qty


def emotion_value(value: Any) -> dict[str, Any]:
    """Single definition of character current_emotion value.

    Accepts:
    - Mapping/dict -> dict(value)
    - str -> {"label": value.strip()} (or {} if blank)
    - None -> {}
    - anything else -> ValueError
    """
    if value is None:
        return {}
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return {}
        return {"label": stripped}
    raise ValueError(f"character current_emotion must be a dict or string, got {type(value).__name__}")


def snapshot_state(body: Any) -> dict[str, Any]:
    """从快照字典提取状态本体。

    Genesis 快照把状态本体保存在 `state` 键下，周围是 meta 和 source_refs；
    周期性快照或老快照可能直接以状态字典存储。统一返回纯状态字典。
    """
    if isinstance(body, dict):
        state = body.get("state")
        if isinstance(state, dict):
            return state
        return body
    return {}


def backfill_state_columns(state: dict[str, Any]) -> None:
    """Ensure older snapshots without new schema v2.0 columns have consistent defaults."""
    state.setdefault("character_goals", [])
    for char in state.get("characters", []):
        if "traits" not in char or char["traits"] is None:
            char["traits"] = []
        if "current_emotion" not in char or char["current_emotion"] is None:
            char["current_emotion"] = {}
        if "flaw" not in char:
            char["flaw"] = None
        if "arc" not in char or char["arc"] is None:
            char["arc"] = {}
        if "speech_style" not in char:
            char["speech_style"] = None
        if "persona" not in char or char["persona"] is None:
            char["persona"] = {}
        if "agent_tier" not in char or char["agent_tier"] is None:
            char["agent_tier"] = "none"
        if "first_chapter" not in char:
            char["first_chapter"] = None


def ensure_state_defaults(state: dict[str, Any]) -> None:
    """Give empty_state() the shapes that apply_item_pure() requires."""
    for key in BEHAVIOR_KEYS:
        if key not in state or state[key] is None:
            state[key] = []
    world = state.get("world")
    if not isinstance(world, dict) or not world:
        state["world"] = {"plugin_state": {}, "power_system": {}}


def structural_for(progress: float) -> float:
    """Mirror of `goals.structural_completion NUMERIC(4,3)` for progress-derived values."""
    return round(min(1.0, max(0.0, float(progress)) / 100.0), 3)


def goal_status_for(progress: float, current: str | None) -> str | None:
    """Derive goal status from progress.

    Kept in one place because `projector.project_item` and `apply_item_pure`
    must agree; otherwise a goal that was marked `achieved` and then corrected
    downwards only reverts on one of the two paths.
    """
    if progress >= 100.0:
        return "achieved"
    if current == "achieved":
        return "active"
    return current


def apply_item_pure(state: dict[str, Any], item: dict[str, Any]) -> None:
    """Apply one delta item to an in-memory StateView.

    This is the replay contract. DB projection must implement the same
    semantics; any divergence is caught by reconcile().
    """
    ensure_state_defaults(state)
    et = item["entity_type"]
    field = item["field"]
    entity_id = str(item["entity_id"]) if item.get("entity_id") else None
    to_value = item.get("to_value")

    if et == "character":
        row = _find(state["characters"], entity_id)
        if row is None:
            raise ValueError(f"character not found: {entity_id}")
        if field == "power_state" and isinstance(to_value, dict):
            row["power_state"] = {**(row.get("power_state") or {}), **to_value}
        elif field == "current_emotion":
            row["current_emotion"] = emotion_value(to_value)
        elif field.startswith("plugin_data."):
            key = field[len("plugin_data.") :]
            plugin_data = dict(row.get("plugin_data") or {})
            plugin_data[key] = to_value
            row["plugin_data"] = plugin_data
        else:
            row[field] = to_value
        return

    if et == "relationship":
        row = _find(state["relationships"], entity_id)
        if row is None:
            raise ValueError(f"relationship not found: {entity_id}")
        if field == "secrets" and isinstance(to_value, dict):
            row["secrets"] = {**(row.get("secrets") or {}), **to_value}
        else:
            row[field] = to_value
        return

    if et == "knowledge":
        character_id = entity_id
        payload = to_value or {}
        fact_key = payload.get("fact_key")
        if not character_id or not fact_key:
            raise ValueError("knowledge/add requires entity_id=character_id and to_value.fact_key")
        if field == "remove":
            state["knowledge"] = [
                k
                for k in state["knowledge"]
                if not (
                    str(k.get("character_id")) == character_id
                    and k.get("fact_key") == fact_key
                )
            ]
            return
        existing = next(
            (
                k
                for k in state["knowledge"]
                if str(k.get("character_id")) == character_id
                and k.get("fact_key") == fact_key
            ),
            None,
        )
        row = {
            # An update must keep the id it was first created with, otherwise the
            # row identity flips mid-replay and reconcile reports a phantom diff.
            "id": str(
                payload.get("id")
                or (existing or {}).get("id")
                or knowledge_row_id(
                    state.get("project_id"), character_id, fact_key, payload.get("known_at_loop", 1)
                )
            ),
            "character_id": character_id,
            "fact": payload.get("fact", fact_key),
            "fact_key": fact_key,
            "known_at_chapter": payload.get("known_at_chapter"),
            "known_at_loop": payload.get("known_at_loop", 1),
            "retention": payload.get("retention", "per_loop"),
        }
        if existing:
            existing.update(row)
        else:
            state["knowledge"].append(row)
        return

    if et == "item_holding":
        row = _find(state["holdings"], entity_id)
        if row is None:
            raise ValueError(f"item_holding not found: {entity_id}")
        payload = to_value or {}
        qty = quantity_delta(payload)
        if field in {"lose", "use", "destroy"}:
            row["quantity"] = int(row.get("quantity", 0)) - qty
        elif field == "gain":
            row["quantity"] = int(row.get("quantity", 0)) + qty
        elif field == "transfer":
            row["holder_character"] = payload.get("holder_character")
        return

    if et == "thread":
        row = _find(state["threads"], entity_id)
        if row is None:
            raise ValueError(f"thread not found: {entity_id}")
        row[field] = to_value
        return

    if et == "foreshadow":
        row = _find(state["foreshadows"], entity_id)
        if row is None:
            raise ValueError(f"foreshadow not found: {entity_id}")
        if field == "plant":
            row["state"] = "planted"
        elif field == "reinforce":
            row["state"] = "reinforced"
        elif field == "reveal":
            row["state"] = "revealed"
            row["revealed_chapter"] = (to_value or {}).get("chapter_no")
        elif field == "close":
            row["state"] = "closed"
        elif field == "abandon":
            row["state"] = "abandoned"
        return

    if et == "truth_fragment":
        row = _find(state["truth_fragments"], entity_id)
        if row is None:
            raise ValueError(f"truth_fragment not found: {entity_id}")
        if field == "reveal":
            level = int((to_value or {}).get("level", 2))
            row["revealed_level"] = max(int(row.get("revealed_level") or 0), level)
            row["revealed_chapter"] = (to_value or {}).get("chapter_no")
        return

    if et == "timeline":
        payload = to_value or {}
        event_id = entity_id or str(payload.get("id") or uuid.uuid4())
        existing = _find(state["timeline"], event_id)
        event = {
            "id": event_id,
            "story_time": payload.get("story_time"),
            "story_time_sort": payload.get("story_time_sort"),
            "chapter_no": payload.get("chapter_no"),
            "summary": payload.get("summary", "未命名事件"),
            "cause_event_id": payload.get("cause_event_id"),
            "loop_iteration": payload.get("loop_iteration", 1),
        }
        if existing:
            existing.update(event)
        else:
            state["timeline"].append(event)
        return

    if et == "world":
        world = state.setdefault("world", {})
        if field == "rule_exception":
            entry = to_value if isinstance(to_value, Mapping) else {"text": to_value}
            plugin = dict(world.get("plugin_state") or {})
            exceptions = list(plugin.get("rule_exceptions") or [])
            exceptions.append(dict(entry))
            plugin["rule_exceptions"] = exceptions
            world["plugin_state"] = plugin
        elif field.startswith("plugin_state."):
            key = field[len("plugin_state.") :]
            plugin = dict(world.get("plugin_state") or {})
            plugin[key] = to_value
            world["plugin_state"] = plugin
        elif field == "danger":
            plugin = dict(world.get("plugin_state") or {})
            plugin["danger_index"] = to_value
            world["plugin_state"] = plugin
        else:
            world["plugin_state"] = {**(world.get("plugin_state") or {}), **(to_value or {})}
        return

    if et == "goal":
        row = _find(state["goal_progress"], entity_id)
        if row is None:
            raise ValueError(f"goal not found: {entity_id}")
        if field == "status":
            row["status"] = normalize_enum("goal", field, to_value)
            return
        # `goals.progress` is NUMERIC(5,2) in the DB: round here as well so the
        # replayed value compares equal to the projected one.
        progress = round(max(0.0, min(100.0, float(to_value or 0))), 2)
        row["progress"] = progress
        row["structural_completion"] = structural_for(progress)
        row["status"] = goal_status_for(progress, row.get("status"))
        return

    if et == "character_goal":
        payload = to_value if isinstance(to_value, Mapping) else {}
        if field == "add":
            cid = str(payload.get("character_id") or "")
            content = str(payload.get("content") or "")
            horizon = str(payload.get("horizon") or "scene")
            priority = int(payload.get("priority") or 3)
            source = str(payload.get("source") or "author")
            gid = character_goal_row_id(state.get("project_id"), cid, content[:500], horizon)
            row = {
                "id": gid,
                "character_id": cid,
                "content": content[:500],
                "horizon": horizon,
                "priority": priority,
                "status": "active",
                "source": source,
            }
            existing = _find(state.get("character_goals", []), gid)
            if existing:
                existing.update(row)
            else:
                state.setdefault("character_goals", []).append(row)
            return

        row = _find(state.get("character_goals", []), entity_id)
        if row is None:
            raise ValueError(f"character_goal not found: {entity_id}")
        if field == "achieve":
            row["status"] = "achieved"
        elif field == "abandon":
            row["status"] = "abandoned"
        elif field == "update":
            if "content" in payload:
                row["content"] = str(payload["content"])[:500]
            if "priority" in payload:
                row["priority"] = int(payload["priority"])
            if "horizon" in payload:
                row["horizon"] = str(payload["horizon"])
        else:
            raise ValueError(f"unsupported character_goal field: {field}")
        return

    raise ValueError(f"unsupported entity_type: {et}")


LEVEL_ORDER = {"book": 1, "volume": 2, "chapter": 3, "scene": 4}


def recompute_goal_rollups(state: dict[str, Any]) -> None:
    """Pure mirror of the DB parent-goal roll-up.

    Child goals are projected first; volume/book progress is the average of
    their direct children. Running a few passes is enough for the four-level
    book -> volume -> chapter -> scene hierarchy.
    """
    goals = state.get("goal_progress") or []
    by_id = {str(g.get("id")): g for g in goals}
    children: dict[str, list[dict[str, Any]]] = {}
    for g in goals:
        parent = g.get("parent_id")
        if parent:
            children.setdefault(str(parent), []).append(g)

    for _ in range(4):
        for parent_id, kids in children.items():
            parent = by_id.get(parent_id)
            if not parent:
                continue
            avg = round(
                sum(float(k.get("progress") or 0) for k in kids) / len(kids), 2
            )
            parent["progress"] = avg
            parent["structural_completion"] = structural_for(avg)
            parent["status"] = goal_status_for(avg, parent.get("status"))


def normalize_state(state: dict[str, Any]) -> dict[str, Any]:
    """Drop volatile/DB-only fields and make ordering deterministic for reconcile."""
    def norm_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out = []
        for row in rows:
            out.append(
                {
                    k: (
                        str(v)
                        if isinstance(v, uuid.UUID)
                        else float(v)
                        if isinstance(v, Decimal)
                        else v
                    )
                    for k, v in sorted(row.items())
                    if k not in {"created_at", "updated_at", "item_name"}
                }
            )
        return sorted(out, key=lambda x: (str(x.get("id", "")),))

    # `structural_completion` / `completion_detail` are plan-derived projections
    # (PRD 7.4: must_happen coverage + scene structure + hook planning). They
    # cannot be recomputed from the Delta log alone, so they are excluded from
    # the replay comparison instead of producing a permanent false diff.
    goals = norm_rows(state.get("goal_progress", []))
    for row in goals:
        row.pop("structural_completion", None)
        row.pop("completion_detail", None)

    return {
        "characters": norm_rows(state.get("characters", [])),
        "relationships": norm_rows(state.get("relationships", [])),
        "knowledge": norm_rows(state.get("knowledge", [])),
        "holdings": norm_rows(state.get("holdings", [])),
        "threads": norm_rows(state.get("threads", [])),
        "foreshadows": norm_rows(state.get("foreshadows", [])),
        "truth_fragments": norm_rows(state.get("truth_fragments", [])),
        "timeline": norm_rows(state.get("timeline", [])),
        "world": {
            "rules": state.get("world", {}).get("rules"),
            "power_system": state.get("world", {}).get("power_system"),
            "plugin_state": state.get("world", {}).get("plugin_state"),
        },
        "goal_progress": goals,
        "character_goals": norm_rows(state.get("character_goals", [])),
    }
