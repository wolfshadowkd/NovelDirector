"""Bible Sync 服务层：受控增量同步模块。

在 Architecture 与 Plan 确认后调用，把细纲中新引入的配角、地点、势力、道具与规则补丁录入 Bible，
并为新角色生成防 OOC 护栏供契约升级。
"""

from __future__ import annotations

import json
import logging
from typing import Any, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.contracts import (
    CharacterProfile,
    Faction,
    KeyItem,
    Location,
    MysteryEntry,
    NovelBibleV2,
    RelationshipProfile,
)
from app.schemas.bible_sync import BibleDeltaPatch
from app.schemas.contract_v2 import CharacterVoiceGuard
from app.core.errors import HardValidationFailed
from app.core.model_config import model_config_manager
from app.services.model_gateway import model_gateway

logger = logging.getLogger("noveldirector.bible_sync")

BIBLE_SYNC_SYSTEM_PROMPT = """你是商业网络小说创作系统的 Bible Expansion Synchronizer。

## 任务
对比现有的 Core Bible 与新生成的叙事架构（Architecture）及分章细纲（Plan），仅提取细纲中【新引入且需要跨场景持续追踪】的关键设定补丁（Patch），使后续的实体白名单和防 OOC 契约完备。

## 核心原则
1. 只输出增量补丁（Delta Patch），严禁重复输出 Core Bible 中已经存在的旧角色、旧地点或旧条目。
2. 严禁把一次性路人甲写入 new_characters；只收录有明确姓名或承担多场戏份、阵营交互的新角色。
3. 每个新增角色必须具备具体的中文姓名（name）、准确的 role_tier、清晰的性格及可区分的 speech_style（语言指纹）。只为承担多场戏份的关键角色填写 voice_profile，次要人物留 null。
4. 严禁把分章细纲里的具体事件进度或剧透谜底写进人物稳定属性；若细纲引入了新的未解谜题或能力限制，按对应字段归档。
5. 若某一栏位没有任何新增实体，返回空数组 []。

## 输出 JSON Schema
只输出合法 JSON 对象（首字符 `{`，尾字符 `}`，禁止 Markdown 围栏与额外解释）：
{
  "new_characters": [
    {
      "character_id": "string（全新英文语义短ID，不得与现有 ID 冲突）",
      "name": "string（具体角色姓名）",
      "role_tier": "key_partner | antagonist | supporting",
      "identity": "string",
      "personality": "string",
      "speech_style": "string",
      "voice_profile": {
        "speech_style": "string",
        "sentence_pattern": "string",
        "vocabulary": "string",
        "emotional_expression": "string",
        "dialogue_habits": ["string（≤4条具体说话习惯）"],
        "catchphrase": "string（口头禅；没有就留空，严禁写口号）",
        "voice_distinction": "string"
      },
      "stable_traits": ["string（2~4个稳定特征）"],
      "baseline_goal": "string"
    }
  ],
  "new_relationships": [
    {
      "character_ids": ["string（可引用新角色或旧角色 ID）"],
      "relationship_type": "string",
      "emotional_bond": "string",
      "interaction_chemistry": "string"
    }
  ],
  "new_factions": [
    {
      "faction_id": "string",
      "name": "string",
      "faction_type": "string",
      "doctrine": "string（核心宗旨、利益诉求或行事准则）",
      "social_status": "string",
      "influence_scope": "string | null"
    }
  ],
  "new_locations": [
    {
      "location_id": "string",
      "name": "string（具体可感的场景或地标名称，不要抽象概念词）",
      "location_type": "string",
      "strategic_value": "string（主角为何必须来这儿）"
    }
  ],
  "new_key_items": [
    {
      "item_id": "string",
      "name": "string",
      "item_type": "goldfinger_carrier | key_artifact | clue_item | resource | other",
      "description": "string",
      "linked_system_id": "string | null",
      "origin_lore": "string | null"
    }
  ],
  "power_system_refinements": [
    {
      "system_id": "string（必须引用已有 system_id）",
      "newly_clarified_rules": "string | null",
      "newly_clarified_limitations": ["string"]
    }
  ],
  "new_mysteries": [
    {
      "mystery_id": "string",
      "question": "string",
      "truth_summary": "string | null",
      "reveal_stage": "early | mid | late | climax | finale",
      "decision_deadline_chapter": "integer | null（晚期谜题必须填）",
      "reveal_plan": ["layer_01 表象", "layer_02 机制", "layer_03 代价"],
      "must_hide_until_reveal": ["string"]
    }
  ],
  "resolved_unresolved_fields": ["string（本次已被明确填补的旧 unresolved_items.field 名称）"]
}
"""

