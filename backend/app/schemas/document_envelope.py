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
    field_path: str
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
