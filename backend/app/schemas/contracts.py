from __future__ import annotations

import re
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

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
    "character_goal",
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


class DeltaItemIn(BaseModel):
    seq: int = Field(ge=1, le=100)
    entity_type: EntityType
    entity_id: UUID | None = None
    entity_key: str | None = None
    field: str = Field(min_length=1, max_length=50)
    from_value: Any | None = None
    to_value: Any = None
    reason: str | None = None
    #: 呈现义务（文档 §6.7）：true 者有且仅有一个 enact 主呈现，false 者
    #: 是纯幕后事实、可以没有正文位置。呈现方式（enact/mention/...）记在
    #: `beat_delta_items.mode`，不在这条明细上重复一遍。
    must_present: bool = True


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
    #: Canon 事件类型（v3.2）。章节改文**不是**事件：它只产生新的正文版本，
    #: 世界事实没变就不该走这个入口。`correction` 必须指向被更正的事件。
    event_kind: Literal["fact", "correction", "branch"] = "fact"
    correction_of: UUID | None = None

    @model_validator(mode="after")
    def _correction_target(self) -> CommitRequest:
        if self.event_kind == "correction" and not self.correction_of:
            raise ValueError("event_kind=correction requires correction_of")
        if self.event_kind != "correction" and self.correction_of:
            raise ValueError("correction_of is only valid for event_kind=correction")
        return self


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


from app.schemas.creative_config import (
    POVMode,
    StoryScale,
    OpeningStyle,
    PovPerson,
    PovFocalization,
    PovPerspectiveMode,
    PovConfig,
    ProjectCreativeConfig,
    normalize_story_scale,
    normalize_opening_style,
)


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
    pov_mode: POVMode = "third_limited"
    story_scale: StoryScale = "long"
    chapter_word_target: int = Field(default=2500, ge=500, le=10000)
    word_count_target: int | None = Field(default=800000, ge=1000)
    opening_style: OpeningStyle = "auto"


class ProjectUpdate(BaseModel):
    """Bookshelf management actions (PRD v1.3 §15.4).

    `title` renames only; `status` walks the transition matrix in
    `services.projects.STATUS_TRANSITIONS`. No content is ever touched here.
    """

    title: str | None = Field(default=None, min_length=1, max_length=200)
    status: Literal["paused", "serializing", "finished", "archived"] | None = None
    pov_mode: POVMode | None = None
    story_scale: StoryScale | None = None
    chapter_word_target: int | None = Field(default=None, ge=500, le=10000)
    word_count_target: int | None = Field(default=None, ge=1000)
    opening_style: OpeningStyle | None = None


class PurgeProjectRequest(BaseModel):
    """彻底删除已归档小说的确认载荷。

    不可撤销的操作不该靠一个布尔值放行：作者必须把书名原样打一遍，
    服务端逐字比对，对不上就拒绝（422）。
    """

    confirm_title: str = Field(min_length=1, max_length=200)


class PurgeAllArchivedRequest(BaseModel):
    """一键彻底清除所有已归档小说的确认载荷。

    作者必须手动输入「确认删除全部书籍」，服务端逐字比对，对不上就拒绝（422）。
    """

    confirm_text: str = Field(min_length=1, max_length=100)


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
    pov_mode: POVMode | None = None
    story_scale: StoryScale | None = None
    chapter_word_target: int | None = Field(default=None, ge=500, le=10000)
    word_count_target: int | None = Field(default=None, ge=1000)
    opening_style: OpeningStyle | None = None


class OptionOut(BaseModel):
    id: UUID
    type: str
    title: str
    description: str | None = None
    predicted_delta: Any
    action_contract: dict[str, Any]
    dramatic_intent: dict[str, Any] = Field(default_factory=dict)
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

class OnboardingBibleGenerateRequest(BaseModel):
    title: str
    seed_idea: str
    genre_primary: str
    platform_id: str
    golden_finger: dict[str, Any] | None = None
    protagonist_name: str | None = None
    #: 第 2 步定下的内核。圣经是**按内核生成**的（文档 §4.1 第 3 步输入 = Kernel），
    #: 不是先有设定再倒推身份。
    kernel: dict[str, Any] | None = None


class SetupProtagonistRequest(BaseModel):
    """第 1 步的「主角最小人物行」（文档 §4.1）。

    只有姓名与一句话定位：第 2 步内核的 `protagonist_id` 要指向一个真实行，
    等第 3 步建圣经再补全成完整人物卡。
    """

    name: str = Field(min_length=1, max_length=50)
    positioning: str = Field(default="", max_length=200)


