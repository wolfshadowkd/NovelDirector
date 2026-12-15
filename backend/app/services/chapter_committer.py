"""ChapterStateCommitter (终稿状态对账与跨章结算服务)。

在整章终审通过定稿后执行：
1. LLM 轻量事实核查：对比【章内预期工作态变更】与【最终定稿正文】，输出精准对账补丁（Reconciliation Patch）；
2. 代码确定性 Commit：合入正式 RuntimeState，递增 state_version 并保存不可变 Canon 快照 + 章客观摘要；
3. 代码确定性 Rollover：推进到下一章起跑线，装载下一章的局面要素（无序岔口），清理词频惩罚并继承物理衔接锚点。
"""

from __future__ import annotations

import json
import logging
from typing import Any, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import HardValidationFailed
from app.core.model_config import model_config_manager
from app.services.model_gateway import GatewayResponse, model_gateway
from app.schemas.arc_blueprint import ChapterBlueprint
from app.schemas.runtime_state import (
    ChapterReconciliationOutput,
    CharReconciliation,
    InventoryRuntimeItem,
    KnowledgeFact,
    MustHappenCheckItem,
    RuntimeStateV2,
)

logger = logging.getLogger("noveldirector.chapter_committer")

COMMITTER_SYSTEM_PROMPT = """你是商业网络小说状态机系统的终稿状态对账员（Canon State Reconciler）。

## 任务
对比【本章预期状态变更汇总】与【最终定稿正文】，以【最终定稿正文】中实际写出来的客观事实为准，输出精确的终稿状态修正补丁（Reconciliation Patch）和本章客观摘要。

## 核心原则
1. 正文事实至上：
   - 如果预期变更中计划了某状态（如获得某物品、受伤、抵达某地），但最终定稿正文（或修稿后）并未实际发生或被删改，必须在 unfulfilled_or_dropped_notes 中指明，禁止把没写进正文的事当成已发生。
   - 如果正文即兴写出了预期之外的持久化变化（如新获得/消耗了关键物品、人物受伤/死亡、移动到了新地点、知晓了新线索、新结识了具名重要配角），必须在 patch 中补充出来。
2. 严守严格事实口径：只记录正文明确发生的客观事实，严禁脑补或提前剧透未揭晓的秘密。
3. 只输出合法 JSON 对象，禁止 Markdown 围栏或解释。

## 输出 JSON Schema
{
  "confirmed_final_location_name": "string（本章结尾所有主要在场人物所处的最终场景名称）",
  "character_reconciliations": [
    {
      "character_id": "string",
      "actual_end_status": "alive | dead | missing | unknown",
      "actual_physical_condition": "string | null（如：左臂擦伤、精疲力竭、健康等）",
      "actual_emotional_state": "string"
    }
  ],
  "emergent_inventory_changes": [
    {
      "action": "gain | lose | use",
      "owner_character_id": "string",
      "item_name": "string",
      "persistence": "standard | persistent_across_resets"
    }
  ],
  "emergent_knowledge_gains": [
    {
      "character_id": "string",
      "fact_key": "string",
      "fact": "string",
      "persistence": "standard | persistent_across_resets"
    }
  ],
  "emergent_named_entities": [
    {
      "entity_type": "character | location",
      "name": "string",
      "brief_description": "string（仅记录正文中新出现且后续可能复用的重要具名角色或地点）"
    }
  ],
  "verified_fulfilled_affordance_ids": ["string（终稿正文里主角真正踩中的局面要素 affordance_id，可以为空）"],
  "unfulfilled_or_dropped_notes": ["string（预期计划过但终稿实际没落地的项，无则 []）"],
  "chapter_ending_physical_anchor": "string（40字以内，精确描述本章最后一句话结束时的物理画面与人物姿态，供下一章第1回合无缝衔接）",
  "chapter_canon_summary": "string（100~150字，客观凝练本章发生的不可逆关键事件与悬念结果，存入长期记忆库）",
  "arc_exit": {
    "met": "boolean（当前幕的退出条件是否已在本章结束时成立）",
    "evidence": "string（哪一条条件成立、正文里什么支撑；未达成填空字符串）"
  },
  "volume_graduated": "boolean（当前卷的毕业条件是否已有任意一条在本章结束时成立——毕业条件比幕退出条件严格，拿不准就 false）",
  "volume_evidence": "string（哪一条毕业条件成立、正文里什么支撑；未毕业填空字符串）"
}"""


