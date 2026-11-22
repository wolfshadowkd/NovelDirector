"""契约、运行时与豁免的读写接口。

三条边界：
- 契约的规则只有一份，存在圣经里；改规则不升版，确认才 +1 并存引用式快照。
  所以没有「另存一版」的接口，只有「写规则」和「确认当前规则」。
- 运行时没有人工写入口：只能读投影，或把「现在」固化成新的 T=0 基线
  （换开局 = 新基线/新分支，不是改历史）。
- 豁免必须先写理由，并绑定规则与范围；没有这些字段的豁免不允许创建。
"""

from __future__ import annotations

from fastapi import APIRouter

from app.api.deps import SessionDep, UserDep
from app.schemas.contracts import (
    BaselineCreateRequest,
    ContractCreateRequest,
    WaiverCreateRequest,
)
from app.services import contract as contract_service
from app.services import projects as project_service
from app.services import runtime as runtime_service

router = APIRouter(prefix="/api/projects/{project_id}", tags=["narrativeos"])


async def _owned(session: SessionDep, project_id: str, user: UserDep) -> None:
    await project_service.get_project(session, project_id, str(user["id"]))


@router.get("/contract")
async def get_contract(project_id: str, session: SessionDep, user: UserDep) -> dict:
    """契约 = 圣经里的规则 + 已确认版本。

    `rules` 是当前内容（可能含未确认的草稿），`active` 是**生效**的那一版
    （快照引用 + 圣经正文）。两者不一致时 `has_draft` 为真。
    """
    await _owned(session, project_id, user)
    current = await contract_service.current_contract(session, project_id)
    active = await contract_service.active_contract(session, project_id)
    clauses = (active or {}).get("clauses") or current["clauses"]
    return {
        "rules": current["rules"],
        "clauses": current["clauses"],
        "version": current["version"],
        "has_draft": current["has_draft"],
        "active": active,
        "latest_version": current["version"],
        "tiers": contract_service.tier_summary(clauses),
        "tier_labels": contract_service.TIER_LABELS,
        "validation": current["validation"],
        "confirmed": active is not None,
        "blank": current["blank"],
    }


@router.get("/contract/versions")
async def list_contract_versions(
    project_id: str, session: SessionDep, user: UserDep
) -> list[dict]:
    await _owned(session, project_id, user)
    return await contract_service.contract_versions(session, project_id)


@router.post("/contract", status_code=201)
async def create_contract(
    project_id: str,
    payload: ContractCreateRequest,
    session: SessionDep,
    user: UserDep,
) -> dict:
    """写入规则。`confirm=false` 时只是改圣经（不升版），确认才 +1 并存快照。"""
    await _owned(session, project_id, user)
    rules = [rule.model_dump(mode="json") for rule in payload.all_rules]
    return await contract_service.create_contract(
        session,
        project_id,
        rules,
        source=payload.source,
        status=(
            contract_service.STATUS_CONFIRMED
            if payload.confirm
            else contract_service.STATUS_PROPOSED
        ),
        user_id=str(user["id"]),
        effective_from_chapter=payload.effective_from_chapter,
        effective_to_chapter=payload.effective_to_chapter,
    )


@router.post("/contract/{version}/confirm")
async def confirm_contract(
    project_id: str, version: int, session: SessionDep, user: UserDep
) -> dict:
    await _owned(session, project_id, user)
    return await contract_service.confirm_contract(
        session, project_id, version, str(user["id"])
    )


@router.get("/runtime")
async def get_runtime(project_id: str, session: SessionDep, user: UserDep) -> dict:
    await _owned(session, project_id, user)
    return await runtime_service.get_runtime(session, project_id)


@router.get("/runtime/baselines")
async def list_baselines(
    project_id: str, session: SessionDep, user: UserDep
) -> list[dict]:
    await _owned(session, project_id, user)
    return await runtime_service.list_baselines(session, project_id)


@router.post("/runtime/baselines", status_code=201)
async def create_baseline(
    project_id: str,
    payload: BaselineCreateRequest,
    session: SessionDep,
    user: UserDep,
) -> dict:
    """把当前状态固化成新的 T=0 基线（开新分支/换开局时使用）。"""
    await _owned(session, project_id, user)
    return await runtime_service.create_baseline(
        session,
        project_id,
        user_id=str(user["id"]),
        status="confirmed",
        source_refs={**payload.source_refs, "origin": "author"},
    )


@router.get("/runtime/version-vector")
async def version_vector(project_id: str, session: SessionDep, user: UserDep) -> dict:
    await _owned(session, project_id, user)
    return await runtime_service.version_vector(session, project_id)


@router.get("/gates")
async def list_gate_results(
    project_id: str,
    session: SessionDep,
    user: UserDep,
    chapter_id: str | None = None,
    limit: int = 20,
) -> list[dict]:
    """闸门结果制品（新到旧）。

    回答的是「这条正文当时是按哪一版规则、哪一版判定器过的」，不是「现在能不能过」。
    后者要重跑一次闸门，得到的是今天的答案。
    """
    await _owned(session, project_id, user)
    return await contract_service.list_gate_results(
        session, project_id, chapter_id=chapter_id, limit=limit
    )


@router.get("/waivers")
async def list_waivers(project_id: str, session: SessionDep, user: UserDep) -> list[dict]:
    await _owned(session, project_id, user)
    return await contract_service.list_waivers(session, project_id)


@router.post("/waivers", status_code=201)
async def create_waiver(
    project_id: str,
    payload: WaiverCreateRequest,
    session: SessionDep,
    user: UserDep,
) -> dict:
    await _owned(session, project_id, user)
    return await contract_service.create_waiver(
        session,
        project_id,
        gate=payload.gate,
        rule_key=payload.rule_key,
        scope=payload.scope,
        reason=payload.reason,
        user_id=str(user["id"]),
        expires_at=payload.expires_at,
    )


@router.post("/waivers/{waiver_id}/revoke")
async def revoke_waiver(
    project_id: str, waiver_id: str, session: SessionDep, user: UserDep
) -> dict:
    await _owned(session, project_id, user)
    return await contract_service.revoke_waiver(session, project_id, waiver_id)
