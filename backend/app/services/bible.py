"""Novel Bible v2.0：小说的基础设定体系（Core Bible）。

Bible 只负责保存跨剧情阶段保持稳定的世界背景、规则体系、核心人物、关系与谜题边界，
供后续开局设计、叙事架构与正文创作引用。

核心原则：
1. 严格静动态分离：只记录稳定背景身份、性格底色、客观规则与物理属性，严禁将剧情当下状态写入。
2. 纯值与按需填充：全量使用纯业务值，绝不输出 {value, status, source} 包装层。
3. 具名化与主次分明：角色必须具名，杜绝千人一面，必须且仅有 1 名主角。
4. 真相必须存在，只是暂时不说：Bible 是作者的设定集，不是角色的认知表。核心谜题必须给出
   truth_summary（真实答案），角色的无知由下游 secrecy_guards 保证，不靠"作者也不知道"来护悬念。
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import HardValidationFailed
from app.schemas.contracts import (
    PLACEHOLDER_STRINGS,
    BibleField,
    CharacterProfile,
    Faction,
    KeyItem,
    Location,
    MysteryEntry,
    NovelBibleV2,
    OnboardingBibleResponse,
    PowerSystem,
    PowerTier,
    PureValueStr,
    RelationshipProfile,
    UnresolvedItem,
    WorldRule,
    WorldSetting,
)
from app.services.model_gateway import GatewayResponse, model_gateway
from app.services.quality.bible_gate import check_bible

logger = logging.getLogger("noveldirector.bible")

BIBLE_VERSION = "2.0"

#: status 的四种取值（向后兼容保留）。
STATUSES = ("confirmed", "proposed", "unknown", "deferred")
SOURCES = ("user_input", "ai_inferred", "derived")

#: 曾经写进骨架的「示例值」，用于生成后的回声检测。
_BIBLE_ECHO_MARKERS = (
    "苏青青",
    "赵崇山",
    "林舟",
    "沈月清",
    "摆脱家族联姻操控",
    "吞并主角所属产业以换取晋升丹药",
)

#: 非阶梯题材里不该出现的修仙语域。命中即视为题材错配。
_CULTIVATION_WORDS = (
    "境界", "灵脉", "灵气", "灵根", "灵晶", "宗门", "丹药", "淬体",
    "筑基", "金丹", "元婴", "渡劫", "飞升", "灵石", "道侣", "仙尊", "功法",
)

#: 自带「力量阶梯」的题材。其余题材不该出现修仙语域。
_LADDER_GENRES = {"xianxia", "xuanhuan", "game", "infinite_flow", "hot_blooded"}

#: 角色占位名
_PLACEHOLDER_NAMES = {"主角", "好友", "配角", "反派", "路人", "C1", "c1"}

#: 三段式字段保留的键。除这些以外，dict 里的其他文本键就是「换了名字的 value」。
_FIELD_META_KEYS = {"value", "status", "source"}

#: world_rules 条目里表示「规则是什么」的合法键。
_RULE_KEYS = ("rule", "text", "content", "description")

#: ability_systems 的专属字段。出现这些说明条目错位（能力被塞进了规则数组）。
_ABILITY_KEYS = {
    "core_function", "core_mechanic", "activation", "limitations",
    "costs", "exceptions", "hard_rules", "tier_system"
}


def _power_system_guidance(genre_primary: str) -> str:
    """按题材给出能力体系的写法要求。"""
    if genre_primary in _LADDER_GENRES:
        return (
            "本题材自带力量阶梯：给 4-6 个由低到高的层级，用本题材的词汇"
            "（境界/序列/等级/权限/改造度皆可），每级必须写清「能做什么、不能做什么」，"
            "最高层要留下明确的能力天花板。"
        )
    return (
        "本题材**没有修炼等级**，严禁编造境界阶梯。power_systems[].name 写这本书真正的"
        "「力量来源/能力规则」名称（例如「时之表盘回溯规则」），core_mechanic 写清运转机制、"
        "代价与硬上限；禁止出现「境界/灵脉/灵气/宗门/丹药/淬体/筑基/功法」等修仙词。"
    )


def blank_bible() -> OnboardingBibleResponse:
    """一份空 Bible v2.0：纯值结构，默认草稿。"""
    return NovelBibleV2(
        bible_version="2.0",
        world=WorldSetting(setting="", background=""),
    )


# ---------------------------------------------------------------------------
# 规整与解析辅助
# ---------------------------------------------------------------------------
def _text(value: Any, limit: int = 400) -> str:
    out = str(value or "").strip()
    if len(out) > limit:
        out = out[: limit - 1].rstrip() + "…"
    return out


def _first_text_value(raw: dict[str, Any]) -> Any:
    for key, value in raw.items():
        if key in _FIELD_META_KEYS:
            continue
        if isinstance(value, str) and value.strip():
            return value
        if isinstance(value, (int, float, bool)):
            return value
        if isinstance(value, list) and value:
            return value
    return None


def _extract_str(raw: Any) -> str:
    """提取纯字符串，支持拆开 {value, status, source} 包装。"""
    if raw is None:
        return ""
    if isinstance(raw, dict):
        if "value" in raw:
            return _extract_str(raw["value"])
        val = _first_text_value(raw)
        return _extract_str(val) if val is not None else ""
    if isinstance(raw, list):
        items = [_extract_str(x) for x in raw if _extract_str(x)]
        return "；".join(items)
    return _text(raw)


def _extract_nullable_str(raw: Any) -> str | None:
    """提取可空纯字符串，保留 None 语义。若为占位符或 None 则返回 None。若明确为空字符串则返回 ""。"""
    if raw is None:
        return None
    if isinstance(raw, dict):
        if "value" in raw:
            return _extract_nullable_str(raw["value"])
        val = _first_text_value(raw)
        return _extract_nullable_str(val) if val is not None else None
    if isinstance(raw, list):
        items = [_extract_str(x) for x in raw if _extract_str(x)]
        return "；".join(items) if items else None
    s = str(raw).strip()
    if s.lower() in PLACEHOLDER_STRINGS:
        return None
    return s


def _field(raw: Any) -> BibleField:
    """向后兼容辅助：把任意形状解析为 BibleField。"""
    if isinstance(raw, dict):
        status = str(raw.get("status") or "").strip()
        source = str(raw.get("source") or "").strip()
        value = raw.get("value")
        if value is None:
            value = _first_text_value(raw)
        if status not in STATUSES:
            status = "proposed" if value not in (None, "", [], {}) else "unknown"
        if source not in SOURCES:
            source = "ai_inferred" if value not in (None, "", [], {}) else None
        if isinstance(value, str):
            value = _text(value) or None
        try:
            return BibleField(value=value, status=status, source=source)
        except ValueError:
            if value not in (None, "", [], {}):
                return BibleField(value=value, status="proposed", source="ai_inferred")
            return BibleField()
    body = _text(raw)
    if body:
        return BibleField(value=body, status="proposed", source="ai_inferred")
    return BibleField()


def _is_ability_entry(item: dict[str, Any]) -> bool:
    """判断条目是否为能力体系结构误放入 world_rules。"""
    if not isinstance(item, dict) or "name" not in item:
        return False
    return bool(_ABILITY_KEYS & set(item))


def _items(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, list):
        return value
    if isinstance(value, dict) and "value" in value:
        return value["value"] if isinstance(value["value"], list) else []
    return []


def _str_list(value: Any) -> list[str]:
    """列表字段（reveal_plan 之类）：接受 list、多行字符串与 {value:[...]} 包装。

    模型偶尔把"三层揭示"写成一段「表象→机制→代价」。按行切开也比整段丢掉好——
    丢掉之后闸门只会说"没写"，作者拿着已经写好的内容无从下手。
    """
    out: list[str] = []
    for chunk in _items(value):
        if isinstance(chunk, str):
            parts = re.split(r"[\n；;]+", chunk)
        else:
            parts = [_extract_str(chunk)]
        out.extend(p.strip() for p in parts if p and p.strip())
    return out


def _int_or_none(value: Any) -> int | None:
    """章节号：模型常写"第 40 章"，直接塞 int 字段会整条 Bible 解析失败。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    digits = re.findall(r"\d+", str(value))
    if not digits:
        return None
    number = int(digits[0])
    return number if number > 0 else None