def build_committer_prompts(
    chapter_no: int,
    chapter_title: str,
    chapter_blueprint: ChapterBlueprint,
    working_deltas_summary: list[dict[str, Any]],
    char_id_to_name_map: dict[str, str],
    final_chapter_text: str,
    arc_block: str = "",
    volume_block: str = "",
) -> tuple[str, str]:
    # 局面要素是**机会**，不是待办：对账只问"正文里真的踩中了哪几个"，
    # 一个都没踩也是合法答案（旧版 `verified_fulfilled_waypoint_ids` 是在核对
    # 路标有没有逐条兑现，那套逻辑已随 waypoints 一起删除）。
    affordances_summary = [
        {
            "affordance_id": a.affordance_id,
            "kind": a.kind,
            "label": a.label,
        }
        for a in chapter_blueprint.scene_affordances
        if a.affordance_id
    ]

    pointers = ""
    if arc_block or volume_block:
        pointers = (
            "\n\n"
            + (arc_block.strip() + "\n\n" if arc_block.strip() else "")
            + (volume_block.strip() + "\n\n" if volume_block.strip() else "")
            + "请只依据本章正文判断这两件事：正文里没写到的事一律不算达成。"
        )

    user_prompt = f"""## 本章预期目标与预期状态汇总
- 当前章节：第 {chapter_no} 章《{chapter_title}》
- 本章局面要素（正文里踩中哪些就填哪些，一个都没踩也合法）：{json.dumps(affordances_summary, ensure_ascii=False)}
- 回合期间已记录的工作态变更（Working Deltas）：{json.dumps(working_deltas_summary, ensure_ascii=False)}
- 现有实体 ID 映射：{json.dumps(char_id_to_name_map, ensure_ascii=False)}

## 本章最终定稿正文（以此为准）
<final_chapter_prose>
{final_chapter_text}
</final_chapter_prose>{pointers}

请执行终稿状态对账并输出 JSON。"""

    return COMMITTER_SYSTEM_PROMPT, user_prompt


def _parse_committer_json(raw_text: str) -> dict[str, Any] | None:
    if not raw_text:
        return None
    text = raw_text.strip()
    if "```json" in text:
        text = text.split("```json", 1)[1].split("```", 1)[0].strip()
    elif "```" in text:
        text = text.split("```", 1)[1].split("```", 1)[0].strip()
    first_b = text.find("{")
    last_b = text.rfind("}")
    if first_b != -1 and last_b != -1 and last_b > first_b:
        text = text[first_b : last_b + 1]
    try:
        return json.loads(text)
    except Exception:
        return None


#: 模型把 JSON Schema 模板里的占位符原样抄回来的产物。
_PLACEHOLDER_VALUES = {"string", "str", "string|null", "null", "none", "n/a", "unknown", "未知"}


def _is_placeholder(value: Any) -> bool:
    """判断一个字段是不是"模板占位符"而不是真实内容。

    日志证据（7aaf7703）：`confirmed_final_location_name` 写的是 `"string"`，
    `character_id` 也写 `"string"`——因为 committer 的提示词里 JSON 模板就是
    `"character_id": "string"`，模型照抄。这类脏数据不会报错，只会让下一章
    按名字找地点、按 id 找角色时全部落空。
    """
    text = str(value or "").strip()
    if not text:
        return True
    lowered = text.lower()
    if lowered in _PLACEHOLDER_VALUES:
        return True
    # `string（本章结尾所有主要在场人物所处的最终场景名称）` 会被整段抄回来
    return lowered.startswith("string") and len(lowered) <= 80


