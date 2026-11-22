from __future__ import annotations

from fastapi import APIRouter

from app.api.deps import IdempotencyKeyDep, SessionDep, UserDep
from app.db.session import fetch_one
from app.schemas.contracts import (
    BeatRerenderRequest,
    BeatSpecPatch,
    ChapterPolishRequest,
    ChapterSettingsUpdate,
    FinalizeRequest,
    TransitionBeatCreateRequest,
)
from app.services import projects as project_service
from app.services import render as render_service

router = APIRouter(prefix="/api/projects/{project_id}/chapters/{chapter_id}", tags=["render"])


@router.get("")
async def get_chapter(
    project_id: str, chapter_id: str, session: SessionDep, user: UserDep
) -> dict:
    await project_service.get_project(session, project_id, str(user["id"]))
    chapter = await fetch_one(
        session,
        """
        SELECT c.*, g.title AS goal_title, g.description AS goal_description,
               g.must_happen, g.structural_completion, g.completion_detail,
               g.hook_type, g.promised_payoff
        FROM chapters c
        LEFT JOIN goals g ON g.id = c.goal_id
        WHERE c.project_id = :pid AND c.id = :cid
        """,
        pid=project_id,
        cid=chapter_id,
    )
    if not chapter:
        from app.core.errors import NotFound

        raise NotFound("chapter not found", details={"chapter_id": chapter_id})
    return chapter


@router.patch("")
async def update_chapter_settings(
    project_id: str,
    chapter_id: str,
    payload: ChapterSettingsUpdate,
    session: SessionDep,
    user: UserDep,
) -> dict:
    """Change the chapter length preset (FR-ONB-08). Only unfinalized chapters."""
    await project_service.get_project(session, project_id, str(user["id"]))
    return await render_service.update_chapter_settings(
        session, project_id, chapter_id, payload.length_preset
    )


@router.get("/render-gate")
async def get_render_gate(
    project_id: str, chapter_id: str, session: SessionDep, user: UserDep
) -> dict:
    """渲染闸门的只读判定：还差什么，前端据此禁用按钮并列缺项。"""
    await project_service.get_project(session, project_id, str(user["id"]))
    return await render_service.render_gate_report(session, project_id, chapter_id)


@router.get("/script-cards")
async def get_script_cards(
    project_id: str, chapter_id: str, session: SessionDep, user: UserDep
) -> dict:
    """FR-DIR-12：场景脚本卡——每场一卡，列 Beat 与其主呈现的状态变化。"""
    await project_service.get_project(session, project_id, str(user["id"]))
    return await render_service.list_script_cards(session, project_id, chapter_id)


@router.patch("/beats/{beat_id}/spec")
async def patch_beat_spec(
    project_id: str,
    chapter_id: str,
    beat_id: str,
    payload: BeatSpecPatch,
    session: SessionDep,
    user: UserDep,
) -> dict:
    """只许改呈现顺序与禁写项，不许改事实（PRD 15.6）。"""
    await project_service.get_project(session, project_id, str(user["id"]))
    return await render_service.patch_beat_spec(
        session, project_id, chapter_id, beat_id, payload
    )


@router.get("/versions")
async def list_versions(
    project_id: str, chapter_id: str, session: SessionDep, user: UserDep
) -> list[dict]:
    await project_service.get_project(session, project_id, str(user["id"]))
    return await render_service.list_versions(session, project_id, chapter_id)


@router.get("/versions/{version_id}")
async def get_version(
    project_id: str, chapter_id: str, version_id: str, session: SessionDep, user: UserDep
) -> dict:
    await project_service.get_project(session, project_id, str(user["id"]))
    return await render_service.get_version(session, project_id, chapter_id, version_id)


@router.post("/render")
async def render_chapter(
    project_id: str,
    chapter_id: str,
    session: SessionDep,
    user: UserDep,
    idem: IdempotencyKeyDep,
    background: bool = False,
) -> dict:
    """渲染整章。

    `background=true` 立刻返回可轮询的 `render_job_id`：一章要跑 5-12 分钟，
    同步 HTTP 请求既扛不住客户端超时，也让前端无法显示进度。默认仍走同步路径
    以便调用方与旧客户端保持兼容。
    """
    await project_service.get_project(session, project_id, str(user["id"]))
    if background:
        return await render_service.start_render_background(
            session, project_id, chapter_id, str(user["id"]), idem
        )
    return await render_service.render_chapter(
        session, project_id, chapter_id, str(user["id"]), idem
    )


