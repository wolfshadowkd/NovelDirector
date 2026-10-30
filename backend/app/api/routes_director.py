from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.api.deps import IdempotencyKeyDep, SessionDep, UserDep
from app.schemas.contracts import CustomInput
from app.services import director as director_service
from app.services import projects as project_service

router = APIRouter(prefix="/api/projects/{project_id}", tags=["director"])


class SelectOptionBody(BaseModel):
    option_id: str
    expected_state_version: int | None = None


class CustomBody(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    expected_state_version: int | None = None


class CustomCommitBody(BaseModel):
    option_id: str
    expected_state_version: int | None = None


@router.post("/chapters/{chapter_id}/sessions", status_code=201)
async def create_session(
    project_id: str, chapter_id: str, session: SessionDep, user: UserDep
) -> dict:
    await project_service.get_project(session, project_id, str(user["id"]))
    return await director_service.create_session(
        session, project_id, chapter_id, str(user["id"])
    )


@router.get("/chapters/{chapter_id}/session")
async def get_active_chapter_session(
    project_id: str, chapter_id: str, session: SessionDep, user: UserDep
) -> dict:
    """Restores the unfinished session so leaving the desk is lossless (§15.5)."""
    await project_service.get_project(session, project_id, str(user["id"]))
    return await director_service.get_active_session(session, project_id, chapter_id)


@router.get("/sessions/{session_id}")
async def get_session(
    project_id: str, session_id: str, session: SessionDep, user: UserDep
) -> dict:
    await project_service.get_project(session, project_id, str(user["id"]))
    return await director_service.get_session_detail(session, project_id, session_id)


@router.get("/sessions/{session_id}/filtered")
async def list_filtered_options(
    project_id: str, session_id: str, session: SessionDep, user: UserDep
) -> list[dict]:
    """被硬过滤掉的选项（PRD 15.6「已过滤 N 项」抽屉）。"""
    await project_service.get_project(session, project_id, str(user["id"]))
    return await director_service.list_filtered_options(session, project_id, session_id)


@router.post("/sessions/{session_id}/options")
async def generate_options(
    project_id: str,
    session_id: str,
    session: SessionDep,
    user: UserDep,
    idem: IdempotencyKeyDep,
) -> dict:
    """返回 `{options, filtered_count, state_version, round_no, turn_id}`。

    以前返回裸数组，前端只能拿父组件 prop 猜 `state_version` 做乐观锁基准，
    提交后几乎必然误报 stale（评审 P0-3）。
    """
    await project_service.get_project(session, project_id, str(user["id"]))
    return await director_service.generate_options(
        session, project_id, session_id, str(user["id"]), idem
    )


@router.post("/sessions/{session_id}/reroll")
async def reroll_options(
    project_id: str,
    session_id: str,
    session: SessionDep,
    user: UserDep,
    idem: IdempotencyKeyDep,
) -> dict:
    await project_service.get_project(session, project_id, str(user["id"]))
    return await director_service.reroll_options(
        session, project_id, session_id, str(user["id"]), idem
    )


@router.post("/sessions/{session_id}/select")
async def select_option(
    project_id: str,
    session_id: str,
    payload: SelectOptionBody,
    session: SessionDep,
    user: UserDep,
    idem: IdempotencyKeyDep,
) -> dict:
    await project_service.get_project(session, project_id, str(user["id"]))
    result = await director_service.select_option(
        session,
        project_id,
        session_id,
        payload.option_id,
        str(user["id"]),
        expected_state_version=payload.expected_state_version,
        idempotency_key=idem,
    )
    return result.model_dump(mode="json")


@router.post("/sessions/{session_id}/custom/draft")
async def draft_custom_input(
    project_id: str,
    session_id: str,
    payload: CustomBody,
    session: SessionDep,
    user: UserDep,
) -> dict:
    """自定义推进第一步：抽取 + 硬校验 + 人话摘要，不落状态（FR-DIR-05）。"""
    await project_service.get_project(session, project_id, str(user["id"]))
    return await director_service.draft_custom_input(
        session,
        project_id,
        session_id,
        CustomInput(text=payload.text),
        str(user["id"]),
    )


@router.post("/sessions/{session_id}/custom/commit")
async def commit_custom_input(
    project_id: str,
    session_id: str,
    payload: CustomCommitBody,
    session: SessionDep,
    user: UserDep,
    idem: IdempotencyKeyDep,
) -> dict:
    """自定义推进第二步：确认草案并落库。"""
    await project_service.get_project(session, project_id, str(user["id"]))
    result = await director_service.commit_custom_option(
        session,
        project_id,
        session_id,
        payload.option_id,
        str(user["id"]),
        expected_state_version=payload.expected_state_version,
        idempotency_key=idem,
    )
    return {
        "option": result["option"],
        "commit": result["commit"].model_dump(mode="json"),
    }


@router.post("/sessions/{session_id}/custom")
async def custom_input(
    project_id: str,
    session_id: str,
    payload: CustomBody,
    session: SessionDep,
    user: UserDep,
    idem: IdempotencyKeyDep,
) -> dict:
    """一步式自定义推进（抽取 → 校验 → 落库）。界面走 draft/commit 两步。"""
    await project_service.get_project(session, project_id, str(user["id"]))
    result = await director_service.custom_input(
        session,
        project_id,
        session_id,
        CustomInput(text=payload.text),
        str(user["id"]),
        expected_state_version=payload.expected_state_version,
        idempotency_key=idem,
    )
    return {
        "option": result["option"],
        "commit": result["commit"].model_dump(mode="json"),
    }


@router.post("/options/{option_id}/preview")
async def preview_option(
    project_id: str, option_id: str, session: SessionDep, user: UserDep
) -> dict:
    await project_service.get_project(session, project_id, str(user["id"]))
    return await director_service.preview_option(
        session, project_id, option_id, str(user["id"])
    )


@router.post("/sessions/{session_id}/conclude")
async def conclude_session(
    project_id: str, session_id: str, session: SessionDep, user: UserDep
) -> dict:
    await project_service.get_project(session, project_id, str(user["id"]))
    return await director_service.conclude_session(
        session, project_id, session_id, str(user["id"])
    )
