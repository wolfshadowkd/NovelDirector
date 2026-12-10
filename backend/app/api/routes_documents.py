from __future__ import annotations

from typing import Any
from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import UserDep
from app.db.session import get_session
from app.schemas.document_envelope import (
    AddEntitiesRequest,
    AiReviseRequest,
    ApplyRevisionRequest,
    AuditReport,
    ConfirmDocRequest,
    DecisionProposeRequest,
    DecisionProposeResponse,
    DispatchRequest,
    DocType,
    FieldPatchRequest,
    ResetDraftRequest,
    RevisionPreview,
    WarningFixRequest,
)
from app.services import document_envelope as doc_service
from app.services import genesis as genesis_service
from app.services import projects as project_service
from app.services import warning_fix as warning_fix_service

router = APIRouter(prefix="/api/projects/{project_id}/docs", tags=["documents"])
decision_router = APIRouter(prefix="/api/projects/{project_id}/decisions", tags=["decisions"])


@router.get("/{doc_type}")
async def get_document_envelope(
    project_id: str,
    doc_type: DocType,
    user: UserDep,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await project_service.get_project(session, project_id, str(user["id"]))
    # 必须先对齐指针：bible 的新版本由生成管线直接写进 `bibles`，指针可能还停在
    # 旧版本上。读裸指针会拿到骨架，前端「扩写完成但页面没更新」就是这么来的。
    pointer = await doc_service.get_working_pointer(session, project_id, doc_type)
    envelope = await doc_service.get_envelope_version(
        session, project_id, doc_type, pointer.working_version
    )
    # 对齐本身是写操作，GET 也要提交，否则旧项目的错位指针永远修不回来。
    await session.commit()
    # 审计结论已经落在 audit_cache 里：刷新页面要能恢复提示区，而不是让作者
    # 再等一次几十秒的 LLM 审计。内容指纹变了就返回 None（过期结论不展示）。
    # Bible 的指纹包含 Genesis，所以这里也要取一次已确认的初始状态。
    audit = None
    if envelope and envelope.audit_cache:
        genesis_document = (
            await genesis_service.get_genesis(session, project_id)
            if doc_type == "bible"
            else None
        )
        audit = doc_service.report_from_cache(envelope, genesis_document)
    return {
        "pointer": pointer.model_dump(),
        "envelope": envelope.model_dump() if envelope else None,
        "audit": audit.model_dump() if audit else None,
    }


@router.put("/{doc_type}/draft")
async def reset_working_draft_endpoint(
    project_id: str,
    doc_type: DocType,
    req: ResetDraftRequest,
    user: UserDep,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await project_service.get_project(session, project_id, str(user["id"]))
    envelope = await doc_service.reset_working_draft(
        session, project_id, doc_type, req.data, req.user_supplements
    )
    await session.commit()
    pointer = await doc_service.get_or_create_pointer(session, project_id, doc_type)
    return {
        "pointer": pointer.model_dump(),
        "envelope": envelope.model_dump(),
    }


@router.patch("/{doc_type}/field")
async def patch_document_field(
    project_id: str,
    doc_type: DocType,
    req: FieldPatchRequest,
    user: UserDep,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await project_service.get_project(session, project_id, str(user["id"]))
    envelope, hints = await doc_service.patch_field(
        session, project_id, doc_type, req
    )
    await session.commit()
    pointer = await doc_service.get_or_create_pointer(session, project_id, doc_type)
    return {
        "pointer": pointer.model_dump(),
        "envelope": envelope.model_dump(),
        "reference_hints": hints,
    }


@router.post("/{doc_type}/field/ai-revise", response_model=RevisionPreview)
async def ai_revise_document_field(
    project_id: str,
    doc_type: DocType,
    req: AiReviseRequest,
    user: UserDep,
    session: AsyncSession = Depends(get_session),
) -> RevisionPreview:
    await project_service.get_project(session, project_id, str(user["id"]))
    preview = await doc_service.ai_revise_field(
        session, project_id, doc_type, req
    )
    await session.commit()
    return preview


@router.post("/{doc_type}/field/apply-revision")
async def apply_document_revision(
    project_id: str,
    doc_type: DocType,
    req: ApplyRevisionRequest,
    user: UserDep,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await project_service.get_project(session, project_id, str(user["id"]))
    envelope = await doc_service.apply_revision(
        session, project_id, doc_type, req
    )
    await session.commit()
    pointer = await doc_service.get_or_create_pointer(session, project_id, doc_type)
    return {
        "pointer": pointer.model_dump(),
        "envelope": envelope.model_dump(),
    }


@router.post("/{doc_type}/audit", response_model=AuditReport)
async def audit_document_endpoint(
    project_id: str,
    doc_type: DocType,
    user: UserDep,
    force: bool = False,
    session: AsyncSession = Depends(get_session),
) -> AuditReport:
    """跑一次语义审计。

    `?force=true` 跳过审计缓存：作者点「运行语义审计」时用这个，否则内容没变时
    会 0ms 返回同一份缓存结论，看上去就是按钮没反应。
    """
    await project_service.get_project(session, project_id, str(user["id"]))
    report = await doc_service.audit_document(
        session, project_id, doc_type, force=force
    )
    await session.commit()
    return report


@router.post("/{doc_type}/warnings/fix")
async def fix_document_warnings(
    project_id: str,
    doc_type: DocType,
    req: WarningFixRequest,
    user: UserDep,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """一键修复当前审计的软警告；只改警告点名的字段，改完立刻复审。"""
    await project_service.get_project(session, project_id, str(user["id"]))
    envelope, result = await warning_fix_service.fix_audit_warnings(
        session, project_id, doc_type, req
    )
    await session.commit()
    pointer = await doc_service.get_or_create_pointer(session, project_id, doc_type)
    return {
        "pointer": pointer.model_dump(),
        "envelope": envelope.model_dump(),
        "fix": result.model_dump(),
    }


@router.post("/{doc_type}/conflicts/fix")
async def fix_document_conflicts(
    project_id: str,
    doc_type: DocType,
    req: WarningFixRequest,
    user: UserDep,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """一键修复当前审计的**硬冲突**。

    硬冲突原来只有「报给你看」这一条路：作者得自己照着 issue 描述逐字改字段，
    改完再手动点一次审计，才知道有没有改对。这里让它和软警告走同一条流水线——
    模型给编辑清单，引擎逐条校验后写入，写完立刻复审。
    """
    await project_service.get_project(session, project_id, str(user["id"]))
    envelope, result = await warning_fix_service.fix_audit_warnings(
        session, project_id, doc_type, req.model_copy(update={"scope": "blocking"})
    )
    await session.commit()
    pointer = await doc_service.get_or_create_pointer(session, project_id, doc_type)
    return {
        "pointer": pointer.model_dump(),
        "envelope": envelope.model_dump(),
        "fix": result.model_dump(),
    }


@router.get("/{doc_type}/dispatch")
async def list_dispatch_candidates(
    project_id: str,
    doc_type: DocType,
    user: UserDep,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """列出「已声明但还没登台」的实体，供导演台/作者把它们请上台。

    只对 Bible 有意义：其它文档没有生命周期概念。
    """
    from app.services import bible_dispatch, bible_store

    await project_service.get_project(session, project_id, str(user["id"]))
    if doc_type != "bible":
        return {"modules": {}}
    document = await bible_store.load_document(session, project_id)
    return {
        "modules": {
            module: bible_dispatch.inactive_entities(document, module)
            for module in bible_dispatch.DISPATCHABLE_MODULES
        }
    }


@router.post("/{doc_type}/dispatch")
async def dispatch_entity(
    project_id: str,
    doc_type: DocType,
    req: DispatchRequest,
    user: UserDep,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """把一个未登台的实体请上舞台（补全 → 审计 → 落库）。

    审计有硬冲突时**不上场**：实体保持 inactive，结论原样返回给作者看。
    这是"新增/修改必须过审计"在调度入口上的落实。
    """
    from app.services import bible_dispatch

    await project_service.get_project(session, project_id, str(user["id"]))
    if doc_type != "bible":
        from app.core.errors import HardValidationFailed

        raise HardValidationFailed("只有故事圣经支持实体调度")
    result = await bible_dispatch.schedule(
        session,
        project_id,
        module=req.module,
        entity_id=req.entity_id,
        user_id=str(user["id"]),
    )
    await session.commit()
    envelope = await doc_service.get_working_envelope(session, project_id, doc_type)
    pointer = await doc_service.get_or_create_pointer(session, project_id, doc_type)
    return {
        "ok": result["ok"],
        "missing": result["missing"],
        "audit": result["audit"].model_dump() if result["audit"] else None,
        "envelope": envelope.model_dump() if envelope else None,
        "pointer": pointer.model_dump(),
    }


@router.post("/{doc_type}/entities")
async def add_entities_endpoint(
    project_id: str,
    doc_type: DocType,
    req: AddEntitiesRequest,
    user: UserDep,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """往故事圣经里**新增**实体（不改任何已有行）。

    新增直接写工作版本、不复制新版本；设计详见 `bible_dispatch.add_entities`。
    有硬冲突时整批撤回，结论原样返回。
    """
    from app.core.errors import HardValidationFailed
    from app.services import bible_dispatch

    await project_service.get_project(session, project_id, str(user["id"]))
    if doc_type != "bible":
        raise HardValidationFailed("只有故事圣经支持新增实体")
    result = await bible_dispatch.add_entities(
        session,
        project_id,
        module=req.module,
        entities=[e.model_dump(mode="json") if hasattr(e, "model_dump") else dict(e) for e in req.entities],
        user_id=str(user["id"]),
    )
    await session.commit()
    pointer = await doc_service.get_or_create_pointer(session, project_id, doc_type)
    envelope = await doc_service.get_envelope_version(
        session, project_id, doc_type, pointer.working_version
    )
    return {
        "ok": result["ok"],
        "written": result["written"],
        "missing": result["missing"],
        "audit": result["audit"].model_dump() if result["audit"] else None,
        "stale": result["stale"],
        "envelope": envelope.model_dump() if envelope else None,
        "pointer": pointer.model_dump(),
    }


@router.post("/{doc_type}/confirm")
async def confirm_document_endpoint(
    project_id: str,
    doc_type: DocType,
    req: ConfirmDocRequest,
    user: UserDep,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await project_service.get_project(session, project_id, str(user["id"]))
    envelope = await doc_service.confirm_document(
        session, project_id, doc_type, req
    )
    await session.commit()
    pointer = await doc_service.get_or_create_pointer(session, project_id, doc_type)
    return {
        "pointer": pointer.model_dump(),
        "envelope": envelope.model_dump(),
    }


@router.post("/{doc_type}/discard-draft")
async def discard_document_draft_endpoint(
    project_id: str,
    doc_type: DocType,
    user: UserDep,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await project_service.get_project(session, project_id, str(user["id"]))
    envelope = await doc_service.discard_draft(session, project_id, doc_type)
    await session.commit()
    pointer = await doc_service.get_or_create_pointer(session, project_id, doc_type)
    return {
        "pointer": pointer.model_dump(),
        "envelope": envelope.model_dump(),
    }


@decision_router.post("/propose", response_model=DecisionProposeResponse)
async def propose_decision_endpoint(
    project_id: str,
    req: DecisionProposeRequest,
    user: UserDep,
    session: AsyncSession = Depends(get_session),
) -> DecisionProposeResponse:
    await project_service.get_project(session, project_id, str(user["id"]))
    res = await doc_service.propose_decisions(session, project_id, req)
    return res
