from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFound
from app.db.session import fetch_all, fetch_one
from app.services import narrative_arcs
from app.services.common import transaction

logger = logging.getLogger("noveldirector.rolling_plan")


async def get_rolling_plan(
    session: AsyncSession,
    project_id: str,
    current_chapter_no: int = 1,
    *,
    horizon: int = 3,
) -> dict[str, Any]:
    """获取当前滚动大纲：近端 horizon 章精细规划 + 远端章节结构骨架。"""
    project = await fetch_one(
        session,
        "SELECT id, title, genre_primary FROM projects WHERE id = :pid",
        pid=project_id,
    )
    if not project:
        raise NotFound("project not found", details={"project_id": project_id})

    arcs = await narrative_arcs.list_arcs(session, project_id, status="active")
    chapters = await fetch_all(
        session,
        """
        SELECT c.id, c.chapter_no, c.title, c.status, c.goal_id,
               g.description AS goal_text, g.must_happen, g.completion_detail,
               g.hook_type, g.promised_payoff
        FROM chapters c
        LEFT JOIN goals g ON g.id = c.goal_id
        WHERE c.project_id = :pid
        ORDER BY c.chapter_no ASC
        """,
        pid=project_id,
    )

    detailed_horizon: list[dict[str, Any]] = []
    distant_skeleton: list[dict[str, Any]] = []

    horizon_max = current_chapter_no + horizon
    for ch in chapters:
        c_no = int(ch.get("chapter_no") or 0)
        c_dict = dict(ch)
        # 关联覆盖本章的剧情弧
        c_dict["active_arcs"] = [
            a["name"]
            for a in arcs
            if not a.get("target_chapters") or c_no in a["target_chapters"]
        ]

        if current_chapter_no <= c_no <= horizon_max:
            detailed_horizon.append(c_dict)
        elif c_no > horizon_max:
            # 远端保留核心目标与骨架，隐藏细节
            distant_skeleton.append(
                {
                    "chapter_no": c_no,
                    "title": c_dict.get("title"),
                    "goal_text": c_dict.get("goal_text"),
                    "status": c_dict.get("status"),
                    "active_arcs": c_dict["active_arcs"],
                }
            )

    return {
        "project_id": project_id,
        "current_chapter_no": current_chapter_no,
        "horizon": horizon,
        "active_arcs_count": len(arcs),
        "detailed_horizon": detailed_horizon,
        "distant_skeleton": distant_skeleton,
    }


async def replan_horizon(
    session: AsyncSession,
    project_id: str,
    from_chapter_no: int,
    *,
    horizon: int = 3,
    chapter_updates: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """滚动重算：仅对从 from_chapter_no 开始的未来未定稿章节进行章纲重排，不推倒历史。"""
    chapter_updates = chapter_updates or []
    async with transaction(session):
        for update in chapter_updates:
            c_no = update.get("chapter_no")
            if not c_no or c_no < from_chapter_no:
                continue

            target_ch = await fetch_one(
                session,
                "SELECT id, status FROM chapters WHERE project_id = :pid AND chapter_no = :cno",
                pid=project_id,
                cno=c_no,
            )
            if not target_ch:
                continue
            if target_ch["status"] in {"finalized", "published"}:
                # 历史定稿章节绝对不可重写
                continue

            title = update.get("title")
            goal_text = update.get("goal_text")
            if title:
                await session.execute(
                    text(
                        "UPDATE chapters SET title = :title, updated_at = now() WHERE id = :cid"
                    ),
                    {"title": title.strip(), "cid": target_ch["id"]},
                )
            if goal_text:
                await session.execute(
                    text(
                        """
                        UPDATE goals SET description = :desc, updated_at = now()
                        WHERE project_id = :pid AND id = (SELECT goal_id FROM chapters WHERE id = :cid)
                        """
                    ),
                    {"desc": goal_text.strip(), "pid": project_id, "cid": target_ch["id"]},
                )

    return await get_rolling_plan(session, project_id, from_chapter_no, horizon=horizon)

