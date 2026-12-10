from __future__ import annotations

import re
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schemas.roles import ROLE_TIER_VALUES as _ROLE_TIER_VALUES
from app.schemas.roles import RoleTier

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


class CustomInput(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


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
    #: 生命周期阶段（v3 `bible_rules.stage`）。
    stage: str = "active"
    description: str
    scope: Any = "universal"
    absolute_limits: str | None = None
    rule_status: str = Field(default="proposed", exclude=True)
    rule_source: str | None = Field(default="ai_inferred", exclude=True)
    #: v3 `bible_rules` 的扩写字段：规则属于哪个域、什么条件下生效、
    #: 生效后发生什么、已确定的例外、与哪些规则互相制约。
    domain: str = "other"
    conditions: list[str] | None = None
    effects: list[str] | None = None
    exceptions: list[str] | None = None
    related_rule_ids: list[str] | None = None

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
    #: 生命周期阶段（v3 `bible_worlds.stage`）。
    stage: str = "active"
    background: str = ""
    setting: str = ""
    summary: str | None = None
    era_and_tech_level: str | None = Field(default=None, exclude=True)
    macro_environment: str = Field(default="", exclude=True)
    world_rules: list[WorldRule] = Field(default_factory=list)
    #: 以下是 v3 的 `bible_worlds` 字段。旧形状只留一段 background，于是
    #: 世界名 / 世界类型 / 核心前提 / 时代 / 文明 / 空间格局全在投影时蒸发。
    name: str = ""
    world_type: str = "other"
    core_premise: str = ""
    #: 老形状写一句人话（"现代"），v3 写 `{name, description}`：两种都要收，
    #: 否则作者写过的时代在拆表/投影时静默消失。
    era: dict[str, Any] | str | None = None
    #: v3 的 `environment = {description, key_features}`。旧形状只把它拍平成一句
    #: `macro_environment`，`key_features` 就再也回不去了。
    environment: dict[str, Any] | None = None
    civilization: dict[str, Any] | None = None
    spatial_structure: dict[str, Any] | None = None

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
        # 老数据只写一段背景：哪一边有值就把另一边补上，避免拆表时出现一半
        # 有内容、一半空白的「半截世界」。两边都有值时保持原样，不再互相覆盖。
        if isinstance(data, dict):
            if data.get("setting") and not data.get("background"):
                data["background"] = data["setting"]
            if data.get("background") and not data.get("setting"):
                data["setting"] = data["background"]
        return data

    @model_validator(mode="after")
    def normalize_nulls(self) -> WorldSetting:
        self.era_and_tech_level = _clean_nullable_str(self.era_and_tech_level)
        return self


class PowerTier(BaseModel):
    tier_level: int | None = None
    tier_name: str = ""
    description: str = ""
    #: v3 `bible_power_systems.tier_system` 的原始字段。`description` 是
    #: `capabilities` 拼出来的一句摘要，只有它的话「这一层要满足什么、能做到
    #: 什么」在整份重建时会被压成一段话。
    requirements: list[str] = Field(default_factory=list)
    capabilities: list[str] = Field(default_factory=list)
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
    #: 生命周期阶段（v3 `bible_power_systems.stage`）。
    stage: str = "active"
    category: PowerCategory = "supernatural"
    #: 核心运转机制与底层逻辑。
    core_mechanic: str = ""
    #: 主角可主动利用该机制获得的优势、破局手段或爽点。
    benefits_or_uses: list[str] = Field(default_factory=list)
    #: 历史镜像字段：旧实现把 core_mechanic 复制一份叫 core_function。现在只作为
    #: 旧数据的读入口（见 normalize_nulls），落盘时不再输出（exclude=True）。
    core_function: str = Field(default="", exclude=True)
    tier_system: list[PowerTier] = Field(default_factory=list)
    #: tier_system 的扁平名字索引。`warning_fix` 按字段路径寻址它，属于地址层而非
    #: 业务事实，保留。
    tiers_or_stages: list[str] = Field(default_factory=list)
    #: 该体系绝对做不到的事（能力天花板）。
    hard_rules: list[str] = Field(default_factory=list)
    activation_and_rules: str | None = None
    #: 每次动用必须付出的代价、消耗或前提限制。与 hard_rules 是两件事：
    #: 代价是"用了要付什么"，边界是"永远做不到什么"。旧实现让两者互相镜像，
    #: 于是闸门要求"必须写代价"永远能靠 hard_rules 蒙混过关——现在不再镜像。
    limitations_and_costs: list[str] = Field(default_factory=list)
    #: v3 扩写字段：能力怎么变强，以及它受哪些世界规则约束。
    progression_description: str | None = None
    related_rule_ids: list[str] | None = None

    @model_validator(mode="after")
    def normalize_nulls(self) -> PowerSystem:
        self.activation_and_rules = _clean_nullable_str(self.activation_and_rules)
        if not self.core_mechanic and self.core_function:
            self.core_mechanic = self.core_function
        if not self.tiers_or_stages and self.tier_system:
            self.tiers_or_stages = [t.tier_name for t in self.tier_system if t.tier_name]
        return self

    @property
    def limitations(self) -> list[PureValueStr]:
        return [PureValueStr(r) for r in self.hard_rules]


class Faction(BaseModel):
    faction_id: str
    name: str
    #: 生命周期阶段（v3 `bible_factions.stage`）：inactive = 影子上的位接口。
    stage: str = "active"
    nature: str = ""
    faction_type: str = "organization"
    #: 核心宗旨、利益诉求或行事准则。
    doctrine: str = ""
    #: 历史镜像字段：旧实现把 doctrine 复制一份叫 stance_and_goal。现在只作为旧数据
    #: 的读入口，落盘时不再输出（exclude=True）。
    stance_and_goal: str = Field(default="", exclude=True)
    social_status: str = ""
    influence_scope: str | None = None
    #: v3 `bible_factions` 字段。`purpose` 与 `doctrine` 是两件事：
    #: 前者是"要什么"，后者是"怎么做事"。
    purpose: str = ""
    narrative_value: str = ""
    base_location_id: str | None = None
    structure: dict[str, Any] | None = None
    methods: list[str] | None = None
    limitations: list[str] | None = None

    @model_validator(mode="after")
    def normalize_nulls(self) -> Faction:
        self.influence_scope = _clean_nullable_str(self.influence_scope)
        if not self.doctrine and self.stance_and_goal:
            self.doctrine = self.stance_and_goal
        return self


class Location(BaseModel):
    location_id: str
    name: str
    #: 生命周期阶段（v3 `bible_locations.stage`）：inactive = 尚未登场的地点。
    stage: str = "active"
    location_type: str = "scene"
    terrain_and_climate: str = ""
    strategic_value: str = ""
    #: 历史字段：旧实现由 terrain_and_climate + strategic_value 拼出 features。
    #: 保留读入口以兼容旧数据与增量补丁，但不再自动合成。
    features: str = ""
    #: v3 `bible_locations` 扩写字段。`sensory_detail` 曾在旧版被当成幽灵字段
    #: 撤掉，v3 重新把它定义为"正文里可直接复用的一个感官锚点"。
    sensory_detail: str | None = None
    stable_features: list[str] | None = None
    access_conditions: list[str] | None = None
    connected_location_ids: list[str] | None = None
    related_rule_ids: list[str] | None = None

    @model_validator(mode="after")
    def normalize_fields(self) -> Location:
        if not self.terrain_and_climate and self.features:
            # 旧数据只有 features 时补到正本字段，避免信息只停在兼容字段里。
            self.terrain_and_climate = self.features
        return self


class KeyItem(BaseModel):
    item_id: str
    name: str
    #: 生命周期阶段（v3 `bible_items.stage`）：inactive = 尚未持有的关键物。
    stage: str = "active"
    item_type: ItemType = "artifact"
    physical_appearance: str | None = None
    #: 道具身上一个独特的异常细节（磨损、裂纹、不该出现的刻度…），
    #: 是正文里"一眼认出它"的抓手。
    abnormal_detail: str = ""
    inherent_properties: str = ""
    linked_system_id: str | None = Field(default=None, exclude=True)
    origin_lore: str | None = Field(default=None, exclude=True)
    #: v3 `bible_items` 字段。`origin` 是正本，`origin_lore` 只作为旧数据的读入口。
    narrative_value: str = ""
    origin: str | None = None
    usage_conditions: list[str] | None = None
    limitations: list[str] | None = None
    related_rule_ids: list[str] | None = None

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
        if self.physical_appearance is not None:
            s = str(self.physical_appearance).strip()
            if s.lower() in PLACEHOLDER_STRINGS:
                self.physical_appearance = None
            else:
                self.physical_appearance = s
        self.linked_system_id = _clean_nullable_str(self.linked_system_id)
        self.origin_lore = _clean_nullable_str(self.origin_lore)
        return self


class VoiceProfile(BaseModel):
    """人物级语言特征（Bible 管辖，不进 Contract）。

    为什么必须结构化：`speech_style` 是一个自由字符串，Bible 生成时容易写成
    "口头禅是'规则必须执行'"这种机器人设定——而它和 Contract 里"不许把角色
    写成只会喊口号的机器"的红线直接打架。结构化之后，`catchphrase` 是显式
    字段，可以被校验器与 `banned_jargon_or_cliches` 交叉检查。

    次要人物可以不填，避免给 Narrator 塞无意义的上下文。
    """

    speech_style: str = ""          # 说话方式的整体印象
    sentence_pattern: str = ""      # 句式习惯：短句为主 / 长句 / 爱用反问
    vocabulary: str = ""            # 用词范围：日常口语 / 书面 / 行业黑话
    emotional_expression: str = ""  # 情绪上来时的表达倾向
    dialogue_habits: list[str] = Field(default_factory=list)  # 具体习惯（≤4 条）
    catchphrase: str = ""           # 口头禅；没有就留空，不要硬编
    voice_distinction: str = ""     # 与其他主要人物的差异点

    @model_validator(mode="after")
    def _trim_habits(self) -> "VoiceProfile":
        # 超过 4 条的"习惯"在提示词里会变成噪音，模型反而记不住。
        if len(self.dialogue_habits) > 4:
            object.__setattr__(self, "dialogue_habits", self.dialogue_habits[:4])
        return self

    def render(self) -> str:
        """压成一行，供 roster / 提示词使用。"""
        bits: list[str] = []
        for label, value in (
            ("风格", self.speech_style),
            ("句式", self.sentence_pattern),
            ("用词", self.vocabulary),
            ("情绪", self.emotional_expression),
            ("口头禅", self.catchphrase),
            ("区分度", self.voice_distinction),
        ):
            if value:
                bits.append(f"{label}：{value}")
        if self.dialogue_habits:
            bits.append("习惯：" + "；".join(self.dialogue_habits))
        return "｜".join(bits)


class CharacterProfile(BaseModel):
    character_id: str
    name: str
    #: 生命周期阶段（v3 `bible_characters.stage`）。旧形状只作为读/写往返的载体：
    #: inactive 的角色存在于世界但还没登场，下游调度据此区分。
    stage: str = "active"
    role_tier: RoleTier = "supporting"
    gender: str = ""
    age: str = ""
    appearance: str = ""
    public_identity: str = ""
    personality: str = ""
    speech_style: str = ""
    voice_profile: VoiceProfile | None = None
    stable_traits: list[str] = Field(default_factory=list)
    initial_abilities_or_skills: list[str] = Field(default_factory=list)
    baseline_goal: str = ""
    #: v3 `bible_characters` 字段。`core_contrast` 是骨架阶段就定下的记忆点，
    #: `narrative_value` 说明"这个角色为什么必须存在"，都是防同质化的抓手。
    core_contrast: str = ""
    narrative_value: str = ""
    background: dict[str, Any] | None = None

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
            if not data.get("appearance"):
                for app_key in ("physical_appearance", "visual_appearance", "visual_anchor", "visual_features"):
                    if data.get(app_key):
                        data["appearance"] = data[app_key]
                        break
            skills = data.get("initial_abilities_or_skills")
            if isinstance(skills, str):
                parts = [s.strip() for s in re.split(r"[,，、\n]+", skills) if s.strip()]
                data["initial_abilities_or_skills"] = parts
        return data


class RelationshipProfile(BaseModel):
    relationship_id: str = ""
    #: 生命周期阶段（v3 `bible_relationships.stage`）。
    stage: str = "active"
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
    #: 生命周期阶段（v3 `bible_mysteries.stage`）。
    stage: str = "active"
    question: str = ""
    truth_summary: str | None = None
    reveal_stage: RevealStage = "mid"
    must_hide_until_reveal: list[str] = Field(default_factory=list)
    # v4.0：晚期谜题允许"先挂账，定死期限"。没有这两个字段，模型写出来的值会被
    # extra="ignore" 静默丢弃，check_bible 就永远判它没写（§18-B6）。
    decision_deadline_chapter: int | None = None
    reveal_plan: list[str] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def coerce_loose_shapes(cls, data: Any) -> Any:
        """先把模型的松散写法收敛掉，再进字段校验。

        模型经常写 `"decision_deadline_chapter": "第40章"`、`reveal_plan` 写成一段
        带换行的字符串。直接按 `int | None` / `list[str]` 校验会抛 ValidationError，
        整份 Bible 解析失败——比丢一个字段更糟。
        """
        if not isinstance(data, dict):
            return data
        raw_deadline = data.get("decision_deadline_chapter")
        if isinstance(raw_deadline, str):
            digits = re.findall(r"\d+", raw_deadline)
            data["decision_deadline_chapter"] = int(digits[0]) if digits else None
        raw_plan = data.get("reveal_plan")
        if isinstance(raw_plan, str):
            data["reveal_plan"] = [
                p.strip() for p in re.split(r"[\n；;]+", raw_plan) if p.strip()
            ]
        return data

    @model_validator(mode="after")
    def normalize_nulls(self) -> MysteryEntry:
        self.truth_summary = _clean_nullable_str(self.truth_summary)
        if not self.title and self.question:
            self.title = self.question[:30]
        elif not self.question and self.title:
            self.question = self.title
        if isinstance(self.decision_deadline_chapter, str):
            digits = re.findall(r"\d+", self.decision_deadline_chapter)
            self.decision_deadline_chapter = int(digits[0]) if digits else None
        if self.decision_deadline_chapter is not None and self.decision_deadline_chapter <= 0:
            self.decision_deadline_chapter = None
        self.reveal_plan = [str(p).strip() for p in self.reveal_plan if str(p).strip()]
        return self

    @property
    def truth_status(self) -> PureValueStr:
        return PureValueStr(
            self.truth_summary or "",
            status="unknown" if not self.truth_summary else "proposed",
            source=None if not self.truth_summary else "ai_inferred",
        )


class UnresolvedItem(BaseModel):
    #: v3 `open_decisions` 的正本 ID 与影响面。不带的话每次整份重建都会重新编号
    #: （`dec_01`…），契约里指向某条未决的引用会全部指错。
    decision_id: str = ""
    domain: DomainName = "world"
    item: str = ""
    field: str = ""
    importance: Importance = "medium"
    reason: str = ""
    impact: str = ""
    related_entity_ids: list[str] = Field(default_factory=list)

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
        default_factory=lambda: WorldSetting(setting="", background="")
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
    misplaced_abilities: int = Field(default=0, exclude=True)
    unconfirmed_truths: list[str] = Field(default_factory=list, exclude=True)


    @model_validator(mode="after")
    def validate_cross_references(self) -> NovelBibleV2:
        sys_ids = {s.system_id for s in self.power_systems}
        for item in self.key_items:
            if item.linked_system_id and item.linked_system_id not in sys_ids:
                item.linked_system_id = None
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
    #: v3 是两阶段：骨架成功但扩写没全成时停在 `blueprint_ready`，
    #: 不是失败——作者可以先读骨架，再单独重试某一路。
    lifecycle_status: Literal[
        "draft", "blueprint_ready", "expanded", "confirmed"
    ] = "draft"
    source: str = "model"
    problems: list[str] = Field(default_factory=list)
    #: 模块 -> pending / blueprint / expanded / not_applicable / failed
    module_status: dict[str, str] = Field(default_factory=dict)
    spec_version: str = "1.0"


# 保持别名对齐以平滑兼容既有导入与 FastAPI 路由 response_model
OnboardingBibleResponse = NovelBibleV2


# ---------------------------------------------------------------------------
# Novel Bible v2.0 规范 JSON Schema（唯一权威结构定义，禁止额外非受控属性）
# ---------------------------------------------------------------------------
#: JSON Schema 里的枚举常量。与上面的 Literal 别名同源，避免两处各写一份。
ROLE_TIER_VALUES: list[str] = list(_ROLE_TIER_VALUES)
POWER_CATEGORY_VALUES: list[str] = list(PowerCategory.__args__)
ITEM_TYPE_VALUES: list[str] = list(ItemType.__args__)

BIBLE_V2_JSON_SCHEMA: dict[str, Any] = {
    "$schema": "http://json-schema.org/draft-07/schema#",
    "title": "NovelBibleV2",
    "type": "object",
    "additionalProperties": False,
    "required": [
        "bible_version",
        "world",
        "power_systems",
        "factions",
        "locations",
        "key_items",
        "characters",
        "relationships",
        "mystery_registry",
        "common_knowledge_baseline",
        "unresolved_items",
    ],
    "properties": {
        "bible_version": {"type": "string", "enum": ["2.0", "0.1"]},
        "world": {
            "type": "object",
            "additionalProperties": False,
            "required": ["background", "world_rules"],
            "properties": {
                "background": {"type": "string"},
                "world_rules": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["rule_id", "name", "description", "scope"],
                        "properties": {
                            "rule_id": {"type": "string"},
                            "name": {"type": "string"},
                            "description": {"type": "string"},
                            "scope": {"type": "string"},
                            "absolute_limits": {"type": ["string", "null"]},
                        },
                    },
                },
            },
        },
        "power_systems": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["system_id", "name", "category", "core_mechanic"],
                "properties": {
                    "system_id": {"type": "string"},
                    "name": {"type": "string"},
                    "category": {"type": "string", "enum": POWER_CATEGORY_VALUES},
                    "core_mechanic": {"type": "string"},
                    "benefits_or_uses": {"type": "array", "items": {"type": "string"}},
                    "tier_system": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "tier_level": {"type": ["integer", "null"]},
                                "tier_name": {"type": "string"},
                                "description": {"type": "string"},
                                "cost_or_limits": {"type": ["string", "null"]},
                            },
                        },
                    },
                    "hard_rules": {"type": "array", "items": {"type": "string"}},
                    "activation_and_rules": {"type": ["string", "null"]},
                    "limitations_and_costs": {"type": "array", "items": {"type": "string"}},
                },
            },
        },
        "factions": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["faction_id", "name"],
                "properties": {
                    "faction_id": {"type": "string"},
                    "name": {"type": "string"},
                    "nature": {"type": "string"},
                    "faction_type": {"type": "string"},
                    "doctrine": {"type": "string"},
                    "social_status": {"type": "string"},
                    "influence_scope": {"type": ["string", "null"]},
                },
            },
        },
        "locations": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["location_id", "name"],
                "properties": {
                    "location_id": {"type": "string"},
                    "name": {"type": "string"},
                    "location_type": {"type": "string"},
                    "terrain_and_climate": {"type": "string"},
                    "strategic_value": {"type": "string"},
                },
            },
        },
        "key_items": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["item_id", "name", "item_type"],
                "properties": {
                    "item_id": {"type": "string"},
                    "name": {"type": "string"},
                    "item_type": {"type": "string", "enum": ITEM_TYPE_VALUES},
                    "physical_appearance": {"type": ["string", "null"]},
                    "abnormal_detail": {"type": "string"},
                    "inherent_properties": {"type": "string"},
                },
            },
        },
        "characters": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["character_id", "name", "role_tier"],
                "properties": {
                    "character_id": {"type": "string"},
                    "name": {"type": "string"},
                    "role_tier": {"type": "string", "enum": ROLE_TIER_VALUES},
                    "gender": {"type": "string"},
                    "age": {"type": "string"},
                    "appearance": {"type": "string"},
                    "public_identity": {"type": "string"},
                    "personality": {"type": "string"},
                    "speech_style": {"type": "string"},
                    "voice_profile": {
                        "type": ["object", "null"],
                        "properties": {
                            "speech_style": {"type": "string"},
                            "sentence_pattern": {"type": "string"},
                            "vocabulary": {"type": "string"},
                            "emotional_expression": {"type": "string"},
                            "dialogue_habits": {
                                "type": "array",
                                "items": {"type": "string"},
                            },
                            "catchphrase": {"type": "string"},
                            "voice_distinction": {"type": "string"},
                        },
                    },
                    "stable_traits": {"type": "array", "items": {"type": "string"}},
                    "initial_abilities_or_skills": {"type": "array", "items": {"type": "string"}},
                    "baseline_goal": {"type": "string"},
                },
            },
        },
        "relationships": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["relationship_id", "party_a_id", "party_b_id"],
                "properties": {
                    "relationship_id": {"type": "string"},
                    "character_ids": {"type": "array", "items": {"type": "string"}},
                    "party_a_id": {"type": "string"},
                    "party_b_id": {"type": "string"},
                    "relation_label": {"type": "string"},
                    "emotional_foundation": {"type": "string"},
                    "interaction_chemistry": {"type": "string"},
                },
            },
        },
        "mystery_registry": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["mystery_id", "title", "question", "reveal_stage"],
                "properties": {
                    "mystery_id": {"type": "string"},
                    "title": {"type": "string"},
                    "question": {"type": "string"},
                    "truth_summary": {"type": ["string", "null"]},
                    "reveal_stage": {"type": "string"},
                    "must_hide_until_reveal": {"type": "array", "items": {"type": "string"}},
                    "decision_deadline_chapter": {"type": ["integer", "null"]},
                    "reveal_plan": {"type": "array", "items": {"type": "string"}},
                },
            },
        },
        "common_knowledge_baseline": {
            "type": "array",
            "items": {"type": "string"},
        },
        "unresolved_items": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["domain", "item", "importance"],
                "properties": {
                    "domain": {"type": "string"},
                    "item": {"type": "string"},
                    "field": {"type": "string"},
                    "importance": {"type": "string"},
                    "reason": {"type": "string"},
                },
            },
        },
    },
}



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
    #: 仅生成 Phase 1 骨架（blueprint_ready），留待初始状态确认后再扩写。
    blueprint_only: bool = False


