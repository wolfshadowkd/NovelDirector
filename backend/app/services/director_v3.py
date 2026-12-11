"""Director v3.0: 回合级场景导演台服务。

核心原则：
1. 全水合白名单：真实中文名 + 角色 ID + 性格指纹，严禁“主角=好友”错位。
2. 注入真实已知 fact_key 列表，杜绝 blind guess 幻觉。
3. 强类型 StateDeltas 替换脆弱的 to_value 万能字典。
4. 内置叙事引力（Gravity Clock）：感知当前回合与剩余路标，最终回合强制收束至 exit_hook。
"""

from __future__ import annotations

import logging
import re
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import HardValidationFailed

from app.schemas.arc_blueprint import ChapterBlueprint
from app.schemas.chapter_strategy import ConvergenceState
from app.schemas.contract_v2 import StoryContractV2
from app.schemas.execution_v3 import (
    CharacterUpdateV3,
    DirectorOptionV3,
    DirectorOptionsOutputV3,
    DirectorScoresV3,
    DramaticIntentV3,
    InventoryOpV3,
    KnowledgeGainV3,
    RelationshipUpdateV3,
    StateDeltasV3,
    ThreadProgressUpdateV3,
)
from app.schemas.runtime_state import RuntimeStateV2
from app.schemas.pressure import ChapterPressure, PressureCanon
from app.services.model_gateway import GatewayResponse, model_gateway
from app.services.story_pressure import build_l2_block, next_available, validate_matrix
from app.services.chapter_strategy import validate_convergence, validate_option_divergence
from app.services.prompt_format import render_inline
from app.services.relationship_views import resolve_relationship_parties

logger = logging.getLogger("noveldirector.director_v3")

DIRECTOR_SYSTEM_PROMPT = """你是商业网文共创系统的场景导演节点（Scene Director）。

## 任务
根据当前 RuntimeState、本章路标蓝图（Chapter Blueprint）及契约红线，为【当前回合（Turn）】构思恰好 3 个在行动路线、戏剧策略或基调呈现上截然不同的推进方案。

## 核心原则
1. 舞台边界优先于任何目标：
   - 给出【舞台】段时，3 个方案都必须发生在当前舞台的边界之内：主角没有离开这一关，
     也不能在边界之外的场景里解决问题。边界是物理或规则上的约束，不是剧情安排。
   - 没有路标清单，也不需要完成任何指定事件。你只需要回答：**在现在这个局里，
     主角有哪几条真正不同的路可走，各自要付什么代价。**
   - 【真实的岔路口】：3 个方案指向不同的局势元素（不同对手 / 不同线索 / 不同代价 /
     不同出口），不能是同一条路换三种说法。作者选了哪条，故事就往哪边走，
     另一条就真的没发生。
   - 【路标是可走的岔口，不是必答题】：若给出了路标清单，它们只说明「这一章哪几处
     可以撞上麻烦」。三个方案既可以各自触发不同路标，也可以一个都不碰——
     只要路走对了、代价写实了，不必为了「完成某个路标」硬把主角拉过去。
2. 严守契约与时间线红线：
   - 未解锁的 timeline_guards 除非本方案显式通过 unlocks_guard_ids 触发，否则严禁提前使用其结果。
   - 严禁泄露 secrecy_guards 中的禁透谜底。
   - 必须落实 style_and_tone_guard（如喜剧反差、悬疑压迫等），拒绝千篇一律的套路。
3. 严禁重复与抄袭：绝对不能重复【本章节已发生事件】或【上一批未采纳选项】的套路。
4. 三个方案必须真实分化（同题异构，严禁雷同）：
   - 【策略互斥】：3 个方案的 strategy_type 必须各不相同！严禁出现两个方案使用相同的 strategy_type（例如：方案A用 advance_main 稳健推进，方案B用 conflict_escalation 或 reversal 突发剧变/反转，方案C用 humor_relief 或 foreshadow 黑色幽默破局/伏笔深挖）。
   - 【动作与内容严禁复制】：3 个方案的 turn_beat_outline、risk_or_cost、dramatic_intent 必须完全独立构思！严禁在不同方案之间复制相同或近似的句子与动作描写，严禁仅修改标题而沿用相同细纲正文！违者判定为严重生成失败。
   - 【并列可行】：严禁把 3 个选项拆解为时间上的串行步骤 1、步骤 2、步骤 3！它们是【并列的 3 条可行路径】，供作者挑选其一执行！
   - 【三种意图方向】：给出【意图方向】段时，3 个方案按其中的方向构思——
     激进破局（踩规则红线换高收益，更快推进时钟）、迂回试探（调查环境异常或试探
     边缘 NPC，拿到线索但可能错过逃生窗口）、妥协 / 另类脑洞（顺从规则或用荒诞方式
     转移矛盾，保命但有被规则进一步绑定的风险）。三种方向都要有，不要三案都走激进。
5. 实体引用精确：所有 character_id、thread_id、foreshadow_id、waypoint_id 必须严格取自【实体白名单】，严禁自造 ID。
5.1 叙事引力（若提示词给了【叙事引力】段）：所有方案都必须服务于本单元的 arc_goal 与 central_tension。不得引入与核心张力无关的新主线、新势力或新谜题；不得在到达单元收束前提前兑现 exit_state_shift。局部的爽感优先让位于单元方向的一致性。
6. 从矩阵取组合，而不是凭空构思（v4.0 硬约束）：
   - 若提示词里给了【本回合的牌】，三个方案必须各自从 actor（谁在拦）/ method（怎么拦）/ cost（让主角付什么）三个维度各取一项。
   - 三个方案在 actor / method / cost 上至少有两项不同。只换标题、只换形容词，判为同构选项，直接打回。
   - **代价必须引用 id，不是改写文案**：`cost_paid.cost_id` 要填【本回合的牌】里 cost 列表**冒号前面那个 id**（如 `cost_01`）。引擎按 id 判"是不是付了不同的代价"，只把 id 抄进 `cost_paid.cost` 文字里、`cost_id` 留空，三个方案在引擎眼里就是同一个代价，直接判同构打回。只有提示词里**根本没有** cost 列表时才允许留空。
   - **牌不够时换维度，别硬凑 id**：牌面给的 id 尽量各不相同；但**牌数少于 3 张时不可能各用一张**——此时用同一张牌的两个方案，必须让「推进的锚点」或「状态增量」不同（谁失去什么、哪条线往前走、多知道了哪件事）。反复改 id 只会再撞一次。
   - 必须填 opposition / cost_paid / divergence 三个字段；divergence.three_turns_later 三案必须互不相同。
   - 严禁使用【已打过的牌】里的组合。
7. 思考与推演收敛硬约束（Thinking Discipline）：
   - 聚焦 3 个方案的策略差异：深度推演当前回合的核心戏剧冲突与 3 种差异化走位，严禁脑内复述全量上下文或上轮细纲。
   - 内部思考控制在 1000~2000 字以内：快速敲定 3 条方案的策略差异、代价权衡与因果逻辑即可。
   - 严禁在思考过程中提前起草完整 JSON 草稿或伪代码；想清方案架构后立刻结束思考，直接输出最终合法 JSON。

## 输出 JSON Schema
只输出合法 JSON 对象（首字符 `{`，尾字符 `}`，禁止 Markdown 围栏与额外解释）：
{
  "options": [
    {
      "option_id": "A | B | C",
      "strategy_type": "advance_main | humor_relief | conflict_escalation | reversal | foreshadow | character_arc",
      "title": "string（8~16字，明确指出本场戏怎么演）",
      "scene_location": "string（本回合发生的具体场景名称）",
      "turn_beat_outline": ["string（3~4句按顺序展开的本回合场景动作/交锋简述，支撑600~1000字完整戏份）"],
      "risk_or_cost": "string（选择该方案将带来的代价、隐患或关系张力）",
      "opposition": {
        "actor": "string（谁在拦：对手名或环境压力源，取自【本回合的牌】）",
        "method": "string（怎么拦：正面拦截/提前设伏/断退路/制造假象/延迟兑现/针对同伴）",
        "target": "string（它这一拍要拿到什么）"
      },
      "cost_paid": {
        "cost_id": "string（填【本回合的牌】cost 列表冒号前的 id，如 cost_01；三案必须各不相同；提示词里没有 cost 列表时才留空）",
        "cost": "string（让主角付出什么，具体到可以拍出来）",
        "irreversible": "boolean"
      },
      "divergence": {
        "fulfills": ["string（本方案达成的 waypoint_id，可以与其他方案不同）"],
        "immediate_cost": "string（当场付出的代价）",
        "new_pressure": "string（引入的新压力/新敌人）",
        "three_turns_later": "string（选它，3 回合后世界有什么不同；三案必须互不相同）"
      },
      "dramatic_intent": {
        "dramatic_goal": "string（本场核心戏剧冲突）",
        "emotional_shift": "string（情绪曲线，如：插科打诨->突生变故->惊险反转）",
        "information_gap": "string（本场人物之间的认知差）",
        "dialogue_subtext": "string（人物台词潜台词与互动化学反应）"
      },
      "state_deltas": {
        "character_updates": [
          {
            "character_id": "string",
            "status": "alive | dead | missing | unknown | null（不变则 null）",
            "emotional_state": "string | null",
            "location_name": "string | null",
            "stat_changes": {}
          }
        ],
        "relationship_updates": [
          {
            "character_ids": ["string", "string"],
            "affinity_delta": "integer（-30~30）",
            "trust_delta": "integer（-30~30）",
            "new_dynamic": "string | null"
          }
        ],
        "inventory_ops": [
          {
            "action": "gain | lose | use | transfer",
            "owner_character_id": "string",
            "item_name": "string",
            "persistence": "standard | persistent_across_resets"
          }
        ],
        "knowledge_gains": [
          {
            "character_id": "string",
            "fact_key": "string（英文短标识）",
            "fact": "string（本回合新获悉的事实）",
            "persistence": "standard | persistent_across_resets"
          }
        ],
        "thread_progress_updates": [
          { "thread_id": "string", "new_progress": "number（0.0~1.0）" }
        ],
        "foreshadow_ops": [
          { "foreshadow_id": "string", "action": "plant | reinforce | reveal | close", "note": "string" }
        ],
        "fulfills_waypoint_ids": ["string（本回合明确达成的 waypoint_id）"],
        "unlocks_guard_ids": ["string（若本回合正式触发了未发生事件，填其 guard_id）"],
        "timeline_event_summary": "string（一句话客观记录本回合结束时已发生的 Canon 事实）"
      },
      "scores": {
        "waypoint_alignment": "number（0~10）",
        "character_arc_fit": "number（0~10）",
        "tone_and_hook_strength": "number（0~10）",
        "novelty": "number（0~10）"
      }
    }
  ]
}"""


