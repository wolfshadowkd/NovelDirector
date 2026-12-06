from __future__ import annotations

from fastapi import APIRouter, Query

from app.api.deps import LimitDep, SessionDep, UserDep
from app.schemas.contracts import DriftIgnoreRequest, RollbackRequest
from app.services import projects as project_service
from app.services.drift import ignore_drift
from app.services.state.replay import reconcile, replay_as_of
from app.services.state.current import load_current_state
from app.services.state.rollback import execute_rollback, preview_rollback
from app.services.state.service import get_delta, list_deltas
from app.services.state.state_view import load_state

router = APIRouter(prefix="/api/projects/{project_id}", tags=["state"])


@router.get("/state")
async def get_state(project_id: str, session: SessionDep, user: UserDep) -> dict:
    await project_service.get_project(session, project_id, str(user["id"]))
    return await load_state(session, project_id)


@router.get("/state/current")
async def get_current_state(
    project_id: str, session: SessionDep, user: UserDep
) -> dict:
    """当前分支最新一份可还原快照（T=0 为 v0）。"""
    await project_service.get_project(session, project_id, str(user["id"]))
    return await load_current_state(session, project_id)


@router.get("/state/replay")
async def replay_state(
    project_id: str,
    session: SessionDep,
    user: UserDep,
    version: int | None = Query(default=None, ge=0),
    branch_no: int | None = Query(default=None, ge=1),
) -> dict:
    await project_service.get_project(session, project_id, str(user["id"]))
    if version is None:
        from app.services.state.replay import replay_current

        return await replay_current(session, project_id)
    return await replay_as_of(session, project_id, version, branch_no)


@router.get("/state/reconcile")
async def reconcile_state(project_id: str, session: SessionDep, user: UserDep) -> dict:
    await project_service.get_project(session, project_id, str(user["id"]))
    report = await reconcile(session, project_id)
    return report.model_dump(mode="json")


@router.get("/deltas")
async def get_deltas(
    project_id: str,
    session: SessionDep,
    user: UserDep,
    limit: LimitDep,
    branch_no: int | None = Query(default=None, ge=1),
    include_superseded: bool = Query(default=True),
) -> list[dict]:
    await project_service.get_project(session, project_id, str(user["id"]))
    return await list_deltas(
        session,
        project_id,
        limit=limit,
        branch_no=branch_no,
        include_superseded=include_superseded,
    )


@router.get("/deltas/{delta_id}")
async def get_delta_detail(
    project_id: str, delta_id: str, session: SessionDep, user: UserDep
) -> dict:
    await project_service.get_project(session, project_id, str(user["id"]))
    return await get_delta(session, project_id, delta_id)


@router.post("/chapters/{chapter_id}/drift/ignore")
async def ignore_drift_hint(
    project_id: str,
    chapter_id: str,
    payload: DriftIgnoreRequest,
    session: SessionDep,
    user: UserDep,
) -> dict:
    """FR-DIR-14：作者选择忽略偏航提示。不拦截、不回滚，只留痕。"""
    await project_service.get_project(session, project_id, str(user["id"]))
    return await ignore_drift(
        session,
        project_id,
        chapter_id,
        user_id=str(user["id"]),
        state_version=payload.state_version,
        note=payload.note,
    )


@router.post("/rollback/preview")
async def rollback_preview(
    project_id: str, payload: RollbackRequest, session: SessionDep, user: UserDep
) -> dict:
    await project_service.get_project(session, project_id, str(user["id"]))
    preview = await preview_rollback(session, project_id, payload.target_version)
    return preview.model_dump(mode="json")


@router.post("/rollback")
async def rollback(
    project_id: str, payload: RollbackRequest, session: SessionDep, user: UserDep
) -> dict:
    await project_service.get_project(session, project_id, str(user["id"]))
    result = await execute_rollback(
        session,
        project_id,
        payload.target_version,
        user_id=str(user["id"]),
        note=payload.note,
    )
    return result.model_dump(mode="json")