class BibleExpandRequest(BaseModel):
    """只补扩写（不重生成骨架）。

    空 `waves` = 全部四波；给定子集时只跑那几波。方案要求「某一路格式错只需
    单独重试那一波」，所以这里允许 wave1 / wave2a / wave2b / wave2c 任意组合。
    """

    #: 要跑的波次；空 = 全部。
    waves: list[str] = Field(default_factory=list)
    #: 已确认的内核。缺省时服务端从库里取。
    kernel: dict[str, Any] | None = None
    #: 已确认的初始世界状态（Genesis v2.0）。缺省时服务端从库里取。
    genesis: dict[str, Any] | None = None
    #: 已确认的开局切入点条件（Opening Conditions）。缺省时服务端从库里取。
    opening_conditions: dict[str, Any] | None = None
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


class OpeningOptionsRequest(BaseModel):
    """生成 3 个平行的 t=0 开局候选。**不落库**。

    只接收已确认的内核：这一步发生在 Bible 骨架之前，所以没有 Bible 可读。
    `manual_opening` 非空时不生成候选，而是把作者手写的那段开局实例化成 1 张卡。
    """

    kernel: dict[str, Any] | None = None
    #: 作者补充的开局要求（逐条）。进 prompt 的「作者的开局偏好」。
    preferences: list[str] = Field(default_factory=list)
    #: 作者已经否决过的舞台 / 冲突模式。重新生成时由前端累积传回。
    avoid: list[str] = Field(default_factory=list)
    #: 开局强度偏好（`auto` / `in_medias_res` / ...）。缺省读 `projects.opening_style`。
    opening_style: str | None = None
    #: 作者自己写的开局。给了就只产 1 张卡。
    manual_opening: str | None = None


