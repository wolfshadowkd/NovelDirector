from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from app.api.deps import SessionDep, UserDep
from app.schemas.contracts import (
    BibleExpandRequest,
    BibleGenerateRequest,
    BibleProposalResponse,
    LegacyOnboardingBibleResponse,
    OnboardingBibleGenerateRequest,
    OnboardingBibleResponse,
    OnboardingCompleteRequest,
    OnboardingDraftRequest,
    OnboardingPlanGenerateRequest,
    OnboardingPlanResponse,
    VolumePlanGenerateRequest,
)
from app.services import bible as bible_service
from app.services import kernel as kernel_service
from app.services import onboarding as onboarding_service
from app.services import projects as project_service
from app.services import volume_plan as volume_plan_service

router = APIRouter(prefix="/api/onboarding", tags=["onboarding"])


@router.post("/bible", response_model=BibleProposalResponse)
async def generate_bible_v0(
    project_id: str,
    payload: BibleGenerateRequest,
    session: SessionDep,
    user: UserDep,
) -> BibleProposalResponse:
    """第 3 步：按**已确认的内核**生成 Novel Bible v0（Stage 3 方案）。

    与旧的 `/generate-bible` 分开是刻意的：旧端点接受金手指与主角名、按"设定集"
    口味一次写满；这一步按方案只做「世界基础 / 规则 / 能力 / 核心人物 / 关系 /
    悬疑边界」，不写 Genesis、不写 Canon、不猜谜底。
    """
    await project_service.get_project(session, project_id, str(user["id"]))
    if payload.kernel:
        kernel = payload.kernel
    else:
        current = await kernel_service.current_kernel(session, project_id)
        kernel = current["confirmed"] or current["kernel"]

    result = await bible_service.proposal_from_kernel(
        session,
        kernel=kernel,
        user_confirmed_decisions="\n".join(payload.user_confirmed_decisions),
        additional_user_settings=payload.additional_user_settings,
        project_id=project_id,
        user_id=user.get("id"),
        blueprint_only=payload.blueprint_only,
    )
    # 生成管线直接写 `bibles` + 9 张实体表；路由负责提交（会话不会自动 commit）。
    await session.commit()
    return BibleProposalResponse(
        bible=result["bible"],
        lifecycle_status=result.get("lifecycle_status", "draft"),
        source=result.get("source", "model"),
        problems=result.get("problems", []),
        module_status=result.get("module_status") or {},
        spec_version=result.get("spec_version") or "1.0",
    )


@router.post("/bible/expand", response_model=BibleProposalResponse)
async def expand_bible(
    project_id: str,
    payload: BibleExpandRequest,
    session: SessionDep,
    user: UserDep,
) -> BibleProposalResponse:
    """只补扩写：在已有骨架上跑 Wave 1 / 2A / 2B / 2C 的任意子集。

    与 `/bible` 分开是刻意的：`/bible` 会新建一版（骨架 + 扩写），而重试不该
    动骨架——某一路偶发格式错就把整份重抽一遍，等于把已扩写好的模块再赌一次。
    """
    await project_service.get_project(session, project_id, str(user["id"]))
    if payload.kernel:
        kernel = payload.kernel
    else:
        current = await kernel_service.current_kernel(session, project_id)
        kernel = current["confirmed"] or current["kernel"]

    from app.services.bible_pipeline import build_context, expand_bible as expand

    supplement = "\n".join(
        part.strip()
        for part in (*payload.user_confirmed_decisions, payload.additional_user_settings)
        if part and part.strip()
    )
    ctx = await build_context(
        session,
        project_id,
        kernel=kernel or {},
        user_supplement=supplement,
        genesis=payload.genesis,
        opening_conditions=payload.opening_conditions,
    )
    aggregate, result = await expand(
        session, project_id, ctx, waves=payload.waves, user_id=user.get("id")
    )
    await session.commit()
    return BibleProposalResponse(
        bible=bible_service.normalize_bible(aggregate.to_legacy_dict()),
        lifecycle_status=result.get("lifecycle_status", aggregate.lifecycle_status),
        source="model",
        problems=result.get("problems", []),
        module_status=dict(aggregate.module_status),
        spec_version=aggregate.spec_version,
    )


@router.post("/generate-bible", response_model=LegacyOnboardingBibleResponse)
async def generate_bible(
    payload: OnboardingBibleGenerateRequest,
    session: SessionDep,
    user: UserDep,
) -> OnboardingBibleResponse:
    return await onboarding_service.generate_world_bible(
        session,
        payload.title,
        payload.seed_idea,
        payload.genre_primary,
        payload.platform_id,
        payload.golden_finger,
        payload.protagonist_name,
        kernel=payload.kernel,
        user_id=user.get("id"),
    )


@router.post("/generate-plan", response_model=OnboardingPlanResponse)
async def generate_plan(
    payload: OnboardingPlanGenerateRequest,
    session: SessionDep,
    user: UserDep,
) -> OnboardingPlanResponse:
    return await onboarding_service.generate_story_plan(
        session,
        payload.title,
        payload.genre_primary,
        payload.platform_id,
        payload.world_bible,
        payload.characters,
        payload.length_preset,
        str(payload.project_id) if payload.project_id else None,
        user_id=user.get("id"),
        opening_conditions=payload.opening_conditions,
        genesis=payload.genesis,
        architecture=payload.architecture,
        contract=payload.contract,
    )


@router.post("/volume-plan")
async def generate_volume_plan(
    payload: VolumePlanGenerateRequest,
    session: SessionDep,
    user: UserDep,
) -> dict[str, Any]:
    """第 6 步之后：把「全书共几卷 / 每卷目标 / 第一卷剩余章节骨架」定下来。

    这一步在架构确认之后、建书之前，因为：
    - 卷划分只能基于已确认的弧（否则弧会跟着卷一起漂）；
    - 建书时要把每一卷写成 `goals` 的 volume 行，`chapters.goal_id` 才有父可挂。
    """
    doc = await volume_plan_service.generate_volume_plan(
        session,
        architecture=payload.architecture,
        planned_chapters=payload.planned_chapters,
        story_scale=payload.story_scale,
        word_count_target=payload.word_count_target,
        chapter_word_target=payload.chapter_word_target,
        user_id=user.get("id"),
    )
    return doc.model_dump(mode="json")


@router.post("/drafts", status_code=201)
async def create_draft(
    payload: OnboardingDraftRequest,
    session: SessionDep,
    user: UserDep,
) -> dict[str, Any]:
    """Creates the `planning` row the wizard writes progress into (§15.3).

    The book shows up on the shelf as 「立项中 · 第 N 步」immediately, which is
    what makes an interrupted wizard resumable.
    """
    return await project_service.create_draft(
        session,
        str(user["id"]),
        draft_id=str(payload.draft_id) if payload.draft_id else None,
        title=payload.title,
        seed_idea=payload.seed_idea,
        genre_primary=payload.genre_primary,
        platform_id=payload.platform_id,
        step=payload.step,
        drafts=payload.drafts,
        pov_mode=payload.pov_mode,
        story_scale=payload.story_scale,
        chapter_word_target=payload.chapter_word_target,
        word_count_target=payload.word_count_target,
        opening_style=payload.opening_style,
    )


@router.post("/complete")
async def complete_onboarding(
    payload: OnboardingCompleteRequest,
    session: SessionDep,
    user: UserDep,
) -> dict[str, Any]:
    return await onboarding_service.complete_onboarding(
        session, str(user["id"]), payload
    )
