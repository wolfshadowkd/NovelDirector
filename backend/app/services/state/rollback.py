from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import Conflict, HardValidationFailed, NotFound
from app.db.session import fetch_all, fetch_one
from app.schemas.contracts import RollbackPreview, RollbackResult, StateView
from app.services.analytics import record_event
from app.services.common import checksum, json_dumps, transaction
from app.services.state.presentation import rebuild_beat_specs
from app.services.state.replay import replay_branch, restore_runtime_state


async def _project(session: AsyncSession, project_id: str, *, lock: bool = False) -> dict[str, Any]:
    row = await fetch_one(
        session,
        "SELECT id, state_version, current_branch, current_plan_version_id "
        "FROM projects WHERE id = :pid AND archived_at IS NULL"
        + (" FOR UPDATE" if lock else ""),
        pid=project_id,
    )
    if not row:
        raise NotFound("project not found", details={"project_id": project_id})
    return row


async def _branch_floor(
    session: AsyncSession, project_id: str, branch_no: int
) -> tuple[dict[str, Any] | None, int]:
    """Return the branch row and the lowest version replay can reconstruct on it.

    A branch is forked from a specific state version; versions below that fork
    point simply do not exist on this branch, so `replay_branch` would have no
    snapshot and no Delta to rebuild from.
    """
    row = await fetch_one(
        session,
        "SELECT id, branch_no, fork_state_version FROM narrative_branches "
        "WHERE project_id = :pid AND branch_no = :branch",
        pid=project_id,
        branch=branch_no,
    )
    return row, int((row or {}).get("fork_state_version") or 0)


async def preview_rollback(
    session: AsyncSession, project_id: str, target_version: int
) -> RollbackPreview:
    project = await _project(session, project_id)
    current = int(project["state_version"])
    if target_version < 0 or target_version >= current:
        raise HardValidationFailed(
            "target_version must be between 0 and current_version - 1",
            details={"target": target_version, "current": current},
        )

    branch = int(project["current_branch"])
    _, floor = await _branch_floor(session, project_id, branch)
    if target_version < floor:
        raise HardValidationFailed(
            "target_version predates this branch's fork point and cannot be replayed",
            details={
                "target": target_version,
                "branch_no": branch,
                "fork_state_version": floor,
            },
        )
    deltas = await fetch_all(
        session,
        """
        SELECT d.id, d.chapter_id, d.state_version, c.chapter_no
        FROM state_deltas d LEFT JOIN chapters c ON c.id = d.chapter_id
        WHERE d.project_id = :pid AND d.branch_no = :branch
          AND d.state_version > :target AND d.status = 'committed'
        ORDER BY d.seq
        """,
        pid=project_id,
        branch=branch,
        target=target_version,
    )
    versions = await fetch_all(
        session,
        """
        SELECT id FROM chapter_versions
        WHERE project_id = :pid AND state_version > :target
        """,
        pid=project_id,
        target=target_version,
    )
    loops = await fetch_all(
        session,
        """
        SELECT loop_no FROM loop_iterations
        WHERE project_id = :pid AND started_chapter IS NOT NULL
          AND started_chapter > COALESCE((
              SELECT max(chapter_no) FROM chapters WHERE project_id = :pid
              AND state_version_after IS NOT NULL AND state_version_after <= :target
          ), 0)
        """,
        pid=project_id,
        target=target_version,
    )
    chapter_nos = sorted({int(d["chapter_no"]) for d in deltas if d.get("chapter_no")})
    warnings: list[str] = []
    if not deltas:
        warnings.append("no committed Delta after the target version on this branch")
    warnings.append(
        "rollback forks a new branch; old manuscript versions are kept as non-current"
    )
    return RollbackPreview(
        target_version=target_version,
        deltas_to_supersede=len(deltas),
        chapters_invalidated=chapter_nos,
        versions_affected=[v["id"] for v in versions],
        loop_iterations_affected=[int(x["loop_no"]) for x in loops],
        warnings=warnings,
    )


