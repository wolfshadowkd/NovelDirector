"""Canon Events：已提交剧情的语义层。

方案把 Canon Events 定义成「已提交剧情历史的唯一权威」。按事件重建不了字段
状态，所以这里把职责拆开：

- 事实权威：`state_deltas` + `delta_items`（append-only，可重放）；
- 语义权威：`canon_events`（参与者、因果、认知变化，引用 delta 明细）。

投影公式因此是 `WorldState(t) = Project(Genesis, Σ DeltaItems)`，
而不是 `Project(Genesis, CanonEvents)`。Event 只回答「发生了什么、因为什么」。
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import fetch_all, fetch_one
from app.services.common import json_dumps


async def ensure_finalized_events(session: AsyncSession, project_id: str) -> None:
    """自动将已定稿章节对齐补齐为 committed 正典事件（幂等保证）。"""
    finalized_chapters = await fetch_all(
        session,
        """
        SELECT c.id, c.chapter_no, c.recap, cv.content
        FROM chapters c
        LEFT JOIN chapter_versions cv ON cv.chapter_id = c.id AND cv.is_current = TRUE
        WHERE c.project_id = :pid AND c.status IN ('finalized', 'published')
        AND NOT EXISTS (
            SELECT 1 FROM canon_events ce
            WHERE ce.project_id = :pid AND ce.chapter_id = c.id AND ce.status = 'committed'
        )
        ORDER BY c.chapter_no ASC
        """,
        pid=project_id,
    )
    for chap in finalized_chapters:
        recap = (chap.get("recap") or "").strip() or (chap.get("content") or "").strip()[:150] or f"第{chap['chapter_no']}章已定稿"
        await record_event(
            session,
            project_id,
            chapter_no=int(chap["chapter_no"]),
            chapter_id=str(chap["id"]),
            event_type="chapter_finalize",
            description=f"第{chap['chapter_no']}章正式定稿入库：{recap}...",
            status="committed",
        )


async def list_events(
    session: AsyncSession,
    project_id: str,
    *,
    chapter_no: int | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    await ensure_finalized_events(session, project_id)
    clauses = ["project_id = :pid", "status = 'committed'"]
    params: dict[str, Any] = {"pid": project_id, "limit": limit}
    if chapter_no is not None:
        clauses.append("chapter_no <= :chapter")
        params["chapter"] = int(chapter_no)
    return await fetch_all(
        session,
        f"""
        SELECT id, chapter_no, chapter_id, event_type, description, participants,
               location_id, cause_event_ids, delta_item_ids, knowledge_changes,
               story_time, branch_no, loop_iteration, committed_at
        FROM canon_events
        WHERE {' AND '.join(clauses)}
        ORDER BY chapter_no DESC, created_at DESC
        LIMIT :limit
        """,
        **params,
    )


async def record_event(
    session: AsyncSession,
    project_id: str,
    *,
    chapter_no: int,
    event_type: str,
    description: str,
    chapter_id: str | None = None,
    scene_id: str | None = None,
    participants: list[dict[str, Any]] | None = None,
    location_id: str | None = None,
    cause_event_ids: list[str] | None = None,
    source_plan_node_ids: list[str] | None = None,
    delta_item_ids: list[str] | None = None,
    knowledge_changes: list[dict[str, Any]] | None = None,
    story_time: str | None = None,
    story_time_sort: int | None = None,
    branch_no: int = 1,
    loop_iteration: int = 1,
    status: str = "proposed",
) -> dict[str, Any]:
    """登记一条 Canon Event。**不自己开事务**：提交管线要和 delta 同生共死。"""
    committed_at = datetime.now(timezone.utc) if status == "committed" else None
    return await fetch_one(
        session,
        """
        INSERT INTO canon_events
            (project_id, branch_no, loop_iteration, chapter_no, chapter_id, scene_id,
             event_type, description, participants, location_id, cause_event_ids,
             source_plan_node_ids, delta_item_ids, knowledge_changes,
             story_time, story_time_sort, status, committed_at)
        VALUES
            (:pid, :branch, :loop, :chapter_no, :chapter_id, :scene_id,
             :event_type, :description, CAST(:participants AS JSONB), :location_id,
             CAST(:causes AS JSONB), CAST(:plan_nodes AS JSONB),
             CAST(:delta_items AS JSONB), CAST(:knowledge AS JSONB),
             :story_time, :sort, :status, :committed_at)
        RETURNING *
        """,
        pid=project_id,
        branch=branch_no,
        loop=loop_iteration,
        chapter_no=chapter_no,
        chapter_id=chapter_id,
        scene_id=scene_id,
        event_type=event_type,
        description=description,
        participants=json_dumps(participants or []),
        location_id=location_id,
        causes=json_dumps(cause_event_ids or []),
        plan_nodes=json_dumps(source_plan_node_ids or []),
        delta_items=json_dumps(delta_item_ids or []),
        knowledge=json_dumps(knowledge_changes or []),
        story_time=story_time,
        sort=story_time_sort,
        status=status,
        committed_at=committed_at,
    )


async def event_from_items(
    session: AsyncSession,
    project_id: str,
    *,
    chapter_no: int,
    chapter_id: str | None,
    items: list[dict[str, Any]],
    delta_item_ids: list[str],
    branch_no: int,
    loop_iteration: int,
    story_time: str | None = None,
) -> dict[str, Any] | None:
    """把一批已提交的 Delta 明细归纳成一条章节事件。

    刻意只产生**一条**章节级事件：事件粒度太细会把 Canon 变成第二份 Delta 日志，
    而它存在的意义是给作者和校验器一个「这一章发生了什么」的语义锚点。
    """
    if not items:
        return None
    summary_bits = []
    knowledge: list[dict[str, Any]] = []
    for item in items[:8]:
        label = item.get("cause_description") or item.get("state_path") or ""
        if label:
            summary_bits.append(str(label))
        if item.get("state_domain") == "knowledge":
            knowledge.append(
                {
                    "character_id": item.get("subject_entity_id"),
                    "change_type": item.get("operation"),
                    "content_ref": item.get("after_value"),
                    "certainty": "known",
                }
            )
    return await record_event(
        session,
        project_id,
        chapter_no=chapter_no,
        chapter_id=chapter_id,
        event_type="chapter_event",
        description="；".join(summary_bits)[:500] or f"第 {chapter_no} 章事件",
        participants=[],
        delta_item_ids=delta_item_ids,
        knowledge_changes=knowledge,
        story_time=story_time,
        branch_no=branch_no,
        loop_iteration=loop_iteration,
        status="committed",
    )


async def event_count(session: AsyncSession, project_id: str) -> int:
    await ensure_finalized_events(session, project_id)
    row = await fetch_one(
        session,
        "SELECT count(*) AS n FROM canon_events WHERE project_id = :pid AND status = 'committed'",
        pid=project_id,
    )
    return int((row or {}).get("n") or 0)


async def apply_knowledge_changes(
    session: AsyncSession,
    project_id: str,
    *,
    chapter_no: int,
    changes: list[dict[str, Any]],
) -> int:
    """认知变化落到 `character_knowledge`（人物认知与客观真相分开管理）。"""
    written = 0
    for change in changes:
        character_id = change.get("character_id")
        content = str(change.get("content_ref") or "").strip()
        if not character_id or not content:
            continue
        fact_key = str(change.get("content_ref") or content)[:100]
        await session.execute(
            text(
                """
                INSERT INTO character_knowledge
                    (project_id, character_id, fact, fact_key, known_at_chapter, source)
                VALUES (:pid, :cid, :fact, :key, :chapter, :source)
                ON CONFLICT (project_id, character_id, fact_key, known_at_loop)
                DO NOTHING
                """
            ),
            {
                "pid": project_id,
                "cid": character_id,
                "fact": content[:2000],
                "key": fact_key,
                "chapter": chapter_no,
                "source": "canon_commit",
            },
        )
        written += 1
    return written
