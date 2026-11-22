"""Director 流水线编排：Spec → Delta Draft → Render → Commit。

方案第九、第十部分把创作拆成 A–G 七段 Prompt，但没说「一段失败之后重跑哪一段」。
真实创作里最常见的不是从零生成，而是：

- 细纲改了一个 Beat → 只需要重提取 Delta；
- Delta 被校验拦住 → 正文不该重渲染；
- 正文渲染好了但作者不满意 → Delta 已经批准时不该重跑提取。

所以这里不做一个大函数，而是把每一步都做成**可以单独重跑**的阶段，并给出
`resume_from`。前端工作台因此可以逐步推进、逐步回退，而不是一个不可解释的
「一键生成」。
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import Conflict, HardValidationFailed, NotFound
from app.db.session import fetch_all, fetch_one
from app.services.arch_v2 import delta, render, spec, validation

logger = logging.getLogger(__name__)

#: 阶段顺序。`commit` 不在自动链路里：它需要作者显式批准草案。
STAGES = ("spec", "draft", "render", "commit")


async def status(session: AsyncSession, project_id: str, chapter_id: str) -> dict[str, Any]:
    """当前章节在流水线上的位置，供工作台一次拉全。"""
    chapter = await fetch_one(
        session,
        "SELECT id, chapter_no, title, status, word_count FROM chapters "
        "WHERE project_id = :pid AND id = :cid",
        pid=project_id,
        cid=chapter_id,
    )
    if not chapter:
        raise NotFound("chapter not found", details={"chapter_id": chapter_id})

    spec_row = await spec.get_spec(session, project_id, chapter_id)
    draft_row = await fetch_one(
        session,
        """
        SELECT id, status, expected_state_version, validation_run_id, created_at
        FROM delta_drafts
        WHERE project_id = :pid AND chapter_id = :cid
        ORDER BY created_at DESC LIMIT 1
        """,
        pid=project_id,
        cid=chapter_id,
    )
    validation_row = None
    if draft_row and draft_row.get("validation_run_id"):
        validation_row = await fetch_one(
            session,
            "SELECT id, overall_status, blocking_issue_ids, issues "
            "FROM validation_runs WHERE id = :rid",
            rid=str(draft_row["validation_run_id"]),
        )
    text_value = await render.current_text(session, project_id, chapter_id)
    commit_row = await fetch_one(
        session,
        """
        SELECT id, delta_id, resulting_state_version, committed_at
        FROM canon_commits
        WHERE project_id = :pid AND chapter_id = :cid
        ORDER BY committed_at DESC LIMIT 1
        """,
        pid=project_id,
        cid=chapter_id,
    )

    steps = {
        "spec": {
            "done": bool(spec_row),
            "status": (spec_row or {}).get("status"),
            "version": (spec_row or {}).get("version"),
            "problems": (spec_row or {}).get("problems") or [],
        },
        "draft": {
            "done": bool(draft_row),
            "draft_id": str(draft_row["id"]) if draft_row else None,
            "status": (draft_row or {}).get("status"),
            "validation_status": (validation_row or {}).get("overall_status"),
            "blocking_issue_ids": (validation_row or {}).get("blocking_issue_ids") or [],
            "issues": (validation_row or {}).get("issues") or [],
        },
        "render": {
            "done": bool(text_value),
            "word_count": int(chapter.get("word_count") or 0),
        },
        "commit": {
            "done": bool(commit_row),
            "delta_id": str((commit_row or {}).get("delta_id") or ""),
            "state_version": int((commit_row or {}).get("resulting_state_version") or 0),
        },
    }
    return {
        "chapter_id": chapter_id,
        "chapter_no": int(chapter["chapter_no"]),
        "chapter_status": chapter["status"],
        "steps": steps,
        "resume_from": _resume_from(steps),
        "chapter_text": text_value,
    }


def _resume_from(steps: dict[str, Any]) -> str:
    if not steps["spec"]["done"]:
        return "spec"
    if not steps["draft"]["done"]:
        return "draft"
    if not steps["render"]["done"]:
        return "render"
    if not steps["commit"]["done"]:
        return "approve"
    return "done"


async def run(
    session: AsyncSession,
    project_id: str,
    *,
    chapter_id: str,
    user_id: str,
    stop_after: str = "render",
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """跑一条章节流水线，最多到 `stop_after`。

    `commit` 不会自动发生：草案必须由作者批准（`delta.approve_draft`）后再提交，
    这是方案「Delta 必须确认」的落地。`stop_after` 里写 `commit` 也只会跑到
    批准之后停下，并把 blocking 原因原样返回。
    """
    if stop_after not in STAGES:
        raise ValueError(f"未知的阶段：{stop_after}")

    produced: dict[str, Any] = {}
    blocked = None

    spec_result = await spec.get_spec(session, project_id, chapter_id)
    if not spec_result:
        spec_result = await spec.compile_spec(
            session, project_id, chapter_id=chapter_id, user_id=user_id
        )
    produced["spec"] = spec_result

    if stop_after == "spec":
        return _result(project_id, chapter_id, produced, blocked)

    draft_result = await _latest_open_draft(session, project_id, chapter_id)
    if not draft_result:
        draft_result = await delta.extract_draft(
            session,
            project_id,
            chapter_id=chapter_id,
            spec=spec_result,
            user_id=user_id,
            idempotency_key=idempotency_key,
        )
    produced["draft"] = draft_result["draft"]
    produced["validation"] = draft_result["validation"]

    if stop_after == "draft":
        return _result(project_id, chapter_id, produced, blocked)

    # 校验没过就不渲染：先修草案，别把错误写进正文。
    if draft_result["validation"]["blocking_issue_ids"]:
        blocked = {
            "stage": "draft",
            "blocking_issue_ids": draft_result["validation"]["blocking_issue_ids"],
            "issues": [
                issue
                for issue in draft_result["validation"]["issues"]
                if issue["severity"] == "blocking"
            ],
        }
        return _result(project_id, chapter_id, produced, blocked)

    text_value = await render.current_text(session, project_id, chapter_id)
    if not text_value:
        rendered = await render.render_chapter(
            session,
            project_id,
            chapter_id=chapter_id,
            spec=spec_result,
            draft=produced["draft"],
            user_id=user_id,
        )
        text_value = rendered["chapter_text"]
        produced["render"] = rendered
    else:
        produced["render"] = {
            "chapter_id": chapter_id,
            "chapter_text": text_value,
            "reused": True,
        }

    return _result(project_id, chapter_id, produced, blocked)


async def _latest_open_draft(
    session: AsyncSession, project_id: str, chapter_id: str
) -> dict[str, Any] | None:
    """可复用的草案：draft / approved 都不该被重新提取覆盖。

    已提交的草案要跳过，否则「重新提取」会悄悄把上一版的事实再提一遍。
    """
    row = await fetch_one(
        session,
        """
        SELECT id FROM delta_drafts
        WHERE project_id = :pid AND chapter_id = :cid
          AND status IN ('draft', 'approved')
        ORDER BY created_at DESC LIMIT 1
        """,
        pid=project_id,
        cid=chapter_id,
    )
    if not row:
        return None
    draft_view = await delta.get_draft(session, project_id, str(row["id"]))
    run_row = await fetch_one(
        session,
        """
        SELECT * FROM delta_drafts WHERE id = :did
        """,
        did=str(row["id"]),
    )
    validation_result = None
    if run_row and run_row.get("validation_run_id"):
        validation_result = await validation.get_validation(
            session, project_id, str(run_row["validation_run_id"])
        )
    if validation_result is None:
        validation_result = {
            "id": None,
            "overall_status": "unknown",
            "blocking_issue_ids": [],
            "issues": [],
            "commit_eligible": False,
        }
    return {"draft": draft_view, "validation": validation_result}


async def approve_and_commit(
    session: AsyncSession,
    project_id: str,
    *,
    draft_id: str,
    user_id: str,
    idempotency_key: str | None = None,
    persist_render: bool = True,
) -> dict[str, Any]:
    """作者批准草案 → 持久化正文 → 提交 Canon。

    顺序刻意是「先落正文，再提交事实」：正文落库失败时状态还没变，作者可以重试；
    反过来的话，事实已提交但正文缺失，下一章会读到「发生过但没人看见」的状态。
    """
    draft_view = await delta.get_draft(session, project_id, draft_id)
    if not draft_view["items"]:
        raise HardValidationFailed(
            "草案没有可提交的明细；请回上一步重新提取或手工补充",
            details={"draft_id": draft_id},
        )
    if draft_view["status"] == "draft":
        await delta.approve_draft(session, project_id, draft_id)

    chapter_id = str(draft_view["chapter_id"])
    spec_result = await spec.get_spec(session, project_id, chapter_id)
    if not spec_result:
        raise Conflict("章节没有 Chapter Spec，不能提交", details={"chapter_id": chapter_id})

    text_value = await render.current_text(session, project_id, chapter_id)
    if not text_value:
        rendered = await render.render_chapter(
            session,
            project_id,
            chapter_id=chapter_id,
            spec=spec_result,
            draft=draft_view,
            user_id=user_id,
        )
        text_value = rendered["chapter_text"]

    state_version = int(
        (
            await fetch_one(session, "SELECT state_version FROM projects WHERE id = :pid", pid=project_id)
            or {}
        ).get("state_version")
        or 0
    )
    version_row = None
    if persist_render:
        version_row = await render.persist_version(
            session,
            project_id,
            chapter_id=chapter_id,
            text_value=text_value,
            state_version=state_version,
            spec=spec_result,
            user_id=user_id,
        )
        await session.commit()

    committed = await delta.commit_draft(
        session,
        project_id,
        draft_id,
        user_id=user_id,
        idempotency_key=idempotency_key,
    )

    # 提交是新的权威事实：把依赖它的下游标 stale，并把未知项重新派生。
    from app.services.arch_v2 import provenance, unknown

    try:
        await provenance.mark_downstream_stale(
            session,
            project_id,
            source_object_type="canon_event",
            source_object_id=None,
            source_version=int(committed.get("state_version") or 0),
            reason="Canon 已提交，相关细纲需要复核",
        )
        await unknown.refresh(session, project_id)
    except Exception:
        logger.warning("提交后派生索引刷新失败", exc_info=True)

    return {
        **committed,
        "chapter_version": version_row,
        "chapter_text": text_value,
    }


def _result(
    project_id: str,
    chapter_id: str,
    produced: dict[str, Any],
    blocked: dict[str, Any] | None,
) -> dict[str, Any]:
    return {
        "project_id": project_id,
        "chapter_id": chapter_id,
        "produced": produced,
        "blocked": blocked,
        "ok": blocked is None,
    }


async def pending_chapters(session: AsyncSession, project_id: str) -> list[dict[str, Any]]:
    """需要作者处理的章节：有 blocking 的排在前面，其次是没有 Spec 的。"""
    rows = await fetch_all(
        session,
        """
        SELECT c.id, c.chapter_no, c.title, c.status,
               s.id AS spec_id, s.status AS spec_status,
               d.id AS draft_id, d.status AS draft_status,
               v.overall_status AS validation_status
        FROM chapters c
        LEFT JOIN LATERAL (
            SELECT id, status FROM chapter_specs
            WHERE project_id = c.project_id AND chapter_id = c.id
            ORDER BY version DESC LIMIT 1
        ) s ON TRUE
        LEFT JOIN LATERAL (
            SELECT id, status, validation_run_id FROM delta_drafts
            WHERE project_id = c.project_id AND chapter_id = c.id
            ORDER BY created_at DESC LIMIT 1
        ) d ON TRUE
        LEFT JOIN validation_runs v ON v.id = d.validation_run_id
        WHERE c.project_id = :pid
        ORDER BY
            CASE WHEN v.overall_status = 'blocked' THEN 0
                 WHEN s.id IS NULL THEN 1
                 ELSE 2 END,
            c.chapter_no
        LIMIT 50
        """,
        pid=project_id,
    )
    return [
        {
            "chapter_id": str(row["id"]),
            "chapter_no": int(row["chapter_no"]),
            "title": row.get("title"),
            "chapter_status": row["status"],
            "spec_status": row.get("spec_status"),
            "draft_id": str(row["draft_id"]) if row.get("draft_id") else None,
            "draft_status": row.get("draft_status"),
            "validation_status": row.get("validation_status"),
        }
        for row in rows
    ]