async def execute_rollback(
    session: AsyncSession,
    project_id: str,
    target_version: int,
    *,
    user_id: str,
    note: str = "",
) -> RollbackResult:
    async with transaction(session):
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:pid))"), {"pid": project_id}
        )
        project = await _project(session, project_id, lock=True)
        current = int(project["state_version"])
        if target_version < 0 or target_version >= current:
            raise HardValidationFailed(
                "target_version must be between 0 and current_version - 1",
                details={"target": target_version, "current": current},
            )

        source_branch = int(project["current_branch"])
        branch, floor = await _branch_floor(session, project_id, source_branch)
        if not branch:
            raise Conflict(
                "current branch has no narrative_branches row",
                details={"branch_no": source_branch},
            )
        if target_version < floor:
            raise HardValidationFailed(
                "target_version predates this branch's fork point and cannot be replayed",
                details={
                    "target": target_version,
                    "branch_no": source_branch,
                    "fork_state_version": floor,
                },
            )

        target_state = await replay_branch(
            session,
            project_id,
            branch_no=source_branch,
            target_version=target_version,
        )

        max_branch = await fetch_one(
            session,
            "SELECT COALESCE(MAX(branch_no), 0) AS n FROM narrative_branches WHERE project_id = :pid",
            pid=project_id,
        )
        new_branch_no = int(max_branch["n"]) + 1
        new_branch = await fetch_one(
            session,
            """
            INSERT INTO narrative_branches
                (project_id, branch_no, parent_branch_id, fork_state_version, reason)
            VALUES (:pid, :branch, :parent, :fork, :reason)
            RETURNING id
            """,
            pid=project_id,
            branch=new_branch_no,
            parent=branch["id"],
            fork=target_version,
            reason=note or f"rollback from v{current} to v{target_version}",
        )

        deltas = await fetch_all(
            session,
            """
            SELECT id, chapter_id FROM state_deltas
            WHERE project_id = :pid AND branch_no = :branch
              AND state_version > :target AND status = 'committed'
            ORDER BY seq
            """,
            pid=project_id,
            branch=source_branch,
            target=target_version,
        )
        version_rows = await fetch_all(
            session,
            "SELECT id, chapter_id FROM chapter_versions "
            "WHERE project_id = :pid AND state_version > :target",
            pid=project_id,
            target=target_version,
        )

        await session.execute(
            text(
                """
                UPDATE state_deltas
                SET status = 'superseded', superseded_at = now(), superseded_by = :rid
                WHERE project_id = :pid AND branch_no = :branch
                  AND state_version > :target AND status = 'committed'
                """
            ),
            {
                "rid": new_branch["id"],
                "pid": project_id,
                "branch": source_branch,
                "target": target_version,
            },
        )
        await session.execute(
            text(
                "UPDATE chapter_versions SET is_current = FALSE "
                "WHERE project_id = :pid AND state_version > :target"
            ),
            {"pid": project_id, "target": target_version},
        )
        # Derived render specs belong to the Delta that produced them. Once a
        # Delta leaves the current branch, its spec must not be used again.
        await session.execute(
            text(
                """
                UPDATE beat_render_specs
                SET is_current = FALSE
                WHERE project_id = :pid
                  AND derived_from_delta_id IN (
                      SELECT id FROM state_deltas
                      WHERE project_id = :pid AND branch_no = :branch
                        AND state_version > :target AND status = 'superseded'
                  )
                """
            ),
            {"pid": project_id, "branch": source_branch, "target": target_version},
        )

        chapter_ids = sorted(
            {
                str(d["chapter_id"])
                for d in deltas
                if d.get("chapter_id")
            }
            | {
                str(v["chapter_id"])
                for v in version_rows
                if v.get("chapter_id")
            }
        )
        if chapter_ids:
            await session.execute(
                text(
                    """
                    UPDATE chapters
                    SET status = 'invalidated', updated_at = now()
                    WHERE project_id = :pid AND id::text = ANY(CAST(:ids AS TEXT[]))
                      AND status IN ('directing', 'rendered', 'reviewing', 'fixing',
                                     'ready_to_render', 'finalized', 'published')
                    """
                ),
                {"pid": project_id, "ids": chapter_ids},
            )

        await session.execute(
            text(
                "UPDATE projects SET current_branch = :branch, state_version = :version, "
                "updated_at = now() WHERE id = :pid"
            ),
            {"branch": new_branch_no, "version": target_version, "pid": project_id},
        )
        await restore_runtime_state(session, project_id, target_state)
        target_state["branch_no"] = new_branch_no

        # Presentation specs are derived from committed Deltas. After the fork
        # the surviving Deltas are the ones at or below the target version, so
        # every affected Beat needs its cumulative spec re-derived — otherwise
        # the chapter would render against specs built from superseded facts.
        for chapter_id in chapter_ids:
            chapter_row = await fetch_one(
                session,
                "SELECT id, chapter_no FROM chapters "
                "WHERE project_id = :pid AND id = :cid",
                pid=project_id,
                cid=chapter_id,
            )
            if not chapter_row:
                continue
            beat_rows = await fetch_all(
                session,
                "SELECT id FROM beats WHERE project_id = :pid AND chapter_id = :cid",
                pid=project_id,
                cid=chapter_id,
            )
            await rebuild_beat_specs(
                session,
                project_id,
                chapter_row,
                [str(b["id"]) for b in beat_rows],
                state_version=target_version,
                delta_id=None,
                branch_no=new_branch_no,
            )

        snapshot = await fetch_one(
            session,
            """
            INSERT INTO state_snapshots
                (project_id, chapter_id, state_version, branch_no,
                 snapshot_schema_version, checksum, snapshot, kind, plan_version_id)
            VALUES
                (:pid, NULL, :version, :branch, 1, :checksum, CAST(:snapshot AS JSONB),
                 'rollback', :plan)
            RETURNING id
            """,
            pid=project_id,
            version=target_version,
            branch=new_branch_no,
            checksum=checksum(target_state),
            snapshot=json_dumps(target_state),
            plan=project.get("current_plan_version_id"),
        )

        record = await fetch_one(
            session,
            """
            INSERT INTO rollback_records
                (project_id, from_state_version, target_state_version, new_branch_no,
                 invalidated_chapter_ids, superseded_delta_count, reason, created_by,
                 source_branch_no, target_branch_no)
            VALUES
                (:pid, :frm, :target, :branch, CAST(:chapters AS JSONB), :count,
                 :reason, :uid, :source, :branch)
            RETURNING id
            """,
            pid=project_id,
            frm=current,
            target=target_version,
            branch=new_branch_no,
            chapters=json_dumps(chapter_ids),
            count=len(deltas),
            reason=note or f"rollback from v{current} to v{target_version}",
            uid=user_id,
            source=source_branch,
        )

        # StateView schema validation at the boundary.
        state = StateView(**target_state)
        _ = snapshot
        await record_event(
            session,
            event_type="rollback_executed",
            user_id=user_id,
            project_id=project_id,
            payload={
                "rollback_id": str(record["id"]),
                "from_state_version": current,
                "target_state_version": target_version,
                "source_branch_no": source_branch,
                "new_branch_no": new_branch_no,
                "superseded_delta_count": len(deltas),
                "invalidated_chapter_count": len(chapter_ids),
                "note": note,
            },
        )
        return RollbackResult(
            rollback_id=uuid.UUID(str(record["id"])),
            new_branch_no=new_branch_no,
            state_version=target_version,
            state=state,
        )
