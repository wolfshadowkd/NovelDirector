from __future__ import annotations

from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

EntityType = Literal[
    "character",
    "relationship",
    "knowledge",
    "item_holding",
    "thread",
    "foreshadow",
    "timeline",
    "truth_fragment",
    "world",
    "goal",
]
DeltaSource = Literal[
    "system_option",
    "user_custom",
    "custom_input",
    "review_fix",
    "rollback",
    "system_loop_reset",
    "system_auto",
]
PresentationRequirement = Literal["must_enact", "may_mention", "offstage"]


class DeltaItemIn(BaseModel):
    seq: int = Field(ge=1, le=100)
    entity_type: EntityType
    entity_id: UUID | None = None
    entity_key: str | None = None
    field: str = Field(min_length=1, max_length=50)
    from_value: Any | None = None
    to_value: Any = None
    reason: str | None = None
    presentation_requirement: PresentationRequirement = "must_enact"


class DeltaDraft(BaseModel):
    source: DeltaSource = "system_option"
    option_id: UUID | None = None
    chapter_id: UUID
    scene_id: UUID | None = None
    summary: str = Field(min_length=1, max_length=500)
    items: list[DeltaItemIn] = Field(min_length=1, max_length=50)
    #: FR-DIR-05：自定义推进必须留作者原文，否则事后无法追责（评审 §2.3：
    #: `state_deltas.user_custom_input` 一直是空的）。
    user_custom_input: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def _unique_seq(self) -> DeltaDraft:
        seqs = [i.seq for i in self.items]
        if len(seqs) != len(set(seqs)):
            raise ValueError("DeltaItem.seq must be unique")
        if self.source == "system_option" and not self.option_id:
            raise ValueError("option_id is required for source=system_option")
        return self


class CommitRequest(BaseModel):
    draft: DeltaDraft
    expected_state_version: int | None = None


class CommitResult(BaseModel):
    delta_id: UUID
    state_version: int
    structural_completion: Decimal | None = None
    chapter_goal_reached: bool = False
    spec_ids: list[UUID] = Field(default_factory=list)
    idempotent_replay: bool = False
    #: FR-DIR-14 偏航软提示：偏离点 + 本章规划原文。`None` 表示本轮没有明显偏离。
    drift_hint: dict[str, Any] | None = None


class StateView(BaseModel):
    project_id: UUID
    state_version: int
    branch_no: int
    characters: list[dict[str, Any]] = Field(default_factory=list)
    relationships: list[dict[str, Any]] = Field(default_factory=list)
    knowledge: list[dict[str, Any]] = Field(default_factory=list)
    holdings: list[dict[str, Any]] = Field(default_factory=list)
    threads: list[dict[str, Any]] = Field(default_factory=list)
    foreshadows: list[dict[str, Any]] = Field(default_factory=list)
    truth_fragments: list[dict[str, Any]] = Field(default_factory=list)
    timeline: list[dict[str, Any]] = Field(default_factory=list)
    world: dict[str, Any] = Field(default_factory=dict)
    goal_progress: list[dict[str, Any]] = Field(default_factory=list)


class ReconcileReport(BaseModel):
    project_id: UUID
    target_version: int
    baseline_version: int
    compared_tables: int
    diffs: list[dict[str, Any]] = Field(default_factory=list)


class RollbackPreview(BaseModel):
    target_version: int
    deltas_to_supersede: int
    chapters_invalidated: list[int] = Field(default_factory=list)
    versions_affected: list[UUID] = Field(default_factory=list)
    loop_iterations_affected: list[int] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class RollbackRequest(BaseModel):
    target_version: int
    note: str = ""


class RollbackResult(BaseModel):
    rollback_id: UUID
    new_branch_no: int
    state_version: int
    state: StateView


