"""沙盒舞台 API：设计 → 确认 → 查看当前舞台。

确认才落库：舞台是重资产，一份舞台决定接下来若干章的所有可能。模型给出的
草案必须经过作者，不能因为一次请求就换掉整本书的局势。
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.api.deps import SessionDep, UserDep
from app.core.errors import Conflict
from app.schemas.sandbox import Sandbox
from app.services import contract_document as contract_document_service
from app.services import projects as project_service
from app.services import sandbox_planner, sandbox_store
from app.services.arch_v2 import authority, documents
from app.services.arch_v2 import context as context_service
from app.services.story_pressure import load_or_create_canon

logger = logging.getLogger("noveldirector.routes_sandbox")

router = APIRouter(prefix="/api/projects/{project_id}/sandbox", tags=["sandbox"])


class SandboxDesignRequest(BaseModel):
    kernel: dict[str, Any] | None = None
    genesis: dict[str, Any] | None = None
    bible: dict[str, Any] | None = None
    contract: dict[str, Any] | None = None
    architecture: dict[str, Any] | None = None
    #: 从上一个舞台换过来时传它的 id：新舞台要接着上一局的实际结局长出来。
    previous_sandbox_id: str | None = None


class SandboxConfirmRequest(BaseModel):
    sandbox: Sandbox = Field(description="作者确认过的舞台")
    #: 是否换舞台：True 会把当前舞台标成 exited 并接上新的。
    replace_current: bool = True


async def _inputs(
    session: SessionDep, project_id: str, payload: SandboxDesignRequest
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any] | None, dict[str, Any] | None]:
    kernel = payload.kernel or await context_service.load_kernel(session, project_id)
    genesis = payload.genesis or await context_service.load_genesis(session, project_id)
    bible = payload.bible or await documents.bible_for_compile(session, project_id)
    architecture = payload.architecture
    if architecture is None:
        row = await context_service.load_planning(session, project_id)
        architecture = (row or {}).get("snapshot") or None
    return kernel or {}, genesis or {}, bible or None, architecture


async def _contract(session: SessionDep, project_id: str, payload_contract: Any) -> dict[str, Any] | None:
    if payload_contract:
        return payload_contract
    view = await contract_document_service.get_contract_document(session, project_id)
    document = view.document
    if hasattr(document, "model_dump"):
        return document.model_dump(mode="json")
    return document if isinstance(document, dict) else None


@router.get("/current")
async def get_current_sandbox(
    project_id: str, session: SessionDep, user: UserDep
) -> dict[str, Any]:
    """当前分支最近进入的舞台；`sandbox=None` 表示旧项目，按章节目标推演。"""
    await project_service.get_project(session, project_id, str(user["id"]))
    sandbox = await sandbox_store.current_sandbox(session, project_id)
    return {
        "sandbox": sandbox.model_dump(mode="json") if sandbox else None,
        "history": [
            {
                "id": row.id,
                "seq_no": row.seq_no,
                "name": row.name,
                "status": row.status,
                "exit_condition": row.exit_condition,
            }
            for row in await sandbox_store.list_sandboxes(session, project_id)
        ],
    }


@router.post("/design")
async def design_sandbox(
    project_id: str,
    payload: SandboxDesignRequest,
    session: SessionDep,
    user: UserDep,
) -> dict[str, Any]:
    """设计一个舞台草案。**不落库**：返回给作者看，确认后走 `/confirm`。"""
    await project_service.get_project(session, project_id, str(user["id"]))
    kernel, genesis, bible, architecture = await _inputs(session, project_id, payload)
    if not bible:
        raise Conflict(
            "故事圣经还没有确认，不能设计舞台（舞台的势力与线索必须能指回圣经）",
            details={"project_id": project_id},
        )
    contract = await _contract(session, project_id, payload.contract)
    canon_obj = await load_or_create_canon(session, project_id=project_id)
    canon = canon_obj.model_dump(mode="json") if canon_obj is not None else None

    previous: Sandbox | None = None
    if payload.previous_sandbox_id:
        previous = next(
            (
                row
                for row in await sandbox_store.list_sandboxes(session, project_id)
                if row.id == payload.previous_sandbox_id
            ),
            None,
        ) or await sandbox_store.current_sandbox(session, project_id)
    elif await sandbox_store.current_sandbox(session, project_id) is not None:
        # 重新设计当前舞台时不把旧舞台当「上一个」：它还没离开。
        previous = None

    result = await sandbox_planner.design_sandbox(
        session,
        project_id=project_id,
        kernel=kernel,
        genesis=genesis,
        bible=bible,
        contract=contract,
        architecture=architecture,
        pressure_canon=canon,
        previous_sandbox=previous,
        user_id=str(user["id"]),
    )
    return {
        "sandbox": result["sandbox"].model_dump(mode="json"),
        "source": result["source"],
        "problems": result["problems"],
    }


@router.post("/confirm")
async def confirm_sandbox(
    project_id: str,
    payload: SandboxConfirmRequest,
    session: SessionDep,
    user: UserDep,
) -> dict[str, Any]:
    """把一个舞台写进当前分支。

    同一分支里同时只能有一个 active 舞台：换舞台时旧舞台标成 `exited`，
    它的线索池保留（没被发现的会作为下一舞台的压力来源被读到）。
    """
    await project_service.get_project(session, project_id, str(user["id"]))
    current = await sandbox_store.current_sandbox(session, project_id)
    if current is not None and payload.replace_current and current.id != payload.sandbox.id:
        await sandbox_store.exit_current_sandbox(session, project_id, current.id)

    sandbox = payload.sandbox
    sandbox.project_id = project_id
    same_as_current = current is not None and current.id == sandbox.id
    if payload.replace_current and not same_as_current:
        # 换舞台：旧舞台已标 exited，新舞台接一个 seq_no，历史保留供回滚。
        sandbox.seq_no = (current.seq_no + 1) if current is not None else 1
        sandbox.id = ""
    elif current is not None and not sandbox.id:
        # 当前分支还没有 stage 记录 id 时，补上当前行的 id，避免插入第二行。
        sandbox.id = current.id
        sandbox.seq_no = current.seq_no
    saved = await sandbox_store.save_sandbox(session, sandbox)
    await session.commit()
    return {"sandbox": saved.model_dump(mode="json"), "source": "author"}


@router.get("/authority")
async def sandbox_authority(
    project_id: str, session: SessionDep, user: UserDep
) -> dict[str, Any]:
    """权威归属说明：沙盒管局势，规划管章节，Bible 管设定。"""
    await project_service.get_project(session, project_id, str(user["id"]))
    return {
        **authority.AUTHORITY,
        "sandbox": "sandboxes（局势：边界 / 出口 / 势力 / 持久时钟 / 线索 / 触发器）",
        "forbidden_sandbox": "不得在沙盒里写「第几章发生什么」；那是剧情规划",
    }