def normalize_bible(raw: Any) -> OnboardingBibleResponse:
    """把模型给的 JSON 收敛成 Novel Bible v2.0 (Core Bible)。
    支持纯值 v2 结构，同时向下兼容旧三段式 `{value, status, source}` 结构。
    """
    raw = raw if isinstance(raw, dict) else {}

    world_raw = raw.get("world") if isinstance(raw.get("world"), dict) else {}
    apoc_raw = (
        world_raw.get("apocalypse")
        if isinstance(world_raw.get("apocalypse"), dict)
        else {}
    )

    # 1. World & WorldRules
    setting_val = _extract_str(
        world_raw.get("background")
        or world_raw.get("setting")
        or world_raw.get("world_state_premise")
    )
    era_val = _extract_str(world_raw.get("era_and_tech_level")) or None
    macro_env = _extract_str(
        world_raw.get("macro_environment") or apoc_raw.get("survival_environment")
    )

    raw_rules = _items(world_raw.get("world_rules")) or _items(raw.get("world_rules"))
    world_rules: list[WorldRule] = []
    misplaced_abilities = 0
    for idx, item in enumerate(raw_rules, start=1):
        if isinstance(item, dict):
            if _is_ability_entry(item) and not any(k in item for k in _RULE_KEYS):
                misplaced_abilities += 1
                continue
            r_desc = ""
            r_status = "proposed"
            r_source = "ai_inferred"
            for k in (*_RULE_KEYS, "value"):
                if k in item and item[k] not in (None, ""):
                    val_obj = item[k]
                    if isinstance(val_obj, dict):
                        r_status = str(val_obj.get("status") or "proposed").strip()
                        r_source = str(val_obj.get("source") or "ai_inferred").strip()
                    r_desc = _extract_str(val_obj)
                    break
            if not r_desc:
                continue
            r_name = _extract_str(item.get("name")) or f"世界规则_{idx}"
            scope_raw = item.get("scope")
            scope_status = "proposed"
            scope_source = "ai_inferred"
            if isinstance(scope_raw, dict):
                scope_status = str(scope_raw.get("status") or "proposed").strip()
                scope_source = str(scope_raw.get("source") or "ai_inferred").strip()
            s_str = _extract_str(scope_raw) or "universal"
            r_scope = PureValueStr(s_str, status=scope_status, source=scope_source)
            r_id = _extract_str(item.get("rule_id")) or f"rule_world_{idx:02d}"
            r_limits = _extract_nullable_str(item.get("absolute_limits"))
            world_rules.append(
                WorldRule(
                    rule_id=r_id,
                    name=r_name,
                    description=r_desc,
                    scope=r_scope,
                    absolute_limits=r_limits,
                    rule_status=r_status,
                    rule_source=r_source,
                )
            )
        elif _text(item):
            world_rules.append(
                WorldRule(
                    rule_id=f"rule_world_{idx:02d}",
                    name=f"世界规则_{idx}",
                    description=_text(item),
                    scope="universal",
                )
            )

    world = WorldSetting(
        setting=setting_val,
        background=setting_val,
        era_and_tech_level=era_val,
        macro_environment=macro_env,
        world_rules=world_rules,
    )

    # 2. Power Systems
    power_raw = _items(raw.get("power_systems")) or _items(raw.get("ability_systems"))
    power_systems: list[PowerSystem] = []
    for idx, item in enumerate(power_raw, start=1):
        if not isinstance(item, dict):
            continue
        p_name = _extract_str(item.get("name"))
        if not p_name:
            continue
        p_id = _extract_str(item.get("system_id")) or f"sys_{idx:02d}"
        p_cat = _extract_str(item.get("category")) or "supernatural"
        if p_cat not in (
            "supernatural", "tech", "cultivation", "martial", "none",
            "power_progression", "special_ability", "goldfinger_system", "social_hierarchy", "other"
        ):
            p_cat = "supernatural"
        p_mech = _extract_str(item.get("core_mechanic") or item.get("core_function"))

        tiers_list = []
        for t in _items(item.get("tier_system")):
            if isinstance(t, dict):
                tiers_list.append(
                    PowerTier(
                        tier_level=t.get("tier_level"),
                        tier_name=_extract_str(t.get("tier_name")),
                        description=_extract_str(t.get("description")),
                        cost_or_limits=_extract_nullable_str(t.get("cost_or_limits")),
                    )
                )
            elif _text(t):
                tiers_list.append(PowerTier(tier_name=_text(t), description=_text(t)))

        stages = [_extract_str(s) for s in _items(item.get("tiers_or_stages")) if _extract_str(s)]
        hard_rules = [
            _extract_str(r)
            for r in (
                _items(item.get("hard_rules"))
                or _items(item.get("limitations"))
                or _items(item.get("limitations_and_costs"))
            )
            if _extract_str(r)
        ]
        activation = _extract_nullable_str(item.get("activation") or item.get("activation_and_rules"))

        power_systems.append(
            PowerSystem(
                system_id=p_id,
                name=p_name,
                category=p_cat,  # type: ignore[arg-type]
                core_mechanic=p_mech,
                core_function=p_mech,
                tier_system=tiers_list,
                tiers_or_stages=stages,
                hard_rules=hard_rules,
                activation_and_rules=activation,
                limitations_and_costs=hard_rules,
            )
        )

    # 3. Factions
    factions: list[Faction] = []
    for idx, item in enumerate(_items(raw.get("factions")), start=1):
        if not isinstance(item, dict):
            continue
        f_name = _extract_str(item.get("name"))
        if not f_name:
            continue
        f_id = _extract_str(item.get("faction_id")) or f"fac_{idx:02d}"
        f_nature = _extract_str(item.get("nature") or item.get("faction_type"))
        f_doc = _extract_str(item.get("doctrine") or item.get("stance_and_goal") or item.get("motto"))
        f_soc = _extract_str(item.get("social_status") or item.get("strength"))
        f_inf = _extract_nullable_str(item.get("influence_scope"))
        factions.append(
            Faction(
                faction_id=f_id,
                name=f_name,
                nature=f_nature,
                doctrine=f_doc,
                stance_and_goal=f_doc,
                social_status=f_soc,
                influence_scope=f_inf,
            )
        )

    # 4. Locations
    locations: list[Location] = []
    for idx, item in enumerate(_items(raw.get("locations")), start=1):
        if not isinstance(item, dict):
            continue
        l_name = _extract_str(item.get("name"))
        if not l_name:
            continue
        l_id = _extract_str(item.get("location_id")) or f"loc_{idx:02d}"
        l_tc = _extract_str(item.get("terrain_and_climate"))
        l_sv = _extract_str(item.get("strategic_value"))
        l_ft = _extract_str(item.get("features"))
        locations.append(
            Location(
                location_id=l_id,
                name=l_name,
                terrain_and_climate=l_tc,
                strategic_value=l_sv,
                features=l_ft,
            )
        )

    # 5. Key Items
    key_items: list[KeyItem] = []
    for idx, item in enumerate(_items(raw.get("key_items")), start=1):
        if not isinstance(item, dict):
            continue
        i_name = _extract_str(item.get("name"))
        if not i_name:
            continue
        i_id = _extract_str(item.get("item_id")) or f"item_{idx:02d}"
        i_type = _extract_str(item.get("item_type")) or "artifact"
        if i_type not in (
            "weapon", "tool", "relic", "artifact", "ordinary",
            "goldfinger_carrier", "key_artifact", "clue_item", "resource", "other"
        ):
            i_type = "artifact"
        i_app = _extract_nullable_str(item.get("physical_appearance"))
        i_prop = _extract_str(item.get("inherent_properties"))
        i_desc = _extract_str(item.get("description"))
        i_link = _extract_nullable_str(item.get("linked_system_id"))
        i_lore = _extract_nullable_str(item.get("origin_lore"))
        key_items.append(
            KeyItem(
                item_id=i_id,
                name=i_name,
                item_type=i_type,  # type: ignore[arg-type]
                physical_appearance=i_app,
                inherent_properties=i_prop,
                description=i_desc,
                linked_system_id=i_link,
                origin_lore=i_lore,
            )
        )

    # 6. Characters
    characters: list[CharacterProfile] = []
    raw_chars = _items(raw.get("characters"))
    for idx, item in enumerate(raw_chars, start=1):
        if not isinstance(item, dict):
            continue
        c_name = _extract_str(item.get("name") or item.get("character_id"))
        if not c_name:
            continue
        c_id = _extract_str(item.get("character_id")) or ("char_protagonist" if idx == 1 else f"char_{idx:02d}")
        c_role = _extract_str(item.get("role_tier") or item.get("role")) or ("protagonist" if idx == 1 else "supporting")
        if c_role not in ("protagonist", "primary_support", "key_partner", "antagonist", "recurring_guest", "supporting"):
            c_role = "protagonist" if idx == 1 else "supporting"
        c_ident = _extract_str(item.get("public_identity") or item.get("identity"))
        c_pers = _extract_str(item.get("personality") or item.get("core_desire"))
        c_speech = _extract_str(item.get("speech_style"))
        c_gender = _extract_str(item.get("gender") or item.get("sex"))
        c_age = _extract_str(item.get("age"))
        c_app = _extract_str(
            item.get("appearance")
            or item.get("physical_appearance")
            or item.get("visual_appearance")
            or item.get("visual_anchor")
            or item.get("visual_features")
        )
        c_traits = [
            _extract_str(t)
            for t in (_items(item.get("stable_traits")) or _items(item.get("traits")))
            if _extract_str(t)
        ]
        c_skills = [
            _extract_str(s)
            for s in (_items(item.get("initial_abilities_or_skills")) or _items(item.get("knowledge")))
            if _extract_str(s)
        ]
        c_goal = _extract_str(item.get("baseline_goal") or item.get("core_fear"))
        characters.append(
            CharacterProfile(
                character_id=c_id,
                name=c_name,
                role_tier=c_role,  # type: ignore[arg-type]
                gender=c_gender,
                age=c_age,
                appearance=c_app,
                public_identity=c_ident,
                identity=c_ident,
                personality=c_pers,
                speech_style=c_speech,
                stable_traits=c_traits,
                initial_abilities_or_skills=c_skills,
                baseline_goal=c_goal,
            )
        )

    # 7. Relationships
    relationships: list[RelationshipProfile] = []
    for idx, item in enumerate(_items(raw.get("relationships")), start=1):
        if not isinstance(item, dict):
            continue
        pa = _extract_str(item.get("party_a_id"))
        pb = _extract_str(item.get("party_b_id"))
        cids = [str(cid).strip() for cid in (item.get("character_ids") or []) if str(cid).strip()]
        if not cids and pa and pb:
            cids = [pa, pb]
        elif cids and not pa and not pb and len(cids) >= 2:
            pa, pb = cids[0], cids[1]
        if len(cids) < 2:
            continue
        r_id = _extract_str(item.get("relationship_id")) or (f"rel_{pa}_{pb}" if pa and pb else f"rel_{idx:02d}")
        r_lbl = _extract_str(item.get("relation_label") or item.get("relationship") or item.get("relationship_type")) or "盟友"
        r_bond = _extract_str(item.get("emotional_foundation") or item.get("emotional_basis") or item.get("emotional_bond"))
        r_chem = _extract_str(item.get("interaction_chemistry"))
        relationships.append(
            RelationshipProfile(
                relationship_id=r_id,
                character_ids=cids[:2],
                party_a_id=pa,
                party_b_id=pb,
                relation_label=r_lbl,
                relationship_type=r_lbl,
                emotional_foundation=r_bond,
                emotional_bond=r_bond,
                interaction_chemistry=r_chem,
            )
        )

    # 8. Mystery Registry
    mysteries: list[MysteryEntry] = []
    for idx, item in enumerate(_items(raw.get("mystery_registry")), start=1):
        if not isinstance(item, dict):
            continue
        m_id = _extract_str(item.get("mystery_id")) or f"mys_{idx:02d}"
        m_q = _extract_str(item.get("question"))
        m_title = _extract_str(item.get("title")) or m_q[:30]
        m_truth = _extract_nullable_str(item.get("truth_summary") or item.get("truth_status"))
        m_stage = _extract_str(item.get("reveal_stage")) or "mid"
        if m_stage not in ("early", "mid", "late", "climax", "finale"):
            m_stage = "mid"
        m_hide = [_extract_str(h) for h in _items(item.get("must_hide_until_reveal")) if _extract_str(h)]
        # v4.0 加的两个字段必须显式搬运：这里是逐字段手工映射，漏一个就等于
        # 把模型写好的内容静默丢掉——2026-11-24 那次三题 reveal_plan 全空、
        # Genesis 被自己的闸门挡住，就是漏了下面这两行（§18-B6 的复发）。
        m_plan = _str_list(item.get("reveal_plan"))
        m_deadline = _int_or_none(item.get("decision_deadline_chapter"))
        mysteries.append(
            MysteryEntry(
                mystery_id=m_id,
                title=m_title,
                question=m_q,
                truth_summary=m_truth,
                reveal_stage=m_stage,  # type: ignore[arg-type]
                must_hide_until_reveal=m_hide,
                decision_deadline_chapter=m_deadline,
                reveal_plan=m_plan,
            )
        )

    # 9. Knowledge boundaries & unconfirmed truths tracking
    unconfirmed_truths: list[str] = []
    common_knowledge: list[str] = [
        _extract_str(k) for k in _items(raw.get("common_knowledge_baseline")) if _extract_str(k)
    ]
    knowledge_raw = (
        raw.get("knowledge_boundaries")
        if isinstance(raw.get("knowledge_boundaries"), dict)
        else {}
    )
    if knowledge_raw:
        for idx, truth in enumerate(_items(knowledge_raw.get("objective_truth")), start=1):
            fld = _field(truth)
            if fld.value and not (fld.status == "confirmed" and fld.source == "user_input"):
                unconfirmed_truths.append(
                    f"objective_truth 第 {idx} 条不是作者确认的事实"
                    f"（status={fld.status}，source={fld.source}）："
                    "AI 推断的谜底不得写进客观真相，请移到 mystery_registry 的 truth_status，"
                    "或标成 proposed"
                )
            elif fld.value:
                common_knowledge.append(fld.value)
        for k in _items(knowledge_raw.get("protagonist_knowledge")):
            val = _extract_str(k)
            if val:
                common_knowledge.append(val)
        for k in _items(knowledge_raw.get("reader_knowledge")):
            val = _extract_str(k)
            if val:
                common_knowledge.append(val)

    # 10. Unresolved Items
    unresolved: list[UnresolvedItem] = []
    for item in _items(raw.get("unresolved_items")):
        if not isinstance(item, dict):
            continue
        u_fld = _extract_str(item.get("item") or item.get("field"))
        if not u_fld:
            continue
        u_dom = _extract_str(item.get("domain")) or "world"
        if u_dom not in (
            "world", "power", "power_systems", "faction", "factions",
            "location", "locations", "key_items", "character", "characters",
            "mystery", "plot_logic"
        ):
            u_dom = "world"
        u_imp = _extract_str(item.get("importance")) or "medium"
        if u_imp not in ("high", "medium", "low"):
            u_imp = "medium"
        u_rsn = _extract_str(item.get("reason"))
        unresolved.append(
            UnresolvedItem(
                domain=u_dom,  # type: ignore[arg-type]
                item=u_fld,
                field=u_fld,
                importance=u_imp,  # type: ignore[arg-type]
                reason=u_rsn,
            )
        )

    return NovelBibleV2(
        bible_version="2.0",
        world=world,
        power_systems=power_systems,
        factions=factions,
        locations=locations,
        key_items=key_items,
        characters=characters,
        relationships=relationships,
        mystery_registry=mysteries,
        common_knowledge_baseline=common_knowledge,
        unresolved_items=unresolved,
        misplaced_abilities=misplaced_abilities,
        unconfirmed_truths=unconfirmed_truths,
    )