def resolve_active_arc(
    architecture: dict[str, Any] | None,
    chapter_no: int,
    chapter_blueprint: ChapterBlueprint | dict[str, Any] | None = None,
    target_arc_id: str | None = None,
) -> dict[str, Any] | None:
    """找出当前这一幕（story_arcs 里 `current=true` 的那一条）。

    幕不再带章节区间：它是「满足退出条件才算走完」，不是「第 1–3 章」。所以
    只能按显式 id 或 `current` 标记来找，**不能**再按章号反查——按章号反查
    等于承认预设的章数，而那正是要拆掉的东西。

    优先级：显式 target_arc_id → chapter_blueprint 里带的 target_arc_id →
    `current=true` 的那一幕 → `order_hint` 最小的那一幕。

    `chapter_no` 保留在签名里只为兼容调用方；它不再参与选择。
    """
    del chapter_no
    arcs = list((architecture or {}).get("story_arcs") or [])
    if not arcs:
        return None

    def _as_dict(a: Any) -> dict[str, Any] | None:
        if isinstance(a, dict):
            return a
        dump = getattr(a, "model_dump", None)
        return dump() if callable(dump) else None

    normalized = [d for d in (_as_dict(a) for a in arcs) if d]

    wanted = target_arc_id
    if not wanted and isinstance(chapter_blueprint, dict):
        wanted = chapter_blueprint.get("target_arc_id")
    if wanted:
        for arc in normalized:
            if arc.get("arc_id") == wanted:
                return arc

    for arc in normalized:
        if arc.get("current"):
            return arc

    if len(normalized) == 1:
        return normalized[0]
    return min(
        normalized,
        key=lambda arc: (int(arc.get("order_hint") or 0), str(arc.get("arc_id") or "")),
    )


def build_arc_gravity_block(
    arc: dict[str, Any] | None,
    *,
    sibling_arcs: list[dict[str, Any]] | None = None,
) -> str:
    """把当前幕渲染成一段「叙事引力」。

    刻意只给局面、不给情节：
    - arc_goal 是这一幕要打通的局部局面；
    - entry_leverage 是此刻在场、可用的客观条件——**怎么用**留给用户；
    - exit_conditions 是**状态级**的结束条件，不是章数。

    读起来像「你要解决什么问题」，而不是「你该怎么打这一场」。

    `sibling_arcs` 是其余升级层级（按 order_hint 排序）。给出来时多一句「后面
    还有 K 档」——这句话让模型知道不会从来没有后续，不会把后续层级的收束提前
    演完。
    """
    if not arc:
        return ""
    arc_id = arc.get("arc_id") or "?"
    arc_name = arc.get("arc_name") or ""
    goal = (arc.get("arc_goal") or "").strip()
    tension = (arc.get("central_tension") or "").strip()
    leverage = [
        str(item).strip() for item in (arc.get("entry_leverage") or []) if str(item).strip()
    ]
    exit_conditions = [
        str(item).strip()
        for item in (arc.get("exit_conditions") or [])
        if str(item).strip()
    ]
    exit_shift = (arc.get("exit_state_shift") or "").strip()
    relief = (arc.get("tone_and_relief_beat") or "").strip()
    if not (goal or tension or exit_shift or exit_conditions):
        return ""

    later = [s for s in (sibling_arcs or [])]
    position = f"，后面还有 {len(later)} 档升级方向" if later else ""

    lines = [
        "## 叙事引力（当前这一幕的局面，不是情节清单）",
        f"- 当前幕：{arc_id}「{arc_name}」（顺序 {arc.get('order_hint', '?')}{position}）",
    ]
    if goal:
        lines.append(f"- 这一幕要打通：{goal}")
    if tension:
        lines.append(f"- 核心张力：{tension}")
    if leverage:
        lines.append(
            "- 此刻在场的客观条件（怎么用由作者决定，不是剧本）：" + "；".join(leverage)
        )
    if exit_conditions:
        lines.append("- 幕的退出条件（满足任意一条，这一幕就结束）：" + "；".join(exit_conditions))
    if exit_shift:
        lines.append(f"- 幕结束时世界应发生的位移：{exit_shift}")
    if relief:
        lines.append(f"- 基调与调剂节拍：{relief}")
    lines.append(
        "- 使用约束：三个方案都必须让局面朝「这一幕要打通」实质推进一步；"
        "不得另起与「核心张力」无关的新主线或新反派；"
        "在满足退出条件之前，不得提前兑现「幕结束时世界应发生的位移」。"
        "但**怎么推进、先碰哪一块**由作者选，不要假定某一条解法是对的。"
    )
    return "\n".join(lines)