class LegacyOnboardingBibleResponse(BaseModel):
    """旧的「设定集」形状：仍由 `/onboarding/generate-bible` 与开书写入使用。

    第 3 步（`/onboarding/bible`）不再产出它，改用下面的 `OnboardingBibleResponse`
    （Stage 3 方案的 Bible v0）。两个端点并存是为了不让开书链路跟着改形状。
    """

    power_system: dict[str, Any]
    factions: list[dict[str, Any]]
    characters: list[dict[str, Any]]
    hidden_truth: str
    world_rules: list[dict[str, Any]]


#: Bible 业务字段的四种状态 + 三种来源（Stage 3 方案 §3）。
#: `unknown` / `deferred` 的 value、source 必须是 null——没有内容，就没有来源。
BibleStatus = Literal["confirmed", "proposed", "unknown", "deferred"]
BibleSource = Literal["user_input", "ai_inferred", "derived"]


class BibleField(BaseModel):
    """Bible 里的一个独立业务字段。

    与 Kernel 的三段式服务的是同一件事：把「说的是什么」和「谁说的、算不算数」
    分开存。少一个 status，下游就没法区分作者拍板的设定与 AI 的顺手一提。
    """

    value: Any = None
    status: BibleStatus = "unknown"
    source: BibleSource | None = None

    @model_validator(mode="after")
    def _unknown_has_no_source(self) -> BibleField:
        # unknown/deferred 带 source 等于「一个没有内容的断言来自某人」——
        # 自相矛盾，而且会让下游误以为有据可查。统一抹成 null。
        has_value = self.value not in (None, "", [], {})
        if self.status in ("unknown", "deferred"):
            if has_value:
                raise ValueError(
                    "unknown/deferred 表示没有内容：value 必须为空，"
                    "不要用 status 掩盖一个猜测"
                )
            self.source = None
            return self
        if not has_value:
            raise ValueError("有内容的字段不能没有 value")
        return self


class BibleWorldSetting(BaseModel):
    setting: BibleField = Field(default_factory=BibleField)
    #: 故事开始时世界的宏观状态（不是 Genesis 的逐项状态）。
    world_state_premise: BibleField = Field(default_factory=BibleField)


class BibleApocalypse(BaseModel):
    cause: BibleField = Field(default_factory=BibleField)
    characteristics: list[BibleField] = Field(default_factory=list)
    survival_environment: BibleField = Field(default_factory=BibleField)


class BibleWorld(BaseModel):
    setting: BibleField = Field(default_factory=BibleField)
    world_state_premise: BibleField = Field(default_factory=BibleField)
    apocalypse: BibleApocalypse = Field(default_factory=BibleApocalypse)


class BibleWorldRule(BaseModel):
    """一条世界客观运行规则：规则是什么 + 它管到哪儿（scope）。"""

    rule: BibleField = Field(default_factory=BibleField)
    scope: BibleField = Field(default_factory=BibleField)


class BibleAbilitySystem(BaseModel):
    name: BibleField = Field(default_factory=BibleField)
    #: 能力概念（是什么）。不等于规则（怎么算、到哪为止）。
    core_function: BibleField = Field(default_factory=BibleField)
    activation: BibleField = Field(default_factory=BibleField)
    limitations: list[BibleField] = Field(default_factory=list)
    costs: list[BibleField] = Field(default_factory=list)
    exceptions: list[BibleField] = Field(default_factory=list)


class BibleCharacter(BaseModel):
    #: 引用 Kernel 里的角色，不是新造 id；只用于串起 relationships。
    character_id: str
    identity: BibleField = Field(default_factory=BibleField)
    role: BibleField = Field(default_factory=BibleField)
    #: 稳定特征——不得写「此刻受了伤」这类 Runtime 状态。
    stable_traits: list[BibleField] = Field(default_factory=list)
    goals: list[BibleField] = Field(default_factory=list)
    knowledge: list[BibleField] = Field(default_factory=list)


class BibleRelationship(BaseModel):
    character_ids: list[str] = Field(default_factory=list)
    relationship: BibleField = Field(default_factory=BibleField)
    emotional_basis: BibleField = Field(default_factory=BibleField)
    conflicts: list[BibleField] = Field(default_factory=list)


class BibleMystery(BaseModel):
    mystery_id: str
    question: BibleField = Field(default_factory=BibleField)
    #: 谜底当前是否已知。允许 unknown——悬疑本来就靠「还不知道」活着。
    truth_status: BibleField = Field(default_factory=BibleField)
    #: 何时、对谁、以什么程度揭露；不写谜底本身。
    reveal_boundary: BibleField = Field(default_factory=BibleField)


class BibleKnowledgeBoundaries(BaseModel):
    """三份认知分开存：写进 objective_truth 就等于替作者定了世界真相。"""

    objective_truth: list[BibleField] = Field(default_factory=list)
    protagonist_knowledge: list[BibleField] = Field(default_factory=list)
    reader_knowledge: list[BibleField] = Field(default_factory=list)


