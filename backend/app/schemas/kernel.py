"""Story Kernel 完整数据模型（定稿版）。

本模型采用纯业务数据结构，全题材通用、无具体名词污染、System/User 零重复。
用户明确提出的故事事实和创作要求逐条进入 creative_boundaries.must_preserve，
AI 推断不得伪装成用户事实。
"""

from __future__ import annotations

from typing import Literal, Optional
from pydantic import BaseModel, Field, model_validator

PayoffCategory = Literal["plot", "mystery", "character", "emotional", "genre"]
ImportanceLevel = Literal["high", "medium", "low"]
LifecycleStatus = Literal["draft", "confirmed"]

# 占位符文本黑名单（不包含空字符串，以允许用户手动清空字段）
PLACEHOLDER_TEXTS = {"...", "string", "string | null", "未知", "未定", "待定", "null", "none"}


def _is_placeholder(val: Optional[str]) -> bool:
    return val is not None and val.strip().lower() in PLACEHOLDER_TEXTS


class StoryIdentity(BaseModel):
    title: Optional[str] = None
    primary_genre: Optional[str] = None
    secondary_genres: list[str] = Field(default_factory=list)
    narrative_mechanisms: list[str] = Field(default_factory=list)
    narrative_tone: list[str] = Field(default_factory=list, min_length=1)


class ProtagonistCore(BaseModel):
    role: Optional[str] = None
    primary_goal: Optional[str] = None
    core_motivation: Optional[str] = None
    stakes: Optional[str] = None


class NarrativeEngine(BaseModel):
    core_mechanism: Optional[str] = None
    progression_mechanism: Optional[str] = None
    escalation_mechanism: Optional[str] = None


class ReaderPromise(BaseModel):
    core_experience: Optional[str] = None
    emotional_experience: Optional[str] = None


class CorePayoff(BaseModel):
    payoff_id: str = "p1"
    payoff: str = ""
    category: PayoffCategory = "plot"
    reader_expectation: str = ""
    completion_criteria: list[str] = Field(default_factory=list, min_length=1)


class CreativeBoundaries(BaseModel):
    must_preserve: list[str] = Field(default_factory=list, min_length=1)
    must_avoid: list[str] = Field(default_factory=list)


class OpenQuestion(BaseModel):
    question_id: str = "q1"
    question: str = ""
    importance: ImportanceLevel = "medium"
    reason: str = ""
    related_fields: list[str] = Field(default_factory=list)


class StoryKernel(BaseModel):
    kernel_version: Literal["1.0"] = "1.0"
    story_identity: StoryIdentity = Field(default_factory=StoryIdentity)
    story_premise: str = ""
    protagonist_core: ProtagonistCore = Field(default_factory=ProtagonistCore)
    central_conflict: Optional[str] = None
    dramatic_question: Optional[str] = None
    narrative_engine: NarrativeEngine = Field(default_factory=NarrativeEngine)
    reader_promise: ReaderPromise = Field(default_factory=ReaderPromise)
    core_payoffs: list[CorePayoff] = Field(default_factory=list, min_length=1)
    resolution_direction: Optional[str] = None
    ending_direction: Optional[str] = None
    creative_boundaries: CreativeBoundaries = Field(default_factory=CreativeBoundaries)
    open_questions: list[OpenQuestion] = Field(default_factory=list)

    @model_validator(mode="after")
    def reject_placeholders(self):
        # 拦截模型照抄模板占位符（如 "..." 或 "string"）
        if _is_placeholder(self.story_premise) or _is_placeholder(self.story_identity.primary_genre):
            raise ValueError("检测到模型输出了模板占位文本，需重新生成")
        return self


# 向下兼容别名
StoryKernelV1_0 = StoryKernel
CorePayoffItem = CorePayoff
PendingDecision = OpenQuestion
KernelPayoff = CorePayoff

__all__ = [
    "CorePayoff",
    "CorePayoffItem",
    "CreativeBoundaries",
    "ImportanceLevel",
    "KernelPayoff",
    "LifecycleStatus",
    "NarrativeEngine",
    "OpenQuestion",
    "PayoffCategory",
    "PendingDecision",
    "ProtagonistCore",
    "ReaderPromise",
    "StoryIdentity",
    "StoryKernel",
    "StoryKernelV1_0",
]
