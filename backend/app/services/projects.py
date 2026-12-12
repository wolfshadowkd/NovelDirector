from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import Conflict, Forbidden, HardValidationFailed, NotFound
from app.db.session import fetch_all, fetch_one
from app.schemas.contracts import ProjectCreate
from app.services import contract as contract_service
from app.services import length
from app.services import runtime as runtime_service
from app.services.common import ambient_transaction, json_dumps, transaction

logger = logging.getLogger("noveldirector.projects")

#: 开书向导的步数。设计文档 §4.1 原本是六步，其中第一步「解析创意」已取消：
#: 现为六步：
#: 小说设定 → 定内核 → 建圣经 → 初始状态 → 定契约 → 规划与建书。
#: 书架上的「立项中 · 第 N 步」按这个数字算进度，所以它只能有一个定义处。
WIZARD_STEPS = 6


def _insert(session: AsyncSession, sql: str, **params: Any):
    return session.execute(text(sql), params)


async def _returning_id(session: AsyncSession, sql: str, **params: Any) -> str:
    result = await session.execute(text(sql), params)
    row = result.mappings().one()
    return str(row["id"])


# ---- bookshelf (PRD v1.3 §15.4) -------------------------------------------

#: 平台默认创作配置联动映射（体量、建议字数、视角模式、开局偏好）
PLATFORM_CREATION_DEFAULTS: dict[str, dict[str, Any]] = {
    "fanqie": {
        "story_scale": "long",
        "word_count_target": 500_000,
        "chapter_word_target": 2500,
        "pov_mode": "third_limited",
        "opening_style": "auto",
    },
    "qidian": {
        "story_scale": "long",
        "word_count_target": 800_000,
        "chapter_word_target": 2800,
        "pov_mode": "third_limited",
        "opening_style": "auto",
    },
    "faloo": {
        "story_scale": "long",
        "word_count_target": 600_000,
        "chapter_word_target": 2000,
        "pov_mode": "third_limited",
        "opening_style": "in_medias_res",
    },
    "jjwxc": {
        "story_scale": "medium",
        "word_count_target": 300_000,
        "chapter_word_target": 3000,
        "pov_mode": "third_limited",
        "opening_style": "auto",
    },
    "zhihu": {
        "story_scale": "short",
        "word_count_target": 30_000,
        "chapter_word_target": 4000,
        "pov_mode": "first_person",
        "opening_style": "in_medias_res",
    },
}

DEFAULT_CREATION_CONFIG: dict[str, Any] = {
    "story_scale": "long",
    "word_count_target": 800_000,
    "chapter_word_target": 2500,
    "pov_mode": "third_limited",
    "opening_style": "auto",
}


def get_platform_creation_defaults(platform_id: str | None) -> dict[str, Any]:
    """根据首发平台返回默认的创作配置（用户可在立项页手动覆盖）。"""
    if not platform_id:
        return dict(DEFAULT_CREATION_CONFIG)
    return dict(PLATFORM_CREATION_DEFAULTS.get(platform_id, DEFAULT_CREATION_CONFIG))


#: Legal `projects.status` transitions. `archived` is only reachable through
#: archive/restore so an archived book can never be edited by a stale tab.
STATUS_TRANSITIONS: dict[str, set[str]] = {
    "planning": {"archived"},
    "serializing": {"paused", "finished", "archived"},
    "paused": {"serializing", "finished", "archived"},
    "finished": {"serializing", "archived"},
    "archived": set(),
}

STATUS_LABEL = {
    "planning": "立项中",
    "serializing": "连载中",
    "paused": "已暂停",
    "finished": "已完结",
    "archived": "已归档",
}

#: Shelf sorts are a whitelist so `sort` can never reach SQL as a fragment.
SHELF_SORTS = {
    "updated": "p.updated_at DESC, p.created_at DESC",
    "created": "p.created_at DESC",
    "words": "word_count DESC, p.updated_at DESC",
}

#: The "current chapter" is the first chapter that is not finalized/published
#: (that is where the author continues writing); when every chapter is done we
#: fall back to the last chapter so the shelf still shows a position.
_SHELF_SELECT = """
    SELECT
        p.id, p.title, p.seed_idea, p.genre_primary, g.name AS genre_name,
        p.genre_tags, p.genre_plugin, p.platform_id, pf.name AS platform_name,
        p.status, p.state_version, p.current_branch, p.current_loop,
        p.current_plan_version_id, p.setup_state, p.selling_points,
        p.pov_mode, p.story_scale, p.word_count_target, p.chapter_word_target, p.opening_style,
        p.created_at, p.updated_at, p.archived_at,
        COALESCE(cur.chapter_no, last_chapter.chapter_no) AS current_chapter_no,
        COALESCE(cur.title, last_chapter.title) AS current_chapter_title,
        COALESCE(cur.status, last_chapter.status) AS current_chapter_status,
        COALESCE(last_chapter.chapter_no, 0) AS last_chapter_no,
        (SELECT count(*) FROM chapters c WHERE c.project_id = p.id) AS chapter_count,
        COALESCE(
            (SELECT SUM(c.word_count) FROM chapters c WHERE c.project_id = p.id), 0
        ) AS word_count,
        (SELECT count(*) FROM foreshadows f
          WHERE f.project_id = p.id
            AND f.state IN ('planted', 'reinforced', 'misdirected')
            AND COALESCE(f.reveal_plan_chapter, 2147483647)
                < COALESCE(last_chapter.chapter_no, 1)
        ) AS overdue_foreshadows
    FROM projects p
    LEFT JOIN genres g ON g.code = p.genre_primary
    LEFT JOIN platform_profiles pf ON pf.id = p.platform_id
    LEFT JOIN LATERAL (
        SELECT c.chapter_no, c.title, c.status
        FROM chapters c
        WHERE c.project_id = p.id AND c.status NOT IN ('finalized', 'published')
        ORDER BY c.chapter_no ASC
        LIMIT 1
    ) cur ON TRUE
    LEFT JOIN LATERAL (
        SELECT c.chapter_no, c.title, c.status
        FROM chapters c
        WHERE c.project_id = p.id
        ORDER BY c.chapter_no DESC
        LIMIT 1
    ) last_chapter ON TRUE
"""


def _decorate(row: dict[str, Any]) -> dict[str, Any]:
    """Adds the fields the shelf renders but does not store."""
    setup = row.get("setup_state") or {}
    if isinstance(setup, str):
        setup = {}
    selling = row.get("selling_points") or {}
    if not isinstance(selling, dict):
        selling = {}
    points = selling.get("points") or []
    one_liner = selling.get("one_liner") or (points[0] if points else None)

    row["status_label"] = STATUS_LABEL.get(str(row.get("status")), str(row.get("status")))
    row["setup_step"] = int(setup.get("step") or 0)
    row["setup_total_steps"] = int(setup.get("total_steps") or WIZARD_STEPS)
    row["setup_drafts"] = setup.get("drafts") or {}
    row["one_liner"] = one_liner or row.get("seed_idea") or ""
    row["word_count"] = int(row.get("word_count") or 0)
    row["overdue_foreshadows"] = int(row.get("overdue_foreshadows") or 0)
    row["pov_mode"] = str(row.get("pov_mode") or "third_limited")
    row["story_scale"] = str(row.get("story_scale") or "long")
    row["word_count_target"] = int(row.get("word_count_target") or 800000)
    row["chapter_word_target"] = int(row.get("chapter_word_target") or 2500)
    row["opening_style"] = str(row.get("opening_style") or "auto")
    return row


async def list_shelf(
    session: AsyncSession,
    user_id: str,
    *,
    status: str | None = None,
    genre: str | None = None,
    q: str | None = None,
    sort: str = "updated",
    include_archived: bool = False,
) -> list[dict[str, Any]]:
    """Bookshelf listing: filters, sort and the derived card fields (§15.4)."""
    if status and status not in STATUS_LABEL:
        raise HardValidationFailed("unknown project status", details={"status": status})
    order = SHELF_SORTS.get(sort)
    if not order:
        raise HardValidationFailed("unknown sort key", details={"sort": sort})

    where = ["p.user_id = :uid"]
    params: dict[str, Any] = {"uid": user_id}

    if status:
        where.append("p.status = CAST(:status AS project_status)")
        params["status"] = status
        # Asking for archived explicitly must show archived rows.
        if status != "archived":
            where.append("p.archived_at IS NULL")
    elif not include_archived:
        where.append("p.archived_at IS NULL")

    if genre:
        where.append("p.genre_primary = :genre")
        params["genre"] = genre
    if q:
        where.append("p.title ILIKE '%' || :q || '%'")
        params["q"] = q

    rows = await fetch_all(
        session,
        _SHELF_SELECT + " WHERE " + " AND ".join(where) + " ORDER BY " + order,
        **params,
    )
    return [_decorate(dict(row)) for row in rows]