class OpeningPackRequest(BaseModel):
    """选定一张 t=0 卡后，一次性生成开局包（最小 Bible 骨架 + Genesis）。

    对作者是**一个动作**，对工程也是**一次**模型调用：同一份 JSON 里先写
    `bible`、再写 `genesis`。骨架只覆盖 t=0 这一刻真正在场的人与开局地点，
    Genesis 引用的 ID 就在它刚写下的那份骨架里，不必靠第二次调用来对齐。

    完整的人物 / 势力 / 场景 / 谜题留到第 5 步扩写（那里允许新增实体）。
    落库仍然是分开的：Bible → `bibles` / `bible_*`；Genesis → `projects.genesis`；
    选中的卡 → `projects.opening_conditions`。
    """

    #: 作者选中的那张卡（`/opening/options` 返回的 options 之一）。
    option: dict[str, Any] | None = None
    #: 作者手写的开局（与 option 二选一）。服务端会先把它实例化成 1 张卡。
    manual_opening: str | None = None
    kernel: dict[str, Any] | None = None
    #: 开局强度偏好；只在 `manual_opening` 需要实例化时用到。
    opening_style: str | None = None
    #: 候选沿哪条轴变化（`stage` / `position`）。只是记录，用来在界面上说明这批
    #: 候选为什么可比；单卡落库时不影响结构。
    variation_axis: str = "stage"
    #: v4.0：作者明确知道要带着空白走（会写进审计日志）。
    force: bool = False