class ProjectCreate(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    seed_idea: str = Field(min_length=1, max_length=5000)
    genre_primary: str | None = None
    platform_id: str | None = "fanqie"
    tags: list[str] = Field(default_factory=list, max_length=20)
    length_preset: Literal["compact", "standard", "rich"] = "standard"
    tone: dict[str, float] = Field(
        default_factory=lambda: {"humor": 0.5, "suspense": 0.5, "darkness": 0.5, "passion": 0.5}
    )


class ProjectUpdate(BaseModel):
    """Bookshelf management actions (PRD v1.3 §15.4).

    `title` renames only; `status` walks the transition matrix in
    `services.projects.STATUS_TRANSITIONS`. No content is ever touched here.
    """

    title: str | None = Field(default=None, min_length=1, max_length=200)
    status: Literal["paused", "serializing", "finished", "archived"] | None = None


class PurgeProjectRequest(BaseModel):
    """彻底删除已归档小说的确认载荷。

    不可撤销的操作不该靠一个布尔值放行：作者必须把书名原样打一遍，
    服务端逐字比对，对不上就拒绝（422）。
    """

    confirm_title: str = Field(min_length=1, max_length=200)


class IntentUpdate(BaseModel):
    """FR-DIR-13 作者意图控制面。保存即生效，不触发升版。"""

    author_intent: str | None = Field(default=None, max_length=2000)
    current_focus: str | None = Field(default=None, max_length=500)


class DriftIgnoreRequest(BaseModel):
    """FR-DIR-14：作者选择忽略偏航提示，留痕用。"""

    state_version: int
    note: str = Field(default="", max_length=500)


class SetupStateUpdate(BaseModel):
    """Wizard progress for a `planning` project (§15.3 可中断续填).

    `drafts` is merged **key by key** into what is already stored, so a caller
    can send only the fields it just changed. Sending the whole object still
    works and still overwrites every key it contains — that keeps the old
    full-snapshot callers correct while making field-level autosave cheap.
    """

    step: int | None = Field(default=None, ge=1, le=20)
    total_steps: int | None = Field(default=None, ge=1, le=20)
    drafts: dict[str, Any] | None = None
    #: 立项期的书名，直接同步到 `projects.title`，否则书架卡片会一直显示
    #: `seed[:20]` 的占位标题（作者选了书名却看不到）。
    title: str | None = Field(default=None, max_length=200)


class OnboardingDraftRequest(BaseModel):
    #: 客户端生成的 id。重试、双击、React StrictMode 的双次挂载都会重复调用
    #: 这个接口，带上 id 就变成幂等写入，不会在书架上多出一本空书。
    draft_id: UUID | None = None
    seed_idea: str = Field(min_length=1, max_length=5000)
    title: str | None = Field(default=None, max_length=200)
    genre_primary: str | None = None
    platform_id: str | None = None
    step: int = Field(default=1, ge=1, le=20)
    drafts: dict[str, Any] | None = None


class OptionOut(BaseModel):
    id: UUID
    type: str
    title: str
    description: str | None = None
    predicted_delta: Any
    action_contract: dict[str, Any]
    risk_warning: str | None = None
    scores: dict[str, Any]
    passed_filter: bool
    filter_reason: str | None = None
    is_chosen: bool


class CustomInput(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


class PreviewOut(BaseModel):
    text: str


class FinalizeResult(BaseModel):
    chapter_id: UUID
    status: str
    chapter_version_id: UUID
    snapshot_id: UUID | None = None


# ---- Extended Feature Schemas -----------------------------------------------

class OnboardingAnalyzeRequest(BaseModel):
    idea: str = Field(min_length=5, max_length=5000)
    genre_primary: str | None = None
    platform_id: str | None = "fanqie"


class OnboardingAnalyzeResponse(BaseModel):
    titles: list[str]
    suggested_genre: str
    suggested_platform: str
    platform_fit_reason: str
    golden_finger: dict[str, Any]
    selling_points: list[str]
    protagonist: dict[str, Any]
    tone: dict[str, float]


class OnboardingMarketFitRequest(BaseModel):
    idea_summary: str = Field(min_length=5, max_length=5000)
    genre_primary: str
    platform_id: str
    benchmark_work_id: str | None = None


class OnboardingMarketFitResponse(BaseModel):
    """第 2 步「商业对标与节奏」的产出。

    `degraded=True` 只出现在 `provider=fake`（没有真实模型，离线演示/测试）时：
    正文来自按题材的规则模板，前端必须显式标注，不能让它看起来像模型判断。
    `innovation_score` 因此允许为空——模板不做没有依据的打分。

    真实 provider 答不出可用结果时**不再**退回模板，而是 422 让作者重试；
    模板句是我们写的，混进「模型给的方案」里会直接误导创作决策。
    """

    benchmark_title: str
    pace_advice: str
    payoff_cycle: str
    toxic_warnings: list[str]
    innovation_score: int | None = None
    suggestions: list[str] = Field(default_factory=list)
    #: 标杆与本书题材的匹配程度，决定 prompt 是「可借设定」还是「只借节奏」。
    benchmark_match: Literal[
        "author", "exact", "genre_cross_platform", "platform_other_genre", "any"
    ] = "exact"
    degraded: bool = False


class OnboardingBibleGenerateRequest(BaseModel):
    title: str
    seed_idea: str
    genre_primary: str
    platform_id: str
    golden_finger: dict[str, Any] | None = None
    protagonist_name: str | None = None


class OnboardingBibleResponse(BaseModel):
    power_system: dict[str, Any]
    factions: list[dict[str, Any]]
    characters: list[dict[str, Any]]
    hidden_truth: str
    world_rules: list[dict[str, Any]]


class OnboardingPlanGenerateRequest(BaseModel):
    title: str
    genre_primary: str
    platform_id: str
    world_bible: dict[str, Any]
    characters: list[dict[str, Any]]
    #: FR-ONB-08. Wizard step 5; drives how many Beats each chapter gets.
    length_preset: Literal["compact", "standard", "rich"] = "standard"
    #: FR-DIR-13. `planning` draft this plan belongs to; when set, the project's
    #: `author_intent` / `current_focus` are injected into the planner prompt.
    project_id: UUID | None = None


class OnboardingPlanResponse(BaseModel):
    volume_title: str
    volume_goal: str
    chapters: list[dict[str, Any]]


class OnboardingCompleteRequest(BaseModel):
    title: str
    seed_idea: str
    genre_primary: str
    platform_id: str
    tone: dict[str, float] = Field(
        default_factory=lambda: {"humor": 0.5, "suspense": 0.5, "darkness": 0.5, "passion": 0.6}
    )
    world_bible: dict[str, Any]
    characters: list[dict[str, Any]]
    factions: list[dict[str, Any]]
    plan: dict[str, Any]
    #: Draft project created at step 1. When present the wizard instantiates
    #: into that row instead of creating a second one (PRD v1.3 §15.3).
    project_id: UUID | None = None
    selling_points: list[str] | None = None
    #: FR-ONB-08 chapter length preset, persisted on every created chapter.
    length_preset: Literal["compact", "standard", "rich"] = "standard"


class BeatRerenderRequest(BaseModel):
    style_preference: Literal["standard", "more_dramatic", "more_action", "more_dialogue", "faster_pace"] = "standard"
    custom_instruction: str | None = None


class BeatSpecPatch(BaseModel):
    """FR-DIR-12 / PRD 15.6：作者只能调呈现顺序与禁写项，不能改事实。

    改事实的唯一入口是回中栏重选或自定义推进——那会走 Delta 提交，留下痕迹。
    """

    #: 呈现顺序：`delta_item_id` 的排列。必须是本 Beat 现有 fact 的子集。
    presentation_order: list[UUID] | None = None
    #: 禁写项：不希望在这一拍出现的表述（如提前泄露的线索）。
    must_not_include: list[str] | None = None


class BeatTakeOut(BaseModel):
    run_id: UUID
    beat_id: UUID
    spec_version: int | None = None
    content: str
    model: str | None = None
    is_current: bool
    created_at: str


class ExportPreviewOut(BaseModel):
    project_id: UUID
    title: str
    total_words: int
    chapter_count: int
    characters_summary: list[dict[str, str]]
    content: str


class ChapterSettingsUpdate(BaseModel):
    """章节级设置（目前只有篇幅档位，FR-ONB-08）。

    档位只影响目标字数与每拍预算，不碰正文；定稿/发布后不可再改。
    """

    length_preset: Literal["compact", "standard", "rich"]


class ChapterPolishRequest(BaseModel):
    content: str = Field(min_length=1)
    reason: str = "manual_polish"


class ChapterPolishResponse(BaseModel):
    chapter_version: dict[str, Any]
    facts_check: dict[str, Any]


class TransitionBeatCreateRequest(BaseModel):
    scene_id: UUID | None = None
    summary: str = Field(min_length=1, max_length=500)
    seq: int | None = None


class PlannedBeat(BaseModel):
    beat_type: str = "action"
    summary: str = Field(min_length=1, max_length=500)


class PlannedScene(BaseModel):
    location_name: str = Field(min_length=1, max_length=200)
    goal_text: str = ""
    conflict: str = ""
    summary: str = ""
    beats: list[PlannedBeat] = Field(default_factory=list)


class PlannedChapter(BaseModel):
    """滚动开卷时的一章规划：目标、钩子、场景与拍子。

    新卷的章节必须自带场/拍计划：没有场拍就进不了导演台（Delta 需要落点），
    与其生成一批空壳章节，不如在入口就把契约说清楚。
    """

    title: str = Field(min_length=1, max_length=200)
    goal_text: str = Field(min_length=1, max_length=500)
    must_happen: list[str] = Field(default_factory=list)
    hook_type: str | None = None
    hook_text: str | None = None
    scenes: list[PlannedScene] = Field(default_factory=list)


class NextVolumeRequest(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    goal: str = Field(min_length=1, max_length=1000)
    chapters: list[PlannedChapter] = Field(min_length=1)
    #: 上一卷未写完时的显式越权开关，会写进审计事件。
    force: bool = False