async def get_shelf_row(
    session: AsyncSession, project_id: str, user_id: str
) -> dict[str, Any]:
    """One shelf card, including archived books (the shelf must show them)."""
    row = await fetch_one(
        session,
        _SHELF_SELECT + " WHERE p.id = :pid AND p.user_id = :uid",
        pid=project_id,
        uid=user_id,
    )
    if not row:
        raise NotFound("project not found", details={"project_id": project_id})
    return _decorate(dict(row))


async def _current_chapter(
    session: AsyncSession, project_id: str
) -> dict[str, Any] | None:
    return await fetch_one(
        session,
        """
        SELECT c.id, c.chapter_no, c.title, c.status
        FROM chapters c
        WHERE c.project_id = :pid
        ORDER BY (c.status IN ('finalized', 'published')) ASC, c.chapter_no ASC
        LIMIT 1
        """,
        pid=project_id,
    )


async def _active_session(
    session: AsyncSession, project_id: str, chapter_id: str
) -> dict[str, Any] | None:
    return await fetch_one(
        session,
        """
        SELECT * FROM director_sessions
        WHERE project_id = :pid AND chapter_id = :cid AND status = 'active'
        ORDER BY started_at DESC
        LIMIT 1
        """,
        pid=project_id,
        cid=chapter_id,
    )


async def resume_target(
    session: AsyncSession, project_id: str, user_id: str
) -> dict[str, Any]:
    """Where "继续写作" should land for this book (§15.4 主操作).

    Planning books resume inside the wizard at the step they stopped on;
    everything else resumes in the workspace at the current chapter, with the
    unfinished Director session attached so the desk can restore it (§15.5).
    """
    project = await get_project(session, project_id, user_id)

    if project["status"] == "planning" and not project["current_plan_version_id"]:
        setup = project.get("setup_state") or {}
        return {
            "project_id": project_id,
            "kind": "wizard",
            "setup_step": int(setup.get("step") or 1),
            "setup_total_steps": int(setup.get("total_steps") or WIZARD_STEPS),
            "chapter_id": None,
            "chapter_no": None,
            "session_id": None,
        }

    chapter = await _current_chapter(session, project_id)
    session_row = (
        await _active_session(session, project_id, str(chapter["id"])) if chapter else None
    )
    return {
        "project_id": project_id,
        "kind": "workspace",
        "setup_step": None,
        "setup_total_steps": None,
        "chapter_id": str(chapter["id"]) if chapter else None,
        "chapter_no": int(chapter["chapter_no"]) if chapter else None,
        "session_id": str(session_row["id"]) if session_row else None,
    }


async def rename_project(
    session: AsyncSession, project_id: str, user_id: str, title: str
) -> dict[str, Any]:
    """Rename only. `projects.title` is the single field this touches."""
    cleaned = (title or "").strip()
    if not cleaned:
        raise HardValidationFailed("title must not be empty")
    if len(cleaned) > 200:
        raise HardValidationFailed("title is longer than 200 characters")

    async with transaction(session):
        result = await session.execute(
            text(
                """
                UPDATE projects SET title = :title, updated_at = now()
                WHERE id = :pid AND user_id = :uid AND archived_at IS NULL
                RETURNING id
                """
            ),
            {"title": cleaned, "pid": project_id, "uid": user_id},
        )
        if not result.first():
            raise NotFound("project not found", details={"project_id": project_id})
    return await get_shelf_row(session, project_id, user_id)


async def get_intent(session: AsyncSession, project_id: str) -> dict[str, Any]:
    """FR-DIR-13：全书作者意图 + 当前焦点（导演台常驻显示）。"""
    row = await fetch_one(
        session,
        "SELECT id, author_intent, current_focus FROM projects WHERE id = :pid",
        pid=project_id,
    )
    if not row:
        raise NotFound("project not found", details={"project_id": project_id})
    return {
        "project_id": str(row["id"]),
        "author_intent": row.get("author_intent") or "",
        "current_focus": row.get("current_focus") or "",
    }


async def update_intent(
    session: AsyncSession,
    project_id: str,
    user_id: str,
    author_intent: str | None,
    current_focus: str | None,
) -> dict[str, Any]:
    """保存即生效：只改 `projects` 两列，不触发圣经/规划升版（FR-DIR-13）。"""
    updates: dict[str, Any] = {}
    if author_intent is not None:
        updates["author_intent"] = author_intent.strip()[:2000]
    if current_focus is not None:
        updates["current_focus"] = current_focus.strip()[:500]
    if not updates:
        return await get_intent(session, project_id)

    assignments = ", ".join(f"{column} = :{column}" for column in updates)
    async with transaction(session):
        result = await session.execute(
            text(
                f"""
                UPDATE projects SET {assignments}, updated_at = now()
                WHERE id = :pid AND user_id = :uid AND archived_at IS NULL
                RETURNING id
                """
            ),
            {**updates, "pid": project_id, "uid": user_id},
        )
        if not result.first():
            raise NotFound("project not found", details={"project_id": project_id})
    return await get_intent(session, project_id)


async def set_project_status(
    session: AsyncSession, project_id: str, user_id: str, target: str
) -> dict[str, Any]:
    """Pause / resume / finish / archive with an explicit transition matrix."""
    if target not in STATUS_LABEL:
        raise HardValidationFailed("unknown project status", details={"status": target})

    async with transaction(session):
        current = await fetch_one(
            session,
            "SELECT id, status FROM projects WHERE id = :pid AND user_id = :uid "
            "AND archived_at IS NULL",
            pid=project_id,
            uid=user_id,
        )
        if not current:
            raise NotFound("project not found", details={"project_id": project_id})

        source = str(current["status"])
        if source == target:
            return await get_shelf_row(session, project_id, user_id)
        if target not in STATUS_TRANSITIONS.get(source, set()):
            raise Conflict(
                f"cannot move project from {source} to {target}",
                details={"from": source, "to": target},
            )

        await session.execute(
            text(
                """
                UPDATE projects
                SET status = CAST(:status AS project_status),
                    archived_at = CASE WHEN :archive THEN now() ELSE archived_at END,
                    updated_at = now()
                WHERE id = :pid
                """
            ),
            {
                "status": target,
                "archive": target == "archived",
                "pid": project_id,
            },
        )
    return await get_shelf_row(session, project_id, user_id)


async def restore_project(
    session: AsyncSession, project_id: str, user_id: str
) -> dict[str, Any]:
    """Un-archive. A book with a plan returns to 连载中, a draft returns to 立项中."""
    async with transaction(session):
        row = await fetch_one(
            session,
            "SELECT id, current_plan_version_id FROM projects "
            "WHERE id = :pid AND user_id = :uid AND archived_at IS NOT NULL",
            pid=project_id,
            uid=user_id,
        )
        if not row:
            raise NotFound("archived project not found", details={"project_id": project_id})

        target = "serializing" if row.get("current_plan_version_id") else "planning"
        await session.execute(
            text(
                """
                UPDATE projects
                SET status = CAST(:status AS project_status),
                    archived_at = NULL,
                    updated_at = now()
                WHERE id = :pid
                """
            ),
            {"status": target, "pid": project_id},
        )
    return await get_shelf_row(session, project_id, user_id)


#: 彻底删除前统计一下要连带删掉什么，界面据此说清代价。
_PURGE_COUNTS = """
    SELECT
      (SELECT count(*) FROM chapters        WHERE project_id = :pid) AS chapters,
      (SELECT count(*) FROM scenes          WHERE project_id = :pid) AS scenes,
      (SELECT count(*) FROM beats           WHERE project_id = :pid) AS beats,
      (SELECT count(*) FROM chapter_versions WHERE project_id = :pid) AS versions,
      (SELECT count(*) FROM state_deltas    WHERE project_id = :pid) AS deltas,
      (SELECT count(*) FROM state_snapshots WHERE project_id = :pid) AS snapshots,
      (SELECT count(*) FROM characters      WHERE project_id = :pid) AS characters
"""