def build_director_user_prompt(
    *,
    chapter_no: int,
    chapter_title: str,
    current_turn: int,
    estimated_turns: int,
    chapter_blueprint: ChapterBlueprint | dict[str, Any],
    runtime_state: RuntimeStateV2 | dict[str, Any],
    contract: StoryContractV2 | dict[str, Any],
    architecture: dict[str, Any] | None = None,
    bible: dict[str, Any] | None = None,
    rejected_option_titles: list[str] | None = None,
    completed_waypoint_ids: list[str] | None = None,
    pressure_block: str = "",
    played_beats: str = "",
    target_arc_id: str | None = None,
    chapter_pressure: ChapterPressure | None = None,
    strategy_block: str = "",
    #: 节奏温控块（见 `services/rhythm.py`）。为空时整段不出现。
    rhythm_block: str = "",
    sandbox: Any = None,
) -> str:
    """构建 Director v3.0 User Prompt

    `strategy_block` 是本章已选定的策略（目标 / 冲突 / 锚点窗口 / 本场功能位 /
    收敛余量）。它排在最前面，因为导演台最常见的失败不是想不出三个方案，
    而是把后面场次的戏提前演完，导致收尾场无事可做。
    """
    is_final_turn = current_turn >= estimated_turns

    # 1. 待抵达路标 (Pending Waypoints)
    cb_dict = chapter_blueprint if isinstance(chapter_blueprint, dict) else chapter_blueprint.model_dump()
    all_wps = cb_dict.get("waypoints", []) or []
    
    # 提取已达成的路标
    fulfilled_ids = set(completed_waypoint_ids or [])
    if isinstance(runtime_state, RuntimeStateV2):
        for wp_item in runtime_state.narrative_tracker.current_chapter_waypoints:
            if getattr(wp_item, "fulfilled", False) or getattr(wp_item, "checked", False):
                fulfilled_ids.add(getattr(wp_item, "requirement_id", "") or "")
                fulfilled_ids.add(getattr(wp_item, "description", "") or "")
                fulfilled_ids.add(getattr(wp_item, "item_text", "") or "")
    elif isinstance(runtime_state, dict):
        nt = runtime_state.get("narrative_tracker", {})
        for wp_item in nt.get("current_chapter_waypoints", []):
            if isinstance(wp_item, dict) and (wp_item.get("fulfilled") or wp_item.get("checked")):
                fulfilled_ids.add(wp_item.get("requirement_id", "") or "")
                fulfilled_ids.add(wp_item.get("description", "") or "")
                fulfilled_ids.add(wp_item.get("item_text", "") or "")
    fulfilled_ids.discard("")

    pending_waypoints = []
    for wp in all_wps:
        wp_id = wp.get("waypoint_id") if isinstance(wp, dict) else getattr(wp, "waypoint_id", "")
        wp_obj = wp.get("objective") if isinstance(wp, dict) else getattr(wp, "objective", "")
        if wp_id not in fulfilled_ids and wp_obj not in fulfilled_ids:
            pending_waypoints.append({
                "waypoint_id": wp_id,
                "order": wp.get("order") if isinstance(wp, dict) else getattr(wp, "order", 1),
                "objective": wp_obj,
                "tone_checkpoint": wp.get("tone_checkpoint") if isinstance(wp, dict) else getattr(wp, "tone_checkpoint", None),
                "unlocks_timeline_guard": wp.get("unlocks_timeline_guard") if isinstance(wp, dict) else getattr(wp, "unlocks_timeline_guard", None),
            })

    # 2. 角色全水合状态（真实姓名 + 弧光阶段 + 状态）
    characters_status = []
    rs_chars = {}
    if isinstance(runtime_state, RuntimeStateV2):
        rs_chars = runtime_state.world_snapshot.character_states
        char_arc_progress = getattr(runtime_state.narrative_tracker, "character_arc_progress", {}) or {}
    else:
        ws = (runtime_state or {}).get("world_snapshot", {})
        rs_chars = ws.get("character_states", {})
        char_arc_progress = (runtime_state or {}).get("narrative_tracker", {}).get("character_arc_progress", {}) or {}

    bible_chars = (bible or {}).get("characters", []) or []
    bible_char_map = {c.get("character_id") or c.get("id"): c for c in bible_chars if isinstance(c, dict)}

    for c_id, c_state in rs_chars.items():
        b_info = bible_char_map.get(c_id, {})
        name = getattr(c_state, "name", None) or b_info.get("name", c_id)
        role = getattr(c_state, "role_tier", None) or b_info.get("role", "supporting")
        current_arc_stage = char_arc_progress.get(c_id, "stage_01")
        if isinstance(c_state, dict):
            phys_cond = c_state.get("physical_condition", "正常")
            emo_state = c_state.get("emotional_state", "冷静")
            curr_goals = c_state.get("current_goals", [])
        else:
            phys_cond = getattr(c_state, "physical_condition", "正常") or "正常"
            emo_state = getattr(c_state, "emotional_state", "冷静") or "冷静"
            curr_goals = getattr(c_state, "current_goals", []) or []

        characters_status.append({
            "character_id": c_id,
            "name": name,
            "role_tier": role,
            "current_arc_stage": current_arc_stage,
            "physical_condition": phys_cond,
            "emotional_state": emo_state,
            "current_goals": curr_goals,
            "speech_style": b_info.get("speech_style", ""),
            "persona_tags": b_info.get("persona_tags", []),
        })

    # 3. 关系与道具
    if isinstance(runtime_state, RuntimeStateV2):
        active_loc = f"{runtime_state.world_snapshot.active_location_id}（{runtime_state.world_snapshot.active_location_env}）"
        relationships = [r.model_dump() for r in runtime_state.world_snapshot.relationship_states]
        inventories = [i.model_dump() for i in runtime_state.world_snapshot.inventory_states]
        knowledge_keys = {
            cid: [f.fact_key for f in getattr(kstate, "facts", [])] if hasattr(kstate, "facts") else list((kstate or {}).get("facts", {}).keys())
            for cid, kstate in runtime_state.world_snapshot.knowledge_states.items()
        }
        raw_events = getattr(runtime_state.narrative_tracker, "committed_events", [])
        committed_events = [
            (e.summary if hasattr(e, "summary") else (e.get("summary") if isinstance(e, dict) else str(e)))
            for e in raw_events
            if getattr(e, "chapter_no", None) == chapter_no or (isinstance(e, dict) and e.get("chapter_no") == chapter_no) or getattr(e, "summary", None)
        ]
        unlocked_guards = set(getattr(runtime_state.narrative_tracker, "unlocked_timeline_guards", []))
    else:
        ws = (runtime_state or {}).get("world_snapshot", {})
        active_loc = f"{ws.get('active_location_id')}（{ws.get('active_location_env')}）"
        relationships = ws.get("relationship_states", []) or ws.get("relationships", [])
        inventories = ws.get("inventory_states", [])
        knowledge_keys = {
            cid: [f.get("fact_key") for f in kstate.get("facts", [])] if isinstance(kstate.get("facts"), list) else list((kstate or {}).get("facts", {}).keys())
            for cid, kstate in ws.get("knowledge_states", {}).items()
        }
        raw_events = (runtime_state or {}).get("narrative_tracker", {}).get("committed_events", [])
        committed_events = [
            (e.get("summary") if isinstance(e, dict) else (getattr(e, "summary", None) or str(e)))
            for e in raw_events
            if (isinstance(e, dict) and e.get("chapter_no") == chapter_no) or getattr(e, "chapter_no", None) == chapter_no or (isinstance(e, dict) and e.get("summary"))
        ]
        unlocked_guards = set((runtime_state or {}).get("narrative_tracker", {}).get("unlocked_timeline_guards", []))

    # 4. 契约红线
    c_dict = (
        contract.model_dump()
        if isinstance(contract, StoryContractV2)
        else (contract or {})
    )
    all_tl_guards = c_dict.get("timeline_guards", []) or []
    locked_timeline_guards = [
        g for g in all_tl_guards
        if (g.get("guard_id") if isinstance(g, dict) else getattr(g, "guard_id", "")) not in unlocked_guards
    ]
    secrecy_guards = c_dict.get("secrecy_guards", []) or []
    style_guard = c_dict.get("style_and_tone_guard", {}) or {}

    # 5. 白名单
    char_whitelist = {c["character_id"]: c["name"] for c in characters_status}
    # 静态关系里可能是「人物 ↔ 势力」：`character_ids` 里带势力 ID 会让导演
    # 把它当成搭档角色，并照着填进 relationship_updates。喂给提示词前先收成人名。
    rel_view = resolve_relationship_parties(relationships, bible)
    thread_whitelist = {
        (t.get("thread_id") or t.get("local_key")): t.get("name")
        for t in (architecture or {}).get("narrative_threads", [])
        if isinstance(t, dict)
    }
    foreshadow_whitelist = {
        (f.get("foreshadow_id") or f.get("id")): f.get("summary") or f.get("description")
        for f in (architecture or {}).get("mystery_and_foreshadow_blueprint", {}).get("foreshadow_blueprints", [])
        if isinstance(f, dict)
    }
    waypoint_whitelist = {
        wp["waypoint_id"]: wp["objective"]
        for wp in pending_waypoints
    }

    # 6. 时钟压力
    #
    # 旧实现按 `current_turn` 索引 `world_escalation_clock`：换章 current_turn 归 1，
    # 于是第 2 章 Turn 1 又演回"避难所资源紧张"，而人早就离开避难所了；同一章里
    # Turn 2 还没捡到手表，时钟已经在演"回溯记忆损耗累积"。
    # 世界时钟必须跟着**实际消耗**走：有压力包就读它的剩余时间，没有才退回
    # 世界级时钟的静态描述（只作氛围，不按回合推进）。
    clock_pressure = _clock_pressure_block(chapter_pressure, architecture)

    freedom_space = cb_dict.get("director_freedom_space", "允许自由设计破局手段与对峙走位")
    exit_hook = cb_dict.get("exit_hook", "章末留下强烈期待")

    arc_block = ""
    active_arc = resolve_active_arc(architecture, chapter_no, cb_dict, target_arc_id)
    if active_arc:
        later_arcs = [
            a
            for a in (architecture or {}).get("story_arcs", [])
            if isinstance(a, dict)
            and a.get("arc_id")
            and a.get("arc_id") != active_arc.get("arc_id")
        ]
        arc_block = build_arc_gravity_block(active_arc, sibling_arcs=later_arcs)

    sandbox_block = _sandbox_block(sandbox)

    rhythm_section = (rhythm_block.strip() + chr(10) + chr(10)) if rhythm_block.strip() else ""
    return f"""{arc_block + chr(10) + chr(10) if arc_block else ""}{(strategy_block.strip() + chr(10) + chr(10)) if strategy_block.strip() else ""}{rhythm_section}{sandbox_block}## 回合调度坐标
- 当前进度：第 {chapter_no} 章《{chapter_title}》 | Turn {current_turn} / {estimated_turns}
- 本章自由发挥空间：{freedom_space}
- 本章预期钩子：{render_inline(exit_hook)}
- 待抵达路标（Pending Waypoints）：{render_inline(pending_waypoints)}
{_INTENT_DIRECTIONS_BLOCK}
{_SANDBOX_RULES_BLOCK if sandbox_block else ""}

## 当前实时世界状态（RuntimeState 快照）
- 当前地点与环境：{active_loc}
- 出场及关联人物状态（含当前弧光阶段）：{render_inline(characters_status)}
- 现有关系与道具：{render_inline({"relationships": rel_view, "inventories": inventories})}
- 各角色当前已知事实（fact_key）：{render_inline(knowledge_keys)}
- 外部时钟压力：{render_inline(clock_pressure)}

## 契约红线（不可违背）
- 尚未解锁的时间线禁区（若本回合触发则必须在 unlocks_guard_ids 声明）：{render_inline(locked_timeline_guards)}
- 剧透保密锁（严禁提前透露）：{render_inline(secrecy_guards)}
- 文风与防 OOC 要求：{render_inline(style_guard)}

## 实体白名单（必须严格使用以下 ID）
- characters: {render_inline(char_whitelist)}
- threads: {render_inline(thread_whitelist)}
- foreshadows: {render_inline(foreshadow_whitelist)}
- waypoints: {render_inline(waypoint_whitelist)}

## 去重参考
- 本章前几回合已提交事件：{render_inline(committed_events)}
- 上一批已否决选项标题：{render_inline(rejected_option_titles or [])}
{(chr(10) + "## 本章已经演过的拍（三个方案都不得重演其中任何一件）" + chr(10) + played_beats.strip()) if played_beats and played_beats.strip() else ""}
{(chr(10) + pressure_block) if pressure_block else ""}

请构思 3 个差异化场景回合方案 JSON。"""


