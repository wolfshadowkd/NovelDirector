"""Runtime State v2.0 数据结构定义（继承快照内核 + 扩展运行时）。

从 Genesis v2.0 确定性初始化出 state_version = 0，并在后续每个 Beat 演化。
支持跨轮回持久记忆、伏笔账本、时间线门禁解锁和正文防复读。
"""

from __future__ import annotations

from typing import Any, Literal, Optional
from pydantic import BaseModel, Field

from app.schemas.roles import RoleTier

CharStatus = Literal["alive", "dead", "missing", "unknown", "not_introduced"]
PersistenceScope = Literal["standard", "persistent_across_resets"]
ThreadState = Literal["open", "advancing", "climax", "closed", "abandoned"]
ForeshadowStatus = Literal["unplanted", "planted", "reinforced", "closed", "abandoned"]


# ==================== 1. 与 Genesis 共享的世界快照层 ====================

class CharacterRuntimeState(BaseModel):
    character_id: str
    name: str
    role_tier: RoleTier = "supporting"
    status: CharStatus = "alive"
    physical_condition: Optional[str] = None
    emotional_state: str = "平静"
    current_location_id: Optional[str] = None
    immediate_goal: Optional[str] = None
    # 通用扩展属性槽：兼容修仙境界(realm)、末世精神负荷(sanity)、职场声望等所有题材
    stats: dict[str, Any] = Field(default_factory=dict)


class RelationshipRuntimeState(BaseModel):
    character_ids: list[str] = Field(min_length=2, max_length=2)
    relation_type: str
    affinity: int = Field(default=0, ge=-100, le=100)
    trust: int = Field(default=0, ge=-100, le=100)
    current_dynamic: str


class InventoryRuntimeItem(BaseModel):
    owner_character_id: str
    item_id: Optional[str] = None
    item_name: str
    quantity_or_state: str
    persistence: PersistenceScope = "standard"


class KnowledgeFact(BaseModel):
    fact_key: str
    fact: str
    persistence: PersistenceScope = "standard"


class CharacterKnowledgeState(BaseModel):
    character_id: str
    facts: list[KnowledgeFact] = Field(default_factory=list)


class WorldSnapshotCore(BaseModel):
    """Genesis 的 initial_snapshot 与 RuntimeState 的 world_snapshot 共用此核心"""
    world_conditions: list[str] = Field(default_factory=list)
    active_location_id: str
    active_location_env: str
    character_states: dict[str, CharacterRuntimeState] = Field(default_factory=dict)          # key = character_id
    relationship_states: list[RelationshipRuntimeState] = Field(default_factory=list)
    inventory_states: list[InventoryRuntimeItem] = Field(default_factory=list)
    knowledge_states: dict[str, CharacterKnowledgeState] = Field(default_factory=dict)      # key = character_id
    faction_states: dict[str, dict[str, Any]] = Field(default_factory=dict)
    active_pressures: list[str] = Field(default_factory=list)
    #: 已被击败 / 甩掉、不再作为主对手登场的实体 id。
    #:
    #: 压力层据此激活它登记过的 `aftermath_hook`，并在挑主对手时跳过它。
    #: 人物本身仍留在 Bible 与正典里（尸体可以被提及），只是不能再上场。
    defeated_character_ids: list[str] = Field(default_factory=list)
    #: 当前生效的余波压力（来自某个已下线对手的 aftermath_hook），与新压力同源。
    aftermath_pressures: list[str] = Field(default_factory=list)
    world_flags: dict[str, Any] = Field(default_factory=dict)  # 如规则例外标记、时间重置次数等


# ==================== 2. Runtime 专属：叙事推进与账本层 ====================

class MustHappenCheckItem(BaseModel):
    requirement_id: str          # 如 "ch1_mh_1"
    description: str
    fulfilled: bool = False
    fulfilled_at_beat: Optional[int] = None


class ThreadRuntimeState(BaseModel):
    thread_id: str               # 如 "t1"
    name: str
    thread_type: Literal["main", "secondary", "supporting"] = "main"
    state: ThreadState = "open"
    progress: float = Field(default=0.0, ge=0.0, le=1.0)
    #: 这条线每一拍走到哪了（结算给的是一句话，不是一个百分比）。
    #: `progress` 只在有人能真的量出来时才动；这里留的是可回溯的事实。
    updates: list[str] = Field(default_factory=list)


class ForeshadowRuntimeState(BaseModel):
    foreshadow_id: str           # 如 "f1"
    summary: str
    importance: int = Field(default=3, ge=1, le=5)
    status: ForeshadowStatus = "unplanted"
    promised_close_chapter: Optional[int] = None


class MysteryRuntimeState(BaseModel):
    mystery_id: str
    question: str
    protagonist_unlocked_layer: int = Field(default=0, ge=0, le=3)
    reader_revealed_layer: int = Field(default=0, ge=0, le=3)