async def purge_project(
    session: AsyncSession,
    project_id: str,
    user_id: str,
    confirm_title: str,
) -> dict[str, Any]:
    """彻底删除一本**已归档**的小说，连同它的全部状态与正文版本。

    三道闸门，缺一不可：

    1. **必须是已归档**。`archived_at IS NOT NULL` 才算——「先归档再删除」是产品
       刻意留下的缓冲：归档可逆，删除不可逆，中间必须有一次人为停顿。
    2. **标题必须原样回填**。不可撤销的操作不该靠一个布尔值放行，作者得把书名
       打一遍，界面才有资格点亮按钮。
    3. **append-only 逃生阀只在本事务内打开**。`set_config(..., true)` 是
       transaction-local，COMMIT/ROLLBACK 后自动失效；见 `purge_guard_0011.sql`。

    删除本身靠外键 `ON DELETE CASCADE` 完成：chapters / scenes / beats /
    chapter_versions / state_deltas / delta_items / characters / plan_versions /
    render_jobs 等全部随 project 行一起消失。`analytics_events` 与
    `usage_records` 是 `ON DELETE SET NULL`——成本和埋点记录保留，但不再指向
    任何一本书（这是 schema 既有的选择，不是这里加的）。

    刻意**不**写 analytics 事件：既然叫「彻底删除」，就不该留下能反查到这本书的
    记录；删了什么通过返回值和系统日志告知。
    """
    async with transaction(session):
        row = await fetch_one(
            session,
            "SELECT id, title, status, archived_at FROM projects "
            "WHERE id = :pid AND user_id = :uid",
            pid=project_id,
            uid=user_id,
        )
        if not row:
            raise NotFound("project not found", details={"project_id": project_id})
        if row.get("archived_at") is None or str(row["status"]) != "archived":
            raise Conflict(
                "only archived projects can be purged; archive it first",
                details={"project_id": project_id, "status": str(row["status"])},
            )

        expected = str(row["title"]).strip()
        if confirm_title.strip() != expected:
            raise HardValidationFailed(
                "confirm_title does not match the project title",
                details={"project_id": project_id, "expected_title": expected},
            )

        counts = await fetch_one(session, _PURGE_COUNTS, pid=project_id) or {}

        # transaction-local 的逃生阀：只放行这一次删除里的 append-only 写入。
        await session.execute(
            text("SELECT set_config('noveldirector.purge', 'on', true)")
        )
        await session.execute(
            text("DELETE FROM projects WHERE id = :pid AND user_id = :uid"),
            {"pid": project_id, "uid": user_id},
        )

    logger.warning(
        "project purged: id=%s title=%r counts=%s", project_id, expected, counts
    )
    return {
        "purged": True,
        "project_id": project_id,
        "title": expected,
        "deleted": {key: int(value or 0) for key, value in counts.items()},
    }


_PURGE_ALL_COUNTS = """
    SELECT
      (SELECT count(*) FROM chapters WHERE project_id IN (SELECT id FROM projects WHERE user_id = :uid AND status = 'archived' AND archived_at IS NOT NULL)) AS chapters,
      (SELECT count(*) FROM scenes WHERE project_id IN (SELECT id FROM projects WHERE user_id = :uid AND status = 'archived' AND archived_at IS NOT NULL)) AS scenes,
      (SELECT count(*) FROM beats WHERE project_id IN (SELECT id FROM projects WHERE user_id = :uid AND status = 'archived' AND archived_at IS NOT NULL)) AS beats,
      (SELECT count(*) FROM chapter_versions WHERE project_id IN (SELECT id FROM projects WHERE user_id = :uid AND status = 'archived' AND archived_at IS NOT NULL)) AS versions,
      (SELECT count(*) FROM state_deltas WHERE project_id IN (SELECT id FROM projects WHERE user_id = :uid AND status = 'archived' AND archived_at IS NOT NULL)) AS deltas,
      (SELECT count(*) FROM state_snapshots WHERE project_id IN (SELECT id FROM projects WHERE user_id = :uid AND status = 'archived' AND archived_at IS NOT NULL)) AS snapshots,
      (SELECT count(*) FROM characters WHERE project_id IN (SELECT id FROM projects WHERE user_id = :uid AND status = 'archived' AND archived_at IS NOT NULL)) AS characters
"""


async def purge_all_archived_projects(
    session: AsyncSession,
    user_id: str,
    confirm_text: str,
) -> dict[str, Any]:
    """彻底清除所有**已归档**的小说，必须精确输入「确认删除全部书籍」放行。"""
    expected = "确认删除全部书籍"
    if confirm_text.strip() != expected:
        raise HardValidationFailed(
            f"确认文字不匹配，必须输入「{expected}」",
            details={"expected": expected, "provided": confirm_text},
        )

    async with transaction(session):
        rows = await fetch_all(
            session,
            "SELECT id, title FROM projects WHERE user_id = :uid AND status = 'archived' AND archived_at IS NOT NULL",
            uid=user_id,
        )
        if not rows:
            return {
                "purged_count": 0,
                "titles": [],
                "deleted": {},
            }

        counts = await fetch_one(session, _PURGE_ALL_COUNTS, uid=user_id) or {}

        # 开启 transaction-local 的逃生阀
        await session.execute(
            text("SELECT set_config('noveldirector.purge', 'on', true)")
        )
        await session.execute(
            text("DELETE FROM projects WHERE user_id = :uid AND status = 'archived' AND archived_at IS NOT NULL"),
            {"uid": user_id},
        )

    titles = [str(r["title"]) for r in rows]
    logger.warning(
        "all archived projects purged for user=%s: count=%d titles=%r counts=%s",
        user_id,
        len(titles),
        titles,
        counts,
    )
    return {
        "purged_count": len(titles),
        "titles": titles,
        "deleted": {key: int(value or 0) for key, value in counts.items()},
    }


async def save_setup_state(
    session: AsyncSession,
    project_id: str,
    user_id: str,
    *,
    step: int | None = None,
    drafts: dict[str, Any] | None = None,
    total_steps: int | None = None,
    title: str | None = None,
) -> dict[str, Any]:
    """Persist wizard progress so the book can be resumed later (§15.3).

    `drafts` is merged key by key, not replaced: the wizard now autosaves single
    fields (书名、档位、一次生成结果), and a full-object write would let a slow
    request clobber a newer one. Merging means "I only touched `title`" is
    expressible, which is what makes field-level autosave safe.
    """
    meta: dict[str, Any] = {}
    if step is not None:
        if step < 1:
            raise HardValidationFailed("step must be >= 1")
        meta["step"] = step
    if total_steps is not None:
        meta["total_steps"] = total_steps

    clean_title = (title or "").strip() or None

    async with transaction(session):
        row = await fetch_one(
            session,
            "SELECT id, status FROM projects WHERE id = :pid AND user_id = :uid "
            "AND archived_at IS NULL",
            pid=project_id,
            uid=user_id,
        )
        if not row:
            raise NotFound("project not found", details={"project_id": project_id})
        if row["status"] != "planning":
            raise Conflict(
                "only a project in planning keeps wizard progress",
                details={"status": row["status"]},
            )

        if drafts is None:
            updated = await fetch_one(
                session,
                """
                UPDATE projects
                SET setup_state = COALESCE(setup_state, '{}'::jsonb) || CAST(:meta AS JSONB),
                    title = COALESCE(:title, title),
                    updated_at = now()
                WHERE id = :pid
                RETURNING setup_state
                """,
                meta=json_dumps(meta),
                title=clean_title,
                pid=project_id,
            )
        else:
            updated = await fetch_one(
                session,
                """
                UPDATE projects
                SET setup_state = jsonb_set(
                        COALESCE(setup_state, '{}'::jsonb) || CAST(:meta AS JSONB),
                        '{drafts}',
                        COALESCE(setup_state->'drafts', '{}'::jsonb)
                            || CAST(:drafts AS JSONB),
                        true
                    ),
                    title = COALESCE(:title, title),
                    updated_at = now()
                WHERE id = :pid
                RETURNING setup_state
                """,
                meta=json_dumps(meta),
                drafts=json_dumps(drafts),
                title=clean_title,
                pid=project_id,
            )
    return {"project_id": project_id, "setup_state": updated["setup_state"]}


