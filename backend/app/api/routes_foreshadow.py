from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from app.api.deps import SessionDep, UserDep
from app.services import foreshadow as foreshadow_service
from app.services import projects as project_service

router = APIRouter(prefix="/api/projects/{project_id}/foreshadows", tags=["foreshadows"])


@router.get("/board")
async def get_foreshadow_board(
    project_id: str,
    session: SessionDep,
    user: UserDep,
) -> dict[str, Any]:
    await project_service.get_project(session, project_id, str(user["id"]))
    return await foreshadow_service.get_foreshadow_board(session, project_id)
