from __future__ import annotations

import copy
import logging
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import Conflict, NotFound
from app.db.session import fetch_all, fetch_one
from app.schemas.contracts import CommitResult, DeltaDraft
from app.services.analytics import record_event
from app.services.common import json_dumps, transaction
from app.services.state.service import commit_delta, result_for_delta
from app.services.state.state_view import apply_item_pure, load_state

logger = logging.getLogger("noveldirector.working_state")


async def get_or_create_working_session(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
) -> dict[str, Any]:
    """获取或初始化章节的沙盒工作会话（Chapter Working Session）。"""
    existing = await fetch_one(
        session,
        """
        SELECT * FROM chapter_working_sessions
        WHERE project_id = :pid AND chapter_id = :cid AND is_active = TRUE
        ORDER BY created_at DESC LIMIT 1
        """,
        pid=project_id,
        cid=chapter_id,
    )
    if existing:
        return dict(existing)

    project = await fetch_one(
        session,
        "SELECT state_version FROM projects WHERE id = :pid",
        pid=project_id,
    )
    if not project:
        raise NotFound("project not found", details={"project_id": project_id})

    base_version = int(project["state_version"] or 0)
    created = await fetch_one(
        session,
        """
        INSERT INTO chapter_working_sessions
            (project_id, chapter_id, base_canonical_version, working_version, is_active)
        VALUES
            (:pid, :cid, :base_ver, 0, TRUE)
        RETURNING *
        """,
        pid=project_id,
        cid=chapter_id,
        base_ver=base_version,
    )
    return dict(created)


async def append_working_delta(
    session: AsyncSession,
    working_session_id: str,
    delta_draft: dict[str, Any],
    dramatic_intent: dict[str, Any] | None = None,
    *,
    beat_no: int | None = None,
    source_option_id: str | None = None,
) -> dict[str, Any]:
    """在沙盒工作会话中追加一步 Working Delta（不直接写入正典 state_deltas）。"""
    ws = await fetch_one(
        session,
        "SELECT * FROM chapter_working_sessions WHERE id = :wid",
        wid=working_session_id,
    )
    if not ws:
        raise NotFound("working session not found", details={"working_session_id": working_session_id})
    if not ws["is_active"]:
        raise Conflict("working session is closed", details={"working_session_id": working_session_id})

    next_ver = int(ws["working_version"] or 0) + 1
    await session.execute(
        text(
            "UPDATE chapter_working_sessions SET working_version = :ver, updated_at = now() WHERE id = :wid"
        ),
        {"ver": next_ver, "wid": working_session_id},
    )

    inserted = await fetch_one(
        session,
        """
        INSERT INTO chapter_working_deltas
            (working_session_id, seq, beat_no, source_option_id, delta_draft, dramatic_intent)
        VALUES
            (:wid, :seq, :beat, :opt_id, CAST(:draft AS JSONB), CAST(:intent AS JSONB))
        RETURNING *
        """,
        wid=working_session_id,
        seq=next_ver,
        beat=beat_no,
        opt_id=source_option_id,
        draft=json_dumps(delta_draft),
        intent=json_dumps(dramatic_intent or {}),
    )
    return dict(inserted)


async def get_working_deltas(
    session: AsyncSession,
    working_session_id: str,
) -> list[dict[str, Any]]:
    """查询工作会话内所有已暂存的 Working Deltas。"""
    rows = await fetch_all(
        session,
        """
        SELECT * FROM chapter_working_deltas
        WHERE working_session_id = :wid
        ORDER BY seq ASC
        """,
        wid=working_session_id,
    )
    return [dict(r) for r in rows]


async def project_working_state(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
) -> dict[str, Any]:
    """基于当前正典（Canonical State）叠加本章 Working Deltas，计算本章工作态视图。"""
    canonical_state = await load_state(session, project_id)
    state = copy.deepcopy(canonical_state)

    ws = await fetch_one(
        session,
        """
        SELECT id, working_version FROM chapter_working_sessions
        WHERE project_id = :pid AND chapter_id = :cid AND is_active = TRUE
        ORDER BY created_at DESC LIMIT 1
        """,
        pid=project_id,
        cid=chapter_id,
    )
    if not ws:
        return state

    deltas = await get_working_deltas(session, str(ws["id"]))
    applied_count = 0
    for delta in deltas:
        draft = delta.get("delta_draft") or {}
        items = draft.get("items") or []
        for item in items:
            try:
                apply_item_pure(state, item)
                applied_count += 1
            except Exception as exc:  # noqa: BLE001 - 单条失败不得拖垮整次投影
                logger.warning("Error applying working delta item during projection: %s", exc)

    state["working_session_id"] = str(ws["id"])
    state["working_version"] = int(ws["working_version"])
    state["working_items_applied"] = applied_count
    return state