#: 三种意图方向。导演台不再问「用哪种方式达成目标」，而是问「选哪条路」。
#: 三个方向各自有明确的收益与风险：激进换快但也加速恶化，试探换线索但可能
#: 错过逃生窗口，妥协保命但会被规则进一步绑定。
_INTENT_DIRECTIONS_BLOCK = """## 三种意图方向（三个方案各占一条，来源与代价必须不同）
- 激进破局：直接踩规则红线换取高收益。代价更重、时钟推得更快，但可能一步打开局面。
- 迂回试探：不正面接触，转而调查环境异常或试探边缘 NPC。拿到线索与秘密揭示，
  风险是错过逃生窗口、被对手发现。
- 妥协 / 另类脑洞：顺从怪物规则或用荒诞方式转移矛盾。保命、制造喜剧反差，
  风险是被规则进一步绑定（欠人情、被迫接受某种身份或条件）。"""

#: 沙盒是舞台时追加的行为约束。没有沙盒（旧章节）时整段不出现，避免把
#: 「没有路标也没有边界」的旧章节弄得比原来更松。
_SANDBOX_RULES_BLOCK = """
## 舞台规则（本回合必须遵守）
1. 三个方案都不能越过【边界】：主角仍在同一关里，没有到达下一舞台。
2. 除非作者的行动已经满足【出口条件】，否则不要写出离开这一关的结果；
   满足时也只写到「出口打开 / 条件达成」，是否真的走由作者下一步决定。
3. 已发现的线索是本拍的可用材料；未发现的线索不得由导演替主角「发现」。
4. 时钟不等人：方案里那些拖延、试错、绕路的选择，要让读者感到时钟在走。
"""


