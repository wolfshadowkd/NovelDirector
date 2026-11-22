"""立项级创作配置 (ProjectCreativeConfig) 与视角模型 (PovConfig)"""

from __future__ import annotations

from typing import Literal, Optional
from pydantic import BaseModel, Field

PovPerson = Literal["first_person", "second_person", "third_person"]
PovFocalization = Literal["limited", "omniscient", "objective"]
PovPerspectiveMode = Literal["single", "multiple"]

# 连续无断层体量区间（单位明确为：中文正文字符数）
StoryScale = Literal[
    "short_1_5w",       # 短篇：1万 ~ 5万中文字符
    "novella_5_15w",    # 中短篇：5万 ~ 15万中文字符
    "medium_15_50w",    # 中长篇：15万 ~ 50万中文字符
    "long_50w_plus",    # 长篇连载：50万中文字符以上
    # 兼容历史别名
    "short",
    "medium",
    "long",
]

# 开局切入风格
OpeningStyle = Literal[
    "auto",
    "chronological_from_zero",
    "crisis_in_medias_res",
    "flashback_suspense",
    # 兼容历史别名
    "chronological",
    "in_medias_res",
    "flashback",
]

# 扁平 POV 模式定义（与三维模型互转）
POVMode = Literal["third_limited", "first_person", "third_multiple", "third_omniscient"]


class PovConfig(BaseModel):
    """后端三维正交模型：人称、聚焦度、视角数量"""
    person: PovPerson = "third_person"
    focalization: PovFocalization = "limited"
    perspective_mode: PovPerspectiveMode = "single"

    @classmethod
    def from_legacy_mode(cls, mode: str | None) -> "PovConfig":
        if mode == "first_person":
            return cls(person="first_person", focalization="limited", perspective_mode="single")
        elif mode == "third_multiple":
            return cls(person="third_person", focalization="limited", perspective_mode="multiple")
        elif mode == "third_omniscient":
            return cls(person="third_person", focalization="omniscient", perspective_mode="multiple")
        return cls(person="third_person", focalization="limited", perspective_mode="single")

    def to_legacy_mode(self) -> POVMode:
        if self.person == "first_person":
            return "first_person"
        if self.focalization == "omniscient":
            return "third_omniscient"
        if self.perspective_mode == "multiple":
            return "third_multiple"
        return "third_limited"


def normalize_story_scale(scale: str | None) -> str:
    if not scale:
        return "long_50w_plus"
    mapping = {
        "short": "short_1_5w",
        "medium": "medium_15_50w",
        "long": "long_50w_plus",
    }
    return mapping.get(scale, scale)


def normalize_opening_style(style: str | None) -> str:
    if not style:
        return "auto"
    mapping = {
        "chronological": "chronological_from_zero",
        "in_medias_res": "crisis_in_medias_res",
        "flashback": "flashback_suspense",
    }
    return mapping.get(style, style)


class ProjectCreativeConfig(BaseModel):
    """立项级创作配置（独立于 Kernel 存储，按需路由给下游节点）"""
    original_idea: str
    user_constraints: list[str] = Field(default_factory=list)
    platform_id: str = "qidian"
    genre_primary: Optional[str] = None
    pov: PovConfig = Field(default_factory=PovConfig)
    story_scale: StoryScale = "long_50w_plus"
    target_total_chars: Optional[int] = Field(default=None, ge=5000)
    chapter_word_target_chars: int = Field(default=2500, ge=1000, le=8000)
    opening_style: OpeningStyle = "auto"