async def create_draft(
    session: AsyncSession,
    user_id: str,
    *,
    draft_id: str | None = None,
    title: str | None = None,
    seed_idea: str,
    genre_primary: str | None = None,
    platform_id: str | None = None,
    step: int = 1,
    drafts: dict[str, Any] | None = None,
    pov_mode: str | None = None,
    story_scale: str | None = None,
    chapter_word_target: int | None = None,
    word_count_target: int | None = None,
    opening_style: str | None = None,
) -> dict[str, Any]:
    """Create the `planning` row the wizard writes drafts into (§15.3).

    The row is what makes "立项中 · 第 N 步" visible on the shelf; without it
    `projects.setup_state` would never have a home.

    `draft_id` is supplied by the client so the call is idempotent: a retry, a
    double click, or React StrictMode mounting the effect twice all land on the
    same row instead of leaving two half-empty books on the shelf.
    """
    seed = (seed_idea or "").strip()
    if not seed:
        raise HardValidationFailed("seed_idea must not be empty")

    defaults = get_platform_creation_defaults(platform_id)
    resolved_pov = pov_mode or defaults["pov_mode"]
    resolved_scale = story_scale or defaults["story_scale"]
    resolved_ch_target = chapter_word_target if chapter_word_target is not None else defaults["chapter_word_target"]
    resolved_wc_target = word_count_target if word_count_target is not None else defaults["word_count_target"]
    resolved_op_style = opening_style or defaults["opening_style"]

    setup = {"step": step, "total_steps": WIZARD_STEPS, "drafts": drafts or {}}
    derived_title = (title or "").strip() or seed[:20]

    async with transaction(session):
        if draft_id:
            row = await fetch_one(
                session,
                """
                INSERT INTO projects
                    (id, user_id, title, seed_idea, genre_primary, platform_id, status,
                     state_version, current_branch, current_loop, setup_state,
                     pov_mode, story_scale, chapter_word_target, word_count_target, opening_style)
                VALUES
                    (CAST(:draft_id AS UUID), :uid, :title, :seed, :genre, :platform,
                     'planning', 0, 1, 1, CAST(:setup AS JSONB),
                     :pov, :scale, :ch_target, :wc_target, :op_style)
                ON CONFLICT (id) DO NOTHING
                RETURNING id
                """,
                draft_id=draft_id,
                uid=user_id,
                title=derived_title,
                seed=seed,
                genre=genre_primary or None,
                platform=platform_id or None,
                setup=json_dumps(setup),
                pov=resolved_pov,
                scale=resolved_scale,
                ch_target=resolved_ch_target,
                wc_target=resolved_wc_target,
                op_style=resolved_op_style,
            )
            if not row:
                existing = await fetch_one(
                    session,
                    "SELECT id, user_id, status FROM projects WHERE id = CAST(:draft_id AS UUID)",
                    draft_id=draft_id,
                )
                # 别人的 id 与「已经建完的书」都不该被复用；两种情况都只回
                # 一句冲突，不透露这一行到底属于谁。
                if (
                    not existing
                    or str(existing["user_id"]) != user_id
                    or existing["status"] != "planning"
                ):
                    raise Conflict(
                        "draft id is not reusable",
                        details={"draft_id": draft_id},
                    )
                await session.execute(
                    text(
                        """
                        UPDATE projects
                        SET title = COALESCE(:title, title),
                            seed_idea = :seed,
                            genre_primary = COALESCE(:genre, genre_primary),
                            platform_id = COALESCE(:platform, platform_id),
                            pov_mode = :pov,
                            story_scale = :scale,
                            chapter_word_target = :ch_target,
                            word_count_target = :wc_target,
                            opening_style = :op_style,
                            updated_at = now()
                        WHERE id = CAST(:draft_id AS UUID) AND user_id = :uid AND status = 'planning'
                        """
                    ),
                    {
                        "draft_id": draft_id,
                        "uid": user_id,
                        "title": derived_title,
                        "seed": seed,
                        "genre": genre_primary or None,
                        "platform": platform_id or None,
                        "pov": resolved_pov,
                        "scale": resolved_scale,
                        "ch_target": resolved_ch_target,
                        "wc_target": resolved_wc_target,
                        "op_style": resolved_op_style,
                    },
                )
                return await get_shelf_row(session, str(existing["id"]), user_id)
        else:
            row = await fetch_one(
                session,
                """
                INSERT INTO projects
                    (user_id, title, seed_idea, genre_primary, platform_id, status,
                     state_version, current_branch, current_loop, setup_state,
                     pov_mode, story_scale, chapter_word_target, word_count_target, opening_style)
                VALUES
                    (:uid, :title, :seed, :genre, :platform, 'planning', 0, 1, 1,
                     CAST(:setup AS JSONB),
                     :pov, :scale, :ch_target, :wc_target, :op_style)
                RETURNING id
                """,
                uid=user_id,
                title=derived_title,
                seed=seed,
                genre=genre_primary or None,
                platform=platform_id or None,
                setup=json_dumps(setup),
                pov=resolved_pov,
                scale=resolved_scale,
                ch_target=resolved_ch_target,
                wc_target=resolved_wc_target,
                op_style=resolved_op_style,
            )
        project_id = str(row["id"])
    return await get_shelf_row(session, project_id, user_id)


async def discard_draft(session: AsyncSession, project_id: str, user_id: str) -> None:
    """Archive a draft that was superseded by a freshly completed project."""
    async with transaction(session):
        await session.execute(
            text(
                """
                UPDATE projects
                SET status = 'archived', archived_at = now(), updated_at = now()
                WHERE id = :pid AND user_id = :uid AND status = 'planning'
                """
            ),
            {"pid": project_id, "uid": user_id},
        )


async def validate_taxonomy(session: AsyncSession, payload: ProjectCreate) -> dict[str, Any]:
    """Validate genre/platform and return the genre row (for plugin_key)."""
    genre: dict[str, Any] = {}
    if payload.genre_primary:
        row = await fetch_one(
            session,
            "SELECT code, name, plugin_key FROM genres WHERE code = :code",
            code=payload.genre_primary,
        )
        if not row:
            raise HardValidationFailed("unknown genre_primary", details={"genre": payload.genre_primary})
        genre = row
    if payload.platform_id:
        row = await fetch_one(
            session,
            "SELECT id FROM platform_profiles WHERE id = :id",
            id=payload.platform_id,
        )
        if not row:
            raise HardValidationFailed(
                "unknown platform_id", details={"platform": payload.platform_id}
            )
    return genre


async def list_projects(session: AsyncSession, user_id: str) -> list[dict[str, Any]]:
    """Legacy listing kept for callers that only need the raw rows.

    The bookshelf uses `list_shelf`, which adds the derived card fields.
    """
    return await fetch_all(
        session,
        """
        SELECT id, title, seed_idea, genre_primary, platform_id, tone, status,
               state_version, current_branch, current_loop, total_words,
               current_plan_version_id, setup_state, created_at, updated_at
        FROM projects
        WHERE user_id = :uid AND archived_at IS NULL
        ORDER BY created_at DESC
        """,
        uid=user_id,
    )


async def get_project(
    session: AsyncSession, project_id: str, user_id: str | None = None
) -> dict[str, Any]:
    """取项目并校验归属。

    v4.0：区分 404 与 403。旧实现把"存在但不属于你"也报成 404，前端于是当成
    可重试错误连点 6 次（日志里 `finalize-atomic` 8ms 返回 404、零次 LLM 调用，
    就是这么来的）。归属问题重试一百次也不会好，必须让前端认出来。
    """
    sql = """
        SELECT p.*, u.nickname AS owner_nickname
        FROM projects p JOIN users u ON u.id = p.user_id
        WHERE p.id = :pid AND p.archived_at IS NULL
    """
    params: dict[str, Any] = {"pid": project_id}
    row = await fetch_one(session, sql, **params)
    if not row:
        raise NotFound("project not found", details={"project_id": project_id})

    owner_id = row.get("user_id")
    if user_id and str(owner_id) != str(user_id):
        # 脱敏后记日志：能对上人就行，不要把完整 UUID 写进日志
        logger.warning(
            "project ownership mismatch: project=%s owner=%s… current=%s…",
            project_id,
            str(owner_id)[:6],
            str(user_id)[:6],
        )
        raise Forbidden(
            "project belongs to another user",
            details={
                "project_id": project_id,
                "reason": "ownership_mismatch",
                "retryable": False,
            },
        )
    return row


