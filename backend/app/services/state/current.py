"""当前实时状态：以快照为权威的读模型。

`state_snapshots` 现在是唯一的运行时状态账本：

* `state_version = 0 / kind = 'initial'` 是 T=0；
* 每章定稿写一条 `state_version = N / kind = 'chapter_finalize'`；
* 两条载荷同构，都带完整的 `RuntimeStateV2`（`snapshot_state`）。

所以「当前状态」就是**当前分支 state_version 最大的那份快照**，不需要重放
`state_deltas`，也不需要区分 initial / chapter_finalize。

旧项目（V3 之前）的 v0 快照没有 `snapshot_state`。这里回退到「从 Genesis 确定性
初始化」，与第 1 章起跑用的是同一个函数。回退结果只用于展示，不写库：v0 是冻结
资产，不能因为一次读取就改它。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFound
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


async def _genesis_fallback_state(
    session: AsyncSession, project_id: str, project: dict[str, Any]
) -> dict[str, Any]:
    """旧项目没有 v0 `snapshot_state` 时，从 Genesis 确定性重建一份 T=0。"""
    from app.services import bible_store
    from app.services import contract_document as contract_document_service
    from app.services.runtime_state import init_runtime_state_v2

    bible_doc = await bible_store.load_document(session, project_id) or {}
    contract_doc: dict[str, Any] = {}
    contract_view = await contract_document_service.get_contract_document(
        session, project_id
    )
    document = getattr(contract_view, "document", None)
    if hasattr(document, "model_dump"):
        contract_doc = document.model_dump(mode="json")
    elif isinstance(document, dict):
        contract_doc = document

    legacy_genesis = project.get("genesis")
    state = init_runtime_state_v2(
        story_id=project_id,
        genesis=legacy_genesis if isinstance(legacy_genesis, dict) else {},
        bible=bible_doc,
        contract=contract_doc,
        architecture=project.get("narrative_architecture"),
    ).model_dump(mode="json")
    state["chapter_no"] = 0
    state["beat_no"] = 0
    return state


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

    # 老项目：kind='initial' 没有 snapshot_state。展示回退结果，不写库。
    state = await _genesis_fallback_state(session, project_id, project)
    return {
        "project_id": project_id,
        "branch_no": branch,
        "state_version": 0,
        "chapter_no": 0,
        "source": "genesis_fallback",
        "chapter_id": None,
        "updated_at": None,
        "state": state,
    }