async def get_working_state_overview(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
) -> dict[str, Any]:
    """返回章节的沙盒工作态全貌，供前端展示工作态、沙盒变更列表与定稿状态。"""
    ws = await fetch_one(
        session,
        """
        SELECT * FROM chapter_working_sessions
        WHERE project_id = :pid AND chapter_id = :cid
        ORDER BY created_at DESC LIMIT 1
        """,
        pid=project_id,
        cid=chapter_id,
    )
    if not ws:
        canon_state = await load_state(session, project_id)
        return {
            "chapter_id": chapter_id,
            "session": None,
            "deltas_count": 0,
            "deltas": [],
            "working_state_projection": canon_state,
        }

    deltas = await get_working_deltas(session, str(ws["id"]))
    projection = await project_working_state(session, project_id, chapter_id)

    session_status = "in_progress" if ws["is_active"] else "finalized"
    session_dict = {
        "id": str(ws["id"]),
        "chapter_id": str(ws["chapter_id"]),
        "base_state_version": int(ws["base_canonical_version"] or 0),
        "status": session_status,
        "working_deltas_count": len(deltas),
    }

    formatted_deltas = []
    for d in deltas:
        draft = d.get("delta_draft") or {}
        created_at_val = d.get("created_at")
        created_at_str = (
            created_at_val.isoformat()
            if hasattr(created_at_val, "isoformat")
            else str(created_at_val or "")
        )
        formatted_deltas.append(
            {
                "id": str(d["id"]),
                "seq": int(d["seq"]),
                "summary": draft.get("summary") or f"变更 #{d['seq']}",
                "items": draft.get("items") or [],
                "created_at": created_at_str,
            }
        )

    return {
        "chapter_id": chapter_id,
        "session": session_dict,
        "deltas_count": len(formatted_deltas),
        "deltas": formatted_deltas,
        "working_state_projection": projection,
    }


async def finalize_chapter_atomic(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    user_id: str,
) -> list[CommitResult]:
    """章节定稿：将工作会话内的所有 Working Deltas 按顺序原子提交至全局正典 state_deltas。"""
    ws = await fetch_one(
        session,
        """
        SELECT * FROM chapter_working_sessions
        WHERE project_id = :pid AND chapter_id = :cid AND is_active = TRUE
        ORDER BY created_at DESC LIMIT 1
        """,
        pid=project_id,
        cid=chapter_id,
    )
    if not ws:
        latest_closed = await fetch_one(
            session,
            """
            SELECT * FROM chapter_working_sessions
            WHERE project_id = :pid AND chapter_id = :cid AND is_active = FALSE
            ORDER BY created_at DESC LIMIT 1
            """,
            pid=project_id,
            cid=chapter_id,
        )
        if latest_closed:
            # 已经定稿过，返回空列表，保持幂等性
            return []
        chap = await fetch_one(
            session,
            "SELECT status FROM chapters WHERE project_id = :pid AND id = :cid",
            pid=project_id,
            cid=chapter_id,
        )
        if not chap:
            raise NotFound("chapter not found", details={"chapter_id": chapter_id})
        # 章节存在但没有活动工作会话（例如已通过 Director v3.0 推演或已定稿），幂等返回空列表，绝不抛出 404
        return []

    working_deltas = await get_working_deltas(session, str(ws["id"]))
    results: list[CommitResult] = []

    project = await fetch_one(
        session,
        "SELECT state_version FROM projects WHERE id = :pid",
        pid=project_id,
    )
    current_version = int(project["state_version"] or 0)

    for wd in working_deltas:
        # 防重检查：如果该 working_delta 源自已提交的正典 option_id，先看是否已写入 state_deltas
        opt_id = wd.get("source_option_id")
        if opt_id:
            opt_row = await fetch_one(
                session,
                """
                SELECT state_delta_id FROM choice_options
                WHERE project_id = :pid AND id = :oid
                """,
                pid=project_id,
                oid=str(opt_id),
            )
            if opt_row and opt_row.get("state_delta_id"):
                commit_res = await result_for_delta(
                    session, project_id, str(opt_row["state_delta_id"])
                )
                results.append(commit_res)
                current_version = max(current_version, commit_res.state_version)
                continue

            existing_by_key = await fetch_one(
                session,
                """
                SELECT id FROM state_deltas
                WHERE project_id = :pid AND idempotency_key = :key
                """,
                pid=project_id,
                key=f"select:{opt_id}",
            )
            if existing_by_key:
                commit_res = await result_for_delta(
                    session, project_id, str(existing_by_key["id"])
                )
                results.append(commit_res)
                current_version = max(current_version, commit_res.state_version)
                continue

        draft_dict = dict(wd.get("delta_draft") or {})
        if opt_id:
            draft_dict["option_id"] = str(opt_id)
        if not draft_dict.get("option_id") and draft_dict.get("source") == "system_option":
            draft_dict["source"] = "system_auto"
        draft = DeltaDraft(**draft_dict)
        commit_res = await commit_delta(
            session,
            project_id,
            draft,
            user_id=user_id,
            expected_state_version=current_version,
            idempotency_key=f"finalize:{ws['id']}:{wd['seq']}",
        )
        results.append(commit_res)
        current_version = commit_res.state_version

    # 关闭当前工作态会话并标记完成，并将章节状态更新为 ready_to_render
    async with transaction(session):
        await session.execute(
            text(
                "UPDATE chapter_working_sessions SET is_active = FALSE, updated_at = now() WHERE id = :wid"
            ),
            {"wid": ws["id"]},
        )
        await session.execute(
            text(
                "UPDATE director_sessions SET status = 'closed', closed_at = now() "
                "WHERE project_id = :pid AND chapter_id = :cid AND status = 'active'"
            ),
            {"pid": project_id, "cid": chapter_id},
        )
        await session.execute(
            text(
                """
                UPDATE chapters
                SET status = 'ready_to_render', updated_at = now()
                WHERE id = :cid AND project_id = :pid AND status IN ('outlined', 'directing', 'goal_reached')
                """
            ),
            {"cid": chapter_id, "pid": project_id},
        )
        await record_event(
            session,
            event_type="chapter_finalized",
            user_id=user_id,
            project_id=project_id,
            payload={
                "chapter_id": chapter_id,
                "working_session_id": str(ws["id"]),
                "deltas_committed": len(results),
            },
        )

    return results