async def get_bible(session: AsyncSession, project_id: str) -> dict[str, Any]:
    """Bible 详情：v3 聚合投影 + 运行时人物/关系 + 版本历史。

    返回形状保持向后兼容：`bible` 是旧形状的 Bible 文档，`characters` /
    `relationships` 仍是**运行时**表的行（正文里的状态），两者不是一回事。
    """
    from app.services import bible_store

    runtime = await fetch_one(
        session,
        "SELECT plugin_state, loop_policy, hidden_truth, updated_at FROM world_runtime_state "
        "WHERE project_id = :pid",
        pid=project_id,
    )
    aggregate = await bible_store.current_bible(session, project_id)
    document = (
        aggregate.to_legacy_dict()
        if aggregate is not None
        else await bible_store.load_document(session, project_id)
    )
    if aggregate is None and not document:
        raise NotFound("world bible not found", details={"project_id": project_id})

    bible: dict[str, Any] = dict(document)
    if aggregate is not None:
        bible.update(
            {
                "id": aggregate.id,
                "project_id": aggregate.project_id,
                "current_version": aggregate.version,
                "lifecycle_status": aggregate.lifecycle_status,
                "spec_version": aggregate.spec_version,
                "module_status": aggregate.module_status,
                "open_decisions": [
                    d.model_dump(mode="json") for d in aggregate.open_decisions
                ],
                "confirmed_at": aggregate.confirmed_at,
            }
        )
    bible["plugin_state"] = (runtime or {}).get("plugin_state") or {}
    bible["loop_policy"] = (runtime or {}).get("loop_policy")
    bible["hidden_truth"] = bible.get("hidden_truth") or (runtime or {}).get("hidden_truth")
    # 老前端读 `rules` / `power_system` / `geography` / `factions` 这几个键。
    bible.setdefault("rules", document.get("world", {}).get("world_rules") or [])
    bible.setdefault("geography", document.get("locations") or [])
    bible.setdefault("factions", document.get("factions") or [])
    if not bible.get("power_system"):
        systems = document.get("power_systems") or []
        bible["power_system"] = {"systems": systems} if systems else {}

    versions = await fetch_all(
        session,
        """
        SELECT id, version, lifecycle_status AS status, change_reason, created_at
        FROM bibles WHERE project_id = :pid ORDER BY version DESC
        """,
        pid=project_id,
    )
    characters = await fetch_all(
        session,
        """
        SELECT id, name, role, core_desire, core_fear, flaw, traits, speech_style,
               status, current_goal, emotion, power_state
        FROM characters WHERE project_id = :pid ORDER BY created_at
        """,
        pid=project_id,
    )
    relationships = await fetch_all(
        session,
        """
        SELECT id, from_character, to_character, relation_type, affinity, trust,
               stance, secrets, note
        FROM character_relationships WHERE project_id = :pid ORDER BY from_character, to_character
        """,
        pid=project_id,
    )
    threads = await fetch_all(
        session,
        "SELECT * FROM plot_threads WHERE project_id = :pid ORDER BY created_at",
        pid=project_id,
    )
    foreshadows = await fetch_all(
        session,
        "SELECT * FROM foreshadows WHERE project_id = :pid ORDER BY created_at",
        pid=project_id,
    )
    truth = await fetch_all(
        session,
        "SELECT * FROM truth_fragments WHERE project_id = :pid ORDER BY seq",
        pid=project_id,
    )
    return {
        "bible": bible,
        "versions": versions,
        "characters": characters,
        "relationships": relationships,
        "threads": threads,
        "foreshadows": foreshadows,
        "truth_fragments": truth,
    }


async def get_plan(session: AsyncSession, project_id: str) -> dict[str, Any]:
    plan = await fetch_one(
        session,
        """
        SELECT id, version, kind, plan_snapshot, note, is_current, created_at
        FROM plan_versions WHERE project_id = :pid AND is_current
        """,
        pid=project_id,
    )
    if not plan:
        raise NotFound("current plan version not found", details={"project_id": project_id})
    goals = await fetch_all(
        session,
        """
        SELECT id, parent_id, level, ref_no, title, status, progress,
               structural_completion, promised_payoff, hook_type,
               start_chapter, end_chapter, completion_detail
        FROM goals WHERE project_id = :pid ORDER BY level, ref_no
        """,
        pid=project_id,
    )
    chapters = await fetch_all(
        session,
        """
        SELECT id, chapter_no, title, status, goal_id, pov_character,
               word_count, state_version_before, state_version_after, recap
        FROM chapters WHERE project_id = :pid ORDER BY chapter_no
        """,
        pid=project_id,
    )
    scenes = await fetch_all(
        session,
        """
        SELECT id, chapter_id, seq, goal_id, pov_character, location_name,
               goal_text, conflict, outcome, summary
        FROM scenes WHERE project_id = :pid ORDER BY chapter_id, seq
        """,
        pid=project_id,
    )
    beats = await fetch_all(
        session,
        """
        SELECT id, chapter_id, scene_id, seq, beat_type, delta_summary
        FROM beats WHERE project_id = :pid ORDER BY scene_id, seq
        """,
        pid=project_id,
    )
    return {
        "plan_version": plan,
        "goals": goals,
        "chapters": chapters,
        "scenes": scenes,
        "beats": beats,
    }


async def list_chapters(session: AsyncSession, project_id: str) -> list[dict[str, Any]]:
    """章节列表 + 所属目标（目标树左栏的数据源）。

    早先只查 `chapters`，`must_happen` / `structural_completion` / `goal_title`
    全都不在返回里，前端拿到 null 就显示成「结构完成度 0% · 关键事件 0/0」——
    而渲染闸门读的是 `goals`，同一章在闸门里其实是 45% / 1-2（2026-10-31）。
    """
    return await fetch_all(
        session,
        """
        SELECT c.id, c.chapter_no, c.title, c.status, c.goal_id, c.pov_character,
               c.word_count, c.length_preset,
               c.state_version_before, c.state_version_after,
               c.goal_reached_at, c.recap,
               g.title AS goal_title, g.description AS goal_description,
               g.must_happen, g.structural_completion, g.completion_detail,
               g.hook_type, g.promised_payoff, g.status AS goal_status,
               (SELECT count(*) FROM chapter_versions v
                 WHERE v.chapter_id = c.id AND v.is_current) AS current_versions,
               (SELECT max(v.version) FROM chapter_versions v
                 WHERE v.chapter_id = c.id) AS latest_version
        FROM chapters c LEFT JOIN goals g ON g.id = c.goal_id
        WHERE c.project_id = :pid ORDER BY c.chapter_no
        """,
        pid=project_id,
    )