def _clean_ghost_fields(data: dict[str, Any]) -> None:
    """深度清洗 8 个历史幽灵字段及废弃结构，确保持久化与对外输出纯净无污染。"""
    if not isinstance(data, dict):
        return
    data.pop("misplaced_abilities", None)
    data.pop("unconfirmed_truths", None)
    world = data.get("world")
    if isinstance(world, dict):
        world.pop("macro_environment", None)
        world.pop("era_and_tech_level", None)
        world.pop("apocalypse", None)
        for r in world.get("world_rules") or []:
            if isinstance(r, dict):
                r.pop("rule_source", None)
                r.pop("rule_status", None)
    for it in data.get("key_items") or []:
        if isinstance(it, dict):
            it.pop("linked_system_id", None)
            it.pop("origin_lore", None)


def standardize_bible_document(document: dict[str, Any] | NovelBibleV2) -> dict[str, Any]:
    """标准化 Bible 文档为纯正 Bible v2.0 结构并准备落库。
    1. 确保消除 8 个幽灵字段 (macro_environment, era_and_tech_level, rule_source, rule_status, origin_lore, linked_system_id, unconfirmed_truths, misplaced_abilities)。
    2. 保留 null 语义（如 key_items[].physical_appearance, absolute_limits, truth_summary 为 None 时序列化为 null，而非 ""）。
    3. 结构符合 Bible v2.0 规范，执行 additionalProperties: false 的清洗与标准化。
    """
    if isinstance(document, NovelBibleV2):
        bible = document
    else:
        bible = normalize_bible(document)

    dumped = bible.model_dump(mode="json")
    _clean_ghost_fields(dumped)
    return dumped


