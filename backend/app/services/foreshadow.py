from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFound
from app.db.session import fetch_all, fetch_one


async def get_foreshadow_board(session: AsyncSession, project_id: str) -> dict[str, Any]:
    project = await fetch_one(
        session, "SELECT id, title FROM projects WHERE id = :pid", pid=project_id
    )
    if not project:
        raise NotFound("project not found", details={"project_id": project_id})

    # Latest chapter number currently in the project
    latest_ch = await fetch_one(
        session,
        "SELECT COALESCE(MAX(chapter_no), 1) AS max_ch FROM chapters WHERE project_id = :pid",
        pid=project_id,
    )
    current_chapter_no = int(latest_ch["max_ch"]) if latest_ch else 1

    threads = await fetch_all(
        session,
        """
        SELECT id, name, type AS thread_type, state AS status, promised_payoff_chapter, created_at
        FROM plot_threads
        WHERE project_id = :pid
        ORDER BY CASE type WHEN 'main' THEN 1 ELSE 2 END, created_at
        """,
        pid=project_id,
    )

    foreshadows = await fetch_all(
        session,
        """
        SELECT f.id, f.related_thread_id AS thread_id, f.content AS name, f.content,
               f.planted_chapter, f.reveal_plan_chapter AS reveal_target_chapter,
               f.revealed_chapter AS resolved_chapter, f.state AS current_state,
               f.importance AS significance, f.alert_level, f.created_at,
               t.name AS thread_name, t.type AS thread_type
        FROM foreshadows f
        LEFT JOIN plot_threads t ON t.id = f.related_thread_id
        WHERE f.project_id = :pid
        ORDER BY f.planted_chapter, f.reveal_plan_chapter
        """,
        pid=project_id,
    )

    truth_fragments = await fetch_all(
        session,
        """
        SELECT id, seq, content, revealed_chapter,
               (revealed_chapter IS NOT NULL) AS is_revealed
        FROM truth_fragments
        WHERE project_id = :pid
        ORDER BY seq
        """,
        pid=project_id,
    )


    # Compute statistics and overdue warnings.
    # `foreshadow_state` is (planted, reinforced, misdirected, revealed, closed,
    # abandoned): "resolved" is a UI concept, not a stored value, so it has to be
    # mapped explicitly here instead of compared against a non-existent enum.
    RESOLVED_STATES = {"revealed", "closed"}
    OPEN_STATES = {"planted", "reinforced", "misdirected"}

    total_foreshadows = len(foreshadows)
    resolved_count = sum(1 for f in foreshadows if f["current_state"] in RESOLVED_STATES)
    planted_count = sum(1 for f in foreshadows if f["current_state"] == "planted")
    partial_count = sum(
        1 for f in foreshadows if f["current_state"] in {"reinforced", "misdirected"}
    )

    overdue_warnings = []
    enriched_foreshadows = []
    for f in foreshadows:
        target = f.get("reveal_target_chapter") or 999
        state = f.get("current_state", "planted")
        is_overdue = current_chapter_no > target and state in OPEN_STATES
        if is_overdue:
            overdue_warnings.append(
                f"伏笔「{f['name']}」原定于第 {target} 章揭秘，当前已推进至第 {current_chapter_no} 章尚未回收！"
            )
        f_copy = dict(f)
        f_copy["is_overdue"] = is_overdue
        # Derived alert level: the column exists in the schema but nothing wrote
        # it, so compute it from state + importance instead of trusting it.
        importance = int(f.get("significance") or 1)
        if not is_overdue:
            f_copy["alert_level"] = "none"
        elif importance >= 4:
            f_copy["alert_level"] = "critical"
        else:
            f_copy["alert_level"] = "warn"
        enriched_foreshadows.append(f_copy)


    resolution_rate = round(resolved_count / total_foreshadows * 100, 1) if total_foreshadows > 0 else 0.0

    return {
        "project_id": project_id,
        "title": project["title"],
        "current_chapter_no": current_chapter_no,
        "metrics": {
            "total_foreshadows": total_foreshadows,
            "resolved_count": resolved_count,
            "planted_count": planted_count,
            "partial_count": partial_count,
            "resolution_rate_percent": resolution_rate,
            "overdue_count": len(overdue_warnings),
        },
        "threads": threads,
        "foreshadows": enriched_foreshadows,
        "truth_fragments": truth_fragments,
        "overdue_warnings": overdue_warnings,
    }