async def _write_bootstrap_bible(
    session: AsyncSession,
    project_id: str,
    world: dict[str, Any],
    user_id: str | None,
) -> None:
    """把演示项目的世界设定写进 v3 实体表（旧形状 -> 实体，走 store 的映射表）。

    这份文档要**过得了自己的完整性闸门**（`quality/bible_gate`）：演示项目
    建完就能直接生成初始状态、开第 1 章，不该因为"地点只有两个"卡在门口。
    所以下面的内容按闸门的硬性要求补齐：力量体系带边界、地点 ≥3 且各有
    战略价值、主要人物有性别/年龄/外貌、谜题写清要藏什么、核心道具写外观。
    """
    from app.services import bible_store

    await bible_store.write_legacy_document(
        session,
        project_id,
        {
            "world": {
                "background": "常被海雾覆盖的港口城市雾港，钟声每十三声重置一次时间。",
                "name": "雾港",
                "world_type": "fictional",
                "core_premise": "每十三声钟响，雾港回到同一天的午夜；只有极少数人记得上一次。",
                "era": "近现代，电气化初期",
                "world_rules": [
                    {
                        "rule_id": rule["id"],
                        "name": rule["name"],
                        "description": rule["content"],
                        "scope": "universal",
                    }
                    for rule in world["rules"]
                ],
            },
            "power_systems": [
                {
                    "system_id": "sys_echo",
                    "name": world["power_system"]["name"],
                    "category": "special_ability",
                    "core_mechanic": world["power_system"]["description"],
                    "benefits_or_uses": ["重置后保留记忆，能提前规避已经发生过的事"],
                    "limitations_and_costs": [
                        "每次回溯都会有人失去一段记忆",
                        "保留记忆的人会被钟声盯上",
                    ],
                    "hard_rules": [
                        "只能回到十一点五十九分，不能选择落点",
                        "一昼夜最多回溯一次，重复使用会丢掉自己的名字",
                    ],
                }
            ],
            "locations": [
                {
                    "location_id": f"loc_{index:02d}",
                    "name": item["name"],
                    "location_type": "场景",
                    "strategic_value": item.get("note") or "",
                }
                for index, item in enumerate(world["geography"], start=1)
            ],
            "factions": [
                {
                    "faction_id": f"fac_{index:02d}",
                    "name": item["name"],
                    "faction_type": "组织",
                    "purpose": item.get("note") or item.get("stance") or "",
                    "narrative_value": item.get("stance") or "",
                }
                for index, item in enumerate(world["factions"], start=1)
            ],
            "characters": [
                {
                    "character_id": "char_01",
                    "name": "林昭",
                    "role_tier": "protagonist",
                    "gender": "男",
                    "age": "二十四岁",
                    "appearance": "瘦高，旧呢外套的袖口磨得发白，右手总插在口袋里。",
                    "public_identity": "钟表铺学徒",
                    "core_contrast": "嘴上只谈修表，心里只找妹妹",
                    "baseline_goal": "查明第十三声钟与妹妹失踪的关系",
                    "narrative_value": "读者跟着他第一次听见第十三声钟",
                },
                {
                    "character_id": "char_02",
                    "name": "苏晚",
                    "role_tier": "key_partner",
                    "gender": "女",
                    "age": "二十三岁",
                    "appearance": "齐耳短发，左眉有一道旧疤，常穿深色工装。",
                    "public_identity": "码头记账员",
                    "core_contrast": "对所有人都说谎，唯独对林昭说真话",
                    "baseline_goal": "确认林昭是否也记得上一次循环",
                    "narrative_value": "第一个能证实「时间真的重来过」的人",
                },
                {
                    "character_id": "char_03",
                    "name": "陈默",
                    "role_tier": "antagonist",
                    "gender": "男",
                    "age": "四十岁上下",
                    "appearance": "个子不高，永远戴着一副没有度数的圆框眼镜。",
                    "public_identity": "钟楼管理员",
                    "core_contrast": "想守住这座城，做法却是让所有人停在同一天",
                    "baseline_goal": "让雾港永远停在十一点五十九分",
                    "narrative_value": "把「循环是保护还是牢笼」这个问题具象化",
                },
                {
                    "character_id": "char_04",
                    "name": "老周",
                    "role_tier": "supporting",
                    "gender": "男",
                    "age": "六十岁",
                    "appearance": "背有点驼，左手少了半截小指，总提着一盏煤油灯。",
                    "public_identity": "钟楼守夜人",
                    "core_contrast": "嘴上劝人别上楼，自己每晚都上去",
                    "baseline_goal": "阻止林昭登上钟楼顶层",
                    "narrative_value": "开篇的「谁在拦」由他提供",
                },
            ],
            "mystery_registry": [
                {
                    "mystery_id": "mys_01",
                    "title": "第十三声钟",
                    "question": "第十三声钟为什么在没有钟摆的钟楼里响起？",
                    "truth_summary": "钟楼不是计时器，而是这座城的记忆锚点；第十三声是重置信号。",
                    "reveal_stage": "mid",
                    "decision_deadline_chapter": 12,
                    "reveal_plan": [
                        "表象：指针停在十一点五十九分",
                        "机制：钟声抹去一个人的记忆来重置全城",
                        "代价：被抹去的人再也无法被任何人想起",
                    ],
                    "must_hide_until_reveal": [
                        "钟楼没有钟摆",
                        "林昭的妹妹就是第一个被抹去的人",
                    ],
                }
            ],
            "key_items": [
                {
                    "item_id": "item_01",
                    "name": "停摆的怀表",
                    "item_type": "artifact",
                    "physical_appearance": "黄铜壳，表盘玻璃有一道斜裂，指针停在十一点五十九分。",
                    "abnormal_detail": "背面刻着一个「夏」字，字迹会在钟声响起时发热。",
                    "inherent_properties": "永远指向重置发生的那一刻",
                    "narrative_value": "林昭确认自己真的重来过，也是老周放他上楼的凭证",
                }
            ],
        },
        source="mvp_bootstrap",
        change_reason="MVP bootstrap",
        user_id=user_id,
    )
    # 演示项目的 Bible 是**已完成**的基线（内核、契约、开篇都已经预置），
    # 不确认的话 `projects.bible_version` 停在 0，任何读「已确认 Bible」的
    # 下游（闸门、导出）都会把这份演示稿当成没有 Bible 的空项目。
    await bible_store.confirm_bible(session, project_id, user_id=user_id)


