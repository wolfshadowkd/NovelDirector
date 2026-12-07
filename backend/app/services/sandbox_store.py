"""沙盒存读：跨章存活的舞台。

权威只有一份：`sandboxes` 表。章节的 `sandbox_id` 只是一根指向，草稿区的
消耗账（时钟走了几格、哪些线索被发现、哪些触发器已触发）写回**沙盒行**——
不是写回章节蓝图，因为蓝图每次重规划都会被重新生成。

为什么状态不放在章节上：时钟「犹豫走一格」是跨章的，一个 4 格钟可能在第 1 章
用了 2 格、第 2 章满格。写成章级状态，换章就得决定「继承还是重置」，这两种
选择在生产里都错过：继承会撞唯一的 (project, chapter) 行，重置又等于没做。
"""

from __future__ import annotations

import json
import logging
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFound
from app.db.session import fetch_all, fetch_one
from app.schemas.sandbox import (
    Sandbox,
    SandboxClock,
    SandboxClue,
    SandboxForce,
    SandboxTrigger,
)

logger = logging.getLogger("noveldirector.sandbox_store")

_COLUMN_NAMES = (
    "id",
    "project_id",
    "branch_no",
    "seq_no",
    "name",
    "boundary",
    "exit_condition",
    "exit_state",
    "status",
    "active_forces",
    "clocks",
    "clue_pool",
    "triggers",
    "entered_at",
    "exited_at",
)
_COLUMNS = ", ".join(_COLUMN_NAMES)
_COLUMNS_S = ", ".join(f"s.{name}" for name in _COLUMN_NAMES)


def _iso(value: Any) -> Any:
    return value.isoformat() if hasattr(value, "isoformat") else value


def _sandbox_from_row(row: dict[str, Any]) -> Sandbox:
    return Sandbox(
        id=str(row["id"]),
        project_id=str(row["project_id"]),
        branch_no=int(row.get("branch_no") or 1),
        seq_no=int(row.get("seq_no") or 1),
        name=str(row.get("name") or ""),
        boundary=str(row.get("boundary") or ""),
        exit_condition=str(row.get("exit_condition") or ""),
        status=str(row.get("status") or "active"),  # type: ignore[arg-type]
        active_forces=[SandboxForce.model_validate(f) for f in row.get("active_forces") or []],
        clocks=[SandboxClock.model_validate(c) for c in row.get("clocks") or []],
        clue_pool=[SandboxClue.model_validate(c) for c in row.get("clue_pool") or []],
        triggers=[SandboxTrigger.model_validate(t) for t in row.get("triggers") or []],
    )


async def current_sandbox(
    session: AsyncSession, project_id: str, *, branch_no: int | None = None
) -> Sandbox | None:
    """当前分支里最后进入的那个沙盒。没有沙盒返回 None（旧项目）。"""
    branch = branch_no
    if branch is None:
        row = await fetch_one(
            session, "SELECT current_branch FROM projects WHERE id = :pid", pid=project_id
        )
        if row is None:
            raise NotFound("project not found", details={"project_id": project_id})
        branch = int(row.get("current_branch") or 1)
    row = await fetch_one(
        session,
        f"SELECT {_COLUMNS} FROM sandboxes "
        "WHERE project_id = :pid AND branch_no = :branch "
        "ORDER BY (status = 'active') DESC, seq_no DESC LIMIT 1",
        pid=project_id,
        branch=branch,
    )
    return _sandbox_from_row(row) if row else None


async def list_sandboxes(
    session: AsyncSession, project_id: str, *, branch_no: int | None = None
) -> list[Sandbox]:
    branch = branch_no
    if branch is None:
        row = await fetch_one(
            session, "SELECT current_branch FROM projects WHERE id = :pid", pid=project_id
        )
        branch = int((row or {}).get("current_branch") or 1)
    rows = await fetch_all(
        session,
        f"SELECT {_COLUMNS} FROM sandboxes "
        "WHERE project_id = :pid AND branch_no = :branch ORDER BY seq_no ASC",
        pid=project_id,
        branch=branch,
    )
    return [_sandbox_from_row(row) for row in rows]