class BibleUnresolvedItem(BaseModel):
    field: str
    importance: Literal["high", "medium", "low"] = "medium"
    reason: str = ""


# ---------------------------------------------------------------------------
# Novel Bible v2.0 纯值本体模型
# ---------------------------------------------------------------------------

PowerCategory = Literal[
    "supernatural", "tech", "cultivation", "martial", "none",
    "power_progression", "special_ability", "goldfinger_system", "social_hierarchy", "other"
]
ItemType = Literal[
    "weapon", "tool", "relic", "artifact", "ordinary",
    "goldfinger_carrier", "key_artifact", "clue_item", "resource", "other"
]
RoleTier = Literal[
    "protagonist", "primary_support", "key_partner", "antagonist", "recurring_guest", "supporting"
]
RevealStage = Literal["early", "mid", "late", "climax", "finale"]
Importance = Literal["high", "medium", "low"]
DomainName = Literal[
    "world", "power", "power_systems", "faction", "factions",
    "location", "locations", "key_items", "character", "characters",
    "mystery", "plot_logic"
]

PLACEHOLDER_STRINGS = {"未知", "未定", "待定", "暂无", "unknown", "none", "null", "N/A", "n/a"}


def _clean_nullable_str(val: str | None) -> str | None:
    if val is None:
        return None
    s = str(val).strip()
    return None if (not s or s.lower() in PLACEHOLDER_STRINGS) else s


class PureValueStr(str):
    value: str | None = None
    status: str = "proposed"
    source: str | None = "ai_inferred"

    def __new__(cls, content: Any = "", status: str = "proposed", source: str | None = "ai_inferred"):
        text_val = str(content or "")
        obj = super().__new__(cls, text_val)
        obj.value = text_val if text_val else None
        obj.status = status
        obj.source = source
        return obj