async def create_project(
    session: AsyncSession,
    user_id: str,
    payload: ProjectCreate,
) -> dict[str, Any]:
    """Create a project plus a playable demo baseline.

    The bootstrap is deliberately deterministic: the MVP has to be runnable
    without a real model. It writes the same artefacts a planning node would
    write: bible version, plan version, one chapter/scene with beats, runtime
    entities and a version-0 baseline snapshot.
    """
    # Tags and the genre plugin come from the taxonomy, not from a hard-coded
    # demo list: a 都市 project must not be tagged 时间循环 (review P2-6).
    genre = await validate_taxonomy(session, payload)
    tags = list(payload.tags)
    if not tags and genre.get("name"):
        tags = [str(genre["name"])]
    plugin = genre.get("plugin_key")

    async with transaction(session):
        project = await fetch_one(
            session,
            """
            INSERT INTO projects
                (user_id, title, seed_idea, genre_primary, genre_tags, genre_plugin,
                 platform_id, tone, status, state_version, current_branch, current_loop,
                 pov_mode, story_scale, chapter_word_target, word_count_target, opening_style)
            VALUES
                (:uid, :title, :seed, :genre, :tags, :plugin, :platform,
                 CAST(:tone AS JSONB), 'planning', 0, 1, 1,
                 :pov, :scale, :ch_target, :wc_target, :op_style)
            RETURNING *
            """,
            uid=user_id,
            title=payload.title,
            seed=payload.seed_idea,
            genre=payload.genre_primary,
            tags=tags,
            plugin=plugin,
            platform=payload.platform_id,
            tone=json_dumps(payload.tone),
            pov=payload.pov_mode,
            scale=payload.story_scale,
            ch_target=payload.chapter_word_target,
            wc_target=payload.word_count_target,
            op_style=payload.opening_style,
        )
        project_id = str(project["id"])

        await _returning_id(
            session,
            """
            INSERT INTO narrative_branches (project_id, branch_no, fork_state_version, reason)
            VALUES (:pid, 1, 0, 'initial branch')
            RETURNING id
            """,
            pid=project_id,
        )

        # ---- world bible ---------------------------------------------------
        # `rules` 是 Contract 的本书规则条目（文档 §6.2），不是另一套世界设定：
        # 判定器能判的规则由契约派生，这里只放「这条世界是这么运转的」这种
        # 只能语义评估的世界规则。早先这里塞的是 {rule_type, hard} 桩，与契约
        # 默认条款重复，等于同一条规则有两个真相源。
        world = {
            "rules": [
                {
                    "id": "world.echo_reset",
                    "name": "钟声重置会抹去记忆",
                    "content": "钟声每十三声重置一次时间，每次重置都会抹去一个人的记忆。",
                    "layer": "soft",
                    "judge": "none",
                    "category": "world",
                    "scope": "global",
                    "status": "confirmed",
                    "source": "author",
                },
                {
                    "id": "world.echo_perception",
                    "name": "只有少数人能保留记忆",
                    "content": "极少数人能在重置的瞬间保留记忆，这是「回声」的来源。",
                    "layer": "soft",
                    "judge": "none",
                    "category": "world",
                    "scope": "global",
                    "status": "confirmed",
                    "source": "author",
                },
            ],
            "power_system": {
                "name": "回声",
                "description": "极少数人能在钟声重置的瞬间保留记忆。",
                "ceilings": {"time_rewind": 3, "echo_perception": 5},
            },
            "geography": [
                {"name": "雾港", "note": "常年被海雾覆盖的港口城市"},
                {"name": "第十三钟楼", "note": "全城唯一一座停摆的钟楼"},
                {
                    "name": "回声会据点",
                    "note": "旧码头仓库改的据点，是拿走怀表和抹去记忆的人待的地方",
                },
            ],
            "factions": [
                {"name": "钟楼守夜人", "stance": "中立"},
                {"name": "回声会", "stance": "敌对"},
            ],
            "plugin_state": {"danger_index": 0.25, "loop_iteration": 1},
            "loop_policy": {"enabled": True, "reset_signal": "第十三声钟"},
            "hidden_truth": "每一次钟声重置都会抹去一个人的记忆，而林昭的妹妹正是第一个被抹去的人。",
        }
        # 运行时状态单独一行；Bible 内容走 v3 实体表（见下方的 write_legacy_document）。
        await session.execute(
            text(
                """
                INSERT INTO world_runtime_state (project_id, plugin_state, loop_policy, hidden_truth)
                VALUES (:pid, CAST(:plugin AS JSONB), CAST(:loop AS JSONB), :truth)
                """
            ),
            {
                "pid": project_id,
                "plugin": json_dumps(
                    {
                        **(world["plugin_state"] or {}),
                        # 能力上限是运行时策略，跟 plugin_state 一起走。
                        "power_ceilings": (world["power_system"] or {}).get("ceilings") or {},
                    }
                ),
                "loop": json_dumps(world["loop_policy"]),
                "truth": world["hidden_truth"],
            },
        )

        async with ambient_transaction(session):
            await _write_bootstrap_bible(session, project_id, world, user_id)

        # ---- characters ----------------------------------------------------
        characters: dict[str, dict[str, Any]] = {}
        character_specs = [
            {
                "name": "林昭",
                "role": "protagonist",
                "core_desire": "找出钟楼停摆与妹妹失踪的真相",
                "core_fear": "再次失去重要的人",
                "flaw": "把一切责任揽在自己身上",
                "traits": ["克制", "执拗", "对细节敏感"],
                "speech_style": "句子很短，很少用形容词。",
                "current_goal": "查明第十三声钟的秘密",
                "emotion": "警惕",
                "power_state": {"level": 1, "echo_perception": 2, "time_rewind_used": 0},
            },
            {
                "name": "苏晚",
                "role": "deuteragonist",
                "core_desire": "离开雾港并保住自己的记忆",
                "core_fear": "被钟声抹去过去",
                "flaw": "习惯用谎言保护别人",
                "traits": ["敏锐", "嘴硬", "行动力强"],
                "speech_style": "语速快，喜欢反问。",
                "current_goal": "确认林昭是否也记得上一次循环",
                "emotion": "戒备",
                "power_state": {"level": 2, "echo_perception": 4, "time_rewind_used": 1},
            },
            {
                "name": "陈默",
                "role": "antagonist",
                "core_desire": "让雾港永远停在同一天",
                "core_fear": "钟声停止后自己会消失",
                "flaw": "相信控制等于安全",
                "traits": ["温和", "偏执", "擅长操控信息"],
                "speech_style": "礼貌、缓慢，从不直接回答。",
                "current_goal": "阻止林昭登上钟楼顶层",
                "emotion": "平静",
                "power_state": {"level": 4, "echo_perception": 5, "time_rewind_used": 2},
            },
            {
                "name": "老周",
                "role": "supporting",
                "core_desire": "守住钟楼的钥匙直到下一个守夜人出现",
                "core_fear": "再次听见第十三声钟",
                "flaw": "酗酒",
                "traits": ["唠叨", "心软"],
                "speech_style": "带着酒气的方言。",
                "current_goal": "劝林昭离开钟楼",
                "emotion": "疲惫",
                "power_state": {"level": 0, "echo_perception": 0, "time_rewind_used": 0},
            },
        ]
        for spec in character_specs:
            cid = await _returning_id(
                session,
                """
                INSERT INTO characters
                    (project_id, name, role, core_desire, core_fear, flaw, traits,
                     speech_style, status, first_chapter, current_goal, emotion, power_state)
                VALUES
                    (:pid, :name, :role, :desire, :fear, :flaw, :traits, :speech,
                     'alive', 1, :goal, :emotion, CAST(:power AS JSONB))
                RETURNING id
                """,
                pid=project_id,
                name=spec["name"],
                role=spec["role"],
                desire=spec["core_desire"],
                fear=spec["core_fear"],
                flaw=spec["flaw"],
                traits=spec["traits"],
                speech=spec["speech_style"],
                goal=spec["current_goal"],
                emotion=spec["emotion"],
                power=json_dumps(spec["power_state"]),
            )
            characters[spec["name"]] = {"id": cid, **spec}

        relations = [
            ("林昭", "苏晚", "盟友", 20, 10, "互相试探", []),
            ("苏晚", "林昭", "盟友", 15, 5, "有所隐瞒", [{"secret": "她记得上一次循环"}]),
            ("林昭", "陈默", "敌对", -40, -30, "公开敌意", []),
            ("陈默", "林昭", "敌对", -50, -40, "视为威胁", [{"secret": "他知道林昭妹妹的下落"}]),
            ("老周", "林昭", "熟人", 25, 20, "想保护他", []),
        ]
        for frm, to, rel, affinity, trust, stance, secrets in relations:
            await _insert(
                session,
                """
                INSERT INTO character_relationships
                    (project_id, from_character, to_character, relation_type,
                     affinity, trust, stance, secrets)
                VALUES
                    (:pid, :frm, :to, :rel, :affinity, :trust, :stance,
                     CAST(:secrets AS JSONB))
                """,
                pid=project_id,
                frm=characters[frm]["id"],
                to=characters[to]["id"],
                rel=rel,
                affinity=affinity,
                trust=trust,
                stance=stance,
                secrets=json_dumps(secrets),
            )

        knowledge = [
            ("林昭", "bell_tower_stopped", "第十三钟楼的所有钟都停在十一点五十九分。", 1),
            ("林昭", "sister_missing", "妹妹林夏在十三年前的同一天失踪。", 1),
            ("苏晚", "remembers_loop", "苏晚保留了上一次循环的记忆。", 1),
            ("陈默", "controls_bells", "陈默知道如何让钟声停止。", 1),
            ("老周", "thirteenth_bell", "老周亲耳听过第十三声钟。", 1),
        ]
        for name, key, fact, chapter in knowledge:
            await _insert(
                session,
                """
                INSERT INTO character_knowledge
                    (project_id, character_id, fact, fact_key, known_at_chapter,
                     known_at_loop, retention, source)
                VALUES
                    (:pid, :cid, :fact, :key, :chapter, 1, 'persistent_across_loops', 'bootstrap')
                """,
                pid=project_id,
                cid=characters[name]["id"],
                fact=fact,
                key=key,
                chapter=chapter,
            )

        # ---- items ---------------------------------------------------------
        item_id = await _returning_id(
            session,
            """
            INSERT INTO items (project_id, name, description, is_key_item, retention)
            VALUES (:pid, '停摆的怀表', '表盘停在十一点五十九分，背面刻着一个"夏"字。',
                    TRUE, 'persistent_across_loops')
            RETURNING id
            """,
            pid=project_id,
        )
        holding_id = await _returning_id(
            session,
            """
            INSERT INTO item_holdings
                (project_id, item_id, holder_character, location_note, quantity, since_chapter)
            VALUES (:pid, :iid, :cid, '林昭的外套内袋', 1, 1)
            RETURNING id
            """,
            pid=project_id,
            iid=item_id,
            cid=characters["林昭"]["id"],
        )

        # ---- threads / foreshadows / truth ---------------------------------
        thread_ids: dict[str, str] = {}
        for name, ttype, progress, promised in [
            ("第十三声钟", "main", 0.10, 12),
            ("妹妹失踪案", "mystery", 0.05, 30),
            ("苏晚的隐瞒", "sub", 0.00, 8),
        ]:
            thread_ids[name] = await _returning_id(
                session,
                """
                INSERT INTO plot_threads
                    (project_id, name, type, state, progress, opened_chapter,
                     promised_payoff_chapter)
                VALUES (:pid, :name, :type, 'open', :progress, 1, :promised)
                RETURNING id
                """,
                pid=project_id,
                name=name,
                type=ttype,
                progress=progress,
                promised=promised,
            )

        await _returning_id(
            session,
            """
            INSERT INTO foreshadows
                (project_id, content, state, importance, planted_chapter,
                 reveal_plan_chapter, reveal_window_start, reveal_window_end,
                 related_thread_id)
            VALUES
                (:pid, '钟楼内墙上有十三道深浅不一的划痕。', 'planted', 5, 1, 3, 2, 5, :tid)
            RETURNING id
            """,
            pid=project_id,
            tid=thread_ids["第十三声钟"],
        )
        await _returning_id(
            session,
            """
            INSERT INTO foreshadows
                (project_id, content, state, importance, planted_chapter,
                 reveal_plan_chapter, reveal_window_start, reveal_window_end)
            VALUES
                (:pid, '苏晚袖口沾着和钟楼墙灰一样的白色粉末。', 'planted', 3, 1, 4, 3, 6)
            RETURNING id
            """,
            pid=project_id,
        )
        await _returning_id(
            session,
            """
            INSERT INTO truth_fragments
                (project_id, seq, content, reveal_window_start, reveal_window_end,
                 reveal_method, required_foreshadow_ids)
            VALUES
                (:pid, 1, '雾港每隔十三年重置一次，只有保留记忆的人能看见第十三声钟。',
                 5, 12, '钟楼顶层', CAST(:required AS JSONB))
            RETURNING id
            """,
            pid=project_id,
            required=json_dumps([]),
        )
        await _returning_id(
            session,
            """
            INSERT INTO timeline_events
                (project_id, story_time, story_time_sort, chapter_no, location_name,
                 summary, loop_iteration)
            VALUES
                (:pid, '第一日 23:58', 1000, 1, '第十三钟楼外', '林昭回到停摆的钟楼下。', 1)
            RETURNING id
            """,
            pid=project_id,
        )

        # ---- plan ----------------------------------------------------------
        plan_version_id = await _returning_id(
            session,
            """
            INSERT INTO plan_versions
                (project_id, version, kind, plan_snapshot, note, created_by, is_current)
            VALUES (:pid, 1, 'initial', '{}'::jsonb, 'MVP bootstrap', :uid, TRUE)
            RETURNING id
            """,
            pid=project_id,
            uid=user_id,
        )

        book_goal = await _returning_id(
            session,
            """
            INSERT INTO goals
                (project_id, level, ref_no, title, description, must_happen,
                 promised_payoff, structural_completion, status, plan_version_id)
            VALUES
                (:pid, 'book', 1, '揭开第十三声钟的真相',
                 '林昭必须在记忆被彻底抹去前找到钟楼循环的源头。',
                 CAST(:must AS JSONB), '林昭当着全城的面敲响第十四声钟。', 0, 'active', :plan)
            RETURNING id
            """,
            pid=project_id,
            must=json_dumps(["林昭发现妹妹失踪与钟楼有关", "苏晚选择坦白", "陈默的循环被打破"]),
            plan=plan_version_id,
        )
        volume_goal = await _returning_id(
            session,
            """
            INSERT INTO goals
                (project_id, parent_id, level, ref_no, title, description,
                 must_happen, promised_payoff, structural_completion, status,
                 plan_version_id, start_chapter)
            VALUES
                (:pid, :parent, 'volume', 1, '第一卷：停摆的钟',
                 '林昭第一次登上钟楼，确认时间正在重复。',
                 CAST(:must AS JSONB), '第十三声钟在没有钟摆的情况下响起。', 0, 'active',
                 :plan, 1)
            RETURNING id
            """,
            pid=project_id,
            parent=book_goal,
            must=json_dumps(["林昭进入钟楼", "看到墙上的划痕", "听见第十三声钟"]),
            plan=plan_version_id,
        )
        chapter_goal = await _returning_id(
            session,
            """
            INSERT INTO goals
                (project_id, parent_id, level, ref_no, title, description,
                 must_happen, promised_payoff, hook_type, structural_completion,
                 status, plan_version_id)
            VALUES
                (:pid, :parent, 'chapter', 1, '第1章：停摆的钟',
                 '林昭回到钟楼，守夜人老周试图阻止他上楼。',
                 CAST(:must AS JSONB), '钟楼在没有钟摆的情况下响起第十三声。',
                 'mystery', 0, 'active', :plan)
            RETURNING id
            """,
            pid=project_id,
            parent=volume_goal,
            must=json_dumps(["林昭抵达钟楼", "与老周交涉", "发现墙上的划痕"]),
            plan=plan_version_id,
        )

        profile = await fetch_one(
            session,
            "SELECT chapter_word_min, chapter_word_max FROM platform_profiles WHERE id = :pid",
            pid=payload.platform_id,
        )
        length_plan = length.beat_plan(
            (profile or {}).get("chapter_word_min"),
            (profile or {}).get("chapter_word_max"),
            payload.length_preset,
        )

        chapter_id = await _returning_id(
            session,
            """
            INSERT INTO chapters
                (project_id, chapter_no, title, goal_id, status, pov_character,
                 word_count, state_version_before, plan_version_id, length_preset)
            VALUES (:pid, 1, '停摆的钟', :goal, 'outlined', :pov, 0, 0, :plan, :preset)
            RETURNING id
            """,
            pid=project_id,
            goal=chapter_goal,
            pov=characters["林昭"]["id"],
            plan=plan_version_id,
            preset=length_plan["preset"],
        )
        scene_id = await _returning_id(
            session,
            """
            INSERT INTO scenes
                (project_id, chapter_id, seq, goal_id, pov_character, location_name,
                 goal_text, conflict, outcome, emotion_before, emotion_after, summary,
                 plan_version_id)
            VALUES
                (:pid, :chapter, 1, :goal, :pov, '第十三钟楼',
                 '进入钟楼并确认时间停摆。', '老周挡在楼梯口，拒绝交出钥匙。',
                 'revelation', 4, 6, '林昭用怀表证明自己来过，老周终于让步。', :plan)
            RETURNING id
            """,
            pid=project_id,
            chapter=chapter_id,
            goal=chapter_goal,
            pov=characters["林昭"]["id"],
            plan=plan_version_id,
        )

        # Beat count is derived from the chapter's length preset (FR-ONB-08);
        # the pool is only a source of beat *content*, not of the count. The last
        # Beat is always the cliffhanger, otherwise `_chapter_structural_completion`
        # finds no hook and every chapter loses its 0.1 hook weight.
        beat_pool = [
            ("hook", "林昭站在雾里，看见钟楼所有指针都停在十一点五十九分。"),
            ("action", "老周挡在楼梯口，林昭把停摆的怀表放到他面前。"),
            ("revelation", "林昭登上钟楼，在墙上数出十三道划痕。"),
            ("complication", "楼梯尽头传来脚步声，更高处的一盏灯亮了。"),
            ("climax", "钟摆的位置空空如也，指针却开始倒退。"),
            ("reflection", "林昭靠在墙上，把今晚听到的每句话重新排了一遍。"),
            ("cliffhanger", "没有钟摆的钟楼响起第十三声，林昭的手机时间归零。"),
        ]
        beat_count = int(length_plan["beat_count"])
        body = [beat_pool[i % (len(beat_pool) - 1)] for i in range(max(0, beat_count - 1))]
        beats = [
            (beat_type, summary, index + 1)
            for index, (beat_type, summary) in enumerate(body)
        ]
        beats.append((beat_pool[-1][0], beat_pool[-1][1], len(beats) + 1))
        beat_ids = []
        for beat_type, summary, seq in beats:
            beat_ids.append(
                await _returning_id(
                    session,
                    """
                    INSERT INTO beats
                        (project_id, chapter_id, scene_id, seq, beat_type,
                         delta_summary, plan_version_id)
                    VALUES (:pid, :chapter, :scene, :seq, :type, :summary, :plan)
                    RETURNING id
                    """,
                    pid=project_id,
                    chapter=chapter_id,
                    scene=scene_id,
                    seq=seq,
                    type=beat_type,
                    summary=summary,
                    plan=plan_version_id,
                )
            )

        plan_snapshot = {
            "book_goal_id": book_goal,
            "volume_goal_id": volume_goal,
            "chapter_goal_id": chapter_goal,
            "chapter_id": chapter_id,
            "scene_id": scene_id,
            "beat_ids": beat_ids,
            "thread_ids": thread_ids,
            "character_ids": {name: c["id"] for name, c in characters.items()},
            "item_id": item_id,
            "item_holding_id": holding_id,
        }
        await _insert(
            session,
            "UPDATE plan_versions SET plan_snapshot = CAST(:snapshot AS JSONB) WHERE id = :id",
            snapshot=json_dumps(plan_snapshot),
            id=plan_version_id,
        )
        await _insert(
            session,
            """
            UPDATE projects
            SET current_plan_version_id = :plan, status = 'serializing', updated_at = now()
            WHERE id = :pid
            """,
            plan=plan_version_id,
            pid=project_id,
        )

        # 平台不变量契约 + Genesis：新项目从第一天起就有尺子和原点，
        # 之后的闸门不需要为「老项目没契约」开特例。
        #
        # Genesis 只写一次（state_snapshots kind='initial' + frozen）。早先这里
        # 还额外写一份 kind='baseline' 的行，那是同一份状态的两个副本——改了一边
        # 忘另一边就是静默的脏读。
        await contract_service.insert_contract(
            session,
            project_id,
            contract_service.default_clauses(),
            source=contract_service.SOURCE_SYSTEM,
            status=contract_service.STATUS_CONFIRMED,
            user_id=user_id,
        )
        await runtime_service.insert_baseline(
            session,
            project_id,
            user_id=user_id,
            status="confirmed",
            source_refs={"origin": "project_create", "plan_version_id": plan_version_id},
        )

    created = await get_project(session, project_id, user_id)
    return {
        "project": created,
        "plan_version_id": plan_version_id,
        "chapter_id": chapter_id,
        "scene_id": scene_id,
        "beat_ids": beat_ids,
        "character_ids": {name: c["id"] for name, c in characters.items()},
        "thread_ids": thread_ids,
        "item_holding_id": holding_id,
    }


async def delete_project(session: AsyncSession, project_id: str, user_id: str) -> None:
    """Archive only. PRD policy: projects/users are never hard-deleted."""
    async with transaction(session):
        result = await session.execute(
            text(
                """
                UPDATE projects SET status = 'archived', archived_at = now(), updated_at = now()
                WHERE id = :pid AND user_id = :uid AND archived_at IS NULL
                RETURNING id
                """
            ),
            {"pid": project_id, "uid": user_id},
        )
        if not result.first():
            raise NotFound("project not found", details={"project_id": project_id})
