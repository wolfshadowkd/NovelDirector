"""当前实时状态：以快照为权威的读模型。

`state_snapshots` 现在是唯一的运行时状态账本：

* `state_version = 0 / kind = 'initial'` 是 T=0；
* 每章定稿写一条 `state_version = N / kind = 'chapter_finalize'`；
* 两条载荷同构，都带完整的 `RuntimeStateV2`（`snapshot_state`）。

所以「当前状态」就是**当前分支 state_version 最大的那份快照**，不需要重放
`state_deltas`，也不需要区分 initial / chapter_finalize。

没有任何一份带 `snapshot_state` 的快照时直接报错——不再用 Genesis 重建一份
「看起来像 T=0」的展示态顶替：那会把前几章已经发生过的状态悄悄抹掉，而且读
到的和写进去的不是同一份东西。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import HardValidationFailed, NotFound
from app.db.session import fetch_one

#: 当前状态查询：只认带 `snapshot_state` 的快照，按版本取最新。
#: `LEFT JOIN chapters` 是为了让 T=0（chapter_id 为 NULL）也能进来。
_CURRENT_SQL = """
    SELECT s.id, s.chapter_id, s.state_version, s.branch_no, s.kind,
           s.snapshot, s.created_at,
           c.chapter_no AS chapter_no
      FROM state_snapshots s
      LEFT JOIN chapters c ON c.id = s.chapter_id
     WHERE s.project_id = :pid
       AND s.branch_no = :branch
       AND s.snapshot ? 'snapshot_state'
     ORDER BY s.state_version DESC, s.created_at DESC
     LIMIT 1
"""


def _iso(value: Any) -> str | None:
    return value.isoformat() if hasattr(value, "isoformat") else value


async def load_current_state(session: AsyncSession, project_id: str) -> dict[str, Any]:
    """当前分支截至最后一章定稿的权威状态。"""
    project = await fetch_one(
        session,
        "SELECT id, current_branch, genesis, narrative_architecture "
        "FROM projects WHERE id = :pid AND archived_at IS NULL",
        pid=project_id,
    )
    if not project:
        raise NotFound("project not found", details={"project_id": project_id})

    branch = int(project.get("current_branch") or 1)
    row = await fetch_one(session, _CURRENT_SQL, pid=project_id, branch=branch)

    if row:
        snapshot = row.get("snapshot") if isinstance(row.get("snapshot"), dict) else {}
        state = snapshot.get("snapshot_state")
        if isinstance(state, dict):
            chapter_no = row.get("chapter_no")
            if chapter_no is None:
                chapter_no = state.get("chapter_no")
            return {
                "project_id": project_id,
                "branch_no": int(row.get("branch_no") or branch),
                "state_version": int(row.get("state_version") or 0),
                "chapter_no": int(chapter_no or 0),
                "source": str(row.get("kind") or "chapter_finalize"),
                "chapter_id": str(row["chapter_id"]) if row.get("chapter_id") else None,
                "updated_at": _iso(row.get("created_at")),
                "state": state,
            }

    # 找不到带 payload 的快照：直接报错。旧项目缺 snapshot_state 时以前会在
    # 这里用 Genesis 重建一份展示态——那会让界面显示一份与真实快照无关的
    # T=0，作者以为前几章白写了。
    raise HardValidationFailed(
        "当前分支还没有可还原的状态快照（缺少 snapshot_state），请先完成一次章节定稿或重新建书",
        details={"project_id": project_id, "branch_no": branch},
    )
