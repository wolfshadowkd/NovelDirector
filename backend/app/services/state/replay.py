from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import HardValidationFailed, NotFound
from app.db.session import fetch_all, fetch_one
from app.schemas.contracts import ReconcileReport
from app.services.state.state_view import (
    STATE_TABLES,
    apply_item_pure,
    backfill_state_columns,
    clone_state,
    empty_state,
    load_state,
    normalize_state,
    recompute_goal_rollups,
    snapshot_state,
)

#: 回滚标记行走的这些行不是「事实」：它们是世代的分界。
ROLLBACK_EVENT_KIND = "rollback"


async def replay_branch(
    session: AsyncSession,
    project_id: str,
    *,
    branch_no: int,
    target_version: int,
    include_superseded: bool = True,
) -> dict[str, Any]:
    """Rebuild a StateView from a branch snapshot plus the Delta log.

    `include_superseded` is what makes history inspectable: a rolled-back
    Delta remains readable at versions before the rollback, while
    replay_current() only sees the new branch and its fork snapshot.
    """
    snapshot = await fetch_one(
        session,
        """
        SELECT state_version, snapshot FROM state_snapshots
        WHERE project_id = :pid AND branch_no = :branch AND state_version <= :target
        ORDER BY state_version DESC
        LIMIT 1
        """,
        pid=project_id,
        branch=branch_no,
        target=target_version,
    )

    if snapshot:
        state = clone_state(snapshot_state(snapshot["snapshot"]))
        backfill_state_columns(state)
        base_version = int(snapshot["state_version"])
    else:
        # A forked branch always starts from a snapshot written at its fork
        # point. Falling back to `empty_state` here would silently replay a
        # rolled-back branch as "the world never existed" and then let
        # restore_runtime_state wipe every runtime table.
        branch_row = await fetch_one(
            session,
            "SELECT fork_state_version FROM narrative_branches "
            "WHERE project_id = :pid AND branch_no = :branch",
            pid=project_id,
            branch=branch_no,
        )
        fork_version = int((branch_row or {}).get("fork_state_version") or 0)
        if fork_version > 0:
            raise HardValidationFailed(
                "no snapshot at or before the target version on this branch; "
                "refusing to replay from an empty state",
                details={
                    "branch_no": branch_no,
                    "target_version": target_version,
                    "fork_state_version": fork_version,
                },
            )
        state = empty_state(project_id)
        base_version = 0

    statuses = ["committed", "superseded"] if include_superseded else ["committed"]
    deltas = await fetch_all(
        session,
        """
        SELECT id, seq, status, state_version
        FROM state_deltas
        WHERE project_id = :pid
          AND branch_no = :branch
          AND state_version > :base
          AND state_version <= :target
          AND status::text = ANY(CAST(:statuses AS TEXT[]))
        ORDER BY seq
        """,
        pid=project_id,
        branch=branch_no,
        base=base_version,
        target=target_version,
        statuses=statuses,
    )

    if deltas:
        delta_ids = [str(d["id"]) for d in deltas]
        items = await fetch_all(
            session,
            """
            SELECT i.delta_id, i.seq, i.entity_type, i.entity_id, i.entity_key,
                   i.field, i.from_value, i.to_value, i.reason
            FROM delta_items i
            WHERE i.project_id = :pid AND i.delta_id::text = ANY(CAST(:ids AS TEXT[]))
            ORDER BY i.delta_id, i.seq
            """,
            pid=project_id,
            ids=delta_ids,
        )
        by_delta: dict[str, list[dict[str, Any]]] = {}
        for item in items:
            by_delta.setdefault(str(item["delta_id"]), []).append(item)
        for delta in deltas:
            for item in by_delta.get(str(delta["id"]), []):
                apply_item_pure(state, item)

    state["state_version"] = target_version
    state["branch_no"] = branch_no
    recompute_goal_rollups(state)
    return state


async def replay_current(session: AsyncSession, project_id: str) -> dict[str, Any]:
    project = await fetch_one(
        session,
        "SELECT state_version, current_branch FROM projects WHERE id = :pid",
        pid=project_id,
    )
    if not project:
        raise NotFound("project not found", details={"project_id": project_id})
    return await replay_branch(
        session,
        project_id,
        branch_no=int(project["current_branch"] or 1),
        target_version=int(project["state_version"]),
    )