# ---------------------------------------------------------------------------
# 提示词：Stage 3 / Novel Bible v2.0
# ---------------------------------------------------------------------------
BIBLE_SYSTEM_PROMPT = """你是商业网络小说创作系统的 Novel Bible Generator。

## 任务
根据已确认的 Story Kernel 与用户补充设定，构建小说的基础静态设定集（Core Bible v0）。
Bible 只负责保存“跨剧情阶段保持稳定”的世界背景、规则体系、核心人物、关系与谜题边界，供后续开局设计、叙事架构与正文创作引用。

## 核心原则
1. 严格静动态分离（最核心）：
   - 只记录稳定的背景身份、性格底色、客观规则与物理属性；
   - 严禁将具体剧情中才会发生的状态或事件结果（如“已死亡/已牺牲/主角已获得某道具/主角已知晓某秘密”）写入人物身份、稳定特征或世界前提。
2. 纯值与按需建满（严禁留空，严禁占位符）：
   - 全部使用纯业务值。**但"留白"只允许出现在剧情层面的未知（角色不知道、读者还没看到），不允许出现在作者层面的空白**：谜底、规则、地点、势力、道具外观这些"作者必须知道"的字段，一律要写实；确实要留到后期定的，登记到 unresolved_items 并写明 importance。
   - 禁止输出“未知/未定/待定/暂无”等占位字符串——占位符会让下游在正文里现编，这比写错更糟。
   - 开篇 3 章涉及的地点必须建档，至少 3 个（起点 / 威胁来源 / 目标），每个必须写清 strategic_value（为什么必须去）与一个可复用的感官细节。
   - 核心机制必须建 power_systems，且必须包含 limitations_and_costs（代价与边界，逐条写，不得为空）。例：时间回溯 → limitations_and_costs=["每次回溯失去一段具体记忆","回溯不能改变已发生的死亡方式"]。hard_rules 写能力绝对做不到的事。
   - 核心道具的 physical_appearance 不得为 null，必须给出材质、磨损痕迹与一个异常细节。
   - 开篇必须至少 1 个具名对手所属的 factions，不得为 []；但不要一次性写满全书图鉴，后续卷册可扩写。
   - 若某题材（如写实都市、纯爱日常）确实无超自然力量或修炼体系，power_systems 可保持 []，但必须在 unresolved_items 中说明理由。
3. 人物必须具名、分主次且具差异化指纹，并承接 Kernel 动机与代价：
   - 每个核心角色必须拥有真实、贴合题材的名字（name），严禁使用“主角/好友/C1”代替姓名；若上游未命名，请拟定一个自然贴合题材的中文姓名。
   - 必须明确 role_tier（主配层级），严格包含且仅包含 1 名主角（role_tier='protagonist'），严禁主次倒置。
   - 必须承接 Kernel 中的核心动机与重大代价（stakes）：主角与核心配角必须明确其初始核心目标（baseline_goal，承接拯救/生存动机，严禁留空）；主角的代价危机（如生命消耗、代价反噬）必须体现于初始能力限制或心理驱动中。
   - initial_abilities_or_skills 必须给出清晰准确的开局初始技能与专业特长（如“战术潜行”、“基础机械维修”等），严禁笔误或语病词汇。
   - 必须提供性别（gender）、年龄（age，字符串格式，记录准确年龄或大约年龄）以及常规外貌特征与视觉锚点（appearance，必须包含1~2个鲜明的视觉锚点，让读者一眼记住并区别于他人）。
   - 必须承接 Kernel 中的叙事风格基调（story_identity.narrative_tone）与核心深层动机（protagonist_core.core_motivation/stakes），为不同角色设计具有明显区分度的 personality 与 speech_style（具体到口吻、用词习惯、幽默/互动特征），杜绝千人一面。
4. 真相必须存在，只是暂时不说（Author Knows, Reader Doesn't）：
   - Bible 是作者的设定集，不是角色的认知表。每一个谜题都必须给出 truth_summary（真实答案），否则下游无法埋设可回收的伏笔，伏笔会变成永远不兑现的空头支票。
   - 若 Kernel 未给出答案，你必须推演一个自洽的答案写入 truth_summary，并给出 reveal_plan（三层揭示：表象 → 机制 → 代价）。
   - 仅当谜题的 reveal_stage 为 late/climax/finale 时，允许 truth_summary 暂为 null，但必须填 decision_deadline_chapter（第几章前必须定稿，建议 ≤ 全书 70% 处）。
   - 角色的无知由下游 secrecy_guards 保证（Narrator 层禁止写出），不需要靠"作者也不知道"来保护悬念。
   - must_hide_until_reveal 必须列明揭示前必须隐瞒的关键线索或事实，且不得为空。
   - common_knowledge_baseline 只写故事开局前普通人或相关方理应知晓的常识，不得提前写入中后期才会发现的秘密或金手指机制。
   - unresolved_items 必须标明 importance（"high" | "medium" | "low"）。若涉及 Kernel 中出现的核心道具、关键超凡机制或核心人物未展开项，必须标为 "high"，保持与上游一致。
5. 思考与推演收敛硬约束（Thinking Discipline）：
   - 聚焦设定骨架与规则：思考过程紧扣角色动机、人物关系底色与客观规则推演，严禁逐条复述上游 Kernel 原文或字段说明。
   - 内部思考控制在 2000~3500 字以内：快速敲定核心世界观、能力与人物架构即可。
   - 严禁在思考过程中提前起草完整 JSON 草稿或伪代码；想清设定架构后立刻结束思考，直接输出最终合法 JSON。

## 输出 JSON Schema
只输出合法 JSON 对象（首字符为 {，末字符为 }），不得输出任何 Markdown 格式或附加解释，顶层结构严格如下：
{
  "bible_version": "2.0",
  "world": {
    "background": "世界整体宏观背景、时代环境、文明/社会状态（纯静态描述）",
    "world_rules": [
      {
        "rule_id": "rule_world_01",
        "name": "规则简名（如：自然灾害频发定律 / 异能觉醒限制）",
        "description": "客观存在的自然/社会/物理法则描述",
        "scope": "universal | regional | faction_specific",
        "absolute_limits": "不可打破的硬约束"
      }
    ]
  },
  "power_systems": [
    {
      "system_id": "sys_01",
      "name": "体系名称（如：灵气修炼体系 / 基因进化途径 / 时间回溯机制）",
      "category": "supernatural | tech | cultivation | martial | none",
      "core_mechanic": "核心运转机制、来源与底层逻辑",
      "tier_system": [
        {
          "tier_level": 1,
          "tier_name": "境界/阶层名称（如：炼气期 / 初醒者）",
          "description": "该阶段能力特征",
          "cost_or_limits": "代价或瓶颈限制"
        }
      ],
      "hard_rules": [
        "本体系不可逾越的绝对法则（如：回溯不能改变既定锚点、每次消耗寿命）"
      ]
    }
  ],
  "factions": [
    {
      "faction_id": "fac_01",
      "name": "势力/组织/门派全称",
      "nature": "势力性质与组织定位（紧扣作品题材背景设定）",
      "doctrine": "核心宗旨、信条或行事准则",
      "social_status": "在当前世界的社会声望与话语权定位"
    }
  ],
  "locations": [
    {
      "location_id": "loc_01",
      "name": "核心地标或场景名称（紧扣作品题材背景设定）",
      "terrain_and_climate": "地形地貌与气候环境",
      "strategic_value": "该地点在故事/世界中的战略价值或功能定位"
    }
  ],
  "key_items": [
    {
      "item_id": "item_01",
      "name": "关键物品/信物/道具名称（紧扣作品题材设定，严禁套用外部固定名词）",
      "item_type": "weapon | tool | relic | artifact | ordinary",
      "physical_appearance": "外观视觉特征与材质触感（静态属性）",
      "inherent_properties": "物品自带的稳定特质或功用规则（不写具体谁持有）"
    }
  ],
  "characters": [
    {
      "character_id": "char_protagonist",
      "name": "真实姓名（贴合题材，严禁叫'主角'）",
      "role_tier": "protagonist | primary_support | antagonist | recurring_guest",
      "gender": "男 | 女 | 其他（贴合角色设定）",
      "age": "年龄（字符串格式，可记录准确年龄或大约年龄，如：'24岁' / '30岁出头' / '约50岁'）",
      "appearance": "主要常规外貌特征，必须包含1~2个独特的视觉锚点（如：右眼角有一道浅褐色细疤、常年穿洗得发白的深蓝夹克，让读者一眼记住区别于他人）",
      "public_identity": "故事开局时的社会公认身份与职业背景",
      "personality": "故事开局时的核心性格特质与内在心理驱动",
      "speech_style": "语言风格与口吻特征（具体到口头禅、句式习惯、语气特征）",
      "stable_traits": ["特征标签1", "特征标签2"],
      "initial_abilities_or_skills": ["初始具体技能1", "初始专业特长2"],
      "baseline_goal": "角色的初始核心目标或执念驱动（必须承接Kernel核心动机，严禁为空）"
    }
  ],
  "relationships": [
    {
      "relationship_id": "rel_01",
      "party_a_id": "char_protagonist",
      "party_b_id": "char_support_01",
      "relation_label": "关系称谓（如：挚友 / 师徒 / 宿敌 / 同僚）",
      "emotional_foundation": "关系的长期历史基础与心理信任度",
      "interaction_chemistry": "日常相处模式与言语互动特征"
    }
  ],
  "mystery_registry": [
    {
      "mystery_id": "mys_01",
      "title": "核心悬念/谜题简述（紧扣作品背景设定）",
      "question": "需要揭开的具体疑问",
      "truth_summary": "真实答案（作者必须知道；仅 late/climax/finale 可暂为 null，但须填 decision_deadline_chapter）",
      "reveal_stage": "early | mid | late | climax",
      "decision_deadline_chapter": 1,
      "reveal_plan": [
        "layer_01 表象：读者先看到的假象或局部真相",
        "layer_02 机制：为什么是这样",
        "layer_03 代价：知道之后要付出什么"
      ],
      "must_hide_until_reveal": ["揭示前对主角或读者必须隐瞒的关键线索或真相"]
    }
  ],
  "common_knowledge_baseline": [
    "世界公众普遍知晓的客观背景常识1",
    "世界公众普遍知晓的客观背景常识2"
  ],
  "unresolved_items": [
    {
      "domain": "world | power | faction | character | plot_logic",
      "item": "未定项简述（如：外部幸存者势力的具体组织架构）",
      "importance": "high | medium | low",
      "reason": "当前阶段不展开的原因（如：第一卷仅聚焦于避难所内部生存，后续卷再扩写）"
    }
  ]
}
"""

