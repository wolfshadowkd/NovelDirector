"""Architecture v2 接口。

一组前缀统一挂在 `/api/projects/{project_id}/architecture` 下，是因为这些对象
全部属于「这本书」；分文件只会让前端多记几个前缀，权限检查也要抄四遍。

每个端点都先做归属校验（`_owned`），再交给对应服务。路由层不写业务规则：
blocking 由 `validation` 算，版本由 `documents` 算，提交由 `delta` 走唯一入口。
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.api.deps import SessionDep, UserDep
from app.core.errors import Conflict
from app.schemas.contracts import OpeningPackRequest
from app.services import projects as project_service
from app.services.arch_v2 import (
    canon,
    contract_constitution,
    delta,
    documents,
    foreshadow_manager,
    narrative,
    onboarding,
    pipeline,
    provenance,
    spec,
    unknown,
    validation,
)

router = APIRouter(
    prefix="/api/projects/{project_id}/architecture", tags=["architecture"]
)


async def _owned(session: SessionDep, project_id: str, user: UserDep) -> None:
    await project_service.get_project(session, project_id, str(user["id"]))


# ---------------------------------------------------------------------------
# 请求模型
# ---------------------------------------------------------------------------


class KernelConfirmRequest(BaseModel):
    kernel: dict[str, Any] | None = None
    version: int | None = None


class BibleConfirmRequest(BaseModel):
    document: dict[str, Any]
    change_reason: str | None = None
    #: 作者明知有缺口仍要确认（例如这一版故意不写某个道具的外观）。
    #: 默认 fail-closed：扩写期字段没补齐就拦下，别让缺口渗进正文。
    force: bool = False


class BibleWriteRequest(BaseModel):
    document: dict[str, Any]
    change_reason: str | None = None


class GenesisConfirmRequest(BaseModel):
    genesis: dict[str, Any]
    opening_conditions: dict[str, Any] | None = None


class FinalizeRequest(BaseModel):
    payload: dict[str, Any] = Field(default_factory=dict)


class ContractCompileRequest(BaseModel):
    contract_type: Literal["baseline", "structural"] = "baseline"
    persist: bool = False


class OpeningDraftRequest(BaseModel):
    """生成 t=0 开局候选：**不落库**，只是作者要挑的草案。"""

    kernel: dict[str, Any] | None = None
    preferences: list[str] = Field(default_factory=list)
    avoid: list[str] = Field(default_factory=list)
    opening_style: str | None = None
    manual_opening: str | None = None


class OpeningDraftResponse(BaseModel):
    """`POST /onboarding/opening/draft` 的返回体。"""

    proposal: dict[str, Any]
    source: Literal["model", "fallback", "fake"] = "model"
    problems: list[dict[str, Any]] = Field(default_factory=list)


class PipelineRunRequest(BaseModel):
    chapter_id: str
    stop_after: Literal["spec", "draft", "render", "commit"] = "render"
    idempotency_key: str | None = None


class DraftItemsRequest(BaseModel):
    items: list[dict[str, Any]]


class CommitRequest(BaseModel):
    idempotency_key: str | None = None


class UnknownResolveRequest(BaseModel):
    status: Literal["open", "resolved", "deferred", "rejected"] = "resolved"
    resolved_by_object_id: str | None = None


class ForeshadowPlanRequest(BaseModel):
    content: str
    importance: int = Field(default=3, ge=1, le=5)
    foreshadow_type: str = "mystery_clue"
    target_window: dict[str, Any] = Field(default_factory=dict)
    source_refs: list[Any] = Field(default_factory=list)


class ForeshadowAdvanceRequest(BaseModel):
    event_type: Literal["setup", "reinforce", "misdirect", "reveal", "payoff", "abandon"]
    chapter_id: str | None = None
    canon_event_id: str | None = None
    evidence_ref: str | None = None
    description: str | None = None


# ---------------------------------------------------------------------------
# 静态说明
# ---------------------------------------------------------------------------


@router.get("/authority")
async def authority_map(project_id: str, session: SessionDep, user: UserDep) -> dict:
    await _owned(session, project_id, user)
    return contract_constitution.authority_notes()


@router.get("/conflicts")
async def conflict_matrix(project_id: str, session: SessionDep, user: UserDep) -> dict:
    await _owned(session, project_id, user)
    return validation.conflict_notes()


# ---------------------------------------------------------------------------
# 开书四步
# ---------------------------------------------------------------------------


@router.get("/onboarding")
async def onboarding_state(project_id: str, session: SessionDep, user: UserDep) -> dict:
    await _owned(session, project_id, user)
    result = await onboarding.state(session, project_id)
    # 读指针时会顺手把 `project_doc_pointers(bible)` 与服务端版本对齐（旧项目的
    # 指针可能停在旧版本）。那是写操作，不提交就白做，下一页还要再修一次。
    await session.commit()
    return result


@router.post("/onboarding/kernel/confirm")
async def onboarding_kernel(
    project_id: str,
    payload: KernelConfirmRequest,
    session: SessionDep,
    user: UserDep,
) -> dict:
    await _owned(session, project_id, user)
    return await onboarding.confirm_kernel(
        session,
        project_id,
        user_id=str(user["id"]),
        kernel=payload.kernel,
        version=payload.version,
    )


@router.post("/onboarding/bible/confirm")
async def onboarding_bible(
    project_id: str,
    payload: BibleConfirmRequest,
    session: SessionDep,
    user: UserDep,
) -> dict:
    await _owned(session, project_id, user)
    return await onboarding.confirm_bible(
        session,
        project_id,
        user_id=str(user["id"]),
        document=payload.document,
        change_reason=payload.change_reason,
        force=payload.force,
    )


@router.post("/onboarding/opening/draft", response_model=OpeningDraftResponse)
async def onboarding_opening_draft(
    project_id: str,
    payload: OpeningDraftRequest,
    session: SessionDep,
    user: UserDep,
) -> OpeningDraftResponse:
    await _owned(session, project_id, user)
    result = await onboarding.propose_opening(
        session,
        project_id,
        user_id=str(user["id"]),
        kernel=payload.kernel,
        preferences=payload.preferences,
        avoid=payload.avoid,
        opening_style=payload.opening_style,
        manual_opening=payload.manual_opening,
    )
    return OpeningDraftResponse.model_validate(result)


@router.post("/onboarding/opening/pack")
async def onboarding_opening_pack(
    project_id: str,
    payload: OpeningPackRequest,
    session: SessionDep,
    user: UserDep,
) -> dict:
    """选定一张 t=0 卡后，一次生成开局包：最小 Bible 骨架 + Genesis。"""
    await _owned(session, project_id, user)
    return await onboarding.build_opening_pack(
        session,
        project_id,
        user_id=str(user["id"]),
        option=payload.option,
        manual_opening=payload.manual_opening,
        kernel=payload.kernel,
        opening_style=payload.opening_style,
        variation_axis=payload.variation_axis,
        force=payload.force,
    )


@router.post("/onboarding/genesis/confirm")
async def onboarding_genesis(
    project_id: str,
    payload: GenesisConfirmRequest,
    session: SessionDep,
    user: UserDep,
) -> dict:
    await _owned(session, project_id, user)
    return await onboarding.confirm_genesis(
        session,
        project_id,
        genesis=payload.genesis,
        opening_conditions=payload.opening_conditions,
    )


@router.post("/onboarding/finalize")
async def onboarding_finalize(
    project_id: str,
    payload: FinalizeRequest,
    session: SessionDep,
    user: UserDep,
) -> dict:
    await _owned(session, project_id, user)
    return await onboarding.finalize(
        session, project_id, user_id=str(user["id"]), payload=payload.payload
    )


@router.post("/contract/compile")
async def compile_contract(
    project_id: str,
    payload: ContractCompileRequest,
    session: SessionDep,
    user: UserDep,
) -> dict:
    await _owned(session, project_id, user)
    return await onboarding.contract_preview(
        session, project_id, contract_type=payload.contract_type
    )


class ContractConfirmStepPayload(BaseModel):
    contract: dict[str, Any]


@router.post("/contract/confirm-step")
async def confirm_contract_step(
    project_id: str,
    payload: ContractConfirmStepPayload,
    session: SessionDep,
    user: UserDep,
) -> dict:
    await _owned(session, project_id, user)
    return await onboarding.confirm_contract(
        session, project_id, contract=payload.contract
    )



# ---------------------------------------------------------------------------
# Bible（一级文档）
# ---------------------------------------------------------------------------


@router.get("/bible")
async def get_bible(project_id: str, session: SessionDep, user: UserDep) -> dict:
    await _owned(session, project_id, user)
    current = await documents.current_bible(session, project_id)
    confirmed = await documents.current_bible(session, project_id, confirmed_only=True)
    return {
        "current": current,
        "confirmed": confirmed,
        "has_draft": bool(
            current and (not confirmed or current["version"] != confirmed["version"])
        ),
    }


@router.put("/bible")
async def write_bible(
    project_id: str,
    payload: BibleWriteRequest,
    session: SessionDep,
    user: UserDep,
) -> dict:
    await _owned(session, project_id, user)
    return await documents.write_bible_document(
        session,
        project_id,
        payload.document,
        status="draft",
        source="author_edit",
        change_reason=payload.change_reason,
        user_id=str(user["id"]),
    )


@router.post("/bible/confirm")
async def confirm_bible(project_id: str, session: SessionDep, user: UserDep) -> dict:
    await _owned(session, project_id, user)
    result = await documents.confirm_bible_document(
        session, project_id, user_id=str(user["id"])
    )
    await unknown.refresh(session, project_id)
    return result


# ---------------------------------------------------------------------------
# Chapter Spec
# ---------------------------------------------------------------------------


@router.get("/specs")
async def list_specs(project_id: str, session: SessionDep, user: UserDep) -> dict:
    await _owned(session, project_id, user)
    return {"items": await spec.list_specs(session, project_id)}


@router.get("/specs/{chapter_id}")
async def get_spec(
    project_id: str, chapter_id: str, session: SessionDep, user: UserDep
) -> dict:
    await _owned(session, project_id, user)
    current = await spec.get_spec(session, project_id, chapter_id)
    if not current:
        raise Conflict(
            "chapter spec not found", details={"chapter_id": chapter_id}
        )
    return current


@router.post("/specs/{chapter_id}/compile")
async def compile_spec(
    project_id: str, chapter_id: str, session: SessionDep, user: UserDep
) -> dict:
    await _owned(session, project_id, user)
    result = await spec.compile_spec(
        session, project_id, chapter_id=chapter_id, user_id=str(user["id"])
    )
    await unknown.refresh(session, project_id)
    return result


@router.post("/specs/{chapter_id}/approve")
async def approve_spec(
    project_id: str, chapter_id: str, session: SessionDep, user: UserDep
) -> dict:
    await _owned(session, project_id, user)
    return await spec.approve_spec(session, project_id, chapter_id)


# ---------------------------------------------------------------------------
# Delta Draft / Validation
# ---------------------------------------------------------------------------


@router.get("/drafts/{draft_id}")
async def get_draft(
    project_id: str, draft_id: str, session: SessionDep, user: UserDep
) -> dict:
    await _owned(session, project_id, user)
    return await delta.get_draft(session, project_id, draft_id)


@router.put("/drafts/{draft_id}/items")
async def update_draft_items(
    project_id: str,
    draft_id: str,
    payload: DraftItemsRequest,
    session: SessionDep,
    user: UserDep,
) -> dict:
    await _owned(session, project_id, user)
    return await delta.update_draft_items(
        session, project_id, draft_id, items=payload.items
    )


@router.post("/drafts/{draft_id}/approve")
async def approve_draft(
    project_id: str, draft_id: str, session: SessionDep, user: UserDep
) -> dict:
    await _owned(session, project_id, user)
    return await delta.approve_draft(session, project_id, draft_id)


@router.post("/drafts/{draft_id}/commit")
async def commit_draft(
    project_id: str,
    draft_id: str,
    payload: CommitRequest,
    session: SessionDep,
    user: UserDep,
) -> dict:
    await _owned(session, project_id, user)
    return await pipeline.approve_and_commit(
        session,
        project_id,
        draft_id=draft_id,
        user_id=str(user["id"]),
        idempotency_key=payload.idempotency_key,
    )


@router.get("/validations")
async def recent_validations(
    project_id: str, session: SessionDep, user: UserDep, limit: int = 20
) -> dict:
    await _owned(session, project_id, user)
    return {"items": await validation.recent(session, project_id, limit=limit)}


@router.get("/validations/{run_id}")
async def get_validation(
    project_id: str, run_id: str, session: SessionDep, user: UserDep
) -> dict:
    await _owned(session, project_id, user)
    return await validation.get_validation(session, project_id, run_id)


# ---------------------------------------------------------------------------
# 流水线
# ---------------------------------------------------------------------------


@router.get("/pipeline/pending")
async def pending_chapters(project_id: str, session: SessionDep, user: UserDep) -> dict:
    await _owned(session, project_id, user)
    return {"items": await pipeline.pending_chapters(session, project_id)}


@router.get("/pipeline/{chapter_id}")
async def pipeline_status(
    project_id: str, chapter_id: str, session: SessionDep, user: UserDep
) -> dict:
    await _owned(session, project_id, user)
    return await pipeline.status(session, project_id, chapter_id)


@router.post("/pipeline/run")
async def pipeline_run(
    project_id: str,
    payload: PipelineRunRequest,
    session: SessionDep,
    user: UserDep,
) -> dict:
    await _owned(session, project_id, user)
    return await pipeline.run(
        session,
        project_id,
        chapter_id=payload.chapter_id,
        user_id=str(user["id"]),
        stop_after=payload.stop_after,
        idempotency_key=payload.idempotency_key,
    )


# ---------------------------------------------------------------------------
# Canon / Provenance / Unknown / Narrative
# ---------------------------------------------------------------------------


@router.get("/canon/events")
async def list_canon_events(
    project_id: str, session: SessionDep, user: UserDep, limit: int = 100
) -> dict:
    await _owned(session, project_id, user)
    return {
        "items": await canon.list_events(session, project_id, limit=limit),
        "count": await canon.event_count(session, project_id),
    }


@router.get("/provenance")
async def list_provenance(
    project_id: str,
    session: SessionDep,
    user: UserDep,
    status: str = "stale",
) -> dict:
    await _owned(session, project_id, user)
    return {
        "edges": await provenance.affected(session, project_id, status=status),
        "stale": await provenance.stale_targets(session, project_id),
    }


@router.get("/unknown")
async def list_unknown(
    project_id: str,
    session: SessionDep,
    user: UserDep,
    status: str | None = "open",
) -> dict:
    await _owned(session, project_id, user)
    return {
        "items": await unknown.list_items(session, project_id, status=status),
    }


@router.post("/unknown/refresh")
async def refresh_unknown(project_id: str, session: SessionDep, user: UserDep) -> dict:
    await _owned(session, project_id, user)
    return await unknown.refresh(session, project_id)


@router.post("/unknown/{unknown_id}/resolve")
async def resolve_unknown(
    project_id: str,
    unknown_id: str,
    payload: UnknownResolveRequest,
    session: SessionDep,
    user: UserDep,
) -> dict:
    await _owned(session, project_id, user)
    return await unknown.resolve(
        session,
        project_id,
        unknown_id,
        resolved_by_object_id=payload.resolved_by_object_id,
        status=payload.status,
    )


@router.get("/narrative")
async def narrative_snapshot(project_id: str, session: SessionDep, user: UserDep) -> dict:
    await _owned(session, project_id, user)
    return await narrative.snapshot(session, project_id)


@router.post("/narrative/recompute")
async def recompute_narrative(project_id: str, session: SessionDep, user: UserDep) -> dict:
    await _owned(session, project_id, user)
    signals = await narrative.recompute(session, project_id)
    return {"signals": signals}


# ---------------------------------------------------------------------------
# Foreshadow
# ---------------------------------------------------------------------------


@router.get("/foreshadows")
async def list_foreshadows(project_id: str, session: SessionDep, user: UserDep) -> dict:
    await _owned(session, project_id, user)
    return {"items": await foreshadow_manager.list_foreshadows(session, project_id)}


@router.post("/foreshadows")
async def plan_foreshadow(
    project_id: str,
    payload: ForeshadowPlanRequest,
    session: SessionDep,
    user: UserDep,
) -> dict:
    await _owned(session, project_id, user)
    return await foreshadow_manager.plan_foreshadow(
        session,
        project_id,
        content=payload.content,
        importance=payload.importance,
        foreshadow_type=payload.foreshadow_type,
        target_window=payload.target_window,
        source_refs=payload.source_refs,
    )


@router.post("/foreshadows/{foreshadow_id}/advance")
async def advance_foreshadow(
    project_id: str,
    foreshadow_id: str,
    payload: ForeshadowAdvanceRequest,
    session: SessionDep,
    user: UserDep,
) -> dict:
    await _owned(session, project_id, user)
    return await foreshadow_manager.advance(
        session,
        project_id,
        foreshadow_id=foreshadow_id,
        event_type=payload.event_type,
        chapter_id=payload.chapter_id,
        canon_event_id=payload.canon_event_id,
        evidence_ref=payload.evidence_ref,
        description=payload.description,
    )


@router.get("/foreshadows/{foreshadow_id}/evidence")
async def foreshadow_evidence(
    project_id: str, foreshadow_id: str, session: SessionDep, user: UserDep
) -> dict:
    await _owned(session, project_id, user)
    return {
        "items": await foreshadow_manager.evidence(session, project_id, foreshadow_id)
    }
