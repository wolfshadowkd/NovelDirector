"""故事内核（Story Kernel）的读写接口。

三条边界：
- 当前内核就存在 `projects` 的 Kernel 列里（§6.1），历史版本存在
  `project_snapshots(kind='kernel')`。版本只在「确认」时前进，草稿原地覆盖
  不刷版本（否则版本历史会变成作者的输入历史）。
- 确认内核 = 同时落一份由它派生的契约。两件事在同一事务里，
  不允许出现「身份换了、尺子还是旧的」。
- 派生是纯函数，接口只负责把结果原样返回给前端预览，不在路由里拼条款。
"""

from __future__ import annotations

from fastapi import APIRouter

from app.api.deps import SessionDep, UserDep
from app.db.session import fetch_one
from app.schemas.contracts import KernelProposeRequest, KernelSaveRequest
from app.services import contract as contract_service
from app.services import kernel as kernel_service
from app.services import projects as project_service

router = APIRouter(prefix="/api/projects/{project_id}", tags=["narrativeos"])


async def _owned(session: SessionDep, project_id: str, user: UserDep) -> None:
    await project_service.get_project(session, project_id, str(user["id"]))


@router.get("/kernel")
async def get_kernel(project_id: str, session: SessionDep, user: UserDep) -> dict:
    await _owned(session, project_id, user)
    current = await kernel_service.current_kernel(session, project_id)
    versions = await kernel_service.kernel_versions(session, project_id)
    return {
        # kernel = projects 列里的当前内容，作者可能刚改过还没确认
        "kernel": current["kernel"],
        # active = 已确认的那一版（第 version 版快照）；从没确认过为 null
        "active": current["confirmed"],
        # draft 只在「列里的内容与已确认版本不一致」时给，避免前端拿两份
        # 一模一样的内核去判断该显示哪个
        "draft": current["kernel"] if current["has_draft"] else None,
        "version": current["version"],
        "confirmed": current["version"] > 0,
        "has_draft": current["has_draft"],
        "versions": versions,
        # 预览用：没有内核时给一份空骨架，前端表单不用自己造结构。
        "blank": kernel_service.blank_kernel(),
    }


@router.post("/kernel/propose")
async def propose_kernel(
    project_id: str,
    payload: KernelProposeRequest,
    session: SessionDep,
    user: UserDep,
) -> dict:
    await _owned(session, project_id, user)
    project = await fetch_one(
        session,
        "SELECT title, seed_idea, genre_primary, platform_id, setup_state "
        "FROM projects WHERE id = :pid",
        pid=project_id,
    )
    setup = (project or {}).get("setup_state") or {}
    drafts = setup.get("drafts") if isinstance(setup, dict) else {}
    drafts = drafts if isinstance(drafts, dict) else {}
    preferences = payload.user_preferences
    if preferences is None:
        preferences = {
            "genre_primary": (project or {}).get("genre_primary"),
            "platform_id": (project or {}).get("platform_id"),
        }
    constraints = payload.user_constraints
    if constraints is None:
        constraints = drafts.get("constraints") or ""

    result = await kernel_service.propose_kernel(
        original_idea=payload.original_idea
        or payload.seed_idea
        or (project or {}).get("seed_idea")
        or "",
        user_preferences=preferences,
        user_constraints=constraints,
        session=session,
        user_id=str(user["id"]),
    )
    # 提议只是预览：不落库。条款是纯函数结果，这里一并给前端，
    # 免得它拿到 undefined 再去 .filter。
    return {**result, "clauses": kernel_service.derive_clauses(result["kernel"])}


@router.post("/kernel/derive")
async def derive_clauses(
    project_id: str,
    payload: KernelSaveRequest,
    session: SessionDep,
    user: UserDep,
) -> dict:
    """纯预览：把这份内核派生出的条款算出来，**不落库**。

    开书向导里作者每改一个字都要看到「这会导致哪条规则」变，而落库一次就
    多一个版本、多一份契约。派生是纯函数，这里就让它保持无副作用。
    """
    await _owned(session, project_id, user)
    kernel, problems = kernel_service.normalize_kernel(payload.kernel)
    clauses = kernel_service.derive_clauses(kernel)
    return {
        "kernel": kernel,
        "problems": problems,
        "clauses": clauses,
        "judgeable": len([c for c in clauses if contract_service.evaluator_key(c)]),
    }


@router.post("/kernel", status_code=201)
async def save_kernel(
    project_id: str,
    payload: KernelSaveRequest,
    session: SessionDep,
    user: UserDep,
) -> dict:
    await _owned(session, project_id, user)
    return await kernel_service.save_kernel(
        session,
        project_id,
        payload.kernel,
        source=kernel_service.SOURCE_AUTHOR,
        protagonist_id=payload.protagonist_id,
    )


@router.post("/kernel/{version}/confirm")
async def confirm_kernel(
    project_id: str,
    version: int,
    session: SessionDep,
    user: UserDep,
    confirm_contract: bool = True,
) -> dict:
    """确认内核。路径里的 `version` 是**乐观锁**：客户端带上它看到的版本号，
    对不上返回 409，不拿旧界面覆盖别人刚确认的身份。"""
    await _owned(session, project_id, user)
    return await kernel_service.confirm_kernel(
        session,
        project_id,
        version=version,
        user_id=str(user["id"]),
        contract_status=("confirmed" if confirm_contract else "draft"),
    )
