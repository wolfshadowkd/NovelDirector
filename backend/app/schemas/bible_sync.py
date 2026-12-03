"""Bible Sync 数据结构定义（受控增量同步补丁）。

在 Architecture 与 Plan 确认后调用，把规划中自然长出的新角色、新地点、新道具、新势力
与规则补丁增量同步录入 Core Bible。
"""

from __future__ import annotations

from typing import Literal, Optional
from pydantic import BaseModel, Field

from app.schemas.contracts import VoiceProfile
from app.schemas.roles import RoleTier


class NewCharacterItem(BaseModel):
    character_id: str
    name: str
    role_tier: RoleTier = "supporting"
    gender: Optional[str] = ""
    age: Optional[str] = ""
    appearance: Optional[str] = ""
    identity: str
    personality: str
    speech_style: str
    #: 人物级语言特征。次要人物留 None，避免给 Narrator 塞无意义上下文。
    voice_profile: Optional[VoiceProfile] = None
    stable_traits: list[str] = Field(min_length=1, max_length=5)
    baseline_goal: str


class NewRelationshipItem(BaseModel):
    character_ids: list[str] = Field(min_length=2, max_length=2)
    relationship_type: str
    emotional_bond: str
    interaction_chemistry: str


class NewFactionItem(BaseModel):
    faction_id: str
    name: str
    faction_type: str
    #: 核心宗旨、利益诉求或行事准则。（stance_and_goal 已删：它是 doctrine 的镜像别名）
    doctrine: str
    social_status: str = ""
    influence_scope: Optional[str] = None


class NewLocationItem(BaseModel):
    location_id: str
    name: str
    location_type: str
    strategic_value: str = ""


class NewKeyItem(BaseModel):
    item_id: str
    name: str
    item_type: Literal[
        "goldfinger_carrier",
        "key_artifact",
        "clue_item",
        "resource",
        "other",
    ] = "other"
    description: str
    linked_system_id: Optional[str] = None
    origin_lore: Optional[str] = None


class PowerSystemRefinementItem(BaseModel):
    system_id: str
    newly_clarified_rules: Optional[str] = None
    newly_clarified_limitations: list[str] = Field(default_factory=list)


class NewMysteryItem(BaseModel):
    mystery_id: str
    question: str
    truth_summary: Optional[str] = None
    reveal_stage: Literal["early", "mid", "late", "climax", "finale"] = "late"
    must_hide_until_reveal: list[str] = Field(default_factory=list)
    #: 增量补丁也要带揭示节奏，否则同步进来的新谜题永远缺这一层。
    decision_deadline_chapter: Optional[int] = None
    reveal_plan: list[str] = Field(default_factory=list)


class BibleDeltaPatch(BaseModel):
    """Bible 增量补丁文档（严格增量，禁止复述既有实体）"""
    new_characters: list[NewCharacterItem] = Field(default_factory=list)
    new_relationships: list[NewRelationshipItem] = Field(default_factory=list)
    new_factions: list[NewFactionItem] = Field(default_factory=list)
    new_locations: list[NewLocationItem] = Field(default_factory=list)
    new_key_items: list[NewKeyItem] = Field(default_factory=list)
    power_system_refinements: list[PowerSystemRefinementItem] = Field(default_factory=list)
    new_mysteries: list[NewMysteryItem] = Field(default_factory=list)
    resolved_unresolved_fields: list[str] = Field(default_factory=list)
