from __future__ import annotations

from typing import Any

from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import fetch_one
from app.services.state.field_dictionary import ENTITY_TABLE

RULE_TYPES = {
    "character_alive",
    "character_knows",
    "thread_open",
    "item_available",
    "timeline_order",
    "ability_ceiling",
    "resource_conservation",
    "foreshadow_window",
}

# ActionContract speaks in reader-facing entity names; the projection names come
# from field_dictionary.ENTITY_TABLE. Only genuinely extra names are added here,
# so adding an entity type stays a one-file change.
CONTRACT_ENTITY_TABLES = {**ENTITY_TABLE, "item": "items"}


def _violation(rule: str, message: str, **details: Any) -> dict[str, Any]:
    return {"rule": rule, "message": message, "details": details}


async def _fetch_in(
    session: AsyncSession, sql: str, ids: list[str], **params: Any
) -> list[dict[str, Any]]:
    """Run one `IN (:ids)` query instead of one query per id (M1 §7)."""
    if not ids:
        return []
    stmt = text(sql).bindparams(bindparam("ids", expanding=True))
    result = await session.execute(stmt, {"ids": ids, **params})
    return [dict(row) for row in result.mappings().all()]


async def validate_action_contract(
    session: AsyncSession,
    project_id: str,
    contract: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    violations: list[dict[str, Any]] = []
    contract = contract or {}

    # --- actors: one preload, then pure in-memory checks -------------------
    actor_ids = [str(a) for a in (contract.get("actors") or []) if a]
    if actor_ids:
        actors = {
            str(row["id"]): row
            for row in await _fetch_in(
                session,
                "SELECT id, name, status FROM characters "
                "WHERE project_id = :pid AND id IN :ids",
                actor_ids,
                pid=project_id,
            )
        }
        for actor in actor_ids:
            row = actors.get(actor)
            if not row:
                violations.append(_violation("character_alive", "actor not found", actor=actor))
            elif row["status"] != "alive":
                violations.append(
                    _violation(
                        "character_alive",
                        f"{row['name']} is {row['status']} and cannot act",
                        actor=actor,
                    )
                )

    # --- required_knowledge: one preload keyed by (character, fact_key) ---
    knowledge_reqs = [
        req for req in (contract.get("required_knowledge") or []) if isinstance(req, dict)
    ]
    knowledge_ids = [str(req.get("character_id")) for req in knowledge_reqs if req.get("fact_key")]
    known: set[tuple[str, str]] = set()
    if knowledge_ids:
        rows = await _fetch_in(
            session,
            "SELECT character_id, fact_key FROM character_knowledge "
            "WHERE project_id = :pid AND character_id IN :ids",
            knowledge_ids,
            pid=project_id,
        )
        known = {(str(r["character_id"]), str(r["fact_key"])) for r in rows}
    for req in knowledge_reqs:
        character_id = str(req.get("character_id"))
        fact_key = req.get("fact_key")
        if not fact_key:
            violations.append(
                _violation("character_knows", "required_knowledge missing fact_key")
            )
            continue
        if (character_id, str(fact_key)) not in known:
            violations.append(
                _violation(
                    "character_knows",
                    f"character {character_id} does not know {fact_key}",
                    character_id=character_id,
                    fact_key=fact_key,
                )
            )

    # --- referenced_threads: one preload ---------------------------------
    thread_ids = [str(t) for t in (contract.get("referenced_threads") or []) if t]
    if thread_ids:
        threads = {
            str(row["id"]): row
            for row in await _fetch_in(
                session,
                "SELECT id, name, state FROM plot_threads "
                "WHERE project_id = :pid AND id IN :ids",
                thread_ids,
                pid=project_id,
            )
        }
        for thread_id in thread_ids:
            row = threads.get(thread_id)
            if not row:
                violations.append(
                    _violation("thread_open", "thread not found", thread_id=thread_id)
                )
            elif row["state"] in {"closed", "abandoned"}:
                violations.append(
                    _violation(
                        "thread_open",
                        f"thread {row['name']} is {row['state']}",
                        thread_id=thread_id,
                    )
                )

    # --- target_entities: one preload per entity type ---------------------
    by_type: dict[str, list[str]] = {}
    for target in contract.get("target_entities") or []:
        raw_type = str((target or {}).get("type"))
        if raw_type not in CONTRACT_ENTITY_TABLES or not target.get("id"):
            violations.append(
                _violation(
                    "entity_ref",
                    "unknown target entity type",
                    target=target,
                    entity_type=raw_type,
                )
            )
            continue
        by_type.setdefault(raw_type, []).append(str(target["id"]))

    for entity_type, entity_ids in by_type.items():
        table = CONTRACT_ENTITY_TABLES[entity_type]
        rows = await _fetch_in(
            session,
            f"SELECT id FROM {table} WHERE project_id = :pid AND id IN :ids",
            entity_ids,
            pid=project_id,
        )
        found = {str(row["id"]) for row in rows}
        for entity_id in entity_ids:
            if entity_id not in found:
                violations.append(
                    _violation(
                        "entity_ref",
                        "target entity not in project",
                        entity_type=entity_type,
                        entity_id=entity_id,
                    )
                )

    # --- rule_refs: pure in-memory check ---------------------------------
    for rule in contract.get("rule_refs") or []:
        if rule not in RULE_TYPES:
            violations.append(
                _violation(
                    "contract",
                    f"unknown rule type: {rule}",
                    rule_ref=rule,
                    known_rules=sorted(RULE_TYPES),
                )
            )

    return violations


async def validate_items(
    session: AsyncSession,
    project_id: str,
    items: list[dict[str, Any]],
    chapter_no: int,
) -> list[dict[str, Any]]:
    violations: list[dict[str, Any]] = []

    for item in items:
        et = item["entity_type"]
        field = item["field"]
        to_value = item.get("to_value") or {}

        if et == "timeline" and field == "add_event":
            sort = to_value.get("story_time_sort")
            if sort is not None:
                row = await fetch_one(
                    session,
                    """
                    SELECT MAX(story_time_sort) AS max_sort
                    FROM timeline_events
                    WHERE project_id = :pid AND loop_iteration = :loop
                    """,
                    pid=project_id,
                    loop=int(to_value.get("loop_iteration", 1)),
                )
                if row and row["max_sort"] is not None and int(sort) < int(row["max_sort"]):
                    violations.append(
                        _violation(
                            "timeline_order",
                            "new event is earlier than an existing event",
                            story_time_sort=sort,
                            max_sort=row["max_sort"],
                        )
                    )

        if et == "item_holding" and field in {"use", "lose", "destroy", "transfer"}:
            entity_id = str(item.get("entity_id"))
            row = await fetch_one(
                session,
                """
                SELECT id, quantity FROM item_holdings
                WHERE project_id = :pid AND id = :id
                """,
                pid=project_id,
                id=entity_id,
            )
            if not row:
                violations.append(
                    _violation("item_available", "holding not found", holding_id=entity_id)
                )
            else:
                need = int(to_value.get("quantity", 1))
                if int(row["quantity"]) < need:
                    violations.append(
                        _violation(
                            "item_available",
                            "insufficient quantity",
                            holding_id=entity_id,
                            available=row["quantity"],
                            required=need,
                        )
                    )

        if et == "foreshadow" and field == "reveal":
            entity_id = str(item.get("entity_id"))
            row = await fetch_one(
                session,
                """
                SELECT id, content, reveal_window_start, reveal_window_end
                FROM foreshadows WHERE project_id = :pid AND id = :id
                """,
                pid=project_id,
                id=entity_id,
            )
            if row:
                start = row["reveal_window_start"]
                end = row["reveal_window_end"]
                if start is not None and chapter_no < int(start):
                    violations.append(
                        _violation(
                            "foreshadow_window",
                            "reveal is before its window",
                            foreshadow_id=entity_id,
                            chapter_no=chapter_no,
                            window_start=start,
                        )
                    )
                if end is not None and chapter_no > int(end):
                    violations.append(
                        _violation(
                            "foreshadow_window",
                            "reveal is after its window",
                            foreshadow_id=entity_id,
                            chapter_no=chapter_no,
                            window_end=end,
                        )
                    )

        if (
            et == "character"
            and field == "power_state"
            and isinstance(to_value, dict)
            and "time_rewind_used" in to_value
        ):
            world = await fetch_one(
                session,
                "SELECT power_system FROM world_bibles WHERE project_id = :pid",
                pid=project_id,
            )
            ceiling = ((world or {}).get("power_system") or {}).get("ceilings", {}).get(
                "time_rewind", 3
            )
            if int(to_value["time_rewind_used"]) > int(ceiling):
                violations.append(
                    _violation(
                        "ability_ceiling",
                        "time rewind exceeds ceiling",
                        used=to_value["time_rewind_used"],
                        ceiling=ceiling,
                    )
                )

        if (
            et == "item_holding"
            and field == "gain"
            and int(to_value.get("quantity", 1)) <= 0
        ):
            violations.append(
                _violation("resource_conservation", "gain quantity must be positive")
            )

    return violations