@router.get("/render-job")
async def get_latest_render_job(
    project_id: str,
    chapter_id: str,
    session: SessionDep,
    user: UserDep,
) -> dict:
    """本章最近一次渲染任务（没有则返回 `{"job": null}`）。

    前端把 job_id 放在内存里，刷新就丢；这个接口让页面一进来就能恢复进度。
    """
    await project_service.get_project(session, project_id, str(user["id"]))
    job = await render_service.latest_render_job(session, project_id, chapter_id)
    return {"job": job}


@router.get("/render-jobs/{job_id}")
async def get_render_job(
    project_id: str,
    chapter_id: str,
    job_id: str,
    session: SessionDep,
    user: UserDep,
) -> dict:
    """轮询渲染任务：状态、逐拍进度、失败原因。"""
    await project_service.get_project(session, project_id, str(user["id"]))
    return await render_service.render_job_status(
        session, project_id, chapter_id, job_id
    )


@router.post("/render-jobs/{job_id}/cancel")
async def cancel_render_job(
    project_id: str,
    chapter_id: str,
    job_id: str,
    session: SessionDep,
    user: UserDep,
) -> dict:
    """作者主动终止渲染，立刻释放本章的渲染锁。"""
    await project_service.get_project(session, project_id, str(user["id"]))
    return await render_service.cancel_render_job(
        session, project_id, chapter_id, job_id, str(user["id"])
    )


@router.post("/review")
async def review_chapter(
    project_id: str, chapter_id: str, session: SessionDep, user: UserDep
) -> dict:
    await project_service.get_project(session, project_id, str(user["id"]))
    return await render_service.review_chapter(
        session, project_id, chapter_id, str(user["id"])
    )


@router.get("/reviews")
async def list_reviews(
    project_id: str, chapter_id: str, session: SessionDep, user: UserDep
) -> list[dict]:
    await project_service.get_project(session, project_id, str(user["id"]))
    return await render_service.list_reviews(session, project_id, chapter_id)


@router.post("/finalize")
async def finalize_chapter(
    project_id: str,
    chapter_id: str,
    session: SessionDep,
    user: UserDep,
    payload: FinalizeRequest | None = None,
) -> dict:
    await project_service.get_project(session, project_id, str(user["id"]))
    return await render_service.finalize_chapter(
        session,
        project_id,
        chapter_id,
        str(user["id"]),
        expected_version_vector=(payload.expected_version_vector if payload else None),
    )


@router.post("/beats/{beat_id}/rerender")
async def rerender_beat(
    project_id: str,
    chapter_id: str,
    beat_id: str,
    payload: BeatRerenderRequest,
    session: SessionDep,
    user: UserDep,
) -> dict:
    await project_service.get_project(session, project_id, str(user["id"]))
    return await render_service.rerender_beat(
        session,
        project_id,
        chapter_id,
        beat_id,
        style_preference=payload.style_preference,
        custom_instruction=payload.custom_instruction,
        user_id=str(user["id"]),
    )


@router.get("/beats/{beat_id}/takes")
async def list_beat_takes(
    project_id: str,
    chapter_id: str,
    beat_id: str,
    session: SessionDep,
    user: UserDep,
) -> list[dict]:
    await project_service.get_project(session, project_id, str(user["id"]))
    return await render_service.list_beat_takes(session, project_id, beat_id)


@router.put("/beats/{beat_id}/takes/{run_id}/adopt")
async def adopt_beat_take(
    project_id: str,
    chapter_id: str,
    beat_id: str,
    run_id: str,
    session: SessionDep,
    user: UserDep,
) -> dict:
    await project_service.get_project(session, project_id, str(user["id"]))
    return await render_service.adopt_beat_take(
        session, project_id, chapter_id, beat_id, run_id
    )


@router.post("/polish")
async def polish_chapter(
    project_id: str,
    chapter_id: str,
    payload: ChapterPolishRequest,
    session: SessionDep,
    user: UserDep,
) -> dict:
    await project_service.get_project(session, project_id, str(user["id"]))
    return await render_service.polish_chapter_content(
        session, project_id, chapter_id, payload.content, payload.reason
    )


@router.post("/beats/transition")
async def create_transition_beat(
    project_id: str,
    chapter_id: str,
    payload: TransitionBeatCreateRequest,
    session: SessionDep,
    user: UserDep,
) -> dict:
    await project_service.get_project(session, project_id, str(user["id"]))
    return await render_service.create_transition_beat(
        session, project_id, chapter_id, str(payload.scene_id) if payload.scene_id else None, payload.summary, payload.seq
    )

