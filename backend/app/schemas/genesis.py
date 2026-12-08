"""Genesis（初始世界状态）的字段定义 —— Genesis v2.0 纯值基线。

定位：作者选定一张 t=0 开局卡后，直接生成唯一、无冗余的初始状态快照。
`initialization_manifest` 由后端代码确定性计算，不让 LLM 瞎填。

## 没有时间轴之后

旧版这里存 `occurred_events` / `excluded_events`，那是「时间轴切点」方案的产物。
现在开局只描述 t=0 这一刻，未来尚未确定，也就不存在一份可枚举的「未发生清单」。

防剧透不再靠排除清单，而靠**在场一致性**：开局卡上写明的人、位置、处境必须逐项
对上（见 `build_genesis_with_validation`）。卡外的人可以存在，但不能被放进开局
场景，也不能知道场景里发生的事。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal, Optional, Union

from pydantic import BaseModel, Field

if TYPE_CHECKING:
    pass

ExistenceState = Literal[
    "active_on_stage", "alive_off_stage", "dead_before_opening", "not_yet_introduced"
]
GenesisDomain = Literal[
    "world_conditions", "factions", "inventory", "abilities", "character_details", "mystery"
]
ManifestStatus = Literal["initialized", "initialized_empty", "uninitialized"]


class StartingLocation(BaseModel):
    location_id: str
    name: str
    environment: str


class CharacterInitState(BaseModel):
    character_id: str
    name: Optional[str] = None
    existence: ExistenceState
    physical_condition: Optional[str] = None
    emotional_state: Optional[str] = None
    immediate_goal: Optional[str] = None
    current_location_id: Optional[str] = None


class RelationshipInitState(BaseModel):
    character_ids: list[str] = Field(min_length=2, max_length=2)
    current_dynamic: str


class InventoryInitItem(BaseModel):
    owner_character_id: str
    item_id: Optional[str] = None
    item_name: str
    state_note: str


class KnowledgeInitState(BaseModel):
    character_id: str
    known_facts: list[str] = Field(default_factory=list)


class GenesisUnresolvedItem(BaseModel):
    domain: GenesisDomain
    reason: str


class GenesisLLMOutput(BaseModel):
    world_conditions: list[str] = Field(min_length=2, max_length=6)
    starting_location: StartingLocation
    character_states: list[CharacterInitState] = Field(min_length=1)
    relationship_states: list[RelationshipInitState] = Field(default_factory=list)
    inventory_states: list[InventoryInitItem] = Field(default_factory=list)
    empty_inventory_confirmed: bool = False
    empty_inventory_reason: Optional[str] = None
    knowledge_states: list[KnowledgeInitState] = Field(default_factory=list)
    active_pressures: list[str] = Field(min_length=1, max_length=5)
    unresolved_items: list[GenesisUnresolvedItem] = Field(default_factory=list)


class ManifestEntry(BaseModel):
    domain: str
    status: ManifestStatus
    reason: str


class GenesisUpstream(BaseModel):
    """这份初始状态是照着哪几版上游推出来的。

    没有它，`projects.genesis` 就只是一段孤立的事实——圣经重生成之后，没人
    说得清「初始状态还算不算数」。`0` 表示「旧数据没记录」，调用方据此要求
    作者重新校验一次，而不是默认它还有效。
    """

    bible_version: int = 0
    kernel_version: int = 0
    #: 开局选择没有版本号（`projects.opening_conditions` 是单条 JSONB），这里只记
    #: 「有没有选定过开局」：0 = 没记录，1 = 有。
    opening_version: int = 0


class GenesisV2(BaseModel):
    """由后端组装 state_id、manifest 后落库的完整 Genesis"""

    genesis_version: Literal["2.0", "1.0"] = "2.0"
    lifecycle_status: Literal["draft", "confirmed", "superseded"] = "draft"
    #: 这份初始状态是照着哪张 t=0 开局卡推出来的（`projects.opening_conditions` 里的
    #: `chosen_option_id`）。卡本身不复制进来——两份副本迟早会不一致。
    opening_option_id: str = ""
    opening_label: str = ""
    state: GenesisLLMOutput
    initialization_manifest: list[ManifestEntry] = Field(default_factory=list)
    upstream: GenesisUpstream | None = None

    # -----------------------------------------------------------------------
    # 向下兼容属性桥接
    # -----------------------------------------------------------------------
    @property
    def world_conditions(self) -> list[str]:
        return self.state.world_conditions

    @property
    def starting_location(self) -> StartingLocation:
        return self.state.starting_location

    @property
    def character_states(self) -> list[CharacterInitState]:
        return self.state.character_states

    @property
    def relationship_states(self) -> list[RelationshipInitState]:
        return self.state.relationship_states

    @property
    def inventory_states(self) -> list[InventoryInitItem]:
        return self.state.inventory_states

    @property
    def knowledge_states(self) -> list[KnowledgeInitState]:
        return self.state.knowledge_states

    @property
    def active_pressures(self) -> list[str]:
        return self.state.active_pressures

    @property
    def unresolved_items(self) -> list[GenesisUnresolvedItem]:
        return self.state.unresolved_items

    @property
    def empty_inventory_confirmed(self) -> bool:
        return self.state.empty_inventory_confirmed

    @property
    def empty_inventory_reason(self) -> str | None:
        return self.state.empty_inventory_reason

    @property
    def world_state(self) -> dict[str, Any]:
        return {"conditions": [{"value": c} for c in self.state.world_conditions]}

    @property
    def entity_states(self) -> list[dict[str, Any]]:
        result = []
        for cs in self.state.character_states:
            result.append({
                "entity_id": cs.character_id,
                "entity_type": "character",
                "existence": {"value": cs.existence},
                "attributes": [
                    {"value": cs.physical_condition} if cs.physical_condition else None,
                    {"value": cs.emotional_state} if cs.emotional_state else None,
                ],
            })
        return result

    @property
    def metadata(self) -> dict[str, Any]:
        return {
            "story_id": "",
            "opening_option_id": self.opening_option_id,
            "opening_label": self.opening_label,
            "source_versions": {},
            "confirmed_at": None,
        }


def _bible_entities(bible: Any, attr: str, key: str) -> list[Any]:
    value = getattr(bible, attr, None)
    if value is None and isinstance(bible, dict):
        value = bible.get(attr) or bible.get(key) or []
    return list(value or [])


def _entity_field(entity: Any, name: str) -> Any:
    if isinstance(entity, dict):
        return entity.get(name)
    return getattr(entity, name, None)


def _bible_characters(bible: Any) -> list[dict[str, str]]:
    """`[{character_id, name, role_tier}]`，两种 Bible 形状都认。"""
    out: list[dict[str, str]] = []
    for raw in _bible_entities(bible, "characters", "characters"):
        cid = str(_entity_field(raw, "character_id") or "").strip()
        if not cid:
            continue
        out.append(
            {
                "character_id": cid,
                "name": str(_entity_field(raw, "name") or _entity_field(raw, "identity") or "").strip(),
                "role_tier": str(
                    _entity_field(raw, "role_tier") or _entity_field(raw, "role") or ""
                ).strip(),
            }
        )
    return out


def _protagonist_id(characters: list[dict[str, str]]) -> str:
    from app.services.character_roles import _PROTAGONIST_IDS, normalize_character_role

    for char in characters:
        if normalize_character_role(char["role_tier"], character_id=char["character_id"]) == "protagonist":
            return char["character_id"]
    for char in characters:
        if char["character_id"].lower() in _PROTAGONIST_IDS:
            return char["character_id"]
    return ""


def _card_names(card: Any) -> list[str]:
    """开局卡上「此刻在场」的配角名。主角在卡里只写「主角」，不参与名字匹配。"""
    if not isinstance(card, dict):
        return []
    names: list[str] = []
    for item in card.get("on_stage") or []:
        if isinstance(item, dict):
            name = str(item.get("name") or "").strip()
        else:
            name = str(item or "").strip()
        if name:
            names.append(name)
    return names


def build_genesis_with_validation(
    llm_out: GenesisLLMOutput,
    bible: Any,
    opening_label: str,
    opening_option_id: str = "",
    opening_card: dict[str, Any] | None = None,
) -> GenesisV2:
    characters = _bible_characters(bible)
    valid_char_ids = {c["character_id"] for c in characters}
    # 若包含通用代号 "protagonist"，也作为有效 ID 容错
    valid_char_ids.discard("")
    valid_char_ids.add("protagonist")

    key_items = getattr(bible, "key_items", None)
    if key_items is None and isinstance(bible, dict):
        key_items = bible.get("key_items") or []
    bible_items_by_id = {}
    for i in (key_items or []):
        iid = getattr(i, "item_id", None) or (i.get("item_id") if isinstance(i, dict) else "")
        if iid:
            bible_items_by_id[iid] = i

    # 1. 强校验：禁止幽灵人物 ID
    for cs in llm_out.character_states:
        if cs.character_id not in valid_char_ids:
            raise ValueError(f"Genesis 出现未在 Bible 注册的 character_id: {cs.character_id}")
    for rel in llm_out.relationship_states:
        for cid in rel.character_ids:
            if cid not in valid_char_ids:
                raise ValueError(f"relationship_states 出现非法 character_id: {cid}")
    for ks in llm_out.knowledge_states:
        if ks.character_id not in valid_char_ids:
            raise ValueError(f"knowledge_states 出现非法 character_id: {ks.character_id}")

    # 2. 强校验：若关联了 Bible 核心道具，名称必须强制对齐 Bible，防止“手表变怀表”
    for inv in llm_out.inventory_states:
        if inv.owner_character_id not in valid_char_ids:
            raise ValueError(f"inventory_states 出现非法持有者: {inv.owner_character_id}")
        if inv.item_id:
            if inv.item_id not in bible_items_by_id:
                raise ValueError(f"inventory_states 引用了不存在的 item_id: {inv.item_id}")
            item_obj = bible_items_by_id[inv.item_id]
            inv.item_name = getattr(item_obj, "name", None) or (
                item_obj.get("name") if isinstance(item_obj, dict) else inv.item_name
            )  # 强制水合官方名称

    # 3. 在场一致性：开局卡是 t=0 的唯一事实来源。
    #
    # 没有时间轴之后，「哪些事还没发生」没法枚举，所以防剧透靠这一条：卡上写明
    # 此刻在场的人，必须真的在场；主角必须在开局地点。卡外的人可以存在于世界
    # 其他地方（反派此刻在别处也是 t=0 的一部分），但不能被摆进开局场景。
    by_id = {cs.character_id: cs for cs in llm_out.character_states}
    protagonist_id = _protagonist_id(characters) or (
        "protagonist" if "protagonist" in by_id else ""
    )
    if protagonist_id:
        state = by_id.get(protagonist_id)
        if state is None:
            raise ValueError(
                "Genesis 缺少主角的 t=0 状态：开局卡写明了主角此刻在场，"
                "character_states 必须包含主角"
            )
        if state.existence != "active_on_stage":
            raise ValueError(
                f"主角的 t=0 存在状态是 {state.existence}，与开局卡「此刻在场」矛盾"
            )
        if not state.current_location_id:
            state.current_location_id = llm_out.starting_location.location_id

    on_stage_names = _card_names(opening_card)
    if on_stage_names:
        id_by_name = {c["name"]: c["character_id"] for c in characters if c["name"]}
        missing: list[str] = []
        for name in on_stage_names:
            cid = id_by_name.get(name)
            if not cid:
                # Bible 没有这个人：可能是模型改名了。不硬失败——2B 生成 Bible 时
                # 名字可能微调，卡上的名字只是意图，不是注册表。
                continue
            state = by_id.get(cid)
            if state is None or state.existence != "active_on_stage":
                missing.append(name)
        if missing:
            raise ValueError(
                "Genesis 与开局卡的在场人物矛盾：卡上写明此刻在场，"
                f"但初始状态里不在场：{'、'.join(missing)}"
            )

    # 4. 确定性计算 initialization_manifest（彻底杜绝数据与清单脱节）
    if llm_out.inventory_states:
        inv_status, inv_reason = "initialized", "开局持有物品已初始化"
    elif llm_out.empty_inventory_confirmed:
        inv_status, inv_reason = "initialized_empty", llm_out.empty_inventory_reason or "已确认为空"
    else:
        inv_status, inv_reason = "uninitialized", "资料未提及开局物资，留待剧情补充"

    factions = getattr(bible, "factions", None)
    if factions is None and isinstance(bible, dict):
        factions = bible.get("factions") or []

    manifest = [
        ManifestEntry(domain="world_conditions", status="initialized", reason="世界初始环境已确立"),
        ManifestEntry(domain="character_states", status="initialized", reason="核心人物 t=0 状态已确立"),
        ManifestEntry(domain="starting_location", status="initialized", reason="开局场景已确立"),
        ManifestEntry(
            domain="relationships",
            status="initialized" if llm_out.relationship_states else "uninitialized",
            reason="初始关系已初始化" if llm_out.relationship_states else "暂未初始化人物关系",
        ),
        ManifestEntry(domain="inventory", status=inv_status, reason=inv_reason),
        ManifestEntry(
            domain="factions",
            status="initialized" if factions else "uninitialized",
            reason="沿用 Bible 势力基线" if factions else "势力派系尚未划分",
        ),
        ManifestEntry(
            domain="character_knowledge",
            status="initialized" if llm_out.knowledge_states else "uninitialized",
            reason="t=0 认知边界已确立" if llm_out.knowledge_states else "初始认知尚未初始化",
        ),
        ManifestEntry(domain="active_pressures", status="initialized", reason="开局即时压力已记录"),
    ]

    return GenesisV2(
        opening_option_id=opening_option_id,
        opening_label=opening_label,
        state=llm_out,
        initialization_manifest=manifest,
    )


# ===========================================================================
# Legacy 模型兼容与接口响应模型
# ===========================================================================

GenesisDocument = GenesisV2

GenesisStatus = Literal["confirmed", "proposed", "unknown"]
GenesisSource = Literal["user_input", "derived", "ai_inferred"]
GenesisLifecycle = Literal["draft", "confirmed", "superseded"]
GenesisEntityType = Literal["character", "object", "location"]
GenesisDomainStatus = Literal["initialized", "initialized_empty", "uninitialized"]
GenesisKnowledgeType = Literal["known", "suspected", "misconception", "unknown"]


class GenesisProblem(BaseModel):
    field: str = ""
    issue: str = ""


class GenesisGenerateResponse(BaseModel):
    document: Union[GenesisV2, dict[str, Any]]
    source: Literal["model", "fallback"] = "model"
    problems: list[GenesisProblem] = Field(default_factory=list)


class GenesisView(BaseModel):
    document: Union[GenesisV2, dict[str, Any], None] = None
    confirmed: bool = False
    unresolved_count: int = 0
    uninitialized_domains: list[str] = Field(default_factory=list)
    problems: list[GenesisProblem] = Field(default_factory=list)


def document_summary(document: Any) -> dict[str, Any]:
    if isinstance(document, GenesisV2):
        return {
            "lifecycle": document.lifecycle_status,
            "entities": [cs.character_id for cs in document.state.character_states],
            "inventory": len(document.state.inventory_states),
            "knowledge": len(document.state.knowledge_states),
            "uninitialized": [
                m.domain for m in document.initialization_manifest if m.status == "uninitialized"
            ],
            "unresolved": len(document.state.unresolved_items),
        }
    if isinstance(document, dict):
        state = document.get("state") or {}
        return {
            "lifecycle": document.get("lifecycle_status", "draft"),
            "entities": [cs.get("character_id") for cs in state.get("character_states") or []],
            "inventory": len(state.get("inventory_states") or []),
            "knowledge": len(state.get("knowledge_states") or []),
            "uninitialized": [
                m.get("domain")
                for m in document.get("initialization_manifest") or []
                if m.get("status") == "uninitialized"
            ],
            "unresolved": len(state.get("unresolved_items") or []),
        }
    return {}