def _sandbox_block(sandbox: Any) -> str:
    """把当前舞台摊成导演看得懂的局势描述。

    只描述「现在场上有什么」：边界、出口、在场势力的欲望与反制、运行中的钟、
    已发现的线索。不写「第几章必须发生什么」——导演不该被剧情规划牵着走。
    """
    if sandbox is None:
        return ""
    forces = []
    for force in getattr(sandbox, "active_forces", []) or []:
        forces.append(
            {
                "force_id": getattr(force, "force_id", ""),
                "name": getattr(force, "name", ""),
                "want": getattr(force, "want", ""),
                "behavior": getattr(force, "behavior", ""),
                "weakness": getattr(force, "weakness", ""),
            }
        )
    clocks = [
        {
            "clock_id": getattr(clock, "clock_id", ""),
            "name": getattr(clock, "name", ""),
            "progress": getattr(clock, "progress_label", ""),
            "visible_signal": getattr(clock, "visible_signal", ""),
            "on_expire": getattr(clock, "on_expire", ""),
        }
        for clock in getattr(sandbox, "running_clocks", lambda: [])()
    ]
    found = [
        {
            "clue_id": getattr(clue, "clue_id", ""),
            "surface": getattr(clue, "surface", ""),
            "reveals": getattr(clue, "reveals", ""),
        }
        for clue in getattr(sandbox, "clue_pool", []) or []
        if getattr(clue, "found", False)
    ]
    lines = [
        "## 当前舞台（局势，不是大纲）",
        f"- 舞台：{getattr(sandbox, 'name', '')}",
        f"- 边界（走不出去）：{getattr(sandbox, 'boundary', '')}",
        f"- 出口条件：{getattr(sandbox, 'exit_condition', '') or '（开放沙盒：离开由作者决定）'}",
        f"- 在场势力（欲望 / 反制法则 / 可打的地方）：{render_inline(forces)}",
        f"- 运行中的时钟：{render_inline(clocks) if clocks else '（无）'}",
        f"- 已发现的线索：{render_inline(found) if found else '（还没有）'}",
    ]
    return "\n".join(lines) + "\n\n"


