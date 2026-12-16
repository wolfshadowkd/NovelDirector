"""Story Bible v3 数据结构：规格驱动骨架 + 分表实体。

与旧 `NovelBibleV2` 的关系：

* `NovelBibleV2` 从此只是**聚合投影**（供闸门、提示词、Genesis、Contract 编译
  继续消费），不再是存储结构；
* 权威结构是 `bibles` + 9 张 `bible_*` 实体表（见 `app/services/bible_store.py`）；
* `BibleAggregate.to_legacy_dict()` 负责把实体还原成 `NovelBibleV2` 的形状，
  这是「换存储不换下游」的唯一适配点。

字段分两段：
* 骨架字段（Phase 1）—— `BIBLE_BLUEPRINT_SPEC` 声明，存在期必填；
* 扩写字段（Phase 2）—— 可为 None，扩写完成后由应用层校验。

枚举按项目实际需要定义，比旧 `NovelBibleV2` 保留了 `supporting` / `key_partner`
两档：闸门需要它们来判「有普通关联人物」。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.roles import (
    CORE_PROFILE_FIELDS,
    CORE_ROLE_TIERS,
    MINIMAL_PROFILE_FIELDS,
    MINOR_ROLE_TIERS,
    ROLE_TIER_VALUES,
    RoleTier,
    is_core_role,
)

__all__ = [
    "BIBLE_MODULES",
    "BibleAggregate",
    "BibleCharacter",
    "BibleFaction",
    "BibleItem",
    "BibleLocation",
    "BibleMystery",
    "BiblePowerSystem",
    "BibleRelationship",
    "BibleRule",
    "BibleWorld",
    "CORE_PROFILE_FIELDS",
    "CORE_ROLE_TIERS",
    "CharacterBackground",
    "CivilizationInfo",
    "EntityStage",
    "EnvironmentInfo",
    "EraInfo",
    "MINIMAL_PROFILE_FIELDS",
    "MINOR_ROLE_TIERS",
    "MODULE_MODELS",
    "OpenDecision",
    "PowerTierV3",
    "ROLE_TIER_VALUES",
    "RoleTier",
    "SpatialStructure",
    "StructureInfo",
    "VoiceProfileV3",
    "is_core_role",
]

# ---------------------------------------------------------------------------
# 枚举
# ---------------------------------------------------------------------------
WorldType = Literal["realistic", "fictional", "alternate_history", "multiverse", "other"]
RuleDomain = Literal[
    "physical", "social", "biological", "supernatural", "technological", "economic", "other"
]
RuleScope = Literal["universal", "regional", "faction_specific"]
PowerCategory = Literal[
    "supernatural", "tech", "cultivation", "martial", "none",
    "power_progression", "special_ability", "goldfinger_system", "social_hierarchy", "other",
]
ItemType = Literal[
    "weapon", "tool", "relic", "artifact", "ordinary",
    "goldfinger_carrier", "key_artifact", "clue_item", "resource", "other",
]
NarrativeAnchor = Literal["core", "recurring", "background"]
RevealStage = Literal["early", "mid", "late", "climax", "finale"]

#: 模块清单：顺序即 Phase 1 / Phase 2 的处理顺序。
BIBLE_MODULES: tuple[str, ...] = (
    "worlds",
    "rules",
    "power_systems",
    "characters",
    "relationships",
    "factions",
    "locations",
    "items",
    "mysteries",
)

#: 不适用时允许整模块为空的模块。
OPTIONAL_MODULES: frozenset[str] = frozenset({"power_systems", "factions", "relationships", "items"})


# ---------------------------------------------------------------------------
# 子结构
# ---------------------------------------------------------------------------
class EraInfo(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str = ""
    description: str = ""


class EnvironmentInfo(BaseModel):
    model_config = ConfigDict(extra="ignore")

    description: str = ""
    key_features: list[str] = Field(default_factory=list)


class CivilizationInfo(BaseModel):
    model_config = ConfigDict(extra="ignore")

    development_level: str = ""
    social_structure: str = ""
    institutions: list[str] = Field(default_factory=list)


class SpatialStructure(BaseModel):
    model_config = ConfigDict(extra="ignore")

    description: str = ""
    regions: list[str] = Field(default_factory=list)


class CharacterBackground(BaseModel):
    model_config = ConfigDict(extra="ignore")

    origin: str = ""
    key_history: list[str] = Field(default_factory=list)


class VoiceProfileV3(BaseModel):
    model_config = ConfigDict(extra="ignore")

    speech_style: str = ""
    sentence_pattern: str = ""
    vocabulary: str = ""
    emotional_expression: str = ""
    dialogue_habits: list[str] = Field(default_factory=list)
    catchphrase: str = ""
    voice_distinction: str = ""


class PowerTierV3(BaseModel):
    model_config = ConfigDict(extra="ignore")

    tier_level: int | None = None
    tier_name: str = ""
    requirements: list[str] = Field(default_factory=list)
    capabilities: list[str] = Field(default_factory=list)
    cost_or_limits: str = ""


class StructureInfo(BaseModel):
    model_config = ConfigDict(extra="ignore")

    description: str = ""
    positions: list[str] = Field(default_factory=list)
    internal_conflicts: list[str] = Field(default_factory=list)


class OpenDecision(BaseModel):
    model_config = ConfigDict(extra="ignore")

    decision_id: str = ""
    question: str = ""
    reason: str = ""
    impact: str = ""
    #: `high` / `medium` / `low`：Unknown Registry 用它算决策优先级，
    #: 归一化成 `medium` 会把作者标成"高"的未决项悄悄降级。
    importance: str = "medium"
    related_entity_ids: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# 实体
# ---------------------------------------------------------------------------
#: 实体的生命周期阶段。只有两个值——`stub` 与 `inactive` 说的是同一件事
#: （存在于世界、但还没登台），没必要并存；`retired` 也不加：人物"死亡/退场"
#: 是剧情事实，由运行时 `existence` / `status` 表达（体现为可被提及、不能再上场），
#: 势力覆灭、道具销毁这类"永久离场"同样先记 inactive。
#:
#:   active    已登台（或正被调度、即将登台）。下游 Genesis / 契约 / 剧情调度只认它。
#:   inactive  存在但未登场。只要求 ID + 名称（用户创意里声明了什么就存什么），
#:             不做完整性审计；被调度上场时才补全数据并转 active。
EntityStage = Literal["active", "inactive"]


class _Entity(BaseModel):
    model_config = ConfigDict(extra="ignore")

    stage: EntityStage = Field(
        default="active",
        description=(
            "生命周期阶段。active=已登台或即将登台；"
            "inactive=存在但尚未登场（后续人物 / 备用反派 / 远期势力），"
            "只需填 ID 与名称，其余字段可留空，不做完整性校验。"
        ),
    )
    field_sources: dict[str, str] = Field(default_factory=dict, exclude=True)


class BibleWorld(_Entity):
    world_id: str
    name: str
    world_type: WorldType = "other"
    core_premise: str = Field(
        default="",
        description=(
            "世界的底层运转逻辑：这个世界靠什么成立、最核心的矛盾是什么。"
            "高度概括，不铺陈历史，也不写地理清单。"
        ),
    )
    background: str = Field(
        default="",
        description=(
            "世界的历史成因或故事开始前的状态：世界如何形成、此前发生过什么重大变故，"
            "为什么今天会变成这样。写「来路」，不要复述核心前提。"
        ),
    )
    setting: str = Field(
        default="",
        description=(
            "故事当前可见的地理与社会表象：读者开局能看到的空间、气候、"
            "阶层与日常秩序。写「现在长什么样」，不要写历史成因。"
        ),
    )
    era: EraInfo | None = None
    environment: EnvironmentInfo | None = None
    civilization: CivilizationInfo | None = None
    spatial_structure: SpatialStructure | None = None
    summary: str | None = Field(
        default=None,
        description=(
            "面向读者的一句话推介语：像书封文案那样，用一句有画面感的话概括"
            "这个世界的看点，不重复设定说明。"
        ),
    )


class BibleRule(_Entity):
    rule_id: str
    name: str
    domain: RuleDomain = "other"
    statement: str = ""
    scope: RuleScope = "universal"
    limitations: list[str] = Field(default_factory=list)
    conditions: list[str] | None = None
    effects: list[str] | None = None
    exceptions: list[str] | None = None
    related_rule_ids: list[str] | None = None


class BiblePowerSystem(_Entity):
    system_id: str
    name: str
    category: PowerCategory = "other"
    core_mechanic: str = ""
    benefits_or_uses: list[str] = Field(default_factory=list)
    limitations_and_costs: list[str] = Field(default_factory=list)
    power_source: str | None = None
    progression_description: str | None = None
    tier_system: list[PowerTierV3] | None = None
    hard_rules: list[str] | None = None
    related_rule_ids: list[str] | None = None


class BibleCharacter(_Entity):
    character_id: str
    name: str
    role_tier: RoleTier = Field(
        default="supporting",
        description=(
            "角色档位。核心档位（protagonist/primary_support/key_partner/antagonist）"
            "必须写全档案；次要档位（recurring_guest/supporting/minor/other）"
            "至少写全 name、gender、public_identity、narrative_value，"
            "年龄/外貌/性格反差/诉求可留空，不要为了填表编造。"
        ),
    )
    narrative_anchor: NarrativeAnchor = "recurring"
    gender: str = Field(
        default="",
        description=(
            "性别（男/女/其他）。所有已登台（active）角色必填，含次要档位；"
            "stage='inactive' 的未登台后备角色可留空。"
        ),
    )
    age: str = Field(
        default="",
        description=(
            "核心档位必填；次要档位可留空。若角色本无年龄概念（怪物 / 机械 / 灵体 / "
            "异界投影等），写「不详（原因）」，例如「不详（异界意志投影，无年龄概念）」，"
            "不得留空——留空会被闸门判为数据缺失。"
        ),
    )
    public_identity: str = Field(
        default="", description="一句话身份（用本书世界观里的说法）。所有已登台角色必填。"
    )
    core_contrast: str = Field(
        default="", description="性格反差/记忆点。核心档位必填；次要档位可留空。"
    )
    baseline_goal: str = Field(
        default="", description="开局前的稳定诉求。核心档位必填；次要档位可留空。"
    )
    narrative_value: str = Field(
        default="",
        description=(
            "为何必须存在：他在这一场 / 这条线里承担的具体叙事功能"
            "（施压、递信息、生活质感、线索来源、误导等）。"
            "所有已登台（active）角色必填，含次要档位；inactive 可留空。"
        ),
    )
    appearance: str | None = Field(
        default=None, description="外貌。核心档位必填；次要档位可留空。"
    )
    personality: str | None = None
    background: CharacterBackground | None = None
    stable_traits: list[str] | None = None
    initial_abilities_or_skills: list[str] | None = None
    voice_profile: VoiceProfileV3 | None = None


class BibleRelationship(_Entity):
    relationship_id: str
    party_a_id: str
    party_b_id: str
    relation_label: str = "盟友"
    emotional_foundation: str | None = None
    interaction_chemistry: str | None = None


class BibleFaction(_Entity):
    faction_id: str
    name: str
    faction_type: str = "组织"
    purpose: str = ""
    narrative_value: str = ""
    base_location_id: str | None = None
    doctrine: str | None = None
    social_status: str | None = None
    structure: StructureInfo | None = None
    methods: list[str] | None = None
    limitations: list[str] | None = None


class BibleLocation(_Entity):
    location_id: str
    name: str
    location_type: str = "场景"
    strategic_value: str = ""
    terrain_and_climate: str | None = None
    sensory_detail: str | None = None
    stable_features: list[str] | None = None
    access_conditions: list[str] | None = None
    connected_location_ids: list[str] | None = None
    related_rule_ids: list[str] | None = None


class BibleItem(_Entity):
    item_id: str
    name: str
    item_type: ItemType = "artifact"
    inherent_properties: str = ""
    narrative_value: str = ""
    physical_appearance: str | None = None
    abnormal_detail: str | None = None
    origin: str | None = None
    usage_conditions: list[str] | None = None
    limitations: list[str] | None = None
    related_rule_ids: list[str] | None = None


class BibleMystery(_Entity):
    mystery_id: str
    title: str = ""
    question: str = ""
    truth_summary: str | None = None
    reveal_stage: RevealStage = "mid"
    decision_deadline_chapter: int | None = None
    reveal_plan: list[str] | None = None
    must_hide_until_reveal: list[str] | None = None


#: 模块 -> 模型。`bible_spec` 与 `bible_store` 共用这一张表，避免两处漂移。
MODULE_MODELS: dict[str, type[_Entity]] = {
    "worlds": BibleWorld,
    "rules": BibleRule,
    "power_systems": BiblePowerSystem,
    "characters": BibleCharacter,
    "relationships": BibleRelationship,
    "factions": BibleFaction,
    "locations": BibleLocation,
    "items": BibleItem,
    "mysteries": BibleMystery,
}

#: 模块 -> 业务 ID 字段名。
MODULE_ID_FIELD: dict[str, str] = {
    "worlds": "world_id",
    "rules": "rule_id",
    "power_systems": "system_id",
    "characters": "character_id",
    "relationships": "relationship_id",
    "factions": "faction_id",
    "locations": "location_id",
    "items": "item_id",
    "mysteries": "mystery_id",
}


# ---------------------------------------------------------------------------
# 聚合读模型
# ---------------------------------------------------------------------------
class BibleAggregate(BaseModel):
    """一份 Bible 的全量视图（主表元数据 + 9 组实体）。"""

    model_config = ConfigDict(extra="ignore")

    id: str = ""
    project_id: str = ""
    version: int = 1
    lifecycle_status: str = "draft"
    spec_version: str = "1.0"
    module_status: dict[str, str] = Field(default_factory=dict)
    common_knowledge_baseline: list[str] = Field(default_factory=list)
    open_decisions: list[OpenDecision] = Field(default_factory=list)
    field_sources: dict[str, str] = Field(default_factory=dict)
    source: str = "ai_inferred"
    change_reason: str | None = None
    created_at: Any = None
    updated_at: Any = None
    confirmed_at: Any = None
    snapshot_json: dict[str, Any] | None = None

    worlds: list[BibleWorld] = Field(default_factory=list)
    rules: list[BibleRule] = Field(default_factory=list)
    power_systems: list[BiblePowerSystem] = Field(default_factory=list)
    characters: list[BibleCharacter] = Field(default_factory=list)
    relationships: list[BibleRelationship] = Field(default_factory=list)
    factions: list[BibleFaction] = Field(default_factory=list)
    locations: list[BibleLocation] = Field(default_factory=list)
    items: list[BibleItem] = Field(default_factory=list)
    mysteries: list[BibleMystery] = Field(default_factory=list)

    def module(self, name: str) -> list[Any]:
        return list(getattr(self, name, []) or [])

    @property
    def world(self) -> BibleWorld | None:
        return self.worlds[0] if self.worlds else None

    def to_legacy_dict(self) -> dict[str, Any]:
        """还原成 `NovelBibleV2` 的形状。

        这是整次重构唯一的下游适配点：闸门、提示词裁剪、Genesis、Contract
        编译全都不需要知道存储已经换成实体表。
        """
        world = self.world
        world_block: dict[str, Any] = {
            # 四个字段各写一件事，不再用 `summary or core_premise` 互相顶替。
            # 以前骨架期这里会把同一句话复制进 background/setting/summary，
            # 页面和审计都以为「已经写了四段」，其实只是同一段回声。
            "background": world.background if world else "",
            "setting": world.setting if world else "",
            "era_and_tech_level": (world.era.description if world and world.era else ""),
            "macro_environment": (
                "；".join([world.environment.description, *world.environment.key_features])
                if world and world.environment else ""
            ),
            # v3 正本字段。旧形状只留一段 background，世界名/类型/核心前提/
            # 时代/文明/空间格局都会在投影时蒸发，作者在界面上看不到也改不了。
            "stage": world.stage if world else "active",
            "world_id": world.world_id if world else "",
            "name": world.name if world else "",
            "world_type": world.world_type if world else "other",
            "core_premise": world.core_premise if world else "",
            "summary": world.summary if world else None,
            "era": world.era.model_dump(mode="json") if world and world.era else None,
            "environment": (
                world.environment.model_dump(mode="json")
                if world and world.environment else None
            ),
            "civilization": (
                world.civilization.model_dump(mode="json")
                if world and world.civilization else None
            ),
            "spatial_structure": (
                world.spatial_structure.model_dump(mode="json")
                if world and world.spatial_structure else None
            ),
            "world_rules": [
                {
                    "rule_id": r.rule_id,
                    "stage": r.stage,
                    "name": r.name,
                    "description": r.statement,
                    "scope": r.scope,
                    "absolute_limits": "；".join(r.limitations) or None,
                    "domain": r.domain,
                    "conditions": list(r.conditions or []),
                    "effects": list(r.effects or []),
                    "exceptions": list(r.exceptions or []),
                    "related_rule_ids": list(r.related_rule_ids or []),
                }
                for r in self.rules
            ],
        }

        return {
            "bible_version": "2.0",
            "world": world_block,
            "power_systems": [
                {
                    "system_id": p.system_id,
                    "stage": p.stage,
                    "name": p.name,
                    "category": p.category,
                    "core_mechanic": p.core_mechanic,
                    "benefits_or_uses": list(p.benefits_or_uses),
                    "limitations_and_costs": list(p.limitations_and_costs),
                    "tier_system": [
                        {
                            **t.model_dump(mode="json"),
                            # 老形状的层级只有一句 `description`；v3 把它拆成
                            # capabilities 列表，投影时拼回去，否则层级说明会丢。
                            "description": "；".join(t.capabilities or []),
                        }
                        for t in (p.tier_system or [])
                    ],
                    "tiers_or_stages": [
                        t.tier_name for t in (p.tier_system or []) if t.tier_name
                    ],
                    "hard_rules": list(p.hard_rules or []),
                    "activation_and_rules": p.power_source,
                    "progression_description": p.progression_description,
                    "related_rule_ids": list(p.related_rule_ids or []),
                }
                for p in self.power_systems
            ],
            "factions": [
                {
                    "faction_id": f.faction_id,
                    "stage": f.stage,
                    "name": f.name,
                    # 老形状的 `nature` 是势力性质的一句话，对应 v3 的 doctrine。
                    "nature": f.doctrine or f.purpose or "",
                    "faction_type": f.faction_type,
                    "doctrine": f.doctrine or f.purpose,
                    "social_status": f.social_status or "",
                    "influence_scope": f.narrative_value or None,
                    "purpose": f.purpose,
                    "narrative_value": f.narrative_value,
                    "base_location_id": f.base_location_id,
                    "structure": (
                        f.structure.model_dump(mode="json") if f.structure else None
                    ),
                    "methods": list(f.methods or []),
                    "limitations": list(f.limitations or []),
                }
                for f in self.factions
            ],
            "locations": [
                {
                    "location_id": l.location_id,
                    "stage": l.stage,
                    "name": l.name,
                    "location_type": l.location_type,
                    "terrain_and_climate": l.terrain_and_climate or "",
                    "strategic_value": l.strategic_value,
                    "features": "",
                    "sensory_detail": l.sensory_detail,
                    "stable_features": list(l.stable_features or []),
                    "access_conditions": list(l.access_conditions or []),
                    "connected_location_ids": list(l.connected_location_ids or []),
                    "related_rule_ids": list(l.related_rule_ids or []),
                }
                for l in self.locations
            ],
            "key_items": [
                {
                    "item_id": i.item_id,
                    "stage": i.stage,
                    "name": i.name,
                    "item_type": i.item_type,
                    "physical_appearance": i.physical_appearance,
                    "abnormal_detail": i.abnormal_detail or "",
                    "inherent_properties": i.inherent_properties,
                    "origin_lore": i.origin,
                    "narrative_value": i.narrative_value,
                    "origin": i.origin,
                    "usage_conditions": list(i.usage_conditions or []),
                    "limitations": list(i.limitations or []),
                    "related_rule_ids": list(i.related_rule_ids or []),
                }
                for i in self.items
            ],
            "characters": [
                {
                    "character_id": c.character_id,
                    "stage": c.stage,
                    "name": c.name,
                    "role_tier": c.role_tier,
                    "narrative_anchor": c.narrative_anchor,
                    "gender": c.gender,
                    "age": c.age,
                    "appearance": c.appearance or "",
                    "public_identity": c.public_identity,
                    "personality": c.personality or "",
                    "speech_style": (c.voice_profile.speech_style if c.voice_profile else ""),
                    "voice_profile": (
                        c.voice_profile.model_dump(mode="json") if c.voice_profile else None
                    ),
                    "stable_traits": list(c.stable_traits or []),
                    "initial_abilities_or_skills": list(c.initial_abilities_or_skills or []),
                    "baseline_goal": c.baseline_goal,
                    "core_contrast": c.core_contrast,
                    "narrative_value": c.narrative_value,
                    "background": (
                        c.background.model_dump(mode="json") if c.background else None
                    ),
                }
                for c in self.characters
            ],
            "relationships": [
                {
                    "relationship_id": r.relationship_id,
                    "stage": r.stage,
                    "character_ids": [r.party_a_id, r.party_b_id],
                    "party_a_id": r.party_a_id,
                    "party_b_id": r.party_b_id,
                    "relation_label": r.relation_label,
                    "emotional_foundation": r.emotional_foundation or "",
                    "interaction_chemistry": r.interaction_chemistry or "",
                }
                for r in self.relationships
            ],
            "mystery_registry": [
                {
                    "mystery_id": m.mystery_id,
                    "stage": m.stage,
                    "title": m.title,
                    "question": m.question,
                    "truth_summary": m.truth_summary,
                    "reveal_stage": m.reveal_stage,
                    "decision_deadline_chapter": m.decision_deadline_chapter,
                    "reveal_plan": list(m.reveal_plan or []),
                    "must_hide_until_reveal": list(m.must_hide_until_reveal or []),
                }
                for m in self.mysteries
            ],
            "common_knowledge_baseline": list(self.common_knowledge_baseline),
            "unresolved_items": [
                {
                    # `decision_id` / `impact` / `related_entity_ids` 也要带出去：
                    # 它们是 `OpenDecision` 的正本字段，投影时丢掉之后，界面上既
                    # 看不到「这条未决会卡住什么」，作者也没法改。
                    "decision_id": d.decision_id,
                    "domain": "world",
                    "item": d.question or d.decision_id,
                    "field": d.question or d.decision_id,
                    "importance": d.importance or "medium",
                    "reason": d.reason,
                    "impact": d.impact,
                    "related_entity_ids": list(d.related_entity_ids or []),
                }
                for d in self.open_decisions
            ],
        }
