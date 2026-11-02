from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from app.api.deps import SessionDep, UserDep
from app.schemas.contracts import (
    OnboardingAnalyzeRequest,
    OnboardingAnalyzeResponse,
    OnboardingBibleGenerateRequest,
    OnboardingBibleResponse,
    OnboardingCompleteRequest,
    OnboardingDraftRequest,
    OnboardingMarketFitRequest,
    OnboardingMarketFitResponse,
    OnboardingPlanGenerateRequest,
    OnboardingPlanResponse,
)
from app.services import onboarding as onboarding_service
from app.services import projects as project_service

router = APIRouter(prefix="/api/onboarding", tags=["onboarding"])


@router.get("/benchmarks")
async def list_benchmarks(
    session: SessionDep,
    platform_id: str | None = None,
    genre_primary: str | None = None,
) -> list[dict[str, Any]]:
    return await onboarding_service.list_benchmarks(session, platform_id, genre_primary)


@router.post("/analyze", response_model=OnboardingAnalyzeResponse)
async def analyze_idea(
    payload: OnboardingAnalyzeRequest,
    session: SessionDep,
    user: UserDep,
) -> OnboardingAnalyzeResponse:
    return await onboarding_service.analyze_idea(
        session,
        payload.idea,
        payload.genre_primary,
        payload.platform_id,
        user_id=user.get("id"),
    )


@router.post("/market-fit", response_model=OnboardingMarketFitResponse)
async def evaluate_market_fit(
    payload: OnboardingMarketFitRequest,
    session: SessionDep,
    user: UserDep,
) -> OnboardingMarketFitResponse:
    return await onboarding_service.evaluate_market_fit(
        session,
        payload.idea_summary,
        payload.genre_primary,
        payload.platform_id,
        payload.benchmark_work_id,
        user_id=user.get("id"),
    )


@router.post("/generate-bible", response_model=OnboardingBibleResponse)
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
    )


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
