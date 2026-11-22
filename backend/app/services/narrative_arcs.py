from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import Conflict, NotFound
from app.db.session import fetch_all, fetch_one
from app.services.common import json_dumps, transaction

logger = logging.getLogger("noveldirector.narrative_arcs")

ARC_TYPES = ("main_plot", "character_growth", "relationship", "mystery_foreshadow")
ARC_STATUSES = ("planned", "active", "climax", "resolved", "abandoned")


async def create_arc(
    session: AsyncSession,
    project_id: str,
    name: str,
    arc_type: str = "main_plot",
    *,
    volume_no: int = 1,
    core_promise: str = "",
    milestones: list[dict[str, Any]] | None = None,
    target_chapters: list[int] | None = None,
) -> dict[str, Any]:
    """创建跨章节剧情弧（Narrative Arc）。"""
    if arc_type not in ARC_TYPES:
        arc_type = "main_plot"
    target_chapters = target_chapters or []
    milestones = milestones or []

    async with transaction(session):
        inserted = await fetch_one(
            session,
            """
            INSERT INTO narrative_arcs
                (project_id, volume_no, name, arc_type, status, target_chapters, core_promise, milestones)
            VALUES
                (:pid, :vno, :name, :atype, 'active', :chapters, :promise, CAST(:milestones AS JSONB))
            RETURNING *
            """,
            pid=project_id,
            vno=volume_no,
            name=name.strip(),
            atype=arc_type,
            chapters=target_chapters,
            promise=core_promise.strip(),
            milestones=json_dumps(milestones),
        )
        return dict(inserted)


async def list_arcs(
    session: AsyncSession,
    project_id: str,
    *,
    volume_no: int | None = None,
    status: str | None = None,
) -> list[dict[str, Any]]:
    """查询项目的剧情弧列表。"""
    query = "SELECT * FROM narrative_arcs WHERE project_id = :pid"
    params: dict[str, Any] = {"pid": project_id}
    if volume_no is not None:
        query += " AND volume_no = :vno"
        params["vno"] = volume_no
    if status is not None:
        query += " AND status = :st"
        params["st"] = status
    query += " ORDER BY volume_no ASC, created_at ASC"

    rows = await fetch_all(session, query, **params)
    return [dict(r) for r in rows]


async def update_arc(
    session: AsyncSession,
    project_id: str,
    arc_id: str,
    *,
    name: str | None = None,
    status: str | None = None,
    core_promise: str | None = None,
    milestones: list[dict[str, Any]] | None = None,
    target_chapters: list[int] | None = None,
) -> dict[str, Any]:
    """更新剧情弧状态或里程碑。"""
    arc = await fetch_one(
        session,
        "SELECT * FROM narrative_arcs WHERE project_id = :pid AND id = :aid",
        pid=project_id,
        aid=arc_id,
    )
    if not arc:
        raise NotFound("narrative arc not found", details={"arc_id": arc_id})

    new_name = name.strip() if name is not None else arc["name"]
    new_status = status if status in ARC_STATUSES else arc["status"]
    new_promise = core_promise.strip() if core_promise is not None else arc["core_promise"]
    new_milestones = milestones if milestones is not None else arc["milestones"]
    new_chapters = target_chapters if target_chapters is not None else arc["target_chapters"]

    async with transaction(session):
        updated = await fetch_one(
            session,
            """
            UPDATE narrative_arcs
            SET name = :name, status = :status, core_promise = :promise,
                milestones = CAST(:milestones AS JSONB), target_chapters = :chapters,
                updated_at = now()
            WHERE id = :aid
            RETURNING *
            """,
            name=new_name,
            status=new_status,
            promise=new_promise,
            milestones=json_dumps(new_milestones),
            chapters=new_chapters,
            aid=arc_id,
        )
        return dict(updated)


async def advance_milestone(
    session: AsyncSession,
    project_id: str,
    arc_id: str,
    milestone_idx: int,
    chapter_no: int,
) -> dict[str, Any]:
    """标记剧情弧的某个里程碑在特定章节已达成/兑现。"""
    arc = await fetch_one(
        session,
        "SELECT * FROM narrative_arcs WHERE project_id = :pid AND id = :aid",
        pid=project_id,
        aid=arc_id,
    )
    if not arc:
        raise NotFound("narrative arc not found", details={"arc_id": arc_id})

    milestones = list(arc.get("milestones") or [])
    if milestone_idx < 0 or milestone_idx >= len(milestones):
        raise Conflict("milestone index out of bounds", details={"milestone_idx": milestone_idx})

    milestones[milestone_idx]["reached_chapter"] = chapter_no
    milestones[milestone_idx]["status"] = "achieved"

    # 如果所有里程碑均已兑现，自动将剧情弧置为 resolved
    all_achieved = all(m.get("status") == "achieved" for m in milestones)
    new_status = "resolved" if all_achieved else arc["status"]

    return await update_arc(
        session,
        project_id,
        arc_id,
        milestones=milestones,
        status=new_status,
    )

