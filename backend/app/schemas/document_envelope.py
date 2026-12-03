from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Generic, Literal, Optional, TypeVar
from pydantic import BaseModel, Field

T = TypeVar("T")

DocType = Literal[
    "kernel",
    "bible",
    "opening_anchor",
    "genesis",
    "contract",
    "architecture",
    "blueprint",
]

FieldControlType = Literal["user_input", "user_edited"]
DocLifecycleStatus = Literal["draft", "confirmed", "outdated"]


class AuditIssue(BaseModel):
    field_paths: list[str] = Field(default_factory=list)
    issue: str
    suggested_value: Any = None


class AuditCacheRecord(BaseModel):
    content_hash: str
    passed: bool
    blocking_conflicts: list[AuditIssue] = Field(default_factory=list)
    warnings: list[AuditIssue] = Field(default_factory=list)
    audited_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class DocumentVersionEnvelope(BaseModel, Generic[T]):
    project_id: str
    doc_type: DocType
    version: int = 1
    lifecycle_status: DocLifecycleStatus = "draft"
    data: T
    field_sources: dict[str, FieldControlType] = Field(default_factory=dict)
    dependencies: dict[str, int] = Field(default_factory=dict)
    outdated_reason: Optional[str] = None
    audit_cache: Optional[AuditCacheRecord] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class ProjectDocPointer(BaseModel):
    project_id: str
    doc_type: DocType
    confirmed_version: Optional[int] = None
    working_version: int = 1
    updated_at: Optional[datetime] = None


class FieldPatchRequest(BaseModel):
    field_path: str
    new_value: Any
    expected_working_version: int


class AiReviseRequest(BaseModel):
    field_path: str
    user_instruction: str
    expected_working_version: int


class CascadeSuggestion(BaseModel):
    field_path: str
    conflict_only: bool = False
    is_user_edited: bool = False
    proposed_value: Any = None
    reason: str = ""


class RevisionPreview(BaseModel):
    preview_id: str
    project_id: str
    doc_type: DocType
    base_working_version: int
    base_content_hash: str
    target_field_path: str
    proposed_value: Any = None
    revision_note: str = ""
    cascade_suggestions: list[CascadeSuggestion] = Field(default_factory=list)
    created_at: Optional[datetime] = None
    expires_at: datetime


class ApplyRevisionRequest(BaseModel):
    preview_id: str
    expected_working_version: int
    target_override_value: Any = None
    accepted_cascade_paths: list[str] = Field(default_factory=list)


class ResetDraftRequest(BaseModel):
    data: dict[str, Any]
    user_supplements: list[str] | None = None


class ConfirmDocRequest(BaseModel):
    expected_working_version: int
    ignore_warnings: bool = False


class AuditReport(BaseModel):
    passed: bool
    blocking_conflicts: list[AuditIssue] = Field(default_factory=list)
    warnings: list[AuditIssue] = Field(default_factory=list)
    cached: bool = False
    #: 审计依据的文档阶段（`skeleton` / `expansion`）。只有 Bible 有阶段之分；
    #: 其它文档为 None。界面据此说明「骨架期不要求扩写字段」，作者才不会把
    #: 一堆空字段当成自己没写。
    phase: Optional[str] = None
    #: 本次审计对应的内容指纹。与当前内容不一致就说明审计已过期，必须重跑
    #: （见 `document_envelope.audit_is_current`）。
    content_hash: Optional[str] = None


class DecisionOption(BaseModel):
    option_id: str
    title: str
    description: str
    rationale: str
    patch_field_path: str
    patch_value: Any


class DecisionProposeRequest(BaseModel):
    decision_key: str
    context_extra: Optional[str] = None
    question: Optional[str] = None
    count: int = Field(default=3, ge=1, le=5)


class DecisionProposeResponse(BaseModel):
    decision_key: str
    options: list[DecisionOption]


# ---------------------------------------------------------------------------
# 软警告一键修复
# ---------------------------------------------------------------------------


class WarningFixRequest(BaseModel):
    expected_working_version: int


class WarningFixEdit(BaseModel):
    """一条被采纳的修改。`kind="fix"` 改的是警告点名的字段，`kind="cascade"`
    改的是被它连带影响、且能证明是同一份数据/同一处引用的字段。"""

    field_path: str
    kind: Literal["fix", "cascade"] = "fix"
    old_value: Any = None
    new_value: Any = None
    reason: str = ""
    #: 引擎自己补的级联（如 tier_system[n].tier_name 与 tiers_or_stages[n] 是同一份数据的镜像）
    auto: bool = False


class WarningFixSkipped(BaseModel):
    field_path: str
    reason: str


class WarningFixReference(BaseModel):
    """修复后仍然出现旧值的其他位置，留给作者人工判断。"""

    field_path: str
    snippet: str


class WarningFixResult(BaseModel):
    applied: list[WarningFixEdit] = Field(default_factory=list)
    skipped: list[WarningFixSkipped] = Field(default_factory=list)
    warnings_before: list[AuditIssue] = Field(default_factory=list)
    warnings_after: list[AuditIssue] = Field(default_factory=list)
    blocking_after: list[AuditIssue] = Field(default_factory=list)
    #: 警告里点到、但这一轮没能改掉的字段路径
    unresolved: list[str] = Field(default_factory=list)
    #: 改名后别处仍出现的旧值（可能是另一个实体的同名设定，不能一律替换）
    remaining_references: list[WarningFixReference] = Field(default_factory=list)
    note: str = ""
    audit: Optional[AuditReport] = None