class WorldRule(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    rule_id: str
    name: str = ""
    description: str
    scope: Any = "universal"
    absolute_limits: str | None = None
    rule_status: str = "proposed"
    rule_source: str | None = "ai_inferred"

    @property
    def rule(self) -> PureValueStr:
        return PureValueStr(self.description, status=self.rule_status, source=self.rule_source)

    @model_validator(mode="after")
    def normalize_nulls(self) -> WorldRule:
        self.absolute_limits = _clean_nullable_str(self.absolute_limits)
        if isinstance(self.scope, str) and not isinstance(self.scope, PureValueStr):
            self.scope = PureValueStr(self.scope)
        return self


class WorldSetting(BaseModel):
    background: str = ""
    era_and_tech_level: str | None = None
    macro_environment: str = ""
    world_rules: list[WorldRule] = Field(default_factory=list)

    @property
    def setting(self) -> str:
        return self.background

    @setting.setter
    def setting(self, val: str) -> None:
        self.background = val

    @property
    def apocalypse(self) -> Any:
        class _Apoc:
            def __init__(self, macro: str):
                self.cause = PureValueStr("", status="unknown", source=None)
                self.characteristics = []
                self.survival_environment = PureValueStr(macro, status="proposed", source="ai_inferred")
        return _Apoc(self.macro_environment)

    @model_validator(mode="before")
    @classmethod
    def _coerce_setting(cls, data: Any) -> Any:
        if isinstance(data, dict):
            if "setting" in data and not data.get("background"):
                data["background"] = data["setting"]
            data.pop("setting", None)
        return data

    @model_validator(mode="after")
    def normalize_nulls(self) -> WorldSetting:
        self.era_and_tech_level = _clean_nullable_str(self.era_and_tech_level)
        return self


class PowerTier(BaseModel):
    tier_level: int | None = None
    tier_name: str = ""
    description: str = ""
    cost_or_limits: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _coerce_tier(cls, v: Any) -> Any:
        if isinstance(v, str):
            return {"tier_name": v, "description": v}
        return v

    @model_validator(mode="after")
    def normalize_nulls(self) -> PowerTier:
        self.cost_or_limits = _clean_nullable_str(self.cost_or_limits)
        return self


class PowerSystem(BaseModel):
    system_id: str
    name: str
    category: PowerCategory = "supernatural"
    core_mechanic: str = ""
    core_function: str = ""
    tier_system: list[PowerTier] = Field(default_factory=list)
    tiers_or_stages: list[str] = Field(default_factory=list)
    hard_rules: list[str] = Field(default_factory=list)
    activation_and_rules: str | None = None
    limitations_and_costs: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def normalize_nulls(self) -> PowerSystem:
        self.activation_and_rules = _clean_nullable_str(self.activation_and_rules)
        if not self.core_mechanic and self.core_function:
            self.core_mechanic = self.core_function
        elif not self.core_function and self.core_mechanic:
            self.core_function = self.core_mechanic
        if not self.tiers_or_stages and self.tier_system:
            self.tiers_or_stages = [t.tier_name for t in self.tier_system if t.tier_name]
        if not self.hard_rules and self.limitations_and_costs:
            self.hard_rules = list(self.limitations_and_costs)
        elif not self.limitations_and_costs and self.hard_rules:
            self.limitations_and_costs = list(self.hard_rules)
        return self

    @property
    def limitations(self) -> list[PureValueStr]:
        return [PureValueStr(r) for r in self.hard_rules]


class Faction(BaseModel):
    faction_id: str
    name: str
    nature: str = ""
    faction_type: str = "organization"
    doctrine: str = ""
    stance_and_goal: str = ""
    social_status: str = ""
    influence_scope: str | None = None

    @model_validator(mode="after")
    def normalize_nulls(self) -> Faction:
        self.influence_scope = _clean_nullable_str(self.influence_scope)
        if not self.doctrine and self.stance_and_goal:
            self.doctrine = self.stance_and_goal
        elif not self.stance_and_goal and self.doctrine:
            self.stance_and_goal = self.doctrine
        return self


class Location(BaseModel):
    location_id: str
    name: str
    location_type: str = "scene"
    terrain_and_climate: str = ""
    strategic_value: str = ""
    features: str = ""

    @model_validator(mode="after")
    def normalize_fields(self) -> Location:
        if not self.features and (self.terrain_and_climate or self.strategic_value):
            parts = [p for p in (self.terrain_and_climate, self.strategic_value) if p]
            self.features = "；".join(parts)
        return self


class KeyItem(BaseModel):
    item_id: str
    name: str
    item_type: ItemType = "artifact"
    physical_appearance: str = ""
    inherent_properties: str = ""
    linked_system_id: str | None = None
    origin_lore: str | None = None

    @property
    def description(self) -> str:
        parts = [p for p in (self.physical_appearance, self.inherent_properties) if p]
        return "；".join(parts)

    @model_validator(mode="before")
    @classmethod
    def _coerce_desc(cls, data: Any) -> Any:
        if isinstance(data, dict):
            if "description" in data and not data.get("inherent_properties"):
                data["inherent_properties"] = data["description"]
            data.pop("description", None)
        return data

    @model_validator(mode="after")
    def normalize_nulls(self) -> KeyItem:
        self.linked_system_id = _clean_nullable_str(self.linked_system_id)
        self.origin_lore = _clean_nullable_str(self.origin_lore)
        return self


class CharacterProfile(BaseModel):
    character_id: str
    name: str
    role_tier: RoleTier = "supporting"
    public_identity: str = ""
    personality: str = ""
    speech_style: str = ""
    stable_traits: list[str] = Field(default_factory=list)
    initial_abilities_or_skills: list[str] = Field(default_factory=list)
    baseline_goal: str = ""

    @property
    def identity(self) -> str:
        return self.public_identity

    @identity.setter
    def identity(self, val: str) -> None:
        self.public_identity = val

    @model_validator(mode="before")
    @classmethod
    def _coerce_character(cls, data: Any) -> Any:
        if isinstance(data, dict):
            if "identity" in data and not data.get("public_identity"):
                data["public_identity"] = data["identity"]
            data.pop("identity", None)
            skills = data.get("initial_abilities_or_skills")
            if isinstance(skills, str):
                parts = [s.strip() for s in re.split(r"[,，、\n]+", skills) if s.strip()]
                data["initial_abilities_or_skills"] = parts
        return data


class RelationshipProfile(BaseModel):
    relationship_id: str = ""
    character_ids: list[str] = Field(default_factory=list)
    party_a_id: str = ""
    party_b_id: str = ""
    relation_label: str = "盟友"
    emotional_foundation: str = ""
    interaction_chemistry: str = ""

    @property
    def emotional_bond(self) -> str:
        return self.emotional_foundation

    @emotional_bond.setter
    def emotional_bond(self, val: str) -> None:
        self.emotional_foundation = val

    @property
    def relationship_type(self) -> str:
        return self.relation_label

    @relationship_type.setter
    def relationship_type(self, val: str) -> None:
        self.relation_label = val

    @model_validator(mode="before")
    @classmethod
    def _coerce_ids(cls, data: Any) -> Any:
        if isinstance(data, dict):
            cids = list(data.get("character_ids") or [])
            pa = str(data.get("party_a_id") or "").strip()
            pb = str(data.get("party_b_id") or "").strip()
            if not cids and pa and pb:
                cids = [pa, pb]
            elif cids and not pa and not pb and len(cids) >= 2:
                data["party_a_id"] = cids[0]
                data["party_b_id"] = cids[1]
            data["character_ids"] = cids
            if not data.get("relationship_id") and pa and pb:
                data["relationship_id"] = f"rel_{pa}_{pb}"
            if "emotional_bond" in data and not data.get("emotional_foundation"):
                data["emotional_foundation"] = data["emotional_bond"]
            data.pop("emotional_bond", None)
            if "relationship_type" in data and not data.get("relation_label"):
                data["relation_label"] = data["relationship_type"]
            data.pop("relationship_type", None)
        return data


class MysteryEntry(BaseModel):
    mystery_id: str
    title: str = ""
    question: str = ""
    truth_summary: str | None = None
    reveal_stage: RevealStage = "mid"
    must_hide_until_reveal: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def normalize_nulls(self) -> MysteryEntry:
        self.truth_summary = _clean_nullable_str(self.truth_summary)
        if not self.title and self.question:
            self.title = self.question[:30]
        elif not self.question and self.title:
            self.question = self.title
        return self

    @property
    def truth_status(self) -> PureValueStr:
        return PureValueStr(
            self.truth_summary or "",
            status="unknown" if not self.truth_summary else "proposed",
            source=None if not self.truth_summary else "ai_inferred",
        )


class UnresolvedItem(BaseModel):
    domain: DomainName = "world"
    item: str = ""
    field: str = ""
    importance: Importance = "medium"
    reason: str = ""

    @model_validator(mode="after")
    def normalize_fields(self) -> UnresolvedItem:
        if not self.field and self.item:
            self.field = self.item
        elif not self.item and self.field:
            self.item = self.field
        return self


class NovelBibleV2(BaseModel):
    model_config = ConfigDict(extra="ignore")

    bible_version: Literal["2.0", "0.1"] = "2.0"
    world: WorldSetting = Field(
        default_factory=lambda: WorldSetting(setting="", macro_environment="")
    )
    power_systems: list[PowerSystem] = Field(default_factory=list)
    factions: list[Faction] = Field(default_factory=list)
    locations: list[Location] = Field(default_factory=list)
    key_items: list[KeyItem] = Field(default_factory=list)
    characters: list[CharacterProfile] = Field(default_factory=list)
    relationships: list[RelationshipProfile] = Field(default_factory=list)
    mystery_registry: list[MysteryEntry] = Field(default_factory=list)
    common_knowledge_baseline: list[str] = Field(default_factory=list)
    unresolved_items: list[UnresolvedItem] = Field(default_factory=list)
    misplaced_abilities: int = 0
    unconfirmed_truths: list[str] = Field(default_factory=list)


    @model_validator(mode="after")
    def validate_cross_references(self) -> NovelBibleV2:
        sys_ids = {s.system_id for s in self.power_systems}
        for item in self.key_items:
            if item.linked_system_id and item.linked_system_id not in sys_ids:
                raise ValueError(f"key_items 引用了不存在的 system_id: {item.linked_system_id}")
        return self

    @property
    def world_rules(self) -> list[WorldRule]:
        return self.world.world_rules

    @world_rules.setter
    def world_rules(self, val: list[WorldRule]) -> None:
        self.world.world_rules = val

    @property
    def ability_systems(self) -> list[PowerSystem]:
        return self.power_systems

    @property
    def knowledge_boundaries(self) -> Any:
        class _KB:
            def __init__(self, truths: list[str], ckb: list[str]):
                self.objective_truth = [PureValueStr(t) for t in truths]
                self.protagonist_knowledge = [PureValueStr(k) for k in ckb]
                self.reader_knowledge = []
        return _KB(self.unconfirmed_truths, self.common_knowledge_baseline)


class BibleProposalResponse(BaseModel):
    bible: NovelBibleV2
    lifecycle_status: Literal["draft", "confirmed"] = "draft"
    source: str = "model"
    problems: list[str] = Field(default_factory=list)


# 保持别名对齐以平滑兼容既有导入与 FastAPI 路由 response_model
OnboardingBibleResponse = NovelBibleV2



class BibleGenerateRequest(BaseModel):
    """第 3 步：按已确认的 Story Kernel 生成 Bible v0（Stage 3 方案）。

    **不接收 golden_finger**：金手指属于第 2 步的故事身份，不在这一步重新创作；
    圣经只按内核长出来，避免同一件事在两处各定一个版本。
    """

    #: 已确认的内核。缺省时服务端从项目 `projects.kernel` 取。
    kernel: dict[str, Any] | None = None
    #: 作者已确认的补充信息（逐条文本）。
    user_confirmed_decisions: list[str] = Field(default_factory=list)
    #: 作者额外设定的其他内容（自由文本）。
    additional_user_settings: str = ""


class ContractCompileRequest(BaseModel):
    """第 4 步：把 Kernel 与 Bible 编译成 Baseline Contract v0（Stage 4 方案）。

    只接收**已确认**的两份上游文档。不接收 Plan —— 这一阶段编译的是基础约束，
    卷/章/Arc/伏笔位置属于 Contract v1（`/contract/compiled-v1`）。
    """

    kernel: dict[str, Any] | None = None
    bible: dict[str, Any] | None = None
    #: 作者已确认的关键决策（逐条文本）。会原样进 prompt 的「用户已确认的关键决策」。
    confirmed_decisions: list[str] = Field(default_factory=list)


class OpeningConditionsRequest(BaseModel):
    """第 5 步：生成 OpeningConditions（Stage 5 方案）。

    只接收**已确认**的上游：内核、设定、契约。**不接收 Plan** —— 顺序反过来才
    说得通：先定从哪一刻开始，再排前三章写什么。把细纲当输入会让模型拿一份
    已经写死的开局倒推时间起点，两者必然对不上。

    产出是「一份文档 + 一个待确认的时间锚点」。整份文档按推荐锚点算好，
    锚点标 `proposed`；作者要么确认它（`/opening-conditions/confirm`），
    要么带着 `anchor_choice` 重新生成一份。
    """

    kernel: dict[str, Any] | None = None
    bible: dict[str, Any] | None = None
    contract: dict[str, Any] | None = None
    #: 作者补充的开局要求（自由文本或逐条）。进 prompt 的「用户指定的开局要求」。
    opening_preferences: list[str] = Field(default_factory=list)
    #: 作者已选定的时间锚点。给了就按这一刻**整份重算**，并直接标 confirmed——
    #: 换锚点会改变哪些事已经发生，只改锚点那一句会让文档自相矛盾。
    anchor_choice: str | None = None


class OpeningAnchorConfirmRequest(BaseModel):
    """确认开局时间锚点（不改其余内容）。

    `document` 是前端当前展示的那份草案，原样回传。`label` 只在作者选了一个
    **不同**的时间点时才给——那种情况应改用 `POST /opening-conditions` 带
    `anchor_choice` 重新生成，直接改标签会被服务端拒绝。
    """

    document: dict[str, Any]
    label: str | None = None


class GenesisGenerateRequest(BaseModel):
    """第 6 步：生成 Genesis 初始世界状态（提示词 §四）。

    只接收**已确认**的上游四件套。Genesis 是 L0 基准，拿草案倒推初始状态
    会让作者每改一次上游就得重写一次历史。

    产出是 `lifecycle_status=draft` 的文档：确认是作者的动作，服务端不代劳。
    """

    kernel: dict[str, Any] | None = None
    bible: dict[str, Any] | None = None
    contract: dict[str, Any] | None = None
    #: 第 5 步已确认的 OpeningConditions / 锚点提案。
    opening_conditions: dict[str, Any] | None = None
    #: Step 3A 选定的开局锚点
    selected_anchor: dict[str, Any] | None = None


class GenesisConfirmRequest(BaseModel):
    """确认 Genesis（草案 → 已确认，此后不可覆盖）。

    `document` 是前端当前展示的那份草案，原样回传：确认的对象必须是作者
    看见的那一份，不能是服务端另算的一份。
    """

    document: dict[str, Any]
    #: 用来跑交叉自检（未来事件有没有泄漏、人物存在状态是否与锚点冲突）。
    opening_conditions: dict[str, Any] | None = None


class ArchitectureGenerateRequest(BaseModel):
    """第 7 步：生成 Narrative Architecture（设计文档 §3）。

    只接收**已确认**的上游五件套。这一阶段可以提方案，但不能拿草案当依据：
    拿草案推出来的架构，作者改一版上游就得全部重做，而下游 Planning 已经
    照着它写了细纲。

    产出是 `design_status=proposed` 的文档：确认是作者的动作，服务端不代劳。
    """

    kernel: dict[str, Any] | None = None
    #: 第 3 步的 Novel Bible。`character_architecture.character_ref` 要按它的
    #: 人物 id 校验，缺了就无法判断「叙事功能绑到谁身上」。
    bible: dict[str, Any] | None = None
    contract: dict[str, Any] | None = None
    opening_conditions: dict[str, Any] | None = None
    #: 第 6 步已确认的 Genesis。缺省时服务端从 `projects.genesis` 取。
    genesis: dict[str, Any] | None = None


class ArchitectureConfirmRequest(BaseModel):
    """确认叙事架构（草案 → 已确认，此后不可被草案覆盖）。

    `document` 是前端当前展示的那份草案，原样回传：确认的对象必须是作者
    看见的那一份，不能是服务端另算的一份。
    """

    document: dict[str, Any]
    #: 用来跑交叉自检（人物引用是否落地、结局边界是否与契约冲突）。
    bible: dict[str, Any] | None = None
    opening_conditions: dict[str, Any] | None = None
    contract: dict[str, Any] | None = None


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
    #: 第 5 步已确认的 OpeningConditions。给了就把开局压成规划约束
    #: （时间锚点 / 世界条件 / 此刻尚未发生的事），否则细纲会按模型自己的直觉写，
    #: 与作者刚定的开局打架。
    opening_conditions: dict[str, Any] | None = None
    #: 第 6 步已确认的 Genesis。给了就把初始状态压成规划约束（谁在哪、有什么、
    #: 知道什么、哪些域还没初始化）。不喂给规划师，前三章会写出「开局没有的人」。
    genesis: dict[str, Any] | None = None
    #: 第 7 步已确认的叙事架构。给了就把宏观结构压成规划约束（主线各自的目标与
    #: 完成条件、必须回答的问题、尚未定的决定）。不给，细纲会自己发明一条主线。
    architecture: dict[str, Any] | None = None
    #: 第 4 步已确认的 Baseline Contract。包含时间线禁区与文风护栏。
    contract: dict[str, Any] | None = None


class OnboardingPlanResponse(BaseModel):
    volume_title: str
    volume_goal: str
    chapters: list[dict[str, Any]]


class OnboardingCompleteRequest(BaseModel):
    #: 书名。第 1 步不再让作者确认书名，所以允许为空——此时用「未命名」占位，
    #: 绝不拿创意摘句冒充书名（作者会以为那是自己定过的）。
    title: str = Field(default="未命名", max_length=200)
    seed_idea: str
    #: 题材 / 平台都落 `projects` 上的外键列，且都允许 NULL：作者选「由系统判断」
    #: 时它们就是空的。空串写不进去（`''` 不是 `genres.code`），所以这里用
    #: `None` 表示「未定」，由调用方决定回落到哪个既有值。
    genre_primary: str | None = None
    platform_id: str | None = None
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
    #: 金手指（立项期产物）。开书时传给「初始认知」，避免主角连自己有金手指都不知道。
    golden_finger: dict[str, Any] | None = None
    #: FR-ONB-08 chapter length preset, persisted on every created chapter.
    length_preset: Literal["compact", "standard", "rich"] = "standard"
    pov_mode: POVMode = "third_limited"
    story_scale: StoryScale = "long"
    chapter_word_target: int = Field(default=2500, ge=500, le=10000)
    word_count_target: int | None = Field(default=800000, ge=1000)
    opening_style: OpeningStyle = "auto"
    #: 故事内核。给了就按它派生闸门条款；不给则退回只有平台不变量的默认契约。
    kernel: dict[str, Any] | None = None
    #: 第 4 步作者确认过的 Baseline Contract v0 文档（提示词 §5 Schema）。
    #: 开书向导会带上它，但**建书以服务端重新编译的结构性契约为准**：
    #: 那一份同时产出文档与闸门条款，两者不会各说各话。这里保留字段是为了
    #: 让「作者确认过什么」留痕；文档本身写进 `world_bibles.contract`。
    contract: dict[str, Any] | None = None
    #: 同一份契约的**闸门条款**（`world_bibles.rules`），由内置编译器投影而来，
    #: 每条带 `judge` / `params` / `scope`。给了就不再用内核重新派生一套——
    #: 否则作者确认的文档与闸门实际检查的规则会对不上。
    contract_clauses: list[dict[str, Any]] | None = None
    #: 第 5 步作者确认过的 OpeningConditions 文档（提示词 §4 Schema）。
    #: 时间锚点必须是 `confirmed`；没确认的会被 `enforce_anchor_confirmed` 挡在建书
    #: 之外——Genesis 不可重写，不能在「不知道从哪一刻开始」的情况下冻结它。
    opening_conditions: dict[str, Any] | None = None
    #: 第 6 步作者确认过的 Genesis 文档（提示词 §4 Schema）。
    #: `lifecycle_status` 必须是 `confirmed`；草案会被 `enforce_confirmed` 挡在建书
    #: 之外——它是 L0 资产，写进去就冻结，不能拿一份没人看过的初始状态开书。
    genesis: dict[str, Any] | None = None
    #: 第 7 步作者确认过的叙事架构文档（设计文档 §5 Schema）。
    #: `design_status` 必须是 `confirmed`；草案会被 `enforce_confirmed` 挡在建书
    #: 之外——细纲是照着它写的，不能拿一份没人看过的设计当既定事实。
    architecture: dict[str, Any] | None = None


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




class ContractRuleIn(BaseModel):
    """契约规则（设计文档 v2.0 §6.2 的 ContractRule）。

    存进 `world_bibles.rules`。`params` / `effective` / `source` 是实现必需的三
    个扩展字段：阈值要有地方放，生效区间要有地方放，「这条谁定的」决定内核重新
    派生时会不会覆盖作者手写的规则。
    """

    id: str | None = None
    name: str | None = None
    content: str
    layer: Literal["hard", "structural", "soft", "preference"]
    #: code:entity.<8 种> / code:structural.<4 种> / semantic / none
    judge: str = "none"
    category: Literal["world", "behavior", "reveal", "style"] = "world"
    scope: str = "global"
    status: Literal["proposed", "confirmed", "deprecated"] | None = None
    exceptions: list[str] = Field(default_factory=list)
    params: dict[str, Any] = Field(default_factory=dict)
    effective: dict[str, Any] = Field(default_factory=dict)
    source: Literal["system", "author", "model"] = "model"


#: 旧名字：契约「条款」。四层的取值没变，只是文档把它叫规则。
ContractClauseIn = ContractRuleIn


class ContractCreateRequest(BaseModel):
    rules: list[ContractRuleIn] = Field(default_factory=list)
    #: 兼容旧客户端：仍可以按 `clauses` 提交，两个字段合并处理。
    clauses: list[ContractRuleIn] = Field(default_factory=list)
    source: Literal["system", "author", "model"] = "model"
    confirm: bool = False
    effective_from_chapter: int = 1
    effective_to_chapter: int | None = None

    @property
    def all_rules(self) -> list[ContractRuleIn]:
        return [*self.rules, *self.clauses]


class KernelSaveRequest(BaseModel):
    """故事内核草稿（Stage 1 方案 §4 的 Kernel 文档）。

    文档本身是「业务字段 → `{value, status, source}`」的嵌套结构，这里不拆列、
    也不做取值校验：草稿阶段作者可能只改了一格，保存不该拦人。必填与状态
    合法性校验放在 `normalize_kernel` / 「确认」那一步（`confirm_kernel`）。

    `protagonist_id` 只是为了让调用方显式说明「这个内核属于谁」，它不是
    Kernel 文档的字段；Kernel 文档本身由 `kernel` 原样承载。
    """

    #: 完整 Kernel 文档。缺省表示「这次只提交主角引用，不动内核内容」。
    kernel: dict[str, Any] = Field(default_factory=dict)
    #: 主角人物 id。第 1 步落下的那一行；不填时服务端从项目列取。
    protagonist_id: str | None = None


class KernelProposeRequest(BaseModel):
    """让模型按 Stage 1 方案生成 Story Kernel。

    输入就是 USER PROMPT 的三个占位符：
    `original_idea` / `user_preferences` / `user_constraints`。
    原始创意直接进内核生成，中间不再有独立的「创意解析」节点。

    这里**没有** `bible`：文档 §4.1 把定内核排在建圣经之前，内核不该反过来读圣经。
    """

    #: 原始创意。缺省时从项目 `seed_idea` 取。
    original_idea: str | None = None
    #: 作者在界面上选的创作偏好（题材 / 平台等），文本或结构均可。
    user_preferences: Any = None
    #: 作者明确写下的创作约束。
    user_constraints: str | None = None
    #: 兼容旧调用方：等价的 `original_idea` 别名，二者给一个即可。
    seed_idea: str | None = None


class WaiverCreateRequest(BaseModel):
    gate: Literal["G1", "G2", "G3", "G4-A", "G4-B", "G5", "G6"]
    rule_key: str
    scope: dict[str, Any] = Field(default_factory=dict)
    reason: str
    expires_at: str | None = None


class BaselineCreateRequest(BaseModel):
    source_refs: dict[str, Any] = Field(default_factory=dict)


class FinalizeRequest(BaseModel):
    """G6 的乐观并发入口：客户端带上它看到的版本向量。

    任何关键依赖（状态/契约/基线/正文/规划/分支）变了，定稿就会被拒绝并
    要求重新载入，而不是拿旧状态提交新剧情。
    """

    expected_version_vector: dict[str, Any] | None = None


# Re-export Contract v2.0 schemas
from app.schemas.contract_v2 import (
    ChapterObligation,
    CharacterVoiceGuard,
    EnforcementPhase,
    ForeshadowWindow,
    RuleCeiling,
    RuleSeverity,
    SecrecyGuard,
    SemanticGuardrailsLLMOutput,
    StoryContractV2,
    StructuralObligations,
    StyleAndToneGuard,
    TimelineGuard,
)

# Re-export Blueprint v3.0 schemas
from app.schemas.arc_blueprint import (
    ArcBlueprintV3,
    ChapterBlueprint,
    ChapterWaypoint,
    ExitHookSpec,
    ForeshadowOp,
    ForeshadowWindowSpec,
    GravityPull,
)

