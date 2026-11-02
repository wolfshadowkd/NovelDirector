from __future__ import annotations

from fastapi import APIRouter, Query

from app.api.deps import IdempotencyKeyDep, SessionDep, UserDep
from app.db.session import fetch_all, fetch_one
from app.schemas.contracts import (
    CommitRequest,
    IntentUpdate,
    NextVolumeRequest,
    ProjectUpdate,
    PurgeProjectRequest,
    SetupStateUpdate,
)
from app.services import craft
from app.services import planning as planning_service
from app.services import projects as project_service
from app.services.state.service import commit_delta

router = APIRouter(prefix="/api", tags=["projects"])


class ProjectCreateBody(project_service.ProjectCreate):
    pass


@router.get("/genres")
async def list_genres(session: SessionDep) -> list[dict]:
    return await fetch_all(
        session,
        "SELECT code, name, dimension, plugin_key, enabled_mvp, sort_order "
        "FROM genres ORDER BY dimension, sort_order",
    )


@router.get("/platforms")
async def list_platforms(session: SessionDep) -> list[dict]:
    return await fetch_all(
        session,
        "SELECT id, name, version, chapter_word_min, chapter_word_max, "
        "hook_min_score, review_pass_score FROM platform_profiles ORDER BY id",
    )


@router.post("/projects", status_code=201)
async def create_project(
    payload: project_service.ProjectCreate,
    session: SessionDep,
    user: UserDep,
) -> dict:
    return await project_service.create_project(session, str(user["id"]), payload)


@router.get("/projects")
async def list_projects(
    session: SessionDep,
    user: UserDep,
    status: str | None = Query(default=None),
    genre: str | None = Query(default=None),
    q: str | None = Query(default=None, max_length=200),
    sort: str = Query(default="updated"),
    include_archived: bool = Query(default=False),
) -> list[dict]:
    """Bookshelf listing (PRD v1.3 §15.4): filters, sort, derived card fields."""
    return await project_service.list_shelf(
        session,
        str(user["id"]),
        status=status,
        genre=genre,
        q=q,
        sort=sort,
        include_archived=include_archived,
    )


@router.get("/projects/{project_id}")
async def get_project(project_id: str, session: SessionDep, user: UserDep) -> dict:
    project = await project_service.get_project(session, project_id, str(user["id"]))
    counts = await fetch_one(
        session,
        """
        SELECT
          (SELECT count(*) FROM chapters WHERE project_id = :pid) AS chapters,
          (SELECT count(*) FROM state_deltas WHERE project_id = :pid AND status = 'committed') AS deltas,
          (SELECT count(*) FROM state_snapshots WHERE project_id = :pid) AS snapshots,
          (SELECT count(*) FROM chapter_versions WHERE project_id = :pid) AS versions
        """,
        pid=project_id,
    )
    return {"project": project, "counts": counts}


@router.patch("/projects/{project_id}")
async def update_project(
    project_id: str,
    payload: ProjectUpdate,
    session: SessionDep,
    user: UserDep,
) -> dict:
    """Rename and/or walk the status matrix (§15.4 卡片菜单)."""
    uid = str(user["id"])
    # Rename first: once archived the row is no longer editable, so a combined
    # "rename + archive" request must apply the title while it still can.
    row = None
    if payload.title:
        row = await project_service.rename_project(session, project_id, uid, payload.title)
    if payload.status:
        row = await project_service.set_project_status(session, project_id, uid, payload.status)
    return row or await project_service.get_shelf_row(session, project_id, uid)


@router.post("/projects/{project_id}/restore")
async def restore_project(project_id: str, session: SessionDep, user: UserDep) -> dict:
    """Un-archive (§15.4 从归档恢复)."""
    return await project_service.restore_project(session, project_id, str(user["id"]))


@router.post("/projects/{project_id}/purge")
async def purge_project(
    project_id: str,
    payload: PurgeProjectRequest,
    session: SessionDep,
    user: UserDep,
) -> dict:
    """彻底删除一本**已归档**的小说：章节、状态、正文版本一并消失。

    用 POST 而不是 DELETE：需要携带 `confirm_title` 让作者把书名打一遍，
    而带 body 的 DELETE 在各层代理里支持得并不一致。
    """
    return await project_service.purge_project(
        session, project_id, str(user["id"]), payload.confirm_title
    )