def _sanitize_reconciliation(
    recon: ChapterReconciliationOutput,
    *,
    char_id_to_name_map: dict[str, str],
    working_state: RuntimeStateV2,
) -> tuple[ChapterReconciliationOutput, list[str]]:
    """把占位符与不存在的实体清出去，返回 (清洗后结果, 问题清单)。

    宁可丢一条对账明细，也不让 `"string"` 变成正典事实——后者会在下一章
    静默失效，前者至少留在日志里。
    """
    problems: list[str] = []
    known_ids = set(char_id_to_name_map.keys())
    known_names = set(char_id_to_name_map.values())

    if _is_placeholder(recon.confirmed_final_location_name):
        fallback_loc = working_state.world_snapshot.active_location_env or "当前场景"
        problems.append(
            f"confirmed_final_location_name 是占位符 {recon.confirmed_final_location_name!r}，"
            f"改用运行时地点 {fallback_loc!r}"
        )
        recon.confirmed_final_location_name = fallback_loc

    def _unknown(cid: str) -> bool:
        return bool(known_ids) and cid not in known_ids and cid not in known_names

    kept = []
    for item in recon.character_reconciliations:
        cid = str(item.character_id or "").strip()
        if _is_placeholder(cid) or _unknown(cid):
            problems.append(f"character_reconciliations 丢弃未知/占位角色 {cid!r}")
            continue
        kept.append(item)
    recon.character_reconciliations = kept

    inventory = []
    for item in recon.emergent_inventory_changes:
        owner = str(item.owner_character_id or "").strip()
        if _is_placeholder(owner) or _unknown(owner) or _is_placeholder(item.item_name):
            problems.append(f"emergent_inventory_changes 丢弃 {owner!r}/{item.item_name!r}")
            continue
        inventory.append(item)
    recon.emergent_inventory_changes = inventory

    gains = []
    for item in recon.emergent_knowledge_gains:
        cid = str(item.character_id or "").strip()
        if _is_placeholder(cid) or _is_placeholder(item.fact):
            problems.append(f"emergent_knowledge_gains 丢弃占位条目 {cid!r}")
            continue
        gains.append(item)
    recon.emergent_knowledge_gains = gains

    recon.emergent_named_entities = [
        entity for entity in recon.emergent_named_entities if not _is_placeholder(entity.name)
    ]
    return recon, problems


def _fallback_reconciliation(
    chapter_no: int,
    chapter_blueprint: ChapterBlueprint,
    working_state: RuntimeStateV2,
    final_chapter_text: str,
) -> ChapterReconciliationOutput:
    """生成稳健的确定性兜底对账结果。"""
    c_reconcils: list[CharReconciliation] = []
    for cid, cs in working_state.world_snapshot.character_states.items():
        c_reconcils.append(
            CharReconciliation(
                character_id=cid,
                actual_end_status=cs.status if cs.status in ("alive", "dead", "missing", "unknown") else "alive",
                actual_physical_condition=cs.physical_condition or "基本平稳",
                actual_emotional_state=cs.emotional_state or "凝重戒备",
            )
        )

    fulfilled_affordances = [a.affordance_id for a in chapter_blueprint.scene_affordances if a.affordance_id]
    end_anchor = final_chapter_text[-40:].strip() if len(final_chapter_text) > 40 else "主角站在原地，深吸一口气注视着前方变化。"
    summary = f"第{chapter_no}章顺利收官。完成了核心路标推演，各方危机进一步交织，正文最后在紧张氛围中收尾。"

    return ChapterReconciliationOutput(
        confirmed_final_location_name=working_state.world_snapshot.active_location_env or "当前场景",
        character_reconciliations=c_reconcils,
        emergent_inventory_changes=[],
        emergent_knowledge_gains=[],
        emergent_named_entities=[],
        verified_fulfilled_waypoint_ids=fulfilled_affordances,
        unfulfilled_or_dropped_notes=[],
        chapter_ending_physical_anchor=end_anchor[:120],
        chapter_canon_summary=summary[:350],
    )