BIBLE_USER_PROMPT = """根据以下资料生成 Novel Bible v2.0 (Core Bible)。

## Story Kernel
{story_kernel}

## 已确认的用户补充信息
{user_confirmed_decisions}

## 用户额外设定
{additional_user_settings}

要求：
1. 严格遵循纯值输出与按需填充原则：
   - 严禁输出 {{value, status, source}} 包装层！全部输出纯业务值。
   - Kernel 明确提到的要素必须建档（主角、关键配角、关键物品/机制等）。
   - 开篇 3 章涉及的地点至少 3 个；核心机制必须有 power_systems 且含 limitations_and_costs（代价与边界）；
     核心道具必须有 physical_appearance；开篇对手所属 factions 不得为空。
   - 非超凡/无修炼设定的题材，power_systems 可保持 []，但须在 unresolved_items 说明。
2. 严格静动态分离：
   - 只记录跨剧情阶段保持稳定的背景、外观、性格底色与客观规则。
   - 严禁写入剧情推演中的当下状态（如“此刻受伤”、“好友已牺牲”、“已获得某特定随身物品”）。
3. 人物必须具名且具区分度与动机：
   - 角色必须有贴合题材的真实中文姓名，杜绝“主角”、“好友”代称。
   - 严格包含且仅包含 1 名主角（role_tier='protagonist'）。
   - 提供明确的性别（gender）、年龄（age，字符串格式，如'24岁' / '30岁出头'）与外貌特征（appearance，包含1~2个独特的视觉锚点，让读者一眼记住区别于他人）。
   - 必须提供 baseline_goal（初始核心动机，承接Kernel目标与stakes代价）和准确具体的 initial_abilities_or_skills。
   - 细化 speech_style（对话口癖）与 interaction_chemistry（互动化学反应）。
4. 悬念与未定项规范对齐：
   - mystery_registry 中的 truth_summary 必须给出真实答案（作者先知道），并提供 reveal_plan 与
     must_hide_until_reveal；仅 reveal_stage 为 late/climax/finale 时允许 null，但须填 decision_deadline_chapter。
   - unresolved_items 必须包含 importance，若涉及Kernel中关键机制/道具标为 "high"。
5. 严格输出合法 JSON，无 Markdown 标记。
"""