BIBLE_SYNC_USER_PROMPT = """## 现有 Core Bible（只读，严禁重复输出）
<existing_bible>
{bible_json}
</existing_bible>

## 已确认的叙事架构（Architecture）
<architecture>
{architecture_json}
</architecture>

## 已确认的分章细纲（Plan）
<plan>
{plan_json}
</plan>

请提取并输出 Bible 增量补丁 JSON。
"""


def _to_json_str(obj: Any) -> str:
    if hasattr(obj, "model_dump"):
        return json.dumps(obj.model_dump(mode="json"), ensure_ascii=False, indent=2)
    if isinstance(obj, (dict, list)):
        return json.dumps(obj, ensure_ascii=False, indent=2)
    return str(obj or "")


def build_bible_sync_prompt(bible: Any, architecture: Any, plan: Any) -> str:
    return BIBLE_SYNC_USER_PROMPT.format(
        bible_json=_to_json_str(bible),
        architecture_json=_to_json_str(architecture),
        plan_json=_to_json_str(plan),
    )


async def generate_bible_sync_patch(
    session: Optional[AsyncSession],
    user_id: Optional[str],
    bible: Any,
    architecture: Any,
    plan: Any,
) -> BibleDeltaPatch:
    """调用 LLM 对比细纲与 Bible，生成增量同步补丁。"""
    fallback = BibleDeltaPatch()

    # 性能优化：快速检查是否有新增角色或实体，若均已存在则跳过 LLM 调用省下 ~8 秒
    try:
        bible_dict = bible if isinstance(bible, dict) else (bible.model_dump() if hasattr(bible, "model_dump") else {})
        existing_cids = {c.get("character_id") or c.get("id") for c in (bible_dict.get("characters") or []) if isinstance(c, dict)}
        
        plan_dict = plan if isinstance(plan, dict) else (plan.model_dump() if hasattr(plan, "model_dump") else {})
        arch_dict = architecture if isinstance(architecture, dict) else (architecture.model_dump() if hasattr(architecture, "model_dump") else {})
        
        plan_cids = set()
        for ch in plan_dict.get("chapters", []) or []:
            if isinstance(ch, dict):
                for cid in ch.get("involved_character_ids", []) or []:
                    if cid:
                        plan_cids.add(cid)
        arch_cids = {
            c.get("character_id")
            for c in arch_dict.get("character_arcs", [])
            if isinstance(c, dict) and c.get("character_id")
        }
        all_target_cids = (plan_cids | arch_cids) - {"", None}
        if all_target_cids and all_target_cids.issubset(existing_cids):
            logger.info("Bible Sync: Plan 与 Architecture 涉及角色全部已在 Core Bible 登记，跳过 LLM 调用")
            return fallback
    except Exception as exc:
        logger.debug("Bible Sync 预检未命中或解析跳过: %s", exc)

    user_content = build_bible_sync_prompt(bible, architecture, plan)

    try:
        response = await model_gateway.chat_completion(
            node="bible",
            messages=[
                {"role": "system", "content": BIBLE_SYNC_SYSTEM_PROMPT},
                {"role": "user", "content": user_content},
            ],
            session=session,
            user_id=user_id,
            prompt_template="bible_expansion_sync",
            prompt_version="v1",
            temperature=0.2,
            max_tokens=16384,
            no_think=True,
            response_format={"type": "json_object"},
            schema_validator=BibleDeltaPatch,
            # 真实模型失败就抛错；空补丁只留给 fake provider 测试替身。
            fallback_fn=(
                (lambda: fallback.model_dump(mode="json"))
                if model_config_manager.get_config().provider == "fake"
                else None
            ),
        )
        if response and response.parsed_json:
            if isinstance(response.parsed_json, BibleDeltaPatch):
                return response.parsed_json
            return BibleDeltaPatch.model_validate(response.parsed_json)
        if model_config_manager.get_config().provider != "fake":
            raise HardValidationFailed("小说圣经同步没有返回可解析的补丁，请重试")
        return fallback
    except Exception as e:
        if model_config_manager.get_config().provider != "fake":
            raise HardValidationFailed(f"小说圣经同步失败：{e}，请重试") from e
        logger.warning("Failed to generate bible sync patch via LLM: %s. Returning empty patch.", e)
        return fallback


