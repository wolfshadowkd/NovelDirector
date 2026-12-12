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
    ROLE_TIER_VALUES,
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
    VoiceProfile,
    PureValueStr,
    RelationshipProfile,
    UnresolvedItem,
    WorldRule,
    WorldSetting,
)
from app.schemas.roles import MINOR_ROLE_TIERS
from app.services.quality.bible_gate import check_bible

logger = logging.getLogger("noveldirector.bible")

BIBLE_VERSION = "2.0"

#: status 的四种取值（向后兼容保留）。
STATUSES = ("confirmed", "proposed", "unknown", "deferred")
SOURCES = ("user_input", "ai_inferred", "derived")

#: 「普通关联人物」的档位：让世界有生活质感的那几个。
#: `other` 是兜底档位（模型自己也没想清楚算什么），不计入。
_WORLD_TEXTURE_TIERS: frozenset[str] = MINOR_ROLE_TIERS - {"other"}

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

#: 口号式口头禅的识别标记。真正的口头禅是"哎哟喂""得嘞""要命了"这类日常习惯，
#: 不是"规则必须执行""我绝不放弃"——后者会让人物退化成念台词的机器。
_SLOGAN_MARKERS = (
    "必须", "绝不", "永不", "一定要", "一定会", "誓死", "不容", "必将", "终将",
)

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
            "本题材自带力量阶梯：给 4-6 个由低到高的层级，层级名称必须用本书世界"
            "自己的术语，不用别处的通用叫法；每级必须写清「能做什么、不能做什么」，"
            "最高层要留下明确的能力天花板。"
        )
    return (
        "本题材**没有修炼等级**，严禁把其他题材的层级体系搬进来（不得编造阶位、"
        "段位或等级阶梯）。power_systems[].name 写这本书真正的「力量来源/能力规则」"
        "名称（用本书自己的设定词命名），core_mechanic 写清运转机制、代价与硬上限；"
        "禁止出现本书世界观之外的层级术语。"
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


def _stage_of(item: Any) -> str:
    """生命周期阶段（v3 `stage`）在旧形状里的读入口。

    旧形状原本没有这个键，`normalize_bible` 一投影就把 inactive 全洗成 active，
    于是调度写回 /**下游** 都以为后备实体已经登台。缺省按 active：旧数据与既有
    写入路径都没写过它，它们本来就是已登台的正史。
    """
    if not isinstance(item, dict):
        return "active"
    return "inactive" if str(item.get("stage") or "active").strip().lower() == "inactive" else "active"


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
    # 四个字段各写一件事；只有老数据确实只给了一段时，才让另一段跟着它。
    background_val = _extract_str(
        world_raw.get("background")
        or world_raw.get("setting")
        or world_raw.get("world_state_premise")
    )
    setting_val = _extract_str(
        world_raw.get("setting")
        or world_raw.get("background")
        or world_raw.get("world_state_premise")
    )
    core_premise_val = _extract_str(world_raw.get("core_premise")) or background_val
    summary_val = _extract_str(world_raw.get("summary")) or None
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
        stage=_stage_of(world_raw),
        setting=setting_val,
        background=background_val,
        core_premise=core_premise_val,
        summary=summary_val,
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
                        # v3 的原始字段。只留 `description` 的话，整份重建会把
                        # 「晋级要求」和「该层能力」压成一段摘要，界面上刚加的两行
                        # 就会在下次重生成时一起变空。
                        requirements=[
                            _text(x) for x in _items(t.get("requirements")) if _text(x)
                        ],
                        capabilities=[
                            _text(x) for x in _items(t.get("capabilities")) if _text(x)
                        ],
                        cost_or_limits=_extract_nullable_str(t.get("cost_or_limits")),
                    )
                )
            elif _text(t):
                tiers_list.append(PowerTier(tier_name=_text(t), description=_text(t)))

        stages = [_extract_str(s) for s in _items(item.get("tiers_or_stages")) if _extract_str(s)]
        # hard_rules（绝对做不到）与 limitations_and_costs（用了要付什么）是两件事。
        # 旧实现让它们互相镜像，闸门「必须写代价」因此永远能靠边界蒙混过关。
        hard_rules = [
            _extract_str(r)
            for r in _items(item.get("hard_rules"))
            if _extract_str(r)
        ]
        costs = [
            _extract_str(r)
            for r in (
                _items(item.get("limitations_and_costs"))
                or _items(item.get("limitations"))
                or _items(item.get("costs"))
            )
            if _extract_str(r)
        ]
        benefits = [
            _extract_str(r)
            for r in (
                _items(item.get("benefits_or_uses"))
                or _items(item.get("benefits"))
                or _items(item.get("uses"))
            )
            if _extract_str(r)
        ]
        activation = _extract_nullable_str(item.get("activation") or item.get("activation_and_rules"))

        power_systems.append(
            PowerSystem(
                stage=_stage_of(item),
                system_id=p_id,
                name=p_name,
                category=p_cat,  # type: ignore[arg-type]
                core_mechanic=p_mech,
                benefits_or_uses=benefits,
                tier_system=tiers_list,
                tiers_or_stages=stages,
                hard_rules=hard_rules,
                activation_and_rules=activation,
                limitations_and_costs=costs,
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
                stage=_stage_of(item),
                faction_id=f_id,
                name=f_name,
                nature=f_nature,
                doctrine=f_doc,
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
                stage=_stage_of(item),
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
        i_abn = _extract_str(item.get("abnormal_detail"))
        i_prop = _extract_str(item.get("inherent_properties") or item.get("description"))
        i_link = _extract_nullable_str(item.get("linked_system_id"))
        i_lore = _extract_nullable_str(item.get("origin_lore"))
        key_items.append(
            KeyItem(
                stage=_stage_of(item),
                item_id=i_id,
                name=i_name,
                item_type=i_type,  # type: ignore[arg-type]
                physical_appearance=i_app,
                abnormal_detail=i_abn,
                inherent_properties=i_prop,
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
        if c_role not in ROLE_TIER_VALUES:
            c_role = "protagonist" if idx == 1 else "supporting"
        c_ident = _extract_str(item.get("public_identity") or item.get("identity"))
        c_pers = _extract_str(item.get("personality") or item.get("core_desire"))
        c_speech = _extract_str(item.get("speech_style"))
        c_voice_raw = item.get("voice_profile")
        c_voice = None
        if isinstance(c_voice_raw, dict):
            c_voice = VoiceProfile(
                speech_style=_extract_str(c_voice_raw.get("speech_style")),
                sentence_pattern=_extract_str(c_voice_raw.get("sentence_pattern")),
                vocabulary=_extract_str(c_voice_raw.get("vocabulary")),
                emotional_expression=_extract_str(c_voice_raw.get("emotional_expression")),
                dialogue_habits=[
                    _extract_str(h)
                    for h in _items(c_voice_raw.get("dialogue_habits"))
                    if _extract_str(h)
                ],
                catchphrase=_extract_str(c_voice_raw.get("catchphrase")),
                voice_distinction=_extract_str(c_voice_raw.get("voice_distinction")),
            )
            if not c_voice.speech_style and c_speech:
                c_voice.speech_style = c_speech
            if not c_speech:
                c_speech = c_voice.speech_style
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
                stage=_stage_of(item),
                character_id=c_id,
                name=c_name,
                role_tier=c_role,  # type: ignore[arg-type]
                gender=c_gender,
                age=c_age,
                appearance=c_app,
                public_identity=c_ident,
                personality=c_pers,
                speech_style=c_speech,
                voice_profile=c_voice,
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
                stage=_stage_of(item),
                relationship_id=r_id,
                character_ids=cids[:2],
                party_a_id=pa,
                party_b_id=pb,
                relation_label=r_lbl,
                emotional_foundation=r_bond,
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
                stage=_stage_of(item),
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
                # `decision_id` / `impact` / `related_entity_ids` 是 v3 正本字段：
                # 不带上就会被重新编号成 `dec_01`，「这条未决卡住什么」也一起丢。
                decision_id=_extract_str(item.get("decision_id")),
                domain=u_dom,  # type: ignore[arg-type]
                item=u_fld,
                field=u_fld,
                importance=u_imp,  # type: ignore[arg-type]
                reason=u_rsn,
                impact=_extract_str(item.get("impact")),
                related_entity_ids=[
                    _extract_str(x) for x in _items(item.get("related_entity_ids"))
                    if _extract_str(x)
                ],
            )
        )

    bible = NovelBibleV2(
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
    _carry_v3_fields(bible, raw)
    return bible


#: v3 独有字段：旧形状原本没有落脚点，`normalize_bible` 会按字段逐个重建模型，
#: 于是它们在归一化时被静默丢掉。投影（`to_legacy_dict`）已经把值放回旧形状，
#: 这里负责在归一化后贴回去——否则作者在界面上永远看不到骨架/扩写产出的
#: core_contrast、sensory_detail、reveal_plan 这些真正值钱的字段。
_V3_CARRY: dict[str, tuple[str, tuple[str, ...]]] = {
    "characters": ("character_id", ("core_contrast", "narrative_value", "background")),
    "locations": (
        "location_id",
        (
            "sensory_detail", "stable_features", "access_conditions",
            "connected_location_ids", "related_rule_ids",
        ),
    ),
    "factions": (
        "faction_id",
        ("purpose", "narrative_value", "base_location_id", "structure", "methods", "limitations"),
    ),
    "key_items": (
        "item_id",
        ("narrative_value", "origin", "usage_conditions", "limitations", "related_rule_ids"),
    ),
    "power_systems": ("system_id", ("progression_description", "related_rule_ids")),
}

#: 旧形状数组键 -> 模型上的属性名。
_CARRY_ATTR = {
    "characters": "characters",
    "locations": "locations",
    "factions": "factions",
    "key_items": "key_items",
    "power_systems": "power_systems",
}

_WORLD_CARRY = (
    "name", "world_type", "core_premise", "era", "environment", "civilization",
    "spatial_structure",
)
_RULE_CARRY = ("domain", "conditions", "effects", "exceptions", "related_rule_ids")


def _is_blank(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (list, tuple, dict)):
        return not value
    return False


def _carry_v3_fields(bible: NovelBibleV2, raw: dict[str, Any]) -> None:
    """把 v3 独有字段从原始字典贴回归一化后的模型。

    按业务 ID 对齐而不是按下标：`normalize_bible` 会跳过不合法条目，
    下标一旦错位就会把 A 的声线贴到 B 身上。
    """
    world_raw = raw.get("world") if isinstance(raw.get("world"), dict) else {}
    for field in _WORLD_CARRY:
        value = world_raw.get(field)
        if not _is_blank(value):
            setattr(bible.world, field, value)

    raw_rules = _items(world_raw.get("world_rules")) or _items(raw.get("world_rules"))
    rule_by_id = {
        str(item.get("rule_id") or ""): item for item in raw_rules if isinstance(item, dict)
    }
    for rule in bible.world.world_rules:
        source = rule_by_id.get(rule.rule_id)
        if not source:
            continue
        for field in _RULE_CARRY:
            value = source.get(field)
            if not _is_blank(value):
                setattr(rule, field, value)

    for key, (id_field, fields) in _V3_CARRY.items():
        entries = [e for e in (raw.get(key) or []) if isinstance(e, dict)]
        if not entries:
            continue
        by_id = {str(e.get(id_field) or ""): e for e in entries}
        for entity in getattr(bible, _CARRY_ATTR[key]):
            source = by_id.get(str(getattr(entity, id_field, "") or ""))
            if not source:
                continue
            for field in fields:
                value = source.get(field)
                if not _is_blank(value):
                    setattr(entity, field, value)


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
# 自检：确定性判定
# ---------------------------------------------------------------------------
#: 稳定特征里不该出现「此刻状态」类措辞。
_RUNTIME_STATE_MARKERS = (
    "此刻", "目前", "正在", "暂时", "刚刚", "身上有伤", "受伤中",
    "身处", "身在", "当前", "本轮", "第几轮", "已牺牲", "已死亡", "已获得",
)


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
            "（name/core_mechanic/activation/…）。世界规则要写成『世界是怎样运作的』"
            "独立约束，例如「某个条件一旦成立，后果就按固定方式发生」；能力规则必须放进 power_systems"
        )

    if genre_primary and genre_primary not in _LADDER_GENRES:
        for ability in bible.power_systems:
            text_blob = " ".join(
                [ability.name, ability.core_mechanic]
                + [t.tier_name + " " + t.description for t in ability.tier_system]
                + ability.tiers_or_stages
                + ability.hard_rules
            )
            hits = [w for w in _CULTIVATION_WORDS if w in text_blob]
            if hits:
                problems.append(
                    f"本题材（{genre_primary}）出现了不属于它的层级术语：{'、'.join(hits)}"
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
        # 开篇可演性：没有对手就没有戏，没有普通人就没有世界。
        if not any(c.role_tier == "antagonist" for c in bible.characters):
            problems.append(
                "缺少具名的前期对手（role_tier='antagonist'）：Core Bible 必须包含至少 1 名"
                "在开篇卷即可出场的对手，其 baseline_goal 要与主角形成直接利益冲突，"
                "否则后期无人可演"
            )
        if not any(c.role_tier in _WORLD_TEXTURE_TIERS for c in bible.characters):
            problems.append(
                "缺少本土普通关联人物（role_tier='supporting' / 'recurring_guest' / 'minor'）："
                "Core Bible 必须包含至少 1 名可互动的普通人或群体代表，让世界有生活质感"
            )
        for c in bible.characters:
            catchphrase = (c.voice_profile.catchphrase if c.voice_profile else "") or ""
            if catchphrase and any(m in catchphrase for m in _SLOGAN_MARKERS):
                problems.append(
                    f"角色「{c.name}」的口头禅「{catchphrase}」像口号，不像日常会脱口而出的"
                    "说话习惯；没有自然口头禅就留空字符串"
                )

    # 未确认真相
    problems.extend(bible.unconfirmed_truths)

    return problems


def bible_gate_problems(
    bible: OnboardingBibleResponse,
    kernel: dict[str, Any] | None = None,
    genre_primary: str = "",
    *,
    blueprint_only: bool = False,
) -> list[str]:
    """自检清单 + 完整性闸门（v4.0）。

    两者分开是有意的：`bible_problems` 查"写得对不对"（模板回声、修仙词串味、
    人物主次），`check_bible` 查"该有的有没有"（力量体系的代价、谜题的答案、
    地点/势力/道具外观）。前者是局部瑕疵，后者会让下游只能现编——在末世里
    凭空长出科幻设备就是这么来的。
    """
    from app.services.quality import check_bible_blueprint_report

    problems = bible_problems(bible, genre_primary)
    if blueprint_only:
        problems.extend(check_bible_blueprint_report(bible, kernel).all())
    else:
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
async def proposal_from_kernel(
    session: AsyncSession | None,
    *,
    kernel: dict[str, Any],
    user_confirmed_decisions: str = "",
    additional_user_settings: str = "",
    genre_primary: str = "",
    project_id: str | None = None,
    user_id: str | None = None,
    blueprint_only: bool = False,
) -> dict[str, Any]:
    """从已确认的 Kernel 生成 Bible（v3：支持仅生成骨架 blueprint_only，或两阶段完整生成）。

    返回 `{bible, lifecycle_status, source, problems, module_status}`；`bible` 是
    聚合投影出来的 `NovelBibleV2` 模型。`module_status` 让前端知道哪一路没扩写
    成功——没有它，作者只能看到「某几个字段是空的」，不知道该重试哪一波。
    """
    if session is None or not project_id:
        raise HardValidationFailed(
            "Bible 生成需要项目上下文（project_id）。这次没有写入任何数据。",
            details={"label": "Novel Bible"},
        )

    from app.services.bible_pipeline import build_context, generate_bible

    supplement = "\n".join(
        part.strip()
        for part in (user_confirmed_decisions, additional_user_settings)
        if part and part.strip()
    )
    ctx = await build_context(
        session,
        project_id,
        kernel=kernel or {},
        genre_primary=genre_primary,
        user_supplement=supplement,
    )
    aggregate, pipeline_problems = await generate_bible(
        session, project_id, ctx, user_id=user_id, blueprint_only=blueprint_only
    )
    document = normalize_bible(aggregate.to_legacy_dict())
    problems = [
        *pipeline_problems,
        *bible_gate_problems(
            document, kernel or {}, genre_primary, blueprint_only=blueprint_only
        ),
    ]
    return {
        "bible": document,
        "lifecycle_status": aggregate.lifecycle_status,
        "source": "model",
        "problems": problems,
        "module_status": dict(aggregate.module_status),
        "spec_version": aggregate.spec_version,
        "aggregate": aggregate,
    }