def _fallback_director_options(
    chapter_blueprint: ChapterBlueprint | dict[str, Any] | int | None = None,
    current_turn: int = 1,
    estimated_turns: int = 3,
    char_whitelist: dict[str, str] | None = None,
    pending_waypoints: list[dict[str, Any]] | None = None,
    scene_location: str = "避难所主控区",
    **kwargs: Any,
) -> DirectorOptionsOutputV3:
    """确定性兜底生成 3 个符合 Schema 的场景选项"""
    if chapter_blueprint is not None and not isinstance(chapter_blueprint, int):
        if isinstance(chapter_blueprint, ChapterBlueprint):
            estimated_turns = chapter_blueprint.estimated_turns
            if pending_waypoints is None:
                pending_waypoints = [w.model_dump() for w in chapter_blueprint.waypoints]
        elif isinstance(chapter_blueprint, dict):
            estimated_turns = chapter_blueprint.get("estimated_turns", estimated_turns)
            if pending_waypoints is None:
                pending_waypoints = chapter_blueprint.get("waypoints", [])

    if char_whitelist is None:
        char_whitelist = {}
        runtime_state = kwargs.get("runtime_state")
        if isinstance(runtime_state, RuntimeStateV2):
            for cid, c in runtime_state.world_snapshot.character_states.items():
                char_whitelist[cid] = getattr(c, "name", cid)

    c_ids = list(char_whitelist.keys())
    c1 = c_ids[0] if c_ids else "c1"
    c2 = c_ids[1] if len(c_ids) > 1 else "c2"
    c1_name = char_whitelist.get(c1, "林越")
    c2_name = char_whitelist.get(c2, "陈默")

    wp_id = "wp_default"
    wp_obj = "推进核心线索调查"
    if pending_waypoints:
        first_wp = pending_waypoints[0]
        if isinstance(first_wp, dict):
            wp_id = first_wp.get("waypoint_id", "wp_default")
            wp_obj = first_wp.get("objective", "推进核心线索调查")
        elif hasattr(first_wp, "waypoint_id"):
            wp_id = getattr(first_wp, "waypoint_id", "wp_default")
            wp_obj = getattr(first_wp, "objective", "推进核心线索调查")

    is_final = kwargs.get("is_final_turn", current_turn >= estimated_turns)

    opt_a = DirectorOptionV3(
        option_id="A",
        strategy_type="advance_main",
        title="智斗摸查核心枢纽" if not is_final else "合力破局收紧网口",
        scene_location=scene_location,
        turn_beat_outline=[
            f"{c1_name}与{c2_name}在{scene_location}碰头，压低声音确认异常参数与外部动态。",
            "两人借巡视掩护深入关键仪器节点，险些与突发警报迎面撞上。",
            f"{c1_name}临场冷静调换布线，暗中搜集到证明危机倒计时的直接物证。",
        ],
        risk_or_cost=f"行动痕迹引起监控轻微报警，{c2_name}精神高度紧绷。",
        dramatic_intent=DramaticIntentV3(
            dramatic_goal="在不惊动外部的前提下完成目标摸查",
            emotional_shift="高度戒备 -> 险遭暴露的窒息感 -> 智力破局的短暂释然",
            information_gap=f"{c1_name}掌握循环规律，而{c2_name}仅以为是一场偶发事故",
            dialogue_subtext="表面平淡对答，实则句句在试探安全退路",
        ),
        state_deltas=StateDeltasV3(
            character_updates=[
                CharacterUpdateV3(character_id=c1, emotional_state="冷静果决"),
                CharacterUpdateV3(character_id=c2, emotional_state="高度戒备"),
            ],
            relationship_updates=[
                RelationshipUpdateV3(character_ids=[c1, c2], trust_delta=5, new_dynamic="战术默契加深"),
            ],
            inventory_ops=[
                InventoryOpV3(action="gain", owner_character_id=c1, item_name="异常记录微晶"),
            ],
            knowledge_gains=[
                KnowledgeGainV3(character_id=c1, fact_key="fact_clock_anomaly", fact="避难所时钟存在人工调慢痕迹"),
            ],
            thread_progress_updates=[ThreadProgressUpdateV3(thread_id="t1", new_progress=0.35)],
            fulfills_waypoint_ids=[wp_id],
            timeline_event_summary=f"{c1_name}成功在{scene_location}取得关键物证，{wp_obj}初步达成。",
        ),
        scores=DirectorScoresV3(waypoint_alignment=9.0, character_arc_fit=8.5, tone_and_hook_strength=8.0, novelty=7.5),
    )

    opt_b = DirectorOptionV3(
        option_id="B",
        strategy_type="conflict_escalation",
        title="正面交锋突围险境",
        scene_location=scene_location,
        turn_beat_outline=[
            f"外部异动骤然冲击{scene_location}防御闸门，刺耳警报瞬间引爆现场。",
            f"{c1_name}当机立断拔枪掩护，与突入的黑影展开短兵相接的近距离搏杀。",
            f"{c2_name}引爆过载装置阻断追击通道，两人借浓烟掩护狼狈突围。",
        ],
        risk_or_cost="剧烈交火导致关键通道彻底坍塌，体能消耗巨大。",
        dramatic_intent=DramaticIntentV3(
            dramatic_goal="强行冲垮围堵以争取撤离窗口",
            emotional_shift="突遭袭击的惊骇 -> 殊死搏杀的暴烈 -> 暂时脱险的虚脱",
            information_gap="袭击者明显掌握两人的撤离路线，内部疑云加剧",
            dialogue_subtext="短促指令与背靠背防御中显露生死托付",
        ),
        state_deltas=StateDeltasV3(
            character_updates=[
                CharacterUpdateV3(character_id=c1, emotional_state="战意紧绷"),
                CharacterUpdateV3(character_id=c2, emotional_state="呼吸急促受创"),
            ],
            relationship_updates=[
                RelationshipUpdateV3(character_ids=[c1, c2], trust_delta=10, affinity_delta=5, new_dynamic="生死之交"),
            ],
            inventory_ops=[
                InventoryOpV3(action="use", owner_character_id=c2, item_name="过载电磁脉冲棒"),
            ],
            knowledge_gains=[
                KnowledgeGainV3(character_id=c1, fact_key="fact_breach_weakpoint", fact="突围黑影畏惧高频强光"),
            ],
            thread_progress_updates=[ThreadProgressUpdateV3(thread_id="t1", new_progress=0.4)],
            fulfills_waypoint_ids=[wp_id],
            timeline_event_summary=f"{c1_name}与{c2_name}在{scene_location}遭遇伏击并强行突围。",
        ),
        scores=DirectorScoresV3(waypoint_alignment=8.5, character_arc_fit=8.0, tone_and_hook_strength=9.0, novelty=8.0),
    )

    opt_c = DirectorOptionV3(
        option_id="C",
        strategy_type="humor_relief" if not is_final else "reversal",
        title="虚张声势绝处逢生",
        scene_location=scene_location,
        turn_beat_outline=[
            "两人误打误撞闯入废弃后勤库，误触广播系统发出古怪杂音。",
            f"{c1_name}顺水推舟伪装成高级巡查官，言语施压震慑门外巡哨。",
            "哨兵犹疑退缩的一瞬，两人闪电般抢下核心控制台权限。",
        ],
        risk_or_cost="骗术随时可能被拆穿，只能维持极短时间。",
        dramatic_intent=DramaticIntentV3(
            dramatic_goal="以小博大化解搜查危机",
            emotional_shift="荒诞错愕 -> 命悬一线的伪装 -> 险胜后的冷汗与反差喜感",
            information_gap="对方误以为主角有深厚背景，主角实则全靠临场硬撑",
            dialogue_subtext="一本正经地胡说八道，眼神疯狂示意配合",
        ),
        state_deltas=StateDeltasV3(
            character_updates=[
                CharacterUpdateV3(character_id=c1, emotional_state="啼笑皆非但眼神锐利"),
            ],
            relationship_updates=[
                RelationshipUpdateV3(character_ids=[c1, c2], affinity_delta=8, new_dynamic="心照不宣的滑头配合"),
            ],
            knowledge_gains=[
                KnowledgeGainV3(character_id=c1, fact_key="fact_sentry_gullible", fact="哨兵通信系统目前与总控脱节"),
            ],
            thread_progress_updates=[ThreadProgressUpdateV3(thread_id="t1", new_progress=0.3)],
            fulfills_waypoint_ids=[wp_id],
            timeline_event_summary=f"{c1_name}虚张声势骗退巡哨，取得控制台短暂权限。",
        ),
        scores=DirectorScoresV3(waypoint_alignment=8.0, character_arc_fit=8.5, tone_and_hook_strength=8.5, novelty=9.0),
    )

    return DirectorOptionsOutputV3(options=[opt_a, opt_b, opt_c])


def _available_cost_ids(cp: ChapterPressure | None) -> list[str]:
    """本回合还能打的代价 id（用于重试时把清单原样贴给模型）。

    只做展示，所以任何异常都吞掉——重试提示写不全不该把一次正常的生成变成 500。
    """
    if cp is None:
        return []
    try:
        free, _ = next_available(cp)
    except Exception:  # noqa: BLE001 - PressureExhausted 及任何账本异常都不该阻断重试
        return []
    return [str(c.cost_id) for c in free if getattr(c, "cost_id", "")]