async def replay_as_of(
    session: AsyncSession, project_id: str, version: int, branch_no: int | None = None
) -> dict[str, Any]:
    project = await fetch_one(
        session,
        "SELECT id, state_version, current_branch FROM projects WHERE id = :pid",
        pid=project_id,
    )
    if not project:
        raise NotFound("project not found", details={"project_id": project_id})
    branch = branch_no or int(project["current_branch"])
    bounds = await fetch_one(
        session,
        """
        SELECT GREATEST(
            COALESCE((SELECT MAX(state_version) FROM state_deltas
                      WHERE project_id = :pid AND branch_no = :branch), 0),
            COALESCE((SELECT MAX(state_version) FROM state_snapshots
                      WHERE project_id = :pid AND branch_no = :branch), 0)
        ) AS max_version
        """,
        pid=project_id,
        branch=branch,
    )
    max_version = int((bounds or {}).get("max_version") or 0)
    if version < 0 or version > max_version:
        raise HardValidationFailed(
            "version is outside this branch's history",
            details={"version": version, "branch_no": branch, "max_version": max_version},
        )
    return await replay_branch(
        session,
        project_id,
        branch_no=branch,
        target_version=version,
    )


def _index(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {str(row.get("id")): row for row in rows}


def _diff_table(table: str, db_rows: list[dict[str, Any]], replay_rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    db = _index(db_rows)
    rp = _index(replay_rows)
    only_db = sorted(set(db) - set(rp))
    only_replay = sorted(set(rp) - set(db))
    changed = []
    for key in sorted(set(db) & set(rp)):
        if db[key] != rp[key]:
            changed.append(
                {
                    "id": key,
                    "fields": sorted(
                        k
                        for k in set(db[key]) | set(rp[key])
                        if db[key].get(k) != rp[key].get(k)
                    ),
                }
            )
    if not only_db and not only_replay and not changed:
        return None
    return {
        "table": table,
        "only_in_db": only_db,
        "only_in_replay": only_replay,
        "changed": changed,
    }


async def reconcile(session: AsyncSession, project_id: str) -> ReconcileReport:
    db_state = normalize_state(await load_state(session, project_id))
    replay_state = normalize_state(await replay_current(session, project_id))
    project = await fetch_one(
        session, "SELECT state_version FROM projects WHERE id = :pid", pid=project_id
    )
    diffs: list[dict[str, Any]] = []
    for table in STATE_TABLES:
        if table == "world":
            if db_state.get("world") != replay_state.get("world"):
                diffs.append(
                    {
                        "table": "world",
                        "db": db_state.get("world"),
                        "replay": replay_state.get("world"),
                    }
                )
            continue
        diff = _diff_table(table, db_state.get(table, []), replay_state.get(table, []))
        if diff:
            diffs.append(diff)
    return ReconcileReport(
        project_id=project_id,
        target_version=int(project["state_version"]),
        baseline_version=int(replay_state.get("state_version", 0)),
        compared_tables=len(STATE_TABLES),
        diffs=diffs,
    )


async def restore_runtime_state(
    session: AsyncSession, project_id: str, state: dict[str, Any]
) -> None:
    """Replace runtime tables with a replayed StateView.

    Planning artefacts (chapters/scenes/beats) are not part of StateView and
    are left alone. Runtime rows are updated/upserted by id so that plan FKs
    (POV character, chapter goal) stay valid.
    """
    for char in state.get("characters", []):
        await session.execute(
            text(
                """
                UPDATE characters
                SET status = :status,
                    core_fear = COALESCE(:fear, core_fear),
                    current_goal = :goal,
                    emotion = :emotion,
                    power_state = CAST(:power AS JSONB),
                    updated_at = now()
                WHERE project_id = :pid AND id = :id
                """
            ),
            {
                "status": char.get("status", "alive"),
                "fear": char.get("core_fear"),
                "goal": char.get("current_goal"),
                "emotion": char.get("emotion"),
                "power": _json(char.get("power_state") or {}),
                "pid": project_id,
                "id": str(char["id"]),
            },
        )

    for rel in state.get("relationships", []):
        await session.execute(
            text(
                """
                UPDATE character_relationships
                SET relation_type = COALESCE(:rel, relation_type),
                    affinity = :affinity,
                    trust = :trust,
                    stance = :stance,
                    secrets = CAST(:secrets AS JSONB)
                WHERE project_id = :pid AND id = :id
                """
            ),
            {
                "rel": rel.get("relation_type"),
                "affinity": int(rel.get("affinity") or 0),
                "trust": int(rel.get("trust") or 0),
                "stance": rel.get("stance"),
                "secrets": _json(rel.get("secrets") or []),
                "pid": project_id,
                "id": str(rel["id"]),
            },
        )

    await session.execute(
        text("DELETE FROM character_knowledge WHERE project_id = :pid"), {"pid": project_id}
    )
    for k in state.get("knowledge", []):
        await session.execute(
            text(
                """
                INSERT INTO character_knowledge
                    (id, project_id, character_id, fact, fact_key, known_at_chapter,
                     known_at_loop, retention, source)
                VALUES
                    (:id, :pid, :cid, :fact, :key, :chapter, :loop, :retention, 'rollback')
                """
            ),
            {
                "id": str(k["id"]),
                "pid": project_id,
                "cid": str(k["character_id"]),
                "fact": k.get("fact", k.get("fact_key")),
                "key": k.get("fact_key"),
                "chapter": int(k.get("known_at_chapter") or 1),
                "loop": int(k.get("known_at_loop") or 1),
                "retention": k.get("retention", "per_loop"),
            },
        )

    for h in state.get("holdings", []):
        await session.execute(
            text(
                """
                UPDATE item_holdings
                SET holder_character = :holder,
                    location_note = COALESCE(:note, location_note),
                    quantity = :qty
                WHERE project_id = :pid AND id = :id
                """
            ),
            {
                "holder": str(h["holder_character"]) if h.get("holder_character") else None,
                "note": h.get("location_note"),
                "qty": int(h.get("quantity") or 0),
                "pid": project_id,
                "id": str(h["id"]),
            },
        )

    for t in state.get("threads", []):
        await session.execute(
            text(
                "UPDATE plot_threads SET state = :state, progress = :progress, updated_at = now() "
                "WHERE project_id = :pid AND id = :id"
            ),
            {
                "state": t.get("state", "open"),
                "progress": float(t.get("progress") or 0),
                "pid": project_id,
                "id": str(t["id"]),
            },
        )

    for f in state.get("foreshadows", []):
        await session.execute(
            text(
                "UPDATE foreshadows SET state = :state, revealed_chapter = :chapter, "
                "updated_at = now() WHERE project_id = :pid AND id = :id"
            ),
            {
                "state": f.get("state", "planted"),
                "chapter": f.get("revealed_chapter"),
                "pid": project_id,
                "id": str(f["id"]),
            },
        )

    for tf in state.get("truth_fragments", []):
        await session.execute(
            text(
                "UPDATE truth_fragments SET revealed_level = :level, "
                "revealed_chapter = :chapter WHERE project_id = :pid AND id = :id"
            ),
            {
                "level": int(tf.get("revealed_level") or 0),
                "chapter": tf.get("revealed_chapter"),
                "pid": project_id,
                "id": str(tf["id"]),
            },
        )

    keep_timeline = [str(e["id"]) for e in state.get("timeline", [])]
    if keep_timeline:
        await session.execute(
            text(
                "DELETE FROM timeline_events WHERE project_id = :pid "
                "AND id::text <> ALL(CAST(:ids AS TEXT[]))"
            ),
            {"pid": project_id, "ids": keep_timeline},
        )
    else:
        await session.execute(
            text("DELETE FROM timeline_events WHERE project_id = :pid"), {"pid": project_id}
        )
    for event in state.get("timeline", []):
        await session.execute(
            text(
                """
                INSERT INTO timeline_events
                    (id, project_id, story_time, story_time_sort, chapter_no, summary,
                     cause_event_id, loop_iteration)
                VALUES
                    (:id, :pid, :story_time, :sort, :chapter, :summary, :cause, :loop)
                ON CONFLICT (id) DO UPDATE
                SET story_time = EXCLUDED.story_time,
                    story_time_sort = EXCLUDED.story_time_sort,
                    chapter_no = EXCLUDED.chapter_no,
                    summary = EXCLUDED.summary,
                    cause_event_id = EXCLUDED.cause_event_id,
                    loop_iteration = EXCLUDED.loop_iteration
                """
            ),
            {
                "id": str(event["id"]),
                "pid": project_id,
                "story_time": event.get("story_time"),
                "sort": event.get("story_time_sort"),
                "chapter": int(event.get("chapter_no") or 1),
                "summary": event.get("summary", "未命名事件"),
                "cause": (
                    str(event["cause_event_id"])
                    if event.get("cause_event_id") and str(event["cause_event_id"]) in keep_timeline
                    else None
                ),
                "loop": int(event.get("loop_iteration") or 1),
            },
        )

    world = state.get("world") or {}
    await session.execute(
        text(
            """
            UPDATE world_bibles
            SET rules = CAST(:rules AS JSONB),
                power_system = CAST(:power AS JSONB),
                plugin_state = CAST(:plugin AS JSONB),
                updated_at = now()
            WHERE project_id = :pid
            """
        ),
        {
            "rules": _json(world.get("rules") or []),
            "power": _json(world.get("power_system") or {}),
            "plugin": _json(world.get("plugin_state") or {}),
            "pid": project_id,
        },
    )

    for g in state.get("goal_progress", []):
        progress = float(g.get("progress") or 0)
        structural = g.get("structural_completion")
        await session.execute(
            text(
                """
                UPDATE goals
                SET progress = :progress,
                    structural_completion = :structural,
                    status = :status,
                    updated_at = now()
                WHERE project_id = :pid AND id = :id
                """
            ),
            {
                "progress": progress,
                "structural": (
                    float(structural)
                    if structural is not None
                    else round(min(1.0, max(0.0, progress / 100.0)), 3)
                ),
                "status": g.get("status", "pending"),
                "pid": project_id,
                "id": str(g["id"]),
            },
        )


def _json(value: Any) -> str:
    import json

    return json.dumps(value, ensure_ascii=False, default=str)