def build_bible_prompt(
    *,
    kernel: dict[str, Any] | None = None,
    user_confirmed_decisions: str = "",
    additional_user_settings: str = "",
) -> str:
    """拼装 Bible 生成用户提示词。"""
    def body(value: str) -> str:
        return (value or "").strip() or "（未提供）"

    kernel_text = (
        json.dumps(kernel, ensure_ascii=False, indent=2) if kernel else "（未提供）"
    )
    return BIBLE_USER_PROMPT.format(
        story_kernel=kernel_text,
        user_confirmed_decisions=body(user_confirmed_decisions),
        additional_user_settings=body(additional_user_settings),
    )


# ---------------------------------------------------------------------------
# 自检：确定性判定
# ---------------------------------------------------------------------------
#: 稳定特征里不该出现「此刻状态」类措辞。
_RUNTIME_STATE_MARKERS = (
    "此刻", "目前", "正在", "暂时", "刚刚", "身上有伤", "受伤中",
    "身处", "身在", "当前", "本轮", "第几轮", "已牺牲", "已死亡", "已获得",
)


def _texts(field: Any) -> list[str]:
    """把一个字段（或字段组）摊平成一串可读文本，供回声/措辞检测。"""
    if isinstance(field, str):
        return [field] if field.strip() else []
    if isinstance(field, dict):
        out: list[str] = []
        for value in field.values():
            out.extend(_texts(value))
        return out
    if isinstance(field, list):
        out = []
        for item in field:
            out.extend(_texts(item))
        return out
    return [str(field)] if field not in (None, "") else []


