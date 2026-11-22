"""执行层新范式数据结构定义 (Execution Tier v3.0)。

包含：
1. Director v3.0 回合级场景导演台 (StateDeltas, DramaticIntent, DirectorOptionV3)
2. Actor v2.0 按需微试演
3. Narrator v3.0 场景执笔与防复读规格
4. Reviewer v2.0 & ChapterEditor 质量闸门质检与定向精修
"""

from __future__ import annotations

from typing import Any, Literal, Optional
from pydantic import BaseModel, Field, model_validator


# ===========================================================================
# 1. Director v3.0: 强类型 StateDeltas 与场景导演选项
# ===========================================================================

StrategyType = Literal[
    "advance_main",
    "humor_relief",
    "conflict_escalation",
    "reversal",
    "foreshadow",
    "character_arc",
]

InventoryAction = Literal["gain", "lose", "use", "transfer"]
ForeshadowAction = Literal["plant", "reinforce", "reveal", "close"]
PersistenceType = Literal["standard", "persistent_across_resets"]


class CharacterUpdateV3(BaseModel):
    """单个角色状态变更"""
    character_id: str
    status: Optional[str] = None  # alive | dead | missing | unknown | None
    emotional_state: Optional[str] = None
    location_name: Optional[str] = None
    stat_changes: dict[str, Any] = Field(default_factory=dict)


class RelationshipUpdateV3(BaseModel):
    """角色双向/单向关系变更"""
    character_ids: list[str] = Field(min_length=2, max_length=2)
    affinity_delta: int = Field(default=0, ge=-30, le=30)
    trust_delta: int = Field(default=0, ge=-30, le=30)
    new_dynamic: Optional[str] = None


class InventoryOpV3(BaseModel):
    """道具流转操作"""
    action: InventoryAction
    owner_character_id: str
    item_name: str
    persistence: PersistenceType = "standard"


class KnowledgeGainV3(BaseModel):
    """角色获悉事实操作"""
    character_id: str
    fact_key: str  # 英文短标识
    fact: str      # 本回合新获悉的事实
    persistence: PersistenceType = "standard"


class ThreadProgressUpdateV3(BaseModel):
    """剧情线进度更新"""
    thread_id: str
    new_progress: float = Field(ge=0.0, le=1.0)


class ForeshadowOpV3(BaseModel):
    """伏笔操作"""
    foreshadow_id: str
    action: ForeshadowAction
    note: str = ""


class StateDeltasV3(BaseModel):
    """强类型状态增量，替换脆弱的 to_value 万能字典"""
    character_updates: list[CharacterUpdateV3] = Field(default_factory=list)
    relationship_updates: list[RelationshipUpdateV3] = Field(default_factory=list)
    inventory_ops: list[InventoryOpV3] = Field(default_factory=list)
    knowledge_gains: list[KnowledgeGainV3] = Field(default_factory=list)
    thread_progress_updates: list[ThreadProgressUpdateV3] = Field(default_factory=list)
    foreshadow_ops: list[ForeshadowOpV3] = Field(default_factory=list)
    fulfills_waypoint_ids: list[str] = Field(default_factory=list)
    unlocks_guard_ids: list[str] = Field(default_factory=list)
    timeline_event_summary: str = Field(description="一句话客观记录本回合结束时已发生的 Canon 事实")


class DramaticIntentV3(BaseModel):
    """回合戏剧意图与潜台词"""
    dramatic_goal: str = Field(description="本场核心戏剧冲突焦点")
    emotional_shift: str = Field(description="情绪曲线（如：意外->怀疑->克制）")
    information_gap: str = Field(default="", description="本场人物之间的认知差")
    dialogue_subtext: str = Field(default="", description="人物台词潜台词与互动化学反应")


class DirectorScoresV3(BaseModel):
    """导演选项多维评分 (0~10)"""
    waypoint_alignment: float = Field(default=8.0, ge=0.0, le=10.0)
    character_arc_fit: float = Field(default=8.0, ge=0.0, le=10.0)
    tone_and_hook_strength: float = Field(default=8.0, ge=0.0, le=10.0)
    novelty: float = Field(default=8.0, ge=0.0, le=10.0)


class DirectorOptionV3(BaseModel):
    """单次回合场景推进方案"""
    option_id: str = Field(description="A | B | C 或自定义标识")
    strategy_type: StrategyType = "advance_main"
    title: str = Field(min_length=4, max_length=60, description="8~16字，明确指出本场戏怎么演")
    scene_location: str = Field(description="本回合发生的具体场景名称")
    turn_beat_outline: list[str] = Field(
        min_length=2,
        max_length=6,
        description="3~4句按顺序展开的本回合场景动作/交锋简述，支撑600~1000字完整戏份",
    )
    risk_or_cost: str = Field(description="选择该方案将带来的代价、隐患或关系张力")
    dramatic_intent: DramaticIntentV3
    state_deltas: StateDeltasV3
    scores: DirectorScoresV3 = Field(default_factory=DirectorScoresV3)


class DirectorOptionsOutputV3(BaseModel):
    """Director v3.0 输出契约"""
    options: list[DirectorOptionV3] = Field(min_length=1, max_length=5)

    @model_validator(mode="after")
    def validate_options_distinct(self) -> "DirectorOptionsOutputV3":
        if len(self.options) < 2:
            return self

        seen_titles = set()
        seen_beats = set()
        for opt in self.options:
            norm_title = opt.title.strip()
            if norm_title in seen_titles:
                raise ValueError(f"场景导演选项标题重复: '{norm_title}'，各选项必须提供差异化的剧情切入点")
            seen_titles.add(norm_title)

            # 校验场景细纲动作是否雷同复制
            beats_str = " ".join(b.strip() for b in opt.turn_beat_outline)
            if beats_str in seen_beats:
                raise ValueError(
                    f"选项 {opt.option_id} 的场景细纲 (turn_beat_outline) 与其它选项雷同复制，违背同题异构原则"
                )
            seen_beats.add(beats_str)
        return self

    def __iter__(self):
        return iter(self.options)

    def __len__(self):
        return len(self.options)

    def __getitem__(self, idx):
        return self.options[idx]