@router.get("/projects/{project_id}/resume")
async def resume_project(project_id: str, session: SessionDep, user: UserDep) -> dict:
    """Where "继续写作" lands: wizard step for drafts, chapter+session otherwise."""
    return await project_service.resume_target(session, project_id, str(user["id"]))


@router.put("/projects/{project_id}/setup")
async def save_setup_state(
    project_id: str,
    payload: SetupStateUpdate,
    session: SessionDep,
    user: UserDep,
) -> dict:
    """Persist wizard progress so the draft can be resumed (§15.3)."""
    return await project_service.save_setup_state(
        session,
        project_id,
        str(user["id"]),
        step=payload.step,
        total_steps=payload.total_steps,
        drafts=payload.drafts,
        title=payload.title,
    )


@router.delete("/projects/{project_id}", status_code=204)
async def archive_project(project_id: str, session: SessionDep, user: UserDep) -> None:
    await project_service.delete_project(session, project_id, str(user["id"]))


@router.get("/projects/{project_id}/bible")
async def get_bible(project_id: str, session: SessionDep, user: UserDep) -> dict:
    await project_service.get_project(session, project_id, str(user["id"]))
    return await project_service.get_bible(session, project_id)


@router.get("/projects/{project_id}/plan")
async def get_plan(project_id: str, session: SessionDep, user: UserDep) -> dict:
    await project_service.get_project(session, project_id, str(user["id"]))
    return await project_service.get_plan(session, project_id)


@router.post("/projects/{project_id}/plan/volumes")
async def plan_next_volume(
    project_id: str,
    payload: NextVolumeRequest,
    session: SessionDep,
    user: UserDep,
) -> dict:
    """滚动开卷：本卷写完后追加下一卷（章节 + 场 + 拍）。

    产品最大的承载问题是「写完一卷就没有下一卷」——规划只在 onboarding 建过一次。
    这里是受控的追加入口：上一卷未定稿时 409，`force=true` 是显式越权。
    """
    await project_service.get_project(session, project_id, str(user["id"]))
    return await planning_service.plan_next_volume(
        session, project_id, str(user["id"]), payload
    )


@router.get("/craft/taxonomy")
async def get_craft_taxonomy() -> dict:
    """钩子 / 爽点 / 拍子类型字典：前端与提示词共用同一套词。"""
    return {
        "hooks": craft.hook_catalog(),
        "payoffs": craft.payoff_catalog(),
        "beats": [
            {"code": code, "label": row["label"], "guidance": row["guidance"]}
            for code, row in craft.BEAT_TYPES.items()
        ],
    }


@router.get("/projects/{project_id}/intent")
async def get_intent(project_id: str, session: SessionDep, user: UserDep) -> dict:
    """FR-DIR-13：全书作者意图 + 当前焦点。"""
    await project_service.get_project(session, project_id, str(user["id"]))
    return await project_service.get_intent(session, project_id)


@router.patch("/projects/{project_id}/intent")
async def update_intent(
    project_id: str, payload: IntentUpdate, session: SessionDep, user: UserDep
) -> dict:
    """保存即生效，不走圣经/规划升版。"""
    return await project_service.update_intent(
        session,
        project_id,
        str(user["id"]),
        payload.author_intent,
        payload.current_focus,
    )


@router.get("/projects/{project_id}/chapters")
async def list_chapters(project_id: str, session: SessionDep, user: UserDep) -> list[dict]:
    await project_service.get_project(session, project_id, str(user["id"]))
    return await project_service.list_chapters(session, project_id)


@router.post("/projects/{project_id}/deltas")
async def commit_manual_delta(
    project_id: str,
    payload: CommitRequest,
    session: SessionDep,
    user: UserDep,
    idem: IdempotencyKeyDep,
) -> dict:
    await project_service.get_project(session, project_id, str(user["id"]))
    result = await commit_delta(
        session,
        project_id,
        payload.draft,
        user_id=str(user["id"]),
        expected_state_version=payload.expected_state_version,
        idempotency_key=idem,
    )
    return result.model_dump(mode="json")