def bible_problems(bible: OnboardingBibleResponse, genre_primary: str = "") -> list[str]:
    """生成结果的自检清单。空列表 = 干净；非空 = 需要定向重试。"""
    problems: list[str] = []
    blob = json.dumps(bible.model_dump(), ensure_ascii=False)

    for marker in _BIBLE_ECHO_MARKERS:
        if marker in blob:
            problems.append(f"出现了模板示例值「{marker}」，必须换成这本书自己的设定")

    if "<" in blob or "占位" in blob:
        problems.append("输出里仍有未替换的占位符")

    if bible.misplaced_abilities:
        problems.append(
            f"world_rules 里有 {bible.misplaced_abilities} 条是 ability_systems 的结构"
            "（name/core_function/activation/…）。世界规则要写成『世界是怎样运作的』"
            "独立约束，例如「断电后所有电子设备不可用」；能力规则必须放进 ability_systems"
        )

    if genre_primary and genre_primary not in _LADDER_GENRES:
        for ability in bible.power_systems:
            text_blob = " ".join(
                [ability.name, ability.core_mechanic, ability.core_function]
                + [t.tier_name + " " + t.description for t in ability.tier_system]
                + ability.tiers_or_stages
                + ability.hard_rules
            )
            hits = [w for w in _CULTIVATION_WORDS if w in text_blob]
            if hits:
                problems.append(
                    f"本题材（{genre_primary}）不该出现修仙词汇：{'、'.join(hits)}"
                )
                break

    for character in bible.characters:
        for trait in character.stable_traits:
            for marker in _RUNTIME_STATE_MARKERS:
                if marker in trait:
                    problems.append(
                        f"人物稳定特征里出现了当下状态「{trait}」"
                        f"（{character.character_id}）：Bible 不该存 Runtime 状态"
                    )
                    break

    # 角色主次与具名检查
    if bible.characters:
        prots = [c for c in bible.characters if c.role_tier == "protagonist"]
        if len(prots) != 1:
            problems.append(f"必须恰好包含 1 名主角（role_tier='protagonist'），当前有 {len(prots)} 名")
        for c in bible.characters:
            if c.name.strip() in _PLACEHOLDER_NAMES:
                problems.append(f"角色（{c.character_id}）的姓名不得使用占位代称「{c.name}」，必须是贴合题材的真实中文姓名")

    # 未确认真相
    problems.extend(bible.unconfirmed_truths)

    return problems


