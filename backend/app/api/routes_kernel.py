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

from typing import Any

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


def _first(*values: Any) -> Any:
    """取第一个「有内容」的值：空串、None、空列表都算没有。"""
    for value in values:
        if value is None:
            continue
        if isinstance(value, str) and not value.strip():
            continue
        if isinstance(value, (list, tuple)) and not value:
            continue
        return value
    return None


def _tags(*values: Any) -> list[str]:
    """标签类字段：合并去重，保留首次出现的顺序。"""
    out: list[str] = []
    for value in values:
        items = value if isinstance(value, (list, tuple)) else [value]
        for item in items:
            text = str(item or "").strip()
            if text and text not in out:
                out.append(text)
    return out


@router.post("/kernel/propose")
async def propose_kernel(
    project_id: str,
    payload: KernelProposeRequest,
    session: SessionDep,
    user: UserDep,
) -> dict:
    """生成内核提案（不落库）。

    第一屏填的每一项都在这里被读出来，缺哪项就退回项目的列或平台默认值。
    以前只取了 `platform_id`，作者选的「第一人称 / 3 万字短篇」根本没进提示词，
    模型于是按长篇连载设计引擎——界面上是硬约束，提示词里却不存在。
    """
    await _owned(session, project_id, user)
    project = await fetch_one(
        session,
        "SELECT title, seed_idea, genre_primary, platform_id, pov_mode, story_scale, "
        "word_count_target, chapter_word_target, opening_style, setup_state "
        "FROM projects WHERE id = :pid",
        pid=project_id,
    )
    project = project or {}
    setup = project.get("setup_state") or {}
    drafts = (setup.get("drafts") if isinstance(setup, dict) else None) or {}
    drafts = drafts if isinstance(drafts, dict) else {}
    # 旧调用方把题材/平台塞在 user_preferences 里；新调用方给显式字段。
    prefs = payload.user_preferences if isinstance(payload.user_preferences, dict) else {}

    result = await kernel_service.propose_kernel(
        raw_idea=_first(payload.raw_idea, payload.original_idea, payload.seed_idea, project.get("seed_idea")) or "",
        constraints=_first(payload.constraints, payload.user_constraints, drafts.get("constraints"), setup.get("constraints")) or "",
        selected_genre=_first(
            payload.selected_genre, prefs.get("genre_primary"), drafts.get("genre_primary"), project.get("genre_primary")
        ),
        tone_tags=_tags(payload.tone_tags, drafts.get("tone_tags")),
        avoid_tags=_tags(payload.avoid_tags, drafts.get("avoid_tags")),
        platform_id=_first(payload.platform_id, prefs.get("platform_id"), drafts.get("platform_id"), project.get("platform_id")),
        volume_tier=_first(payload.volume_tier, drafts.get("story_scale"), project.get("story_scale")),
        target_total_words=_first(
            payload.target_total_words, drafts.get("word_count_target"), project.get("word_count_target")
        ),
        target_chapter_words=_first(
            payload.target_chapter_words, drafts.get("chapter_word_target"), project.get("chapter_word_target")
        ),
        pov_mode=_first(payload.pov_mode, drafts.get("pov_mode"), project.get("pov_mode")),
        opening_preference=_first(
            payload.opening_preference, drafts.get("opening_style"), project.get("opening_style")
        ),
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
