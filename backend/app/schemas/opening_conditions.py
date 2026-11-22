"""OpeningConditions 与 OpeningAnchorProposal（开局锚点提案）。

Step 3A：开局锚点提案（OpeningAnchorProposal）
定位：先基于 Kernel 和 Bible 排出因果时间轴，给出 2~4 个真正不同的开局切入时刻供作者（或默认规则）拍板。
"""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, model_validator


# ===========================================================================
# Step 3A: 开局锚点提案 Pydantic 模型（带时间轴数学切分校验）
# ===========================================================================


class StoryMilestone(BaseModel):
    milestone_id: str
    summary: str = Field(max_length=60)


class AnchorOption(BaseModel):
    option_id: str
    label: str = Field(max_length=40)
    opening_scene_preview: str = Field(max_length=100)
    pacing_note: str
    occurred_milestone_ids: list[str]
    excluded_milestone_ids: list[str]
    is_recommended: bool = False


class OpeningAnchorProposal(BaseModel):
    opening_conditions_version: str = "2.0"
    story_milestones: list[StoryMilestone] = Field(min_length=2, max_length=16)
    anchor_options: list[AnchorOption] = Field(min_length=2, max_length=6)

    @model_validator(mode="after")
    def validate_timeline_partition(self):
        ordered_ids = [m.milestone_id for m in self.story_milestones]
        if len(set(ordered_ids)) != len(ordered_ids):
            raise ValueError("milestone_id 不能重复")

        recommended_count = sum(1 for opt in self.anchor_options if opt.is_recommended)
        if recommended_count != 1:
            raise ValueError("anchor_options 必须恰好有 1 个 is_recommended=True")

        for opt in self.anchor_options:
            # 数学级保障：已发生 + 未发生 必须严格等于完整时间轴的前缀与后缀划分
            if opt.occurred_milestone_ids + opt.excluded_milestone_ids != ordered_ids:
                raise ValueError(
                    f"选项 {opt.option_id} 的时间轴切分不连续或不完整："
                    f"{opt.occurred_milestone_ids} + {opt.excluded_milestone_ids} != {ordered_ids}"
                )
        return self


class OpeningProposalResponse(BaseModel):
    """`POST /onboarding/opening/draft` 的返回体。"""

    proposal: OpeningAnchorProposal
    source: Literal["model", "fallback"] = "model"
    problems: list[str] = Field(default_factory=list)


# ===========================================================================
# Legacy 模型兼容（供遗留数据与测试引用）
# ===========================================================================

OpeningStatus = Literal["confirmed", "proposed", "unknown"]
OpeningSource = Literal["user_input", "ai_inferred", "derived"]
OpeningImportance = Literal["high", "medium", "low"]


class OpeningValue(BaseModel):
    value: str | None = None
    status: OpeningStatus = "unknown"
    source: OpeningSource | None = None


class OpeningAnchor(BaseModel):
    relative_position: OpeningValue = Field(default_factory=OpeningValue)
    description: OpeningValue = Field(default_factory=OpeningValue)


class OpeningLocation(BaseModel):
    name: OpeningValue = Field(default_factory=OpeningValue)
    environment: OpeningValue = Field(default_factory=OpeningValue)


class OpeningCharacterState(BaseModel):
    character_id: str = ""
    existence: OpeningValue = Field(default_factory=OpeningValue)
    physical_condition: OpeningValue = Field(default_factory=OpeningValue)
    current_role: OpeningValue = Field(default_factory=OpeningValue)


class OpeningRelationship(BaseModel):
    character_ids: list[str] = Field(default_factory=list)
    value: str | None = None
    status: OpeningStatus = "unknown"
    source: OpeningSource | None = None


class OpeningKnowledge(BaseModel):
    character_id: str = ""
    value: str | None = None
    status: OpeningStatus = "unknown"
    source: OpeningSource | None = None


class OpeningEvent(BaseModel):
    event: str = ""
    status: OpeningStatus = "proposed"
    source: OpeningSource | None = "ai_inferred"


class OpeningAnchorOption(BaseModel):
    option_id: str = ""
    label: str = ""


class OpeningUnresolved(BaseModel):
    field: str = ""
    importance: OpeningImportance = "medium"
    reason: str = ""
    options: list[OpeningAnchorOption] = Field(default_factory=list)


class OpeningConditionsDocument(BaseModel):
    opening_conditions_version: str = "0.1"
    opening_anchor: OpeningAnchor = Field(default_factory=OpeningAnchor)
    world_conditions: list[OpeningValue] = Field(default_factory=list)
    location: OpeningLocation = Field(default_factory=OpeningLocation)
    character_states: list[OpeningCharacterState] = Field(default_factory=list)
    relationships: list[OpeningRelationship] = Field(default_factory=list)
    initial_assets: list[OpeningValue] = Field(default_factory=list)
    initial_knowledge: list[OpeningKnowledge] = Field(default_factory=list)
    active_threats: list[OpeningValue] = Field(default_factory=list)
    excluded_events: list[OpeningEvent] = Field(default_factory=list)
    unresolved_items: list[OpeningUnresolved] = Field(default_factory=list)


class OpeningProblem(BaseModel):
    field: str = ""
    issue: str = ""


class OpeningConditionsResponse(BaseModel):
    document: OpeningConditionsDocument
    source: Literal["model", "fallback"] = "model"
    problems: list[OpeningProblem] = Field(default_factory=list)


class OpeningConditionsView(BaseModel):
    document: OpeningConditionsDocument | None = None
    anchor_confirmed: bool = False
    anchor: str | None = None
    unresolved_count: int = 0


def document_summary(document: OpeningConditionsDocument) -> dict[str, Any]:
    return {
        "anchor": document.opening_anchor.relative_position.value,
        "anchor_status": document.opening_anchor.relative_position.status,
        "characters": [item.character_id for item in document.character_states],
        "excluded": len(document.excluded_events),
        "unresolved": len(document.unresolved_items),
    }
