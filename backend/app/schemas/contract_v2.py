"""Contract v2.0 数据结构定义（混合编译架构 + Baseline / Structural 两阶段模型）。

将结构化的硬约束 100% 由代码确定性编译，LLM 仅负责提炼“人物防 OOC 护栏”与“基调/禁词防线”。
"""

from __future__ import annotations

from typing import Any, Literal, Optional
from pydantic import BaseModel, Field, model_validator

EnforcementPhase = Literal["architecture", "planning", "director", "actor", "narrator", "reviewer"]
RuleSeverity = Literal["blocking", "warning"]


class TimelineGuard(BaseModel):
    """基于 Genesis.excluded_events 编译的时间线禁区"""
    guard_id: str
    event_description: str            # 例如：“好友为救主角牺牲”
    unlocked: bool = False            # 运行时该事件未正式提交(commit)前为 False
    blocking_rule: str                # 未解锁前，禁止把该事件结果写入状态或正文
    applicable_phases: list[EnforcementPhase] = ["planning", "director", "narrator"]


class SecrecyGuard(BaseModel):
    """基于 Bible.mystery_registry 编译的剧透锁"""
    mystery_id: str
    reveal_stage: Literal["early", "mid", "late", "climax", "finale"]
    must_hide_items: list[str]
    unlocked: bool = False


class CharacterVoiceGuard(BaseModel):
    """LLM 提炼的单个角色防 OOC 红线"""
    character_id: str
    character_name: str
    must_reflect: list[str] = Field(min_length=1, max_length=3)   # 语言指纹/核心性格表现
    forbidden_ooc: list[str] = Field(min_length=1, max_length=3)  # 禁止出现的违和行为/台词风格


class StyleAndToneGuard(BaseModel):
    """LLM 提炼的全书文风护栏（替代无效的“保持某基调”空话）"""
    tone_rules: list[str] = Field(min_length=1, max_length=4)             # 可执行的写法要求
    banned_jargon_or_cliches: list[str] = Field(default_factory=list)     # 破坏题材基调的禁词/套话表


class RuleCeiling(BaseModel):
    """基于 Bible.world_rules & power_systems 编译的规则上限"""
    source_id: str
    name: str
    constraint: str


class ForeshadowWindow(BaseModel):
    """Phase 2 (Structural) 增量编译：伏笔履约窗口"""
    foreshadow_id: str
    description: str
    plant_by_chapter: int
    no_reveal_before_chapter: int
    close_by_chapter: Optional[int] = None


class ChapterObligation(BaseModel):
    """Phase 2 (Structural) 增量编译：单章硬约束"""
    chapter_no: int
    waypoints: list[str] = Field(default_factory=list)  # 取代原 must_happen
    hook_type: str = "cliffhanger"
    turn_count_range: tuple[int, int] = (2, 4)         # 取代固定 7 拍
    word_count_min: int = 2000
    word_count_max: int = 3000

    @model_validator(mode="before")
    @classmethod
    def remap_must_happen(cls, data: Any) -> Any:
        if isinstance(data, dict):
            if "must_happen" in data and "waypoints" not in data:
                data = dict(data)
                data["waypoints"] = data["must_happen"]
        return data

    def __init__(self, **data):
        if "must_happen" in data and "waypoints" not in data:
            data["waypoints"] = data["must_happen"]
        super().__init__(**data)

    # 兼容过渡
    @property
    def must_happen(self) -> list[str]:
        return self.waypoints


class StructuralObligations(BaseModel):
    """仅在 Architecture + Plan 完成后增量填充"""
    required_resolutions: list[str] = Field(default_factory=list)
    prohibited_endings: list[str] = Field(default_factory=list)
    causal_order_chain: list[str] = Field(default_factory=list)
    foreshadow_windows: list[ForeshadowWindow] = Field(default_factory=list)
    chapter_obligations: list[ChapterObligation] = Field(default_factory=list)


class SemanticGuardrailsLLMOutput(BaseModel):
    """LLM 仅需输出这一小块语义护栏，其余全部由代码确定性组装"""
    character_voice_guards: list[CharacterVoiceGuard] = Field(min_length=1)
    style_and_tone_guard: StyleAndToneGuard
    baseline_conflict_warnings: list[str] = Field(default_factory=list)


class StoryContractV2(BaseModel):
    contract_version: Literal["2.0"] = "2.0"
    contract_stage: Literal["baseline", "structural"]
    # --- Phase 1: Baseline（代码确定性编译 + 轻量 LLM 护栏）---
    timeline_guards: list[TimelineGuard] = Field(default_factory=list)
    secrecy_guards: list[SecrecyGuard] = Field(default_factory=list)
    rule_ceilings: list[RuleCeiling] = Field(default_factory=list)
    must_preserve: list[str] = Field(default_factory=list)
    must_avoid: list[str] = Field(default_factory=list)
    open_undecided_fields: list[str] = Field(default_factory=list)
    character_voice_guards: list[CharacterVoiceGuard] = Field(default_factory=list)
    style_and_tone_guard: StyleAndToneGuard
    # --- Phase 2: Structural（规划完成后确定性增量合并）---
    structural_obligations: Optional[StructuralObligations] = None