async def run_chapter_state_committer(
    session: AsyncSession,
    chapter_no: int,
    chapter_title: str,
    chapter_blueprint: ChapterBlueprint,
    working_state: RuntimeStateV2,
    working_deltas_summary: list[dict[str, Any]],
    char_id_to_name_map: dict[str, str],
    final_chapter_text: str,
    user_id: Optional[str] = None,
    arc_block: str = "",
    volume_block: str = "",
) -> ChapterReconciliationOutput:
    """执行 ChapterStateCommitter LLM 轻量事实核查。"""
    sys_prompt, user_prompt = build_committer_prompts(
        chapter_no=chapter_no,
        chapter_title=chapter_title,
        chapter_blueprint=chapter_blueprint,
        working_deltas_summary=working_deltas_summary,
        char_id_to_name_map=char_id_to_name_map,
        final_chapter_text=final_chapter_text,
        arc_block=arc_block,
        volume_block=volume_block,
    )

    try:
        response: GatewayResponse | None = await model_gateway.chat_completion(
            node="reviewer",
            task_name="终稿状态对账与跨章结算 (ChapterStateCommitter)",
            messages=[
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": user_prompt},
            ],
            session=session,
            user_id=user_id,
            no_think=True,
            temperature=0.2,
            max_tokens=16384,
            response_format={"type": "json_object"},
            schema_validator=ChapterReconciliationOutput,
        )
        if response and response.parsed_json:
            if isinstance(response.parsed_json, ChapterReconciliationOutput):
                recon_out = response.parsed_json
            else:
                recon_out = ChapterReconciliationOutput.model_validate(response.parsed_json)
            return _finish_reconciliation(
                recon_out,
                char_id_to_name_map=char_id_to_name_map,
                working_state=working_state,
                chapter_no=chapter_no,
                chapter_blueprint=chapter_blueprint,
                final_chapter_text=final_chapter_text,
            )

        content = response.content if response else None
        if not content:
            raise ValueError("模型返回为空")

        parsed = _parse_committer_json(content)
        if not parsed:
            raise ValueError("无法解析对账 JSON")

        recon_out = ChapterReconciliationOutput.model_validate(parsed)
        # 过滤已在白名单/已知人物中的实体，防止老角色被误判为新角色
        known_names = set(char_id_to_name_map.values()) | set(char_id_to_name_map.keys())
        recon_out.emergent_named_entities = [
            e for e in recon_out.emergent_named_entities
            if e.name.strip() not in known_names and not any(k in e.name for k in char_id_to_name_map.values() if len(k) >= 2)
        ]
        return _finish_reconciliation(
            recon_out,
            char_id_to_name_map=char_id_to_name_map,
            working_state=working_state,
            chapter_no=chapter_no,
            chapter_blueprint=chapter_blueprint,
            final_chapter_text=final_chapter_text,
        )
    except Exception as exc:
        # 真实模型失败就抛错：一份确定性兜底对账会带着"已对账"的假象写进状态，
        # 下次开章读到的就是编出来的处境。兜底只留给 fake provider 测试替身。
        if (
            model_config_manager.get_config().provider != "fake"
            and not (response is not None and getattr(response, "provider", "") == "fake")
        ):
            raise HardValidationFailed(f"终稿对账失败：{exc}，请重试") from exc
        logger.warning("ChapterStateCommitter 对账模型调用异常: %s，使用确定性兜底", exc)
        return _fallback_reconciliation(
            chapter_no=chapter_no,
            chapter_blueprint=chapter_blueprint,
            working_state=working_state,
            final_chapter_text=final_chapter_text,
        )