class TimelineEventRecord(BaseModel):
    event_seq: int
    chapter_no: int
    beat_no: int
    story_time_label: str
    location_name: str
    summary: str
    unlocked_guard_id: Optional[str] = None  # 若触发了某个 excluded_event，记录解锁的门禁ID


class NarrativeTracker(BaseModel):
    threads: dict[str, ThreadRuntimeState] = Field(default_factory=dict)
    foreshadows: dict[str, ForeshadowRuntimeState] = Field(default_factory=dict)
    mysteries: dict[str, MysteryRuntimeState] = Field(default_factory=dict)
    #: 本章的岔口清单（局面要素，无序）。列名沿用旧名：跨章结算与旧快照都读它。
    current_chapter_waypoints: list[MustHappenCheckItem] = Field(default_factory=list)
    character_arc_progress: dict[str, str] = Field(default_factory=dict)  # 记录各人物当前已触发的最新 stage_id
    unlocked_timeline_guards: list[str] = Field(default_factory=list)  # 已发生并解锁的 guard_id
    committed_events: list[TimelineEventRecord] = Field(default_factory=list)

    # 兼容过渡
    @property
    def current_chapter_must_happen(self) -> list[MustHappenCheckItem]:
        return self.current_chapter_waypoints


# ==================== 3. Runtime 专属：正文防复读运行时上下文 ====================

class ChapterEditorialContext(BaseModel):
    """每章开始时重置，每拍渲染完成后更新，彻底终结 Narrator 复读机问题"""
    last_beat_ending_state: Optional[str] = None       # 上一拍结束瞬间的物理画面与未完动作（非原文照抄）
    recent_phrase_frequency: dict[str, int] = Field(default_factory=dict)  # 如 {"惊疑": 2, "摩挲": 1}
    banned_repetitions_next_beat: list[str] = Field(default_factory=list)  # 达到阈值自动拉黑进下一拍


# ==================== 4. 顶层 RuntimeState v2.0 ====================

class RuntimeStateV2(BaseModel):
    story_id: str
    state_version: int = 0
    volume_no: int = 1
    chapter_no: int = 1
    beat_no: int = 0
    last_delta_id: Optional[str] = None
    world_snapshot: WorldSnapshotCore
    narrative_tracker: NarrativeTracker
    editorial_context: ChapterEditorialContext = Field(default_factory=ChapterEditorialContext)


# ==================== 5. ChapterStateCommitter 对账与跨章结算数据结构 ====================

class CharReconciliation(BaseModel):
    character_id: str
    actual_end_status: Literal["alive", "dead", "missing", "unknown"]
    actual_physical_condition: Optional[str] = None
    actual_emotional_state: str


class EmergentInventoryChange(BaseModel):
    action: Literal["gain", "lose", "use"]
    owner_character_id: str
    item_name: str
    persistence: Literal["standard", "persistent_across_resets"] = "standard"


class EmergentKnowledgeGain(BaseModel):
    character_id: str
    fact_key: str
    fact: str
    persistence: Literal["standard", "persistent_across_resets"] = "standard"


class EmergentNamedEntity(BaseModel):
    entity_type: Literal["character", "location"]
    name: str
    brief_description: str


class ArcExitVerdict(BaseModel):
    """这一幕的退出条件在本章是否达成。

    对账模型已经在读整章正文，让它顺手回答这一句是零额外成本；再单独发一次
    调用既慢，又会出现两个模型对同一件事各说一套。
    """

    met: bool = False
    #: 哪一条条件成立了、由正文里什么支撑——给作者回看，也写进幕的 `exit_evidence`。
    evidence: str = ""


class ChapterReconciliationOutput(BaseModel):
    confirmed_final_location_name: str
    character_reconciliations: list[CharReconciliation]
    emergent_inventory_changes: list[EmergentInventoryChange] = Field(default_factory=list)
    emergent_knowledge_gains: list[EmergentKnowledgeGain] = Field(default_factory=list)
    emergent_named_entities: list[EmergentNamedEntity] = Field(default_factory=list)
    #: 已废弃：旧版核对"路标兑现了没有"。现在锚点是局面要素，不再有路标，
    #: 保留字段只为让旧对账 JSON 仍能解析（默认空数组）。
    verified_fulfilled_waypoint_ids: list[str] = Field(default_factory=list)
    unfulfilled_or_dropped_notes: list[str] = Field(default_factory=list)
    chapter_ending_physical_anchor: str = Field(max_length=120)
    chapter_canon_summary: str = Field(max_length=350)
    #: 幕 / 卷的指针推进判定。默认「未达成」——拿不准时不推进，宁可让作者手动改。
    arc_exit: ArcExitVerdict = Field(default_factory=ArcExitVerdict)
    volume_graduated: bool = False
    volume_evidence: str = ""