# ===========================================================================
# 2. Actor v2.0: 按需微试演
# ===========================================================================

class ActorPreviewRequest(BaseModel):
    option_id: str
    target_character_ids: list[str] = Field(default_factory=list)


class ActorPreviewResponse(BaseModel):
    option_id: str
    preview_dialogue_and_action: str
    cost_seconds: float = 0.0


# ===========================================================================
# 3. Narrator v3.0: 场景执笔与防复读
# ===========================================================================

class TurnRenderRequest(BaseModel):
    chapter_no: int
    current_turn: int
    estimated_turns: int
    selected_option: DirectorOptionV3
    target_word_count: int = Field(default=2500)
    current_chars: int = Field(default=0)


class TurnRenderResponse(BaseModel):
    chapter_no: int
    turn_no: int
    prose: str
    word_count: int
    timeline_event_summary: str
    banned_repetitions_added: list[str] = Field(default_factory=list)


# ===========================================================================
# 4. Reviewer v2.0 & ChapterEditor: 全章质检与定向精修
# ===========================================================================

class ReviewerScoresV2(BaseModel):
    """各维度 0~10 整数打分，7分为商业及格线"""
    hook_and_cliffhanger: int = Field(ge=0, le=10)
    tone_and_emotion_fit: int = Field(ge=0, le=10)
    pacing_and_anti_water: int = Field(ge=0, le=10)
    payoff_and_tension: int = Field(ge=0, le=10)
    character_voice_and_ooc: int = Field(ge=0, le=10)
    pov_consistency: int = Field(ge=0, le=10)


class ChapterReviewOutputV2(BaseModel):
    """Reviewer v2.0 输出结构"""
    overall_pass: bool = Field(description="所有单项 >= 7 且 contract_violations 为空时才为 true")
    scores: ReviewerScoresV2
    contract_violations: list[str] = Field(
        default_factory=list,
        description="违背时间线、剧透禁区、出现内部代号或遗漏路标的问题，无则 []",
    )
    repeated_cliches_detected: list[str] = Field(
        default_factory=list,
        description="文中出现次数过多导致审美疲劳的词句，如'惊疑x6'",
    )
    actionable_fix_instructions: list[str] = Field(
        default_factory=list,
        description="给修稿编辑的明确、可执行修改指令；若 overall_pass 为 true 则 []",
    )


class ChapterEditorResult(BaseModel):
    """ChapterEditor 定向精修结果"""
    original_text: str
    edited_text: str
    fixes_applied: list[str] = Field(default_factory=list)
    word_count: int
    attempt: int = 1


# ===========================================================================
# 5. Chapter Execution & Autopilot 交互契约
# ===========================================================================

from app.schemas.runtime_state import (
    CharReconciliation,
    EmergentInventoryChange,
    EmergentKnowledgeGain,
    EmergentNamedEntity,
    ChapterReconciliationOutput,
)


class TurnExecutionRecord(BaseModel):
    """单回合推进与正文留痕"""
    turn_no: int
    selected_option: DirectorOptionV3
    scene_text: str
    word_count: int
    state_deltas: StateDeltasV3
    timeline_summary: str = ""


class ChapterExecutionContextView(BaseModel):
    """章节当前回合推演全景视界"""
    project_id: str
    chapter_id: str
    chapter_no: int
    working_title: str
    current_turn: int
    estimated_turns: int
    target_word_count: int
    current_chars: int
    turn_budget: int
    pending_waypoints: list[dict[str, Any]] = Field(default_factory=list)
    completed_waypoints: list[dict[str, Any]] = Field(default_factory=list)
    freedom_space: str = ""
    exit_hook: dict[str, Any] = Field(default_factory=dict)
    current_options: list[DirectorOptionV3] = Field(default_factory=list)
    turn_history: list[TurnExecutionRecord] = Field(default_factory=list)
    full_prose: str = ""
    status: Literal["in_progress", "turns_completed", "reviewed", "finalized"] = "in_progress"
    review_result: Optional[ChapterReviewOutputV2] = None
    editor_result: Optional[ChapterEditorResult] = None
    reconciliation_result: Optional[ChapterReconciliationOutput] = None
    chapter_snapshot: Optional[dict[str, Any]] = None
    is_committed: bool = False


class SelectAndRenderTurnRequest(BaseModel):
    """选择导演方案（或提交自定义方案）并生成本回合正文"""
    option_id: Optional[str] = None
    custom_option: Optional[DirectorOptionV3] = None


class AutopilotRunRequest(BaseModel):
    """自动巡航跑完全章请求"""
    max_edits: int = Field(default=1, ge=0, le=3)


class AutopilotRunResponse(BaseModel):
    """自动巡航跑完全章返回"""
    chapter_id: str
    chapter_no: int
    turns_executed: int
    final_word_count: int
    final_prose: str
    review_result: ChapterReviewOutputV2
    editor_result: Optional[ChapterEditorResult] = None
    turn_history: list[TurnExecutionRecord] = Field(default_factory=list)
    reconciliation_result: Optional[ChapterReconciliationOutput] = None
    chapter_snapshot: Optional[dict[str, Any]] = None
    is_committed: bool = True