async def save_sandbox(
    session: AsyncSession, sandbox: Sandbox, *, branch_no: int | None = None
) -> Sandbox:
    """写入或更新一个沙盒。调用方负责事务边界。"""
    branch = int(branch_no or sandbox.branch_no or 1)
    params = {
        "pid": sandbox.project_id,
        "branch": branch,
        "seq": int(sandbox.seq_no),
        "name": sandbox.name,
        "boundary": sandbox.boundary,
        "exit_condition": sandbox.exit_condition,
        "exit_state": json.dumps({}, ensure_ascii=False),
        "status": sandbox.status,
        "forces": json.dumps([f.model_dump(mode="json") for f in sandbox.active_forces], ensure_ascii=False),
        "clocks": json.dumps([c.model_dump(mode="json") for c in sandbox.clocks], ensure_ascii=False),
        "clues": json.dumps([c.model_dump(mode="json") for c in sandbox.clue_pool], ensure_ascii=False),
        "triggers": json.dumps([t.model_dump(mode="json") for t in sandbox.triggers], ensure_ascii=False),
    }
    if sandbox.id:
        await session.execute(
            text(
                """
                UPDATE sandboxes
                   SET name = :name, boundary = :boundary,
                       exit_condition = :exit_condition, status = :status,
                       active_forces = CAST(:forces AS jsonb),
                       clocks = CAST(:clocks AS jsonb),
                       clue_pool = CAST(:clues AS jsonb),
                       triggers = CAST(:triggers AS jsonb),
                       updated_at = now()
                 WHERE id = :sid AND project_id = :pid
                """
            ),
            {**params, "sid": sandbox.id},
        )
    row = await fetch_one(
        session,
        f"""
        INSERT INTO sandboxes
            (project_id, branch_no, seq_no, name, boundary, exit_condition,
             exit_state, status, active_forces, clocks, clue_pool, triggers,
             entered_at, updated_at)
        VALUES
            (:pid, :branch, :seq, :name, :boundary, :exit_condition,
             CAST(:exit_state AS jsonb), :status, CAST(:forces AS jsonb),
             CAST(:clocks AS jsonb), CAST(:clues AS jsonb),
             CAST(:triggers AS jsonb), now(), now())
        ON CONFLICT (project_id, branch_no, seq_no) DO UPDATE
           SET name = EXCLUDED.name, boundary = EXCLUDED.boundary,
               exit_condition = EXCLUDED.exit_condition,
               status = EXCLUDED.status,
               active_forces = EXCLUDED.active_forces,
               clocks = EXCLUDED.clocks,
               clue_pool = EXCLUDED.clue_pool,
               triggers = EXCLUDED.triggers,
               updated_at = now()
        RETURNING {_COLUMNS}
        """,
        **params,
    )
    if row is None:
        raise NotFound("sandbox not found", details={"project_id": sandbox.project_id})
    return _sandbox_from_row(row)


async def bind_chapter(
    session: AsyncSession, project_id: str, chapter_id: str, sandbox_id: str
) -> None:
    """把章节挂到沙盒上。旧章节 `sandbox_id` 为 NULL，按旧逻辑推演。"""
    await session.execute(
        text(
            "UPDATE chapters SET sandbox_id = :sid WHERE id = :cid AND project_id = :pid"
        ),
        {"sid": sandbox_id, "cid": chapter_id, "pid": project_id},
    )


async def chapter_sandbox(session: AsyncSession, chapter_id: str) -> Sandbox | None:
    """章节所属的沙盒；旧章节返回 None。"""
    row = await fetch_one(
        session,
        f"""
        SELECT {_COLUMNS_S} FROM chapters c
          JOIN sandboxes s ON s.id = c.sandbox_id
         WHERE c.id = :cid
        """,
        cid=chapter_id,
    )
    return _sandbox_from_row(row) if row else None


async def exit_current_sandbox(
    session: AsyncSession, project_id: str, sandbox_id: str
) -> None:
    """标记沙盒已离开。换舞台时调用；旧沙盒保留供回滚与追溯。"""
    await session.execute(
        text(
            "UPDATE sandboxes SET status = 'exited', exited_at = now(), updated_at = now() "
            "WHERE id = :sid AND project_id = :pid"
        ),
        {"sid": sandbox_id, "pid": project_id},
    )


__all__ = [
    "bind_chapter",
    "chapter_sandbox",
    "current_sandbox",
    "exit_current_sandbox",
    "list_sandboxes",
    "save_sandbox",
]


async def force_ids(session: AsyncSession, project_id: str) -> dict[str, str]:
    """在场势力 id -> 名字。导演台白名单用它：模型的 opposition.actor 必须能落到真实势力。"""
    sandbox = await current_sandbox(session, project_id)
    if sandbox is None:
        return {}
    return {
        force.force_id: (force.name or force.force_id) for force in sandbox.active_forces
    }