class GenesisGenerateRequest(BaseModel):
    """单独重新生成 Genesis（不落库）。

    正常流程里 Genesis 由 `/opening/pack` 与 Bible 骨架一起生成；这个接口给
    「作者改过 Bible，想把初始状态重新生成一遍」用。开局卡从 `opening_conditions`
    或库里已选定的那一份读，不需要再选一次。
    """

    kernel: dict[str, Any] | None = None
    bible: dict[str, Any] | None = None
    #: 已选定的开局选择（`OpeningSelection` 形状）。缺省时读库里那份。
    opening_conditions: dict[str, Any] | None = None
    #: v4.0：作者明确知道 Bible 有空白仍要生成（会写进审计日志）。
    force: bool = False


class GenesisConfirmRequest(BaseModel):
    """确认 Genesis（草案 → 已确认，此后不可覆盖）。

    `document` 是前端当前展示的那份草案，原样回传：确认的对象必须是作者
    看见的那一份，不能是服务端另算的一份。
    """

    document: dict[str, Any]
    #: 选中的开局卡，用来跑在场一致性自检。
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
    #: 闸门降级说明。非空 = 这份细纲是「带缺陷交付」的，前端要显示成提示条，
    #: 而不是当成失败——失败会把已经生成好的三章细纲一起扔掉。
    warnings: list[str] = Field(default_factory=list)