def bible_gate_problems(
    bible: OnboardingBibleResponse,
    kernel: dict[str, Any] | None = None,
    genre_primary: str = "",
) -> list[str]:
    """自检清单 + 完整性闸门（v4.0）。

    两者分开是有意的：`bible_problems` 查"写得对不对"（模板回声、修仙词串味、
    人物主次），`check_bible` 查"该有的有没有"（力量体系的代价、谜题的答案、
    地点/势力/道具外观）。前者是局部瑕疵，后者会让下游只能现编——在末世里
    凭空长出科幻设备就是这么来的。
    """
    problems = bible_problems(bible, genre_primary)
    problems.extend(check_bible(bible, kernel))
    # 去重保序：两个校验器可能对同一处各说一句
    seen: set[str] = set()
    unique: list[str] = []
    for item in problems:
        if item not in seen:
            seen.add(item)
            unique.append(item)
    return unique


# ---------------------------------------------------------------------------
# 生成
# ---------------------------------------------------------------------------
def _looks_like_bible(item: Any) -> bool:
    return isinstance(item, dict) and any(
        key in item
        for key in ("world", "world_rules", "power_systems", "ability_systems", "mystery_registry", "key_items")
    )


def _coerce_bible_payload(payload: Any) -> dict[str, Any] | None:
    if isinstance(payload, list):
        payload = next((item for item in payload if _looks_like_bible(item)), None)
    if not isinstance(payload, dict):
        return None
    nested = payload.get("content")
    if isinstance(nested, str) and nested.strip().startswith("{"):
        try:
            inner = json.loads(nested)
        except ValueError:
            inner = None
        if _looks_like_bible(inner):
            payload = inner
    return payload


async def _commit_usage(session: AsyncSession | None) -> None:
    if session is None:
        return
    try:
        await session.commit()
    except Exception:  # noqa: BLE001
        await session.rollback()


async def proposal_from_kernel(
    session: AsyncSession | None,
    *,
    kernel: dict[str, Any],
    user_confirmed_decisions: str = "",
    additional_user_settings: str = "",
    genre_primary: str = "",
    user_id: str | None = None,
) -> dict[str, Any]:
    """按 Novel Bible v2.0 规范从已确认的 Kernel 生成 Bible；返回 `{bible, problems}`。"""
    prompt = build_bible_prompt(
        kernel=kernel or {},
        user_confirmed_decisions=user_confirmed_decisions,
        additional_user_settings=additional_user_settings,
    )
    system_message = {"role": "system", "content": BIBLE_SYSTEM_PROMPT}

    async def _ask(extra: str = "") -> GatewayResponse | None:
        try:
            return await model_gateway.chat_completion(
                node="bible",
                task_name="提炼世界设定 (Bible)",
                messages=[
                    system_message,
                    {"role": "user", "content": prompt + extra},
                ],
                session=session,
                user_id=user_id,
                prompt_template="onboarding_bible",
                prompt_version="v4",
                temperature=0.4,
                max_tokens=16384,
                response_format={"type": "json_object"},
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("bible: 模型调用失败或返回非 JSON：%s", exc)
            return None

    generic_retry = (
        "\n\n【重试】只输出一个合法的 JSON 对象（首字符为 {，末字符为 }），"
        "顶层必须包含 world, power_systems, factions, locations, key_items, characters, relationships, mystery_registry。"
        "所有字段直接输出业务纯值，严禁输出 {value, status, source} 包装层。"
    )
    max_attempts = 2
    extra = ""
    for index in range(max_attempts):
        res = await _ask(extra)
        await _commit_usage(session)
        if res is None:
            extra = generic_retry
            continue
        document = _coerce_bible_payload(res.parsed_json)
        if document is None:
            if res.provider == "fake":
                return {"bible": blank_bible(), "lifecycle_status": "draft", "source": "fallback", "problems": []}
            extra = generic_retry
            continue
        bible = normalize_bible(document)
        if not (bible.world.setting or bible.world.background):
            logger.info("bible: 第 %s 次缺世界背景设定，重试", index + 1)
            extra = generic_retry
            continue
        problems = bible_gate_problems(bible, kernel, genre_primary)
        if not problems:
            return {"bible": bible, "lifecycle_status": "draft", "source": "model", "problems": []}
        # 定向重试：把命中的缺陷回灌，比整段重抽更可能改对（Bible 一次 16k token，重抽很贵）。
        # 只补一次；仍不闭合就带着问题清单返回——作者看得见、改得动，
        # 真正的拦截放在 Genesis 入口（见 routes_projects.generate_genesis_draft）。
        if res.provider != "fake" and index + 1 < max_attempts:
            extra = (
                generic_retry
                + "\n\n【重试】上一次输出有以下问题，请逐条修正后重新输出**完整** JSON：\n- "
                + "\n- ".join(problems)
            )
            logger.info("bible: 第 %s 次输出有 %s 处缺陷，定向重试", index + 1, len(problems))
            continue
        return {"bible": bible, "lifecycle_status": "draft", "source": "model", "problems": problems}

    raise HardValidationFailed(
        "模型连续两次没有给出可用的 Bible（缺少 world.background 或 setting）。"
        "请稍后重试；这次没有写入任何数据。",
        details={"label": "Novel Bible"},
    )
