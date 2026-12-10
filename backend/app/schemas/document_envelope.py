from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Generic, Literal, Optional, TypeVar
from pydantic import BaseModel, Field, field_validator

T = TypeVar("T")

DocType = Literal[
    "kernel",
    "bible",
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
    #: 针对这条 issue 的具体修改方案，给人读的，不是可回填字段的值。
    #:
    #: 一条问题经常牵连多个字段（「角色 A 与 B 的外貌太像」），所以它允许
    #: 自然语言、允许同时点名几处。真正的写入走「一键修复」流水线（模型给
    #: 编辑清单、引擎逐条校验）或作者手动改，不存在「把这句话写进字段」的入口。
    suggested_fix: Optional[str] = None

    @field_validator("suggested_fix", mode="before")
    @classmethod
    def _coerce_suggested_fix(cls, value: Any) -> Optional[str]:
        """模型偶尔会把数组/对象塞进 `suggested_fix`，转成文本而不是让整份审计失败。"""
        if value is None or isinstance(value, str):
            return value
        return json.dumps(value, ensure_ascii=False)


class AuditCacheRecord(BaseModel):
    content_hash: str
    passed: bool
    blocking_conflicts: list[AuditIssue] = Field(default_factory=list)
    warnings: list[AuditIssue] = Field(default_factory=list)
    #: 这次审计依据的阶段（只有 Bible 有）。刷新页面时据此恢复「骨架/完整稿」提示。
    phase: Optional[str] = None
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


class DispatchRequest(BaseModel):
    """把一个未登台（`stage=inactive`）的 Bible 实体请上舞台。"""

    module: str
    entity_id: str


class AddEntitiesRequest(BaseModel):
    """往故事圣经里新增实体（不覆盖已有行）。"""

    module: str
    entities: list[dict[str, Any]] = Field(default_factory=list)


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
    #: 这份结论是什么时候跑出来的。命中缓存时是那一次的时间——作者点「运行语义
    #: 审计」拿到 0ms 的相同结论时，界面至少能说清「沿用的是 12:42 那次」，而不是
    #: 看起来什么都没发生。
    audited_at: Optional[datetime] = None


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


#: 一键修复的作用域。硬冲突和软警告走同一条「模型给编辑清单 → 引擎校验写入 → 复审」
#: 流水线，区别只在取哪一份问题清单。`all` 先修硬冲突再修警告（硬冲突不修完，
#: 确认按钮本来就不给点）。
FixScope = Literal["warnings", "blocking", "all"]


class WarningFixRequest(BaseModel):
    expected_working_version: int
    scope: FixScope = "warnings"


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
    #: 本次修复的作用域。`blocking` 时 `warnings_before` / `warnings_after` 里装的是
    #: **硬冲突**，界面据此把措辞从「警告」换成「硬冲突」。
    scope: FixScope = "warnings"
    #: 本轮要修的问题清单（按 scope 取自软警告或硬冲突）
    warnings_before: list[AuditIssue] = Field(default_factory=list)
    warnings_after: list[AuditIssue] = Field(default_factory=list)
    blocking_after: list[AuditIssue] = Field(default_factory=list)
    #: 警告里点到、但这一轮没能改掉的字段路径
    unresolved: list[str] = Field(default_factory=list)
    #: 改名后别处仍出现的旧值（可能是另一个实体的同名设定，不能一律替换）
    remaining_references: list[WarningFixReference] = Field(default_factory=list)
    note: str = ""
    audit: Optional[AuditReport] = None