def apply_bible_patch(
    bible: Any,
    patch: BibleDeltaPatch,
) -> tuple[NovelBibleV2, list[CharacterVoiceGuard]]:
    """将增量补丁合并到现有 Bible 中，并返回 (更新后的Bible, 新增角色防OOC护栏清单)。"""
    # 确保转成 NovelBibleV2 模型
    if isinstance(bible, NovelBibleV2):
        bible_model = bible.model_copy(deep=True)
    elif isinstance(bible, dict):
        bible_model = NovelBibleV2.model_validate(bible)
    else:
        raise ValueError("Invalid bible format, expected NovelBibleV2 or dict")

    existing_char_ids = {c.character_id for c in bible_model.characters}
    new_char_guards: list[CharacterVoiceGuard] = []

    # 1. 合并新角色
    for nc in patch.new_characters:
        if nc.character_id in existing_char_ids:
            continue
        bible_model.characters.append(
            CharacterProfile(
                character_id=nc.character_id,
                name=nc.name,
                role_tier=nc.role_tier,
                gender=nc.gender or "",
                age=nc.age or "",
                appearance=nc.appearance or "",
                identity=nc.identity,
                personality=nc.personality,
                speech_style=nc.speech_style,
                voice_profile=nc.voice_profile,
                stable_traits=nc.stable_traits,
                baseline_goal=nc.baseline_goal,
            )
        )
        existing_char_ids.add(nc.character_id)
        # 为新角色生成防 OOC 护栏
        new_char_guards.append(
            CharacterVoiceGuard(
                character_id=nc.character_id,
                character_name=nc.name,
                must_reflect=[f"体现性格：{nc.personality}", f"说话口吻：{nc.speech_style}"],
                forbidden_ooc=[f"禁止出现与 {nc.personality} 严重脱节的违和言行"],
            )
        )

    # 2. 合并新关系
    for nr in patch.new_relationships:
        bible_model.relationships.append(
            RelationshipProfile(
                character_ids=nr.character_ids,
                relationship_type=nr.relationship_type,
                emotional_bond=nr.emotional_bond,
                interaction_chemistry=nr.interaction_chemistry,
            )
        )

    # 3. 合并新势力
    existing_faction_ids = {f.faction_id for f in bible_model.factions}
    for nf in patch.new_factions:
        if nf.faction_id in existing_faction_ids:
            continue
        bible_model.factions.append(
            Faction(
                faction_id=nf.faction_id,
                name=nf.name,
                faction_type=nf.faction_type,
                doctrine=nf.doctrine,
                social_status=nf.social_status,
                influence_scope=nf.influence_scope,
            )
        )
        existing_faction_ids.add(nf.faction_id)

    # 4. 合并新地点
    existing_loc_ids = {l.location_id for l in bible_model.locations}
    for nl in patch.new_locations:
        if nl.location_id in existing_loc_ids:
            continue
        bible_model.locations.append(
            Location(
                location_id=nl.location_id,
                name=nl.name,
                location_type=nl.location_type,
                strategic_value=nl.strategic_value,
            )
        )
        existing_loc_ids.add(nl.location_id)

    # 5. 合并新关键道具
    existing_item_ids = {i.item_id for i in bible_model.key_items}
    for ni in patch.new_key_items:
        if ni.item_id in existing_item_ids:
            continue
        bible_model.key_items.append(
            KeyItem(
                item_id=ni.item_id,
                name=ni.name,
                item_type=ni.item_type,
                physical_appearance=ni.description,
                linked_system_id=ni.linked_system_id,
                origin_lore=ni.origin_lore,
            )
        )
        existing_item_ids.add(ni.item_id)

    # 6. 精炼能力体系
    if patch.power_system_refinements:
        sys_map = {ps.system_id: ps for ps in bible_model.power_systems}
        for ref in patch.power_system_refinements:
            target_sys = sys_map.get(ref.system_id)
            if target_sys:
                if ref.newly_clarified_rules:
                    if hasattr(target_sys, "hard_rules") and isinstance(target_sys.hard_rules, list):
                        target_sys.hard_rules.append(ref.newly_clarified_rules)
                    elif hasattr(target_sys, "core_mechanic"):
                        target_sys.core_mechanic = f"{target_sys.core_mechanic}; {ref.newly_clarified_rules}".strip("; ")
                if ref.newly_clarified_limitations:
                    for lim in ref.newly_clarified_limitations:
                        if lim not in target_sys.limitations_and_costs:
                            target_sys.limitations_and_costs.append(lim)

    # 7. 合并新谜题
    existing_mystery_ids = {m.mystery_id for m in bible_model.mystery_registry}
    for nm in patch.new_mysteries:
        if nm.mystery_id in existing_mystery_ids:
            continue
        bible_model.mystery_registry.append(
            MysteryEntry(
                mystery_id=nm.mystery_id,
                question=nm.question,
                truth_summary=nm.truth_summary,
                reveal_stage=nm.reveal_stage,
                must_hide_until_reveal=nm.must_hide_until_reveal,
                decision_deadline_chapter=nm.decision_deadline_chapter,
                reveal_plan=list(nm.reveal_plan),
            )
        )
        existing_mystery_ids.add(nm.mystery_id)

    # 8. 清理已解决的 unresolved_items
    if patch.resolved_unresolved_fields:
        resolved_set = set(patch.resolved_unresolved_fields)
        bible_model.unresolved_items = [
            u for u in bible_model.unresolved_items if u.field not in resolved_set
        ]

    return bible_model, new_char_guards