async def generate_director_options_v3(
    session: AsyncSession,
    *,
    chapter_no: int,
    chapter_title: str,
    current_turn: int,
    estimated_turns: int,
    chapter_blueprint: ChapterBlueprint | dict[str, Any],
    runtime_state: RuntimeStateV2 | dict[str, Any],
    contract: StoryContractV2 | dict[str, Any],
    architecture: dict[str, Any] | None = None,
    bible: dict[str, Any] | None = None,
    rejected_option_titles: list[str] | None = None,
    completed_waypoint_ids: list[str] | None = None,
    project_id: str | None = None,
    user_id: str | None = None,
    chapter_pressure: ChapterPressure | None = None,
    pressure_canon: PressureCanon | None = None,
    played_beats: str = "",
    target_arc_id: str | None = None,
    strategy_block: str = "",
    convergence: ConvergenceState | None = None,
    sandbox: Any = None,
    #: 节奏温控块（见 `services/rhythm.py`）。传空串等同于没有节奏提示。
    rhythm_block: str = "",
) -> DirectorOptionsOutputV3:
    """生成 Director v3.0 三大差异化推进方案。

    `chapter_pressure` 非空时，提示词里会多一段【本回合的牌】（L2），并且三案要过
    `validate_matrix`：actor/method/cost 至少两项不同，`three_turns_later` 互不相同。
    不合格就把违规原因回灌重试一次——这比"标题不能重复"强得多，因为它查的是
    结构差异，而不是措辞差异。
    """
    pressure_block = build_l2_block(chapter_pressure, pressure_canon)
    user_prompt = build_director_user_prompt(
        chapter_no=chapter_no,
        chapter_title=chapter_title,
        current_turn=current_turn,
        estimated_turns=estimated_turns,
        chapter_blueprint=chapter_blueprint,
        runtime_state=runtime_state,
        contract=contract,
        architecture=architecture,
        bible=bible,
        rejected_option_titles=rejected_option_titles,
        completed_waypoint_ids=completed_waypoint_ids,
        pressure_block=pressure_block,
        played_beats=played_beats,
        target_arc_id=target_arc_id,
        chapter_pressure=chapter_pressure,
        strategy_block=strategy_block,
        rhythm_block=rhythm_block,
        sandbox=sandbox,
    )

    # `response` 必须在 try 之外初始化：`chat_completion` 抛异常时它从未赋值，
    # 而 except 分支要读 `response.provider`——那会变成 UnboundLocalError，
    # 把一个本该是 422 的模型故障升级成 500（日志里 777 秒那次 autopilot 就是这么死的）。
    response: GatewayResponse | None = None
    extra = ""
    matrix_errors: list[str] = []
    for attempt in range(2):
        try:
            # 回灌重试在任务面板里会**另起一条任务**（新 chain、attempt=1），
            # 名字和第一次一模一样，作者看到的就是「同一拍跑了两遍」。
            # 把轮次写进 task_name：面板上能一眼看出这是重试而不是重复执行。
            task_name = (
                f"构思剧情走向 (Director v3.0 Turn {current_turn}/{estimated_turns})"
            )
            if attempt > 0:
                task_name += f" · 第 {attempt + 1} 轮（结构校验打回）"
            response = await model_gateway.chat_completion(
                node="director",
                task_name=task_name,
                messages=[
                    {"role": "system", "content": DIRECTOR_SYSTEM_PROMPT},
                    {"role": "user", "content": user_prompt + extra},
                ],
                session=session,
                user_id=user_id,
                prompt_template="director_options_v3",
                prompt_version="v3.0",
                temperature=0.75,
                max_tokens=16384,
                response_format={"type": "json_object"},
                schema_validator=DirectorOptionsOutputV3,
            )
            if response and response.parsed_json:
                output = (
                    response.parsed_json
                    if isinstance(response.parsed_json, DirectorOptionsOutputV3)
                    else DirectorOptionsOutputV3.model_validate(response.parsed_json)
                )
                # L2 校验：三案是不是真的来自矩阵、是不是真的不一样
                matrix_errors = (
                    validate_matrix(list(output.options), chapter_pressure)
                    if pressure_block
                    else []
                )
                # P3 结构校验：同构选项 + 按 slack 判定的收敛要求。
                # 这两条与矩阵校验互补——矩阵查"牌是不是重复"，它们查
                # "选哪个是不是一样"和"这一章还收不收得住"。
                # 把本回合真正可选的 id 一并传进去：牌不够时"各用一个不同的 id"
                # 是做不到的，打回理由必须改口说"换锚点或状态增量"。
                usable_ids = _available_cost_ids(chapter_pressure)
                structure_errors = list(
                    validate_option_divergence(list(output.options), cost_ids=usable_ids)
                )
                if convergence is not None:
                    structure_errors += validate_convergence(list(output.options), convergence)
                matrix_errors += structure_errors
                if not matrix_errors:
                    return output
                # 只打「N 处」等于没打：事后想知道为什么多跑一遍，得去翻
                # `logs/llm.jsonl` 里下一轮的 `【重试】` 段才看得出来。
                logger.info(
                    "director: 三案不合格（%s 处），回灌重试：%s",
                    len(matrix_errors),
                    "；".join(matrix_errors[:4]),
                )
                extra = (
                    "\n\n【重试】上一次的三个方案有以下结构问题，请重新构思并输出完整 JSON：\n- "
                    + "\n- ".join(matrix_errors)
                )
                if usable_ids:
                    # 只说"请引用代价 id"是不够的：模型手里没有 id 清单时会自己编一个，
                    # 编出来的 id 又对不上账本。把可用的 id 原样贴给它，并说清
                    # "够不够三个方案各用一张"——不够就别再逼它换 id。
                    if len(usable_ids) >= len(output.options):
                        extra += (
                            "\n\n本章本回合**可用**的代价 id 只有这几个："
                            + "、".join(f"`{cid}`" for cid in usable_ids)
                            + "。`cost_paid.cost_id` 必须从这里原样取，三个方案各取一个不同的。"
                        )
                    else:
                        extra += (
                            f"\n\n本章本回合**只有 {len(usable_ids)} 张牌**："
                            + "、".join(f"`{cid}`" for cid in usable_ids)
                            + "。三个方案不可能各用一张不同的 id，不要在这上面纠缠——"
                            "用同一张牌的两个方案，必须让「推进的锚点」或「状态增量」不同"
                            "（谁失去什么、哪条线往前走、多知道了哪件事）。"
                        )
                continue
        except Exception as exc:
            logger.warning("模型生成 Director v3 选项失败: %s", exc)
            if not (response and response.provider == "fake"):
                raise HardValidationFailed(f"场景导演台: 模型生成场景方案选项失败: {exc}，请重试")

        # 没有 parsed_json：只有 fake 可以继续走兜底
        if not (response and response.provider == "fake"):
            raise HardValidationFailed("场景导演台: 模型未返回有效场景方案选项，请重试")
        break

    if matrix_errors:
        # 两次都同构：这是"模型不会从矩阵选"的信号，不是偶发。宁可报错让作者
        # 换一批，也不要给他三个看起来不同、其实一样的选项——那正是交互失效的根源。
        message = (
            "场景导演台: 三个方案在「谁在拦 / 怎么拦 / 付什么代价」上过于雷同，已连续两次打回。"
        )
        leftover = _available_cost_ids(chapter_pressure)
        if leftover and len(leftover) < 3:
            # 牌不够时反复重试是白等：每轮 50 秒以上，改的还是同一件事。
            # 直接告诉作者该换的是牌，不是重试。
            message += (
                f"本章只剩 {len(leftover)} 张代价牌（{'、'.join(leftover)}），"
                "三个方案本来就无法在代价上分开——先点「🔄 重出本章压力包」换一批牌，再重试。\n- "
            )
        else:
            message += "请点击重试或换一批：\n- "
        raise HardValidationFailed(message + "\n- ".join(matrix_errors[:4]))
    char_whitelist = {}
    if bible and bible.get("characters"):
        for c in bible["characters"]:
            if isinstance(c, dict):
                cid = c.get("character_id") or c.get("id") or "char_mc"
                char_whitelist[cid] = c.get("name", "主角")
    if not char_whitelist:
        char_whitelist = {"char_mc": "主角", "char_partner": "搭档"}

    cb_dict = chapter_blueprint if isinstance(chapter_blueprint, dict) else chapter_blueprint.model_dump()
    pending_wps = cb_dict.get("waypoints", []) or []

    return _fallback_director_options(
        chapter_no=chapter_no,
        current_turn=current_turn,
        estimated_turns=estimated_turns,
        char_whitelist=char_whitelist,
        pending_waypoints=pending_wps,
        scene_location=cb_dict.get("entry_premise", "安全据点"),
    )