def commit_chapter_and_rollover(
    working_state: RuntimeStateV2,
    reconcile: ChapterReconciliationOutput,
    next_chapter_blueprint: Optional[ChapterBlueprint] = None,
    sandbox: Any = None,
) -> tuple[RuntimeStateV2, dict[str, Any], dict[str, Any] | None]:
    """
    1. 将对账修正合入正式 RuntimeState
    2. 封印当前章不可变 Canon 快照与摘要
    3. 确定性滚动初始化下一章起跑线状态
    4. 沙盒结算：线索是否被发现、时钟是否到期、触发器是否满足（有沙盒时）

    返回 `(committed, snapshot_record, sandbox_record)`。`sandbox_record` 为 None
    表示这本书没有舞台（旧章节），调用方不该去写沙盒行。
    """
    committed = working_state.model_copy(deep=True)

    # 1. 合入最终位置与角色真实状态
    if reconcile.confirmed_final_location_name:
        committed.world_snapshot.active_location_env = reconcile.confirmed_final_location_name

    for cr in reconcile.character_reconciliations:
        if cr.character_id in committed.world_snapshot.character_states:
            cs = committed.world_snapshot.character_states[cr.character_id]
            cs.status = cr.actual_end_status
            cs.physical_condition = cr.actual_physical_condition
            cs.emotional_state = cr.actual_emotional_state

    # 2. 补充正文即兴产出的道具与认知（去重后合并）
    for inv in reconcile.emergent_inventory_changes:
        if inv.action == "gain":
            existing = next(
                (
                    item
                    for item in committed.world_snapshot.inventory_states
                    if item.owner_character_id == inv.owner_character_id
                    and item.item_name == inv.item_name
                ),
                None,
            )
            if not existing:
                committed.world_snapshot.inventory_states.append(
                    InventoryRuntimeItem(
                        owner_character_id=inv.owner_character_id,
                        item_name=inv.item_name,
                        quantity_or_state="持有中",
                        persistence=inv.persistence,
                    )
                )
        elif inv.action in ("lose", "use"):
            committed.world_snapshot.inventory_states = [
                item
                for item in committed.world_snapshot.inventory_states
                if not (
                    item.owner_character_id == inv.owner_character_id
                    and item.item_name == inv.item_name
                )
            ]

    for kg in reconcile.emergent_knowledge_gains:
        if kg.character_id not in committed.world_snapshot.knowledge_states:
            from app.schemas.runtime_state import CharacterKnowledgeState

            committed.world_snapshot.knowledge_states[kg.character_id] = CharacterKnowledgeState(
                character_id=kg.character_id, facts=[]
            )
        k_entry = committed.world_snapshot.knowledge_states[kg.character_id]
        if not any(f.fact_key == kg.fact_key for f in k_entry.facts):
            k_entry.facts.append(
                KnowledgeFact(
                    fact_key=kg.fact_key,
                    fact=kg.fact,
                    persistence=kg.persistence,
                )
            )

    # 3. 核验本章岔口：对账里点了名的要素就当踩中（可以为空）
    verified_set = set(reconcile.verified_fulfilled_waypoint_ids)
    for wp in committed.narrative_tracker.current_chapter_waypoints:
        if wp.requirement_id in verified_set:
            wp.fulfilled = True

    # 3b. 对手下线：把"这一章谁被打倒 / 甩掉了"记进对账，交给压力层激活余波。
    #
    # 以前 `dead|missing` 只写进角色状态，没有任何人消费它——开局反派被干掉后，
    # 下一章的压力只能凭空刷人，读起来就是打地鼠。
    defeated_ids = {
        str(cr.character_id)
        for cr in reconcile.character_reconciliations
        if str(cr.actual_end_status) in ("dead", "missing")
    }
    committed.world_snapshot.defeated_character_ids = sorted(
        set(committed.world_snapshot.defeated_character_ids or []) | defeated_ids
    )

    # 4. 递增版本号并保存本章正式终稿快照（用于回滚与长期记忆）
    committed.state_version += 1
    chapter_snapshot_record = {
        "chapter_no": committed.chapter_no,
        "state_version": committed.state_version,
        "canon_summary": reconcile.chapter_canon_summary,
        "emergent_entities_to_sync_bible": [
            e.model_dump(mode="json") for e in reconcile.emergent_named_entities
        ],
        "snapshot_state": committed.model_dump(mode="json"),
    }

    # 5. Rollover：推进到下一章起跑线
    if next_chapter_blueprint is not None:
        committed.chapter_no = next_chapter_blueprint.chapter_no
        committed.beat_no = 0
        # 装入下一章的岔口清单（局面要素，无序）
        committed.narrative_tracker.current_chapter_waypoints = [
            MustHappenCheckItem(
                requirement_id=a.affordance_id,
                description=a.label,
                fulfilled=False,
            )
            for a in next_chapter_blueprint.scene_affordances
            if a.affordance_id
        ]
        # 清空本章词频惩罚，但继承本章末尾物理画面锚点，保证第 N+1 章开篇无缝衔接
        committed.editorial_context.last_beat_ending_state = (
            reconcile.chapter_ending_physical_anchor
        )
        committed.editorial_context.recent_phrase_frequency = {}
        committed.editorial_context.banned_repetitions_next_beat = []

    # 6. 沙盒结算：这一章实际写出了什么，就记录什么。
    #
    # 线索按本章正文命中 `discoverable_by` 判定；时钟按本章那些拖延/踩线的行动
    # 推进；触发器按结算后的真实状态求值。全部写回沙盒行，下一章接着用。
    sandbox_record: dict[str, Any] | None = None
    if sandbox is not None:
        from app.services import sandbox as sandbox_engine

        chapter_text = reconcile.chapter_canon_summary or ""
        ctx_turn = sandbox_engine.TurnContext(
            action_text=chapter_text,
            scene_location=reconcile.confirmed_final_location_name or "",
            state=committed.model_dump(mode="json"),
        )
        found = [clue.clue_id for clue in sandbox_engine.find_clues(sandbox, ctx_turn)]
        # 整章定稿是一段很长的时间：每推进一次该类行动，钟走一格。
        # 与回合级结算（每一拍走一格）区别开来，否则一章 4 拍只算一次犹豫。
        clock_events = sandbox_engine.tick_clocks_for_chapter(sandbox, ctx_turn)
        trigger_events = sandbox_engine.fire_triggers(
            sandbox, ctx_turn, turn_no=committed.chapter_no
        )
        sandbox_record = {
            "found_clues": found,
            "clock_events": clock_events,
            "trigger_events": trigger_events,
            "exit_ready": sandbox_engine.exit_condition_met(sandbox, ctx_turn),
        }

    return committed, chapter_snapshot_record, sandbox_record