class VolumePlanGenerateRequest(BaseModel):
    """卷结构与第一卷章节骨架。只吃已确认的架构与已有细纲，不吃创意。"""

    #: 第 7 步已确认的叙事架构。story_arcs 是卷划分的唯一依据。
    architecture: dict[str, Any]
    #: 已有细纲的章节（通常就是黄金三章）。骨架从它的最大章号 +1 开始。
    planned_chapters: list[dict[str, Any]] = Field(default_factory=list)
    #: 体量档位只用于给「几卷」一个合理区间，不参与情节。
    story_scale: str = "long_50w_plus"
    word_count_target: int = 500000
    chapter_word_target: int = 2000
    project_id: UUID | None = None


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
    #: 不给时按平台默认值补（起点 2800 / 番茄 2500），否则非空的默认值会把
    #: `PLATFORM_CREATION_DEFAULTS` 完全挡住，起点新书的单章目标会静默变成 2500。
    chapter_word_target: int | None = Field(default=None, ge=500, le=10000)
    word_count_target: int | None = Field(default=800000, ge=1000)
    opening_style: OpeningStyle = "auto"
    #: 故事内核。给了就按它派生闸门条款；不给则退回只有平台不变量的默认契约。
    kernel: dict[str, Any] | None = None
    #: 第 4 步作者确认过的 Baseline Contract v0 文档（提示词 §5 Schema）。
    #: 开书向导会带上它，但**建书以服务端重新编译的结构性契约为准**：
    #: 那一份同时产出文档与闸门条款，两者不会各说各话。这里保留字段是为了
    #: 让「作者确认过什么」留痕；文档本身写进 `contract_documents`。
    contract: dict[str, Any] | None = None
    #: 同一份契约的**闸门条款**（`contract_clauses`），由内置编译器投影而来，
    #: 每条带 `judge` / `params` / `scope`。给了就不再用内核重新派生一套——
    #: 否则作者确认的文档与闸门实际检查的规则会对不上。
    contract_clauses: list[dict[str, Any]] | None = None
    #: 卷结构与第一卷章节骨架。给了就把每一卷写成 `goals` 的 volume 行，
    #: 章节 goal 挂到第一卷下；不给则退回「一卷 + plan.volume_goal」的老行为。
    volume_plan: dict[str, Any] | None = None
    #: 第 5 步作者确认过的 OpeningConditions 文档（提示词 §4 Schema）。
    #: 开局选择必须是 `confirmed`；没确认的会被 `validate_selection` 挡在建书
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

    存进 `contract_clauses`。`params` / `effective` / `source` 是实现必需的三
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

    输入是 USER PROMPT 的全部占位符：创意、约束、题材、基调、避雷、平台、
    体量与结构预期。**任何一项缺省时都从项目本身回退**（setup_state.drafts →
    projects 的列 → 平台默认值），前端不必把第一屏的全部状态再抄一遍。

    这里**没有** `bible`：文档 §4.1 把定内核排在建圣经之前，内核不该反过来读圣经。
    """

    #: 原始创意。缺省时从项目 `seed_idea` 取。
    raw_idea: str | None = None
    #: 兼容旧调用方：等价的别名，三者给一个即可。
    original_idea: str | None = None
    seed_idea: str | None = None
    #: 作者明确写下的创作约束（硬约束，AI 推断不得覆盖）。
    constraints: str | None = None
    user_constraints: str | None = None
    #: 题材代码（`apocalypse` 等）；空表示「由模型判断」。
    selected_genre: str | None = None
    #: 第一屏的基调 / 避雷快捷标签。
    tone_tags: list[str] = Field(default_factory=list)
    avoid_tags: list[str] = Field(default_factory=list)
    platform_id: str | None = None
    #: 体量档位（`long_50w_plus` 等）与字数预期。
    volume_tier: str | None = None
    target_total_words: int | None = None
    target_chapter_words: int | None = None
    #: 视角与开局偏好。
    pov_mode: str | None = None
    opening_preference: str | None = None
    #: 兼容旧调用方：作者在界面上选的创作偏好（题材 / 平台等）。
    user_preferences: Any = None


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