def apply_state_deltas_v3(
    state: RuntimeStateV2,
    deltas: StateDeltasV3,
    scene_location: str | None = None,
    bible: dict[str, Any] | None = None,
    chapter_no: int = 1,
) -> RuntimeStateV2:
    """确定性执行 StateDelta v3.0 并更新 RuntimeState 快照与叙事追踪器"""
    ws = state.world_snapshot
    nt = state.narrative_tracker
    old_loc = ws.active_location_id
    new_loc = None

    # 0. 地点同步更新
    if scene_location and scene_location.strip():
        new_loc = scene_location.strip()

    # 1. 角色状态更新
    for cu in deltas.character_updates:
        if cu.character_id in ws.character_states:
            c = ws.character_states[cu.character_id]
            if cu.emotional_state:
                c.emotional_state = cu.emotional_state
            if cu.status:
                c.status = cu.status
                if cu.status == "alive" and getattr(c, "physical_condition", None) == "死亡":
                    c.physical_condition = "正常"
                elif cu.status == "dead":
                    c.physical_condition = "死亡"
            if getattr(cu, "physical_condition", None):
                c.physical_condition = cu.physical_condition
            if cu.location_name:
                c.current_location_id = cu.location_name
                if getattr(c, "role_tier", None) == "protagonist" or cu.character_id in {"char_mc", "char_protagonist"}:
                    new_loc = cu.location_name

    # 若主角或场景地点改变，同步清空/刷新环境描述，防止旧场景（如超市货架）带进新场景（如配电房）
    if new_loc and new_loc != old_loc:
        ws.active_location_id = new_loc
        matched_env = None
        if bible and isinstance(bible, dict):
            for loc in bible.get("locations", []) or []:
                if isinstance(loc, dict) and (loc.get("location_id") == new_loc or loc.get("name") == new_loc):
                    matched_env = loc.get("environment") or loc.get("description")
                    break
        ws.active_location_env = matched_env or "新进入的场景，按剧情自然展开"
    elif new_loc:
        ws.active_location_id = new_loc

    # 2. 关系更新
    for ru in deltas.relationship_updates:
        pair_set = set(ru.character_ids)
        matched = False
        for rel in ws.relationship_states:
            if set(rel.character_ids) == pair_set:
                rel.affinity = max(-100, min(100, rel.affinity + ru.affinity_delta))
                rel.trust = max(-100, min(100, rel.trust + ru.trust_delta))
                if ru.new_dynamic:
                    rel.current_dynamic = ru.new_dynamic
                matched = True
                break
        if not matched and len(ru.character_ids) == 2:
            from app.schemas.runtime_state import RelationshipRuntimeState
            ws.relationship_states.append(RelationshipRuntimeState(
                character_ids=ru.character_ids,
                relation_type="ally",
                affinity=ru.affinity_delta,
                trust=ru.trust_delta,
                current_dynamic=ru.new_dynamic or "初识",
            ))

    # 3. 道具流转（含去重保护）
    for inv in deltas.inventory_ops:
        if inv.action == "gain":
            # 道具去重：防止同一角色重复获得同名随身道具
            already_holds = any(
                item.item_name == inv.item_name and item.owner_character_id == inv.owner_character_id
                for item in ws.inventory_states
            )
            if not already_holds:
                from app.schemas.runtime_state import InventoryRuntimeItem
                ws.inventory_states.append(InventoryRuntimeItem(
                    owner_character_id=inv.owner_character_id,
                    item_name=inv.item_name,
                    quantity_or_state="完好",
                    persistence=inv.persistence,
                ))
        elif inv.action in ("lose", "use", "transfer"):
            for item in ws.inventory_states:
                if item.item_name == inv.item_name and item.owner_character_id == inv.owner_character_id:
                    if inv.action == "use":
                        item.quantity_or_state = "已使用"
                    elif inv.action == "lose":
                        item.quantity_or_state = "遗失"
                    break

    # 4. 角色认知增益
    for kg in deltas.knowledge_gains:
        from app.schemas.runtime_state import CharacterKnowledgeState, KnowledgeFact
        if kg.character_id not in ws.knowledge_states:
            ws.knowledge_states[kg.character_id] = CharacterKnowledgeState(
                character_id=kg.character_id,
                facts=[],
            )
        k_state = ws.knowledge_states[kg.character_id]
        found = False
        for f in k_state.facts:
            if f.fact_key == kg.fact_key:
                f.fact = kg.fact
                found = True
                break
        if not found:
            k_state.facts.append(KnowledgeFact(
                fact_key=kg.fact_key,
                fact=kg.fact,
                persistence=kg.persistence,
            ))

    # 5. 剧情线进度
    for tp in deltas.thread_progress_updates:
        if nt and tp.thread_id in nt.threads:
            nt.threads[tp.thread_id].progress = tp.new_progress

    # 6. 伏笔操作
    for fo in deltas.foreshadow_ops:
        if nt and fo.foreshadow_id in nt.foreshadows:
            fs = nt.foreshadows[fo.foreshadow_id]
            if fo.action == "plant":
                fs.status = "active"
            elif fo.action in ("reveal", "close"):
                fs.status = "closed"
                fs.status = "closed"

    # 7. 达成路标标记
    fulfilled_set = set(deltas.fulfills_waypoint_ids)
    for wp in nt.current_chapter_waypoints:
        req_id = getattr(wp, "requirement_id", None) or getattr(wp, "item_text", None)
        desc = getattr(wp, "description", None) or getattr(wp, "item_text", None)
        if (req_id and req_id in fulfilled_set) or (desc and desc in fulfilled_set):
            if hasattr(wp, "fulfilled"):
                wp.fulfilled = True
            if hasattr(wp, "checked"):
                wp.checked = True

    # 8. 时间线禁区解锁
    for g_id in deltas.unlocks_guard_ids:
        if g_id not in nt.unlocked_timeline_guards:
            nt.unlocked_timeline_guards.append(g_id)

    # 9. 记录 Canon 事实
    if deltas.timeline_event_summary:
        from app.schemas.runtime_state import TimelineEventRecord
        if isinstance(deltas.timeline_event_summary, str):
            nt.committed_events.append(TimelineEventRecord(
                event_seq=len(nt.committed_events) + 1,
                # 曾经写死 1：第 2 章之后的事件全记在第 1 章名下，
                # 章内去重与跨章回溯都跟着错。章号由调用方传入。
                chapter_no=chapter_no,
                beat_no=len(nt.committed_events) + 1,
                story_time_label="即时",
                location_name=ws.active_location_id or "场景内",
                summary=deltas.timeline_event_summary,
            ))

    # 10. 版本自增
    state.state_version += 1
    return state


def _clock_pressure_block(
    chapter_pressure: ChapterPressure | None,
    architecture: dict[str, Any] | None,
) -> dict[str, Any]:
    """把"世界时钟"换算成这一段提示词要的事实。

    有压力包：给剩余时间与到期后果——这是**真实**的推进依据。
    没有压力包：只给世界级时钟的静态描述，且**不按回合索引**（那正是串台的根源）。
    """
    if chapter_pressure is not None:
        clock = chapter_pressure.clock_state
        if clock and (clock.name or clock.remaining):
            return {
                "clock": clock.name or "倒计时",
                "remaining_hours": round(float(clock.remaining or 0), 2),
                "visible_signal": clock.visible_signal,
                "on_expire": clock.on_expire,
                "source": "pressure",
            }
    steps = (architecture or {}).get("world_escalation_clock") or []
    events = [
        str(step.get("event") or step.get("description") or "")
        for step in steps
        if isinstance(step, dict)
    ]
    return {
        "clock": "（本章无压力包，仅世界级氛围）",
        "world_events": [e for e in events if e][:3],
        "source": "architecture_static",
    }