def _finish_reconciliation(
    recon: ChapterReconciliationOutput,
    *,
    char_id_to_name_map: dict[str, str],
    working_state: RuntimeStateV2,
    chapter_no: int,
    chapter_blueprint: ChapterBlueprint,
    final_chapter_text: str,
) -> ChapterReconciliationOutput:
    """清洗占位符；如果角色对账被清空，说明这份结果不可用，退回确定性兜底。"""
    original_char_count = len(recon.character_reconciliations)
    recon, problems = _sanitize_reconciliation(
        recon,
        char_id_to_name_map=char_id_to_name_map,
        working_state=working_state,
    )
    if problems:
        logger.warning("ChapterStateCommitter 结果含占位/未知实体，已清洗：%s", "；".join(problems[:5]))
    if original_char_count and not recon.character_reconciliations:
        logger.warning("ChapterStateCommitter 的角色对账全被清洗")
        if model_config_manager.get_config().provider != "fake":
            raise HardValidationFailed(
                "终稿对账的角色结果全是占位/未知实体，已被清洗为空；请重试对账"
            )
        return _fallback_reconciliation(
            chapter_no=chapter_no,
            chapter_blueprint=chapter_blueprint,
            working_state=working_state,
            final_chapter_text=final_chapter_text,
        )
    return recon
