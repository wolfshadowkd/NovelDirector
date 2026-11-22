"""Foreshadow Manager：伏笔生命周期与证据链。

方案第十一部分区分了两件容易混为一谈的事：
- **未来承诺**归 Planning（「这条线将在第三卷兑现」）；
- **伏笔生命周期**归 Foreshadow Manager（「它实际上埋了、强化了、揭了」）。

状态推进必须有正文/事件证据，不能因为规划里写了 `revealed` 就提前兑现。
本模块把这条约束写成状态机，并把证据落到 `foreshadow_events`。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import Conflict, NotFound
from app.db.session import fetch_all, fetch_one
from app.services.common import json_dumps, transaction

#: 允许的状态转移。`planned` 只能来自规划，不能由已发布正文推进。
TRANSITIONS: dict[str, set[str]] = {
    "planned": {"planted", "abandoned"},
    "planted": {"reinforced", "misdirected", "revealed", "abandoned"},
    "reinforced": {"reinforced", "misdirected", "revealed", "abandoned"},
    "misdirected": {"reinforced", "revealed", "abandoned"},
    "revealed": {"closed", "abandoned"},
    "closed": set(),
    "abandoned": set(),
}

#: 外部事件 -> 目标状态。`payoff` 是「回报」证据，不改变生命周期状态本身。
EVENT_TO_STATE = {
    "setup": "planted",
    "reinforce": "reinforced",
    "misdirect": "misdirected",
    "reveal": "revealed",
    "close": "closed",
    "abandon": "abandoned",
}

_EVIDENCE_REQUIRED = {"planted", "reinforced", "misdirected", "revealed", "closed"}


async def list_foreshadows(session: AsyncSession, project_id: str) -> list[dict[str, Any]]:
    rows = await fetch_all(
        session,
        """
        SELECT f.*, 
               (SELECT count(*) FROM foreshadow_events e WHERE e.foreshadow_id = f.id) AS evidence_count
        FROM foreshadows f
        WHERE f.project_id = :pid
        ORDER BY f.importance DESC, f.planted_chapter
        """,
        pid=project_id,
    )
    return [
        {
            "id": str(row["id"]),
            "content": row["content"],
            "state": row["state"],
            "importance": int(row["importance"]),
            "foreshadow_type": row.get("foreshadow_type"),
            "scope": row.get("scope"),
            "planted_chapter": int(row["planted_chapter"] or 0),
            "reveal_window_start": row.get("reveal_window_start"),
            "reveal_window_end": row.get("reveal_window_end"),
            "target_window": row.get("target_window") or {},
            "source_refs": row.get("source_refs") or [],
            "evidence_count": int(row.get("evidence_count") or 0),
            "lifecycle_version": int(row.get("lifecycle_version") or 1),
        }
        for row in rows
    ]


async def plan_foreshadow(
    session: AsyncSession,
    project_id: str,
    *,
    content: str,
    importance: int = 3,
    foreshadow_type: str = "mystery_clue",
    target_window: dict[str, Any] | None = None,
    source_refs: list[Any] | None = None,
) -> dict[str, Any]:
    """规划期只能创建 `planned`：它还没有正文证据。"""
    row = await fetch_one(
        session,
        """
        INSERT INTO foreshadows
            (project_id, content, state, importance, planted_chapter,
             foreshadow_type, scope, target_window, source_refs)
        VALUES
            (:pid, :content, 'planned', :importance, 0,
             :ftype, 'book', CAST(:window AS JSONB), CAST(:refs AS JSONB))
        RETURNING *
        """,
        pid=project_id,
        content=content[:2000],
        importance=max(1, min(5, int(importance))),
        ftype=foreshadow_type[:30],
        window=json_dumps(target_window or {}),
        refs=json_dumps(source_refs or []),
    )
    return {"id": str(row["id"]), "state": row["state"], "content": row["content"]}


async def advance(
    session: AsyncSession,
    project_id: str,
    *,
    foreshadow_id: str,
    event_type: str,
    chapter_id: str | None = None,
    canon_event_id: str | None = None,
    evidence_ref: str | None = None,
    description: str | None = None,
) -> dict[str, Any]:
    """推进生命周期。证据缺失或转移非法时直接拒绝。"""
    target = EVENT_TO_STATE.get(event_type)
    if not target:
        raise Conflict("未知的伏笔事件类型", details={"event_type": event_type})

    async with transaction(session):
        row = await fetch_one(
            session,
            "SELECT * FROM foreshadows WHERE project_id = :pid AND id = :fid FOR UPDATE",
            pid=project_id,
            fid=foreshadow_id,
        )
        if not row:
            raise NotFound("foreshadow not found", details={"foreshadow_id": foreshadow_id})
        current = str(row["state"])
        if target not in TRANSITIONS.get(current, set()):
            raise Conflict(
                f"伏笔不能从 {current} 直接变为 {target}",
                details={"foreshadow_id": foreshadow_id, "from": current, "to": target},
            )
        if target in _EVIDENCE_REQUIRED and not (chapter_id or evidence_ref):
            raise Conflict(
                "伏笔状态推进必须有正文或事件证据",
                details={"foreshadow_id": foreshadow_id, "target": target},
            )

        await session.execute(
            text(
                """
                UPDATE foreshadows
                SET state = CAST(:state AS foreshadow_state),
                    planted_chapter = CASE WHEN :state_text = 'planted' AND planted_chapter = 0
                                           THEN COALESCE(:chapter_no, planted_chapter)
                                           ELSE planted_chapter END,
                    revealed_chapter = CASE WHEN :state_text = 'revealed'
                                            THEN COALESCE(:chapter_no, revealed_chapter)
                                            ELSE revealed_chapter END,
                    lifecycle_version = lifecycle_version + 1,
                    updated_at = now()
                WHERE id = :fid
                """
            ),
            {
                "state": target,
                "state_text": target,
                "chapter_no": await _chapter_no(session, project_id, chapter_id),
                "fid": foreshadow_id,
            },
        )
        event = await fetch_one(
            session,
            """
            INSERT INTO foreshadow_events
                (project_id, foreshadow_id, event_type, chapter_id, canon_event_id,
                 evidence_ref, description)
            VALUES (:pid, :fid, :etype, :cid, :evid, :ref, :desc)
            RETURNING *
            """,
            pid=project_id,
            fid=foreshadow_id,
            etype=event_type,
            cid=chapter_id,
            evid=canon_event_id,
            ref=(evidence_ref or "")[:500] or None,
            desc=(description or "")[:1000] or None,
        )
        version_row = await fetch_one(
            session, "SELECT lifecycle_version FROM foreshadows WHERE id = :fid", fid=foreshadow_id
        )

    return {
        "foreshadow_id": foreshadow_id,
        "previous_state": current,
        "state": target,
        "event_id": str(event["id"]),
        "lifecycle_version": int((version_row or {}).get("lifecycle_version") or 1),
    }


async def _chapter_no(
    session: AsyncSession, project_id: str, chapter_id: str | None
) -> int | None:
    if not chapter_id:
        return None
    row = await fetch_one(
        session,
        "SELECT chapter_no FROM chapters WHERE project_id = :pid AND id = :cid",
        pid=project_id,
        cid=chapter_id,
    )
    return int(row["chapter_no"]) if row else None


async def evidence(session: AsyncSession, project_id: str, foreshadow_id: str) -> list[dict[str, Any]]:
    return await fetch_all(
        session,
        """
        SELECT id, event_type, chapter_id, canon_event_id, evidence_ref, description, created_at
        FROM foreshadow_events
        WHERE project_id = :pid AND foreshadow_id = :fid
        ORDER BY created_at
        """,
        pid=project_id,
        fid=foreshadow_id,
    )


async def refresh_from_commit(
    session: AsyncSession, project_id: str, *, draft_id: str
) -> list[dict[str, Any]]:
    """提交后：把 Delta 里的伏笔类明细转成生命周期事件。

    只处理 `foreshadow` 域、且操作能映射到合法事件的明细；其余留给作者手动推进。
    """
    rows = await fetch_all(
        session,
        """
        SELECT i.*, d.chapter_id
        FROM delta_draft_items i
        JOIN delta_drafts d ON d.id = i.draft_id
        WHERE i.project_id = :pid AND i.draft_id = :did AND i.state_domain = 'foreshadow'
        """,
        pid=project_id,
        did=draft_id,
    )
    results: list[dict[str, Any]] = []
    for row in rows:
        operation = str(row["operation"])
        if operation not in EVENT_TO_STATE:
            continue
        try:
            results.append(
                await advance(
                    session,
                    project_id,
                    foreshadow_id=str(row["subject_entity_id"]),
                    event_type=operation,
                    chapter_id=str(row["chapter_id"]) if row.get("chapter_id") else None,
                    evidence_ref=f"delta_item:{row['id']}",
                    description=row.get("cause_description"),
                )
            )
        except Conflict:
            # 证据不足或状态非法：不阻断提交，留给作者在伏笔看板处理。
            continue
        except NotFound:
            continue
    return results
