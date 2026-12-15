"""Director v3.0: 回合级场景导演台服务。

核心原则：
1. 全水合白名单：真实中文名 + 角色 ID + 性格指纹，严禁“主角=好友”错位。
2. 注入真实已知 fact_key 列表，杜绝 blind guess 幻觉。
3. 强类型 StateDeltas 替换脆弱的 to_value 万能字典。
4. 内置叙事引力（Gravity Clock）：感知当前回合与剩余路标，最终回合强制收束至 exit_hook。
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import HardValidationFailed

from app.schemas.arc_blueprint import ChapterBlueprint
from app.schemas.chapter_strategy import ConvergenceState
from app.schemas.contract_v2 import StoryContractV2
from app.schemas.execution_v3 import (
    CharacterUpdateV3,
    CostPaidV3,
    DirectorNotesV3,
    DirectorOptionV3,
    DirectorOptionsOutputV3,
    DraftDeltasV3,
    InventoryOpV3,
    RelationshipUpdateV3,
    SceneBeat,
    StateDeltasV3,
    ThreadProgressUpdateV3,
    TurnResolutionV3,
)
from app.schemas.runtime_state import RuntimeStateV2
from app.schemas.pressure import ChapterPressure, PressureCanon
from app.services.model_gateway import GatewayResponse, model_gateway
from app.services.story_pressure import (
    build_l2_block,
    chapter_context_text,
)
from app.services.chapter_strategy import validate_option_intents
from app.services.prompt_format import render_inline
from app.services.relationship_views import resolve_relationship_parties

logger = logging.getLogger("noveldirector.director_v3")

DIRECTOR_SYSTEM_PROMPT = """你是商业网文共创系统的场景导演节点（Scene Director）。

## 任务
根据当前 RuntimeState、本章局面卡与契约红线，为【当前回合】构思恰好 3 条**截然不同的路**。
你只回答：**主角这一刻有哪几种真正不同的走法，各自打算干什么、赌的是什么。**
不写结果、不写台词、不替作者把这一场演完。

## 核心原则
1. 舞台边界优先于任何目标：
   - 给出【舞台】段时，3 个方案都必须发生在当前舞台的边界之内：主角没有离开这一关，
     也不能在边界之外的场景里解决问题。
   - 【真实的岔路口】：3 个方案指向不同的局势元素（不同对手 / 不同线索 / 不同代价 /
     不同出口），不能是同一条路换三种说法。作者选了哪条，故事就往哪边走，
     另一条就真的没发生。
   - 【岔口是桌上的东西，不是必答题】：若给出了局面要素，它们只说明「这一章哪里
     有几样可以碰的东西」。三个方案既可以各自踩不同的要素，也可以一个都不碰。
2. 严守契约与时间线红线：
   - 未解锁的 timeline_guards 除非本方案显式声明要触发，否则严禁提前使用其结果。
   - 严禁泄露 secrecy_guards 中的禁透谜底。
   - `director_notes.tone_hint` 要落实 style_and_tone_guard（如冷幽默反差、压迫式紧张）。
3. 严禁重复：绝对不能重复【本章已演过的拍】或【上一批未采纳选项】的套路。
4. 三个方案必须真实分化（同题异构，严禁雷同）：
   - 【策略互斥】：3 个方案的 strategy_type 必须各不相同。
   - 【并列可行】：严禁把 3 个选项拆成时间上的步骤 1、2、3，它们是并列的三条路。
   - 【三种意图方向】：给出【意图方向】段时按其中的方向构思——
     激进破局（踩规则红线换高收益，更快推进时钟）、迂回试探（调查环境异常或试探
     边缘 NPC，拿到线索但可能错过逃生窗口）、妥协 / 另类脑洞（顺从规则或用荒诞方式
     转移矛盾，保命但有被规则进一步绑定的风险）。
5. 实体引用精确：出现的 character_id、thread_id、foreshadow_id、affordance_id 必须严格取自【实体白名单】，严禁自造 ID。
5.1 叙事引力（若提示词给了【叙事引力】段）：所有方案都必须服务于本单元的 arc_goal 与 central_tension；不得引入与核心张力无关的新主线、新势力或新谜题。

## 每个方案只写这些
- `action_intent`：**打算干什么**，一句话，只写第一步的动作与意图，**不写结果、不写"他因此……"**。
  判定标准：读完之后作者仍不知道成败——那才是他要做的选择。
  - 它是**互动式短文案**：用第二人称「你」（如「你推开配电房的门」），或极简动作宣言
    （如「先稳住她」），**15~25 个字**。
  - **不写结果、不带地点前缀、不带类型标签、不剧透**。地点单独放 `scene_location`。
  - 读起来像游戏里的行动选项，不是一句话剧情提要。
- `stakes_and_risk`：**机会与风险**，一句话。成了能换到什么、不免要付出或背上什么。
  不要在这里把代价写成整段文案；具体落地是选定之后的事。
- `director_notes`：给写手的两条，**不给作者看**，用于防剧透。
  - `information_gap`：这一场人物之间的认知差（谁不知道什么）。
  - `tone_hint`：这一场的语气与节奏方向。

**不要输出**：动作细纲、台词、情绪弧、状态增量、代价金额、好感度、推进百分比、
"3 回合后会怎样"。这些都在作者选定之后，针对那一条路单独推演。
6. 思考收敛：只比较三条路的差异，内部思考控制在 800 字以内，严禁起草完整 JSON。

## 输出 JSON Schema
只输出合法 JSON 对象（首字符 `{`，尾字符 `}`，禁止 Markdown 围栏与额外解释）：
{
  "options": [
    {
      "option_id": "A | B | C",
      "strategy_type": "advance_main | humor_relief | conflict_escalation | reversal | foreshadow | character_arc",
      "title": "string（8~16字，这条路怎么走）",
      "scene_location": "string（这一拍发生在哪里）",
      "action_intent": "string（互动式短文案，15~25字，第二人称或极简动作宣言；不写结果、不带地点前缀、不带类型标签）",
      "stakes_and_risk": "string（机会与风险：成了换到什么、不免要付出或背上什么）",
      "director_notes": {
        "information_gap": "string（这一场人物之间的认知差）",
        "tone_hint": "string（这一场的语气与节奏方向）"
      }
    }
  ]
}"""


RESOLUTION_SYSTEM_PROMPT = """你是商业网文共创系统的场景结算节点（Turn Resolver）。

## 任务
作者已经从 3 条路里选定了一条。请只把**这一条路**推演成一次可写的场景：
2~4 个按顺序发生的结构化 beat、这一拍结束时人和物停在哪，以及真实留下的状态变化。

这些 beat 是这一拍**唯一的叙事事实来源**：互动片段会把它们演成一段第二人称短镜头，
整章成稿会按用户设定的视角重写它们。两层都不会新增事实，所以 beat 必须写全。

## 核心原则
1. 只推这一条路。不要顺手把别的可能也写进来，不要在结尾暗示"如果当初"。
2. 动作必须落地，不能停在意图：
   - 每个 beat 写清「谁做了什么 → 世界怎么回」，不写心理总结，不写"他感到……"。
   - 结果可以失败、可以只成功一半、也可以引出更大的麻烦；但必须与选定的 action_intent 同一件事。
3. **beat 必须视角中性**：用人物姓名或身份写，不要写「你」。互动层才用第二人称；
   成稿会按第三人称等用户设定重写，beat 里的「你」会被原样带进正文，造成视角穿帮。
4. 台词写真的：`dialogue` 必须是人物会当场说出口的话，用引号括起来
   （例如：“别碰那个。”）。这一拍没人说话就留空，不要在 `dialogue` 里写描述。
5. 代价写实、写一次：`cost_paid.summary` 一句话，说清这一拍失去了什么
   （东西 / 时间 / 关系 / 机会 / 身体上的痕迹）。不要在这里重复 beat 里已经写过的整段描述。
6. 状态增量必须与 beat 一致：beat 里没发生的事，不许写进 draft_deltas。
   - 不给死人加好感度、不给尸体加信任度；
   - 剧情线推进只写一句方向（`update`），不要编 0.34 这种小数；
   - 不要输出路标 / 要素完成情况，也不要给任何 0~10 的评分。
7. 未解锁的 timeline_guards 除非这一拍真的触发，否则不得写其结果。
8. `outcome` 只能取：full_success / partial_success / failure / escalation。

## 输出 JSON Schema
{
  "outcome": "full_success | partial_success | failure | escalation",
  "scene_beats": [
    {
      "action": "string（谁做了什么 → 世界怎么回，禁止出现「你」）",
      "dialogue": "“string（人物真的会说出口的话，用引号；没有就留空）”",
      "subtext": "string（这句台词底下的意思，没有就留空）",
      "prop": "string（本 beat 用到或改变的道具，没有就留空）",
      "weight": "1 | 2 | 3（1=过场，2=推进，3=本章高潮）"
    }
  ],
  "end_state": "string（这一拍结束时：谁在哪、手上还有什么、还剩多久）",
  "draft_deltas": {
    "character_updates": [
      {
        "character_id": "string（必须取自实体白名单）",
        "status": "alive | dead | missing | unknown | null",
        "emotional_state": "string | null",
        "location_name": "string | null",
        "condition_changes": ["string（身体 / 处境上的具体变化）"]
      }
    ],
    "relationship_updates": [
      { "character_ids": ["string", "string"], "new_dynamic": "string（变成什么关系）" }
    ],
    "inventory_ops": [
      { "action": "gain | lose | use | pledge | transfer", "owner_character_id": "string", "item_name": "string" }
    ],
    "knowledge_gains": [
      { "character_id": "string", "fact_key": "string（英文短标识）", "fact": "string（本回合新获悉的事实）" }
    ],
    "thread_progress_updates": [
      { "thread_id": "string", "update": "string（这条线往哪走了一步）" }
    ],
    "foreshadow_ops": [
      { "foreshadow_id": "string", "action": "plant | reinforce | reveal | close", "note": "string" }
    ],
    "unlocks_guard_ids": ["string（只有真的触发了未发生事件才填）"],
    "cost_paid": { "summary": "string（一句话：这一拍付出了什么）", "irreversible": "boolean" },
    "timeline_event_summary": "string（一句话客观记录本回合结束时的 Canon 事实）",
    "fulfills_affordance_ids": ["string（踩中的局面要素 id，可以留空）"]
  }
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
    norm = []
    for arc in arcs:
        if isinstance(arc, dict):
            norm.append(arc)
        elif hasattr(arc, "model_dump"):
            norm.append(arc.model_dump(mode="json"))
    wanted = target_arc_id or (
        (chapter_blueprint or {}).get("target_arc_id")
        if isinstance(chapter_blueprint, dict)
        else None
    )
    if wanted:
        hit = next((a for a in norm if a.get("arc_id") == wanted), None)
        if hit:
            return hit
    return next(
        (a for a in norm if a.get("current")),
        min(norm, key=lambda a: int(a.get("order_hint") or 99)),
    )


def build_arc_gravity_block(
    active_arc: dict[str, Any] | None,
    sibling_arcs: list[dict[str, Any]] | None = None,
) -> str:
    """本单元的方向与边界：这一幕要往哪走、不能提前兑现什么。

    没有当前幕时返回空串——`resolve_active_arc` 在书还没有架构时就返回 None，
    调用方不该为了这一句去做空值判断。
    """
    if not active_arc:
        return ""
    lines = ["## 叙事引力（本单元的方向，不是情节安排）"]
    if active_arc.get("arc_name"):
        lines.append(f"- 本幕：{active_arc.get('arc_name')}")
    if active_arc.get("arc_goal"):
        lines.append(f"- 本幕目标：{active_arc.get('arc_goal')}")
    if active_arc.get("central_tension"):
        lines.append(f"- 核心张力：{active_arc.get('central_tension')}")
    if active_arc.get("exit_conditions"):
        lines.append(
            "- 本幕走完的条件（状态级，不是某章某事件）："
            + render_inline(active_arc.get("exit_conditions"))
        )
    if sibling_arcs:
        future = [
            str(a.get("arc_name") or a.get("arc_id") or "")
            for a in sibling_arcs
            if a.get("arc_name") or a.get("arc_id")
        ]
        if future:
            lines.append(
                "- 后续幕（这一章不得提前兑现它们的重大战役或谜底）：" + "、".join(future)
            )
    return "\n".join(lines)


_AFFORDANCE_KIND_CN = {
    "exit": "出口 / 退路",
    "opportunity": "契机",
    "pressure": "压迫",
    "leverage": "筹码",
}


def _affordances_block(cb_dict: dict[str, Any]) -> str:
    """本章局面要素：摆在桌上的东西，**无序**，先碰哪个由这一回合决定。"""
    items = [a for a in (cb_dict.get("scene_affordances") or []) if isinstance(a, dict)]
    if not items:
        return ""
    lines = ["## 本章局面要素（无序：先碰哪个、什么时候碰，由这一回合的选择决定）"]
    for a in items:
        kind = str(a.get("kind") or "opportunity")
        label = str(a.get("label") or "").strip()
        detail = str(a.get("detail") or "").strip()
        trigger = str(a.get("trigger") or "").strip()
        if not label and not detail:
            continue
        line = f"- [{_AFFORDANCE_KIND_CN.get(kind, kind)}] {label or detail}"
        if label and detail:
            line += f"：{detail}"
        if trigger:
            line += f"（触发条件：{trigger}）"
        lines.append(line)
    if len(lines) == 1:
        return ""
    lines.append(
        "- 三条路必须**各自踩不同的要素**（硬闯出口 / 当面交涉 / 险中求变去摸契机），"
        "不要把同一个要素换三种措辞。"
    )
    lines.append("- 要素没有先后：这一回合就用掉出口也是合法的，作者想先谈也可以。")
    return "\n".join(lines)


#: 三种意图方向。导演台不再问「用哪种方式达成目标」，而是问「选哪条路」。
#: 三个方向各自有明确的收益与风险：激进换快但也加速恶化，试探换线索但可能
#: 错过逃生窗口，妥协保命但会被规则进一步绑定。
_INTENT_DIRECTIONS_BLOCK = """## 三种意图方向（三个方案各占一条，来源与代价必须不同）
- 激进破局：直接踩规则红线换取高收益。代价更重、时钟推得更快，但可能一步打开局面。
- 迂回试探：不正面接触，转而调查环境异常或试探边缘 NPC。拿到线索与秘密揭示，
  风险是错过逃生窗口、被对手发现。
- 妥协 / 另类脑洞：顺从对方的规则或用荒诞方式转移矛盾。保命、制造反差与荒诞感，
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
    scene_location: str = "当前场景",
    **kwargs: Any,
) -> DirectorOptionsOutputV3:
    """确定性兜底生成 3 个符合 Schema 的场景选项"""
    if chapter_blueprint is not None and not isinstance(chapter_blueprint, int):
        if isinstance(chapter_blueprint, ChapterBlueprint):
            estimated_turns = chapter_blueprint.estimated_turns
            if pending_waypoints is None:
                pending_waypoints = [
                    {"waypoint_id": a.affordance_id, "objective": a.label, "kind": a.kind}
                    for a in chapter_blueprint.scene_affordances
                    if a.affordance_id
                ]
        elif isinstance(chapter_blueprint, dict):
            estimated_turns = chapter_blueprint.get("estimated_turns", estimated_turns)
            if pending_waypoints is None:
                pending_waypoints = [
                    {
                        "waypoint_id": a.get("affordance_id") or "",
                        "objective": a.get("label") or a.get("detail") or "",
                        "kind": a.get("kind") or "opportunity",
                    }
                    for a in chapter_blueprint.get("scene_affordances") or []
                    if isinstance(a, dict)
                    and (a.get("affordance_id") or a.get("label") or a.get("detail"))
                ]

    if char_whitelist is None:
        char_whitelist = {}
        runtime_state = kwargs.get("runtime_state")
        if isinstance(runtime_state, RuntimeStateV2):
            for cid, c in runtime_state.world_snapshot.character_states.items():
                char_whitelist[cid] = getattr(c, "name", cid)

    c_ids = list(char_whitelist.keys())
    c1 = c_ids[0] if c_ids else "c1"
    c2 = c_ids[1] if len(c_ids) > 1 else "c2"
    c1_name = char_whitelist.get(c1, "主角")
    c2_name = char_whitelist.get(c2, "同行者")

    # 兜底选项不声明"踩中了哪个要素"：要素是机会，不是待办；让模型去填
    # `divergence.fulfills` 才是正事，兜底只给一句可用的局面描述。
    wp_obj = "本章局面里一个可以碰的要素"
    if pending_waypoints:
        first_wp = pending_waypoints[0]
        if isinstance(first_wp, dict):
            wp_obj = first_wp.get("objective", wp_obj)
        elif hasattr(first_wp, "objective"):
            wp_obj = getattr(first_wp, "objective", wp_obj)

    is_final = kwargs.get("is_final_turn", current_turn >= estimated_turns)

    # 兜底只给**轻意图**：三条路各自打算干什么、赌什么。不写结果、不写状态增量——
    # 旧版在这里把三套 state_deltas 全编出来，作者选一条，另外两条直接作废。
    def _opt(
        option_id: str,
        strategy_type: str,
        title: str,
        intent: str,
        risk: str,
        gap: str,
        tone: str,
    ) -> DirectorOptionV3:
        return DirectorOptionV3(
            option_id=option_id,
            strategy_type=strategy_type,  # type: ignore[arg-type]
            title=title,
            scene_location=scene_location,
            action_intent=intent,
            stakes_and_risk=risk,
            director_notes=DirectorNotesV3(information_gap=gap, tone_hint=tone),
        )

    return DirectorOptionsOutputV3(
        options=[
            _opt(
                "A",
                "advance_main",
                "试探摸清关键节点" if not is_final else "合力破局收紧局面",
                f"{c1_name}不正面硬碰，先借着现场掩护靠近「{wp_obj}」，想摸清对方到底盯着哪一处。",
                "摸清了就能抢先一步；但靠近的过程只要被看一眼，就等于把自己交到对方视野里。",
                f"{c1_name}掌握一部分{c2_name}不知道的信息，而{c2_name}只当成一场偶发状况。",
                "压低声音、动作收着，紧张里带一点自嘲。",
            ),
            _opt(
                "B",
                "conflict_escalation",
                "正面交锋突围险境",
                f"{c1_name}不等对方继续逼近，当场把局面掀开，正面撞上眼前那道压迫。",
                "撞开能抢到一步先手，但这一步同时也把退路往对方手里递了过去。",
                "对方明显预判了两人的走位，这份预判从哪来的，两人都还没有头绪。",
                "节奏突然加快，句子变短，喘息与动作压过对白。",
            ),
            _opt(
                "C",
                "humor_relief" if not is_final else "reversal",
                "虚张声势绝处逢生",
                f"{c1_name}顺着对方给的规矩往下说，用一层听起来很像样的说法把对方架住。",
                "说法立得住就能换来一次喘息；立不住，就把自己写成一笔要有人抵的账。",
                "对方以为主角手里有底牌，主角其实只靠临场硬撑。",
                "一本正经地胡说八道，越危险语气越稳。",
            ),
        ]
    )


def _knowledge_fact_keys(kstate: Any) -> list[str]:
    """一个角色已知事实的 key 清单。

    `facts` 有三种形状：`{key: {...}}` 字典、`[KnowledgeFact]` 列表、
    `[{"fact_key": ...}]` 字典列表。旧实现只认第一种，于是 dict 形态的
    runtime_state（断点恢复、脚本、测试）一进来就 `list.keys()` 崩掉。
    """
    facts = kstate.get("facts") if isinstance(kstate, dict) else getattr(kstate, "facts", None)
    if isinstance(facts, dict):
        return [str(key) for key in facts.keys()]
    keys: list[str] = []
    for fact in facts or []:
        key = fact.get("fact_key") if isinstance(fact, dict) else getattr(fact, "fact_key", None)
        if key:
            keys.append(str(key))
    return keys


def _runtime_blocks(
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
    chapter_pressure: ChapterPressure | None = None,
    strategy_block: str = "",
    rhythm_block: str = "",
    sandbox: Any = None,
    target_arc_id: str | None = None,
    played_beats: str = "",
    previous_tail: str = "",
) -> dict[str, str]:
    """把「选哪条路」需要的全部上下文摊成可拼装的块。

    选前选项与选后结算吃的是**同一份**上下文：分开拼一次，迟早出现
    "选项里说在墙根、结算时说在过秤房"这种两边对不上。
    """
    cb_dict = (
        chapter_blueprint
        if isinstance(chapter_blueprint, dict)
        else chapter_blueprint.model_dump()
    )
    c_dict = contract if isinstance(contract, dict) else (contract or {})
    c_dict = c_dict.model_dump(mode="json") if hasattr(c_dict, "model_dump") else c_dict

    # ---- 在场角色 / 关系 / 道具 ----
    characters_status: list[dict[str, Any]] = []
    rs_chars: dict[str, Any] = {}
    if isinstance(runtime_state, RuntimeStateV2):
        rs_chars = runtime_state.world_snapshot.character_states
        char_arc_progress = getattr(runtime_state.narrative_tracker, "character_arc_progress", {}) or {}
    else:
        ws = (runtime_state or {}).get("world_snapshot", {})
        rs_chars = ws.get("character_states", {})
        char_arc_progress = (runtime_state or {}).get("narrative_tracker", {}).get("character_arc_progress", {}) or {}

    bible_chars = (bible or {}).get("characters", []) or []
    bible_char_map = {
        c.get("character_id") or c.get("id"): c for c in bible_chars if isinstance(c, dict)
    }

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

    if isinstance(runtime_state, RuntimeStateV2):
        active_loc = f"{runtime_state.world_snapshot.active_location_id}（{runtime_state.world_snapshot.active_location_env}）"
        relationships = [r.model_dump() for r in runtime_state.world_snapshot.relationship_states]
        inventories = [i.model_dump() for i in runtime_state.world_snapshot.inventory_states]
        knowledge_keys = {
            cid: _knowledge_fact_keys(kstate)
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
        nt = (runtime_state or {}).get("narrative_tracker", {})
        active_loc = f"{ws.get('active_location_id', '')}（{ws.get('active_location_env', '')}）"
        relationships = ws.get("relationship_states", [])
        inventories = ws.get("inventory_states", [])
        knowledge_keys = {
            cid: _knowledge_fact_keys(kstate)
            for cid, kstate in (ws.get("knowledge_states") or {}).items()
        }
        committed_events = [
            e.get("summary", "") for e in nt.get("committed_events", []) if isinstance(e, dict)
        ]
        unlocked_guards = set(nt.get("unlocked_timeline_guards", []))

    all_tl_guards = c_dict.get("timeline_guards", []) or []
    locked_timeline_guards = [
        g for g in all_tl_guards
        if (g.get("guard_id") if isinstance(g, dict) else getattr(g, "guard_id", "")) not in unlocked_guards
    ]
    secrecy_guards = c_dict.get("secrecy_guards", []) or []
    style_guard = c_dict.get("style_and_tone_guard", {}) or {}

    # ---- 白名单 ----
    char_whitelist = {c["character_id"]: c["name"] for c in characters_status}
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

    # ---- 还没碰过的局面要素 ----
    fulfilled_ids = {str(x) for x in (completed_waypoint_ids or [])}
    if isinstance(runtime_state, RuntimeStateV2):
        for wp_item in runtime_state.narrative_tracker.current_chapter_waypoints:
            if getattr(wp_item, "fulfilled", False) or getattr(wp_item, "checked", False):
                fulfilled_ids.add(getattr(wp_item, "requirement_id", "") or "")
                fulfilled_ids.add(getattr(wp_item, "description", "") or "")
    else:
        for wp_item in ((runtime_state or {}).get("narrative_tracker", {}) or {}).get(
            "current_chapter_waypoints", []
        ):
            if isinstance(wp_item, dict) and (wp_item.get("fulfilled") or wp_item.get("checked")):
                fulfilled_ids.add(wp_item.get("requirement_id", "") or "")
                fulfilled_ids.add(wp_item.get("description", "") or "")
    fulfilled_ids.discard("")

    pending_waypoints = []
    for aff in cb_dict.get("scene_affordances") or []:
        if not isinstance(aff, dict):
            continue
        aid = str(aff.get("affordance_id") or "").strip()
        label = str(aff.get("label") or aff.get("detail") or "").strip()
        if not aid or not label or aid in fulfilled_ids or label in fulfilled_ids:
            continue
        pending_waypoints.append({
            "affordance_id": aid,
            "kind": aff.get("kind") or "opportunity",
            "label": label,
            "detail": aff.get("detail") or "",
            "trigger": aff.get("trigger") or "",
        })

    affordance_whitelist = {
        wp["affordance_id"]: wp["label"]
        for wp in pending_waypoints
        if wp.get("affordance_id") and wp.get("label")
    }

    clock_pressure = _clock_pressure_block(chapter_pressure, architecture)
    freedom_space = cb_dict.get("director_freedom_space", "允许自由设计破局手段与对峙走位")
    hook_requirement = (
        (cb_dict.get("commercial_guardrails") or {}).get("hook_requirement")
        or (cb_dict.get("exit_hook") or {}).get("hook_target")
        or "章末必须卡在一个因本章选择产生的更坏局面或强烈悬念瞬间"
    )

    arc_block = ""
    active_arc = resolve_active_arc(architecture, chapter_no, cb_dict, target_arc_id)
    if active_arc:
        later_arcs = [
            a
            for a in (architecture or {}).get("story_arcs", [])
            if isinstance(a, dict) and a.get("arc_id") and a.get("arc_id") != active_arc.get("arc_id")
        ]
        arc_block = build_arc_gravity_block(active_arc, sibling_arcs=later_arcs)

    sandbox_block = _sandbox_block(sandbox)
    affordances_section = _affordances_block(cb_dict)
    affordances_part = (affordances_section + chr(10) + chr(10)) if affordances_section else ""
    rhythm_section = (rhythm_block.strip() + chr(10) + chr(10)) if rhythm_block.strip() else ""

    decided = f"""{arc_block + chr(10) + chr(10) if arc_block else ""}{(strategy_block.strip() + chr(10) + chr(10)) if strategy_block.strip() else ""}{rhythm_section}{sandbox_block}## 回合调度坐标
- 当前进度：第 {chapter_no} 章《{chapter_title}》 | Turn {current_turn} / {estimated_turns}
- 本章自由发挥空间：{freedom_space}
- 章末钩子要求（只写标准，不写画面）：{hook_requirement}
- 桌上的局面要素（可以碰，也可以不碰）：{render_inline(pending_waypoints)}
{affordances_part}{_INTENT_DIRECTIONS_BLOCK}

## 当前实时世界状态（RuntimeState 快照）
- 当前地点与环境：{active_loc}
- 出场及关联人物状态（含当前弧光阶段）：{render_inline(characters_status)}
- 现有关系与道具：{render_inline({"relationships": rel_view, "inventories": inventories})}
- 各角色当前已知事实（fact_key）：{render_inline(knowledge_keys)}
- 外部时钟压力：{render_inline(clock_pressure)}

## 契约红线（不可违背）
- 尚未解锁的时间线禁区（若本回合触发则必须声明）：{render_inline(locked_timeline_guards)}
- 剧透保密锁（严禁提前透露）：{render_inline(secrecy_guards)}
- 文风与防 OOC 要求：{render_inline(style_guard)}

## 实体白名单（出现的 ID 必须严格来自这里）
- characters: {render_inline(char_whitelist)}
- threads: {render_inline(thread_whitelist)}
- foreshadows: {render_inline(foreshadow_whitelist)}
- affordances（踩中的要素填在 fulfills_affordance_ids）: {render_inline(affordance_whitelist)}

## 去重参考
- 本章前几回合已提交事件：{render_inline(committed_events)}
- 上一批已否决选项标题：{render_inline(rejected_option_titles or [])}
{(chr(10) + "## 本章已经演过的拍（三个方案都不得重演其中任何一件）" + chr(10) + played_beats.strip()) if played_beats and played_beats.strip() else ""}{(chr(10) + "## 上一拍怎么收的（三个方案的 action_intent 必须正面接住它收尾的提问或动作）" + chr(10) + previous_tail.strip()) if previous_tail and previous_tail.strip() else ""}
"""
    return {
        "context": decided,
        "pressure": "",
    }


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
    previous_tail: str = "",
    target_arc_id: str | None = None,
    chapter_pressure: ChapterPressure | None = None,
    strategy_block: str = "",
    rhythm_block: str = "",
    sandbox: Any = None,
) -> str:
    """选前「挑哪条路」的提示词：只要三条轻意图，不要状态增量。"""
    del chapter_pressure
    blocks = _runtime_blocks(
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
        strategy_block=strategy_block,
        rhythm_block=rhythm_block,
        sandbox=sandbox,
        target_arc_id=target_arc_id,
        played_beats=played_beats,
        previous_tail=previous_tail,
    )
    pressure_part = (chr(10) + pressure_block) if pressure_block else ""
    return (
        blocks["context"]
        + pressure_part
        + chr(10)
        + "请构思 3 条差异化推进路线 JSON（只写意图与赌注，不写结果、不写状态增量）。"
    )


def build_resolution_user_prompt(
    *,
    chapter_no: int,
    chapter_title: str,
    current_turn: int,
    estimated_turns: int,
    chapter_blueprint: ChapterBlueprint | dict[str, Any],
    runtime_state: RuntimeStateV2 | dict[str, Any],
    contract: StoryContractV2 | dict[str, Any],
    selected_option: DirectorOptionV3 | dict[str, Any],
    architecture: dict[str, Any] | None = None,
    bible: dict[str, Any] | None = None,
    completed_waypoint_ids: list[str] | None = None,
    chapter_pressure: ChapterPressure | None = None,
    pressure_canon: PressureCanon | None = None,
    strategy_block: str = "",
    rhythm_block: str = "",
    sandbox: Any = None,
    target_arc_id: str | None = None,
    played_beats: str = "",
) -> str:
    """选后结算的提示词：只推作者选中的这一条路。"""
    opt = (
        selected_option
        if isinstance(selected_option, dict)
        else selected_option.model_dump(mode="json")
    )
    blocks = _runtime_blocks(
        chapter_no=chapter_no,
        chapter_title=chapter_title,
        current_turn=current_turn,
        estimated_turns=estimated_turns,
        chapter_blueprint=chapter_blueprint,
        runtime_state=runtime_state,
        contract=contract,
        architecture=architecture,
        bible=bible,
        completed_waypoint_ids=completed_waypoint_ids,
        chapter_pressure=chapter_pressure,
        strategy_block=strategy_block,
        rhythm_block=rhythm_block,
        sandbox=sandbox,
        target_arc_id=target_arc_id,
        played_beats=played_beats,
    )
    pressure_part = (
        chr(10)
        + build_l2_block(
            chapter_pressure,
            pressure_canon,
            chapter_text=chapter_context_text(chapter_blueprint),
            # 选后只有一条路：让模型在牌里挑一张，而不是"三个方案各用一张"。
            single=True,
        )
    ) if chapter_pressure is not None else ""
    return (
        blocks["context"]
        + pressure_part
        + chr(10)
        + "## 作者选定的这条路（只推这一条，不要顺手写别的）"
        + chr(10)
        + render_inline(opt)
        + chr(10)
        + chr(10)
        + "请把这条路推演成一次可写的场景，输出 TurnResolution JSON："
    )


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
    #: 上一拍互动片段的收尾（末两句）。三个选项必须接住这个提问 / 动作。
    previous_tail: str = "",
) -> DirectorOptionsOutputV3:
    """选前：3 条轻意图。

    只输出 `option_id / strategy_type / title / scene_location / action_intent /
    stakes_and_risk / director_notes`。旧版在这里同时推演 A/B/C 三套 beat、代价与
    状态增量，作者只选一条，另外两条直接作废——那个设计既慢也让同一件事在一个
    JSON 里被写成四遍。状态增量改到 `resolve_turn_v3` 里只对选中的那条算一次。

    `convergence` 保留在签名里只为兼容调用方：选前不再判定"收不收得住"，
    那是结算与收尾层的事。
    """
    del convergence, project_id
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
        played_beats=played_beats,
        target_arc_id=target_arc_id,
        strategy_block=strategy_block,
        rhythm_block=rhythm_block,
        sandbox=sandbox,
        previous_tail=previous_tail,
    )

    response: GatewayResponse | None = None
    extra = ""
    errors: list[str] = []
    for attempt in range(2):
        try:
            task_name = f"构思剧情走向 (Director v3.0 Turn {current_turn}/{estimated_turns})"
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
                prompt_version="v4.0",
                temperature=0.75,
                max_tokens=4096,
                response_format={"type": "json_object"},
                schema_validator=DirectorOptionsOutputV3,
            )
            if response and response.parsed_json:
                output = (
                    response.parsed_json
                    if isinstance(response.parsed_json, DirectorOptionsOutputV3)
                    else DirectorOptionsOutputV3.model_validate(response.parsed_json)
                )
                errors = validate_option_intents(list(output.options))
                if not errors:
                    return output
                logger.info("director: 三条路线不合格（%s 处），回灌重试：%s", len(errors), "；".join(errors[:4]))
                extra = (
                    "\n\n【重试】上一次的三条路有以下问题，请重新构思并输出完整 JSON：\n- "
                    + "\n- ".join(errors)
                )
                continue
        except Exception as exc:  # noqa: BLE001
            logger.warning("模型生成 Director v3 选项失败: %s", exc)
            if not (response and response.provider == "fake"):
                raise HardValidationFailed(f"场景导演台: 模型生成场景方案选项失败: {exc}，请重试")

        if not (response and response.provider == "fake"):
            raise HardValidationFailed("场景导演台: 模型未返回有效场景方案选项，请重试")
        break

    if errors:
        raise HardValidationFailed(
            "场景导演台: 三条路在意图或赌注上过于雷同，已连续两次打回：\n- "
            + "\n- ".join(errors[:4])
        )

    # 真实模型不走假数据兜底：网关重试耗尽后直接抛错，让作者看到"这次没成、重试"。
    # 只有 fake provider（测试替身）在刻意没给 fallback 时才回退到确定性结构。
    char_whitelist = {}
    if bible and bible.get("characters"):
        for c in bible["characters"]:
            if isinstance(c, dict):
                cid = c.get("character_id") or c.get("id") or "char_mc"
                char_whitelist[cid] = c.get("name", "主角")
    if not char_whitelist:
        char_whitelist = {"char_mc": "主角", "char_partner": "搭档"}
    return _fallback_director_options(
        chapter_blueprint=chapter_blueprint,
        current_turn=current_turn,
        estimated_turns=estimated_turns,
        char_whitelist=char_whitelist,
        scene_location=(chapter_blueprint if isinstance(chapter_blueprint, dict) else chapter_blueprint.model_dump()).get("entry_premise", "本章开篇处境"),
    )


async def resolve_turn_v3(
    session: AsyncSession,
    *,
    chapter_no: int,
    chapter_title: str,
    current_turn: int,
    estimated_turns: int,
    chapter_blueprint: ChapterBlueprint | dict[str, Any],
    runtime_state: RuntimeStateV2 | dict[str, Any],
    contract: StoryContractV2 | dict[str, Any],
    selected_option: DirectorOptionV3 | dict[str, Any],
    architecture: dict[str, Any] | None = None,
    bible: dict[str, Any] | None = None,
    completed_waypoint_ids: list[str] | None = None,
    user_id: str | None = None,
    chapter_pressure: ChapterPressure | None = None,
    pressure_canon: PressureCanon | None = None,
    played_beats: str = "",
    target_arc_id: str | None = None,
    strategy_block: str = "",
    rhythm_block: str = "",
    sandbox: Any = None,
) -> TurnResolutionV3:
    """选后：只把选中的这一条路推演成 beat + 单线状态增量。

    为什么和选项分成两次调用：三项里只有一项会被执行，另外两项的 beat 与
    `state_deltas` 在选前算出来就是纯浪费（自由输入时 100% 浪费）。而把
    「打算干什么」与「真的发生了什么」分开写，也从结构上堵住了选前剧透结局。
    """
    user_prompt = build_resolution_user_prompt(
        chapter_no=chapter_no,
        chapter_title=chapter_title,
        current_turn=current_turn,
        estimated_turns=estimated_turns,
        chapter_blueprint=chapter_blueprint,
        runtime_state=runtime_state,
        contract=contract,
        selected_option=selected_option,
        architecture=architecture,
        bible=bible,
        completed_waypoint_ids=completed_waypoint_ids,
        chapter_pressure=chapter_pressure,
        pressure_canon=pressure_canon,
        strategy_block=strategy_block,
        rhythm_block=rhythm_block,
        sandbox=sandbox,
        target_arc_id=target_arc_id,
        played_beats=played_beats,
    )
    try:
        response = await model_gateway.chat_completion(
            node="director",
            task_name=f"推演本回合走向 (Turn Resolver {current_turn}/{estimated_turns})",
            messages=[
                {"role": "system", "content": RESOLUTION_SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            session=session,
            user_id=user_id,
            prompt_template="director_resolution_v1",
            prompt_version="v1.0",
            temperature=0.7,
            max_tokens=4096,
            response_format={"type": "json_object"},
            schema_validator=TurnResolutionV3,
        )
        if response and response.parsed_json:
            return (
                response.parsed_json
                if isinstance(response.parsed_json, TurnResolutionV3)
                else TurnResolutionV3.model_validate(response.parsed_json)
            )
        if response is not None and response.provider == "fake":
            return _fallback_resolution(selected_option)
    except Exception as exc:  # noqa: BLE001
        logger.warning("模型推演本回合结算失败: %s", exc)
        raise HardValidationFailed(f"场景导演台: 推演本回合结算失败: {exc}，请重试") from exc
    raise HardValidationFailed("场景导演台: 模型未返回有效的本回合结算 JSON，请重试")


def _fallback_resolution(selected_option: Any) -> TurnResolutionV3:
    """**仅 fake provider（测试替身）**使用：把选中的意图展开成结构。

    生产路径不走这里：真实模型的失败由网关重试，重试耗尽后 `resolve_turn_v3`
    直接抛 `HardValidationFailed`，不会拿这个函数编一份"看起来成功"的结算。
    """
    opt = (
        selected_option
        if isinstance(selected_option, dict)
        else selected_option.model_dump(mode="json")
    )
    intent = str(opt.get("action_intent") or "顺着这条路往前推")
    place = str(opt.get("scene_location") or "当前场景")
    return TurnResolutionV3(
        outcome="partial_success",
        scene_beats=[
            SceneBeat(beat_no=1, action=intent, weight=2),
            SceneBeat(beat_no=2, action=f"{place}的局势因此变动，原来的退路少了一条。", weight=2),
            SceneBeat(beat_no=3, action="这一步只换来一次喘息，新的麻烦已经在眼前。", weight=1),
        ],
        end_state=f"{place}：退路少了一条，麻烦还在眼前",
        draft_deltas=DraftDeltasV3(
            timeline_event_summary=f"{place}：{intent[:40]}",
            cost_paid=CostPaidV3(summary="用掉了一次机会，也留下了一处痕迹。", irreversible=False),
        ),
    )


def settlement_deltas(draft: DraftDeltasV3) -> StateDeltasV3:
    """把结算期的 `draft_deltas` 转成状态引擎吃的 `StateDeltasV3`。

    结算模型有意**不给**好感度 / 信任度 / 推进百分比：那几个数字在选前算不出来，
    选了以后也只是编出来的。这里只做一处确定性的映射——`condition_changes` 里的
    第一句当作体感变化写进 `emotional_state` 的补充位，其余交给正文与对账。
    """
    rel_updates: list[RelationshipUpdateV3] = []
    for rel in draft.relationship_updates:
        ids = [str(x) for x in (rel.character_ids or [])]
        if len(ids) != 2:
            continue
        rel_updates.append(
            RelationshipUpdateV3(
                character_ids=[ids[0], ids[1]],
                affinity_delta=0,
                trust_delta=0,
                new_dynamic=rel.new_dynamic,
            )
        )
    char_updates: list[CharacterUpdateV3] = []
    for cu in draft.character_updates:
        physical = "；".join(c for c in (cu.condition_changes or []) if str(c).strip())
        char_updates.append(
            CharacterUpdateV3(
                character_id=cu.character_id,
                status=cu.status,
                emotional_state=cu.emotional_state,
                location_name=cu.location_name,
                **({"physical_condition": physical} if physical else {}),
            )
        )
    inv_ops: list[InventoryOpV3] = []
    for op in draft.inventory_ops:
        if op.action not in ("gain", "lose", "use", "transfer"):
            # `pledge`（押上）不是库存流转：道具还在手上，只是变成了凭据。
            # 不往库存里写，避免把抵押当成"用掉了"。
            continue
        inv_ops.append(op)
    thread_updates: list[ThreadProgressUpdateV3] = []
    for tp in draft.thread_progress_updates:
        if not str(tp.thread_id or "").strip():
            continue
        # 只带一句话，不带百分比：章中的"进度 0.34"是编的。
        thread_updates.append(
            ThreadProgressUpdateV3(thread_id=tp.thread_id, update=str(tp.update or "").strip())
        )
    return StateDeltasV3(
        character_updates=char_updates,
        relationship_updates=rel_updates,
        inventory_ops=inv_ops,
        # 只保留「这一拍正文里真的写出来的情报」：fact 为空或 fact_key 为空
        # 的条目是模型占位，落进运行时状态就是「还没写出来就已被知晓」。
        knowledge_gains=[
            kg
            for kg in draft.knowledge_gains
            if str(kg.fact or "").strip() and str(kg.fact_key or "").strip()
        ],
        thread_progress_updates=thread_updates,
        foreshadow_ops=list(draft.foreshadow_ops),
        unlocks_guard_ids=list(draft.unlocks_guard_ids),
        timeline_event_summary=str(draft.timeline_event_summary or "").strip(),
    )


def apply_resolution_v3(
    state: RuntimeStateV2,
    resolution: TurnResolutionV3,
    *,
    scene_location: str | None = None,
    bible: dict[str, Any] | None = None,
    chapter_no: int = 1,
) -> RuntimeStateV2:
    """执行一次选后结算：把 draft_deltas 落到 RuntimeState。"""
    return apply_state_deltas_v3(
        state,
        settlement_deltas(resolution.draft_deltas),
        scene_location=scene_location,
        bible=bible,
        chapter_no=chapter_no,
    )


def _coerce_resolution(value: Any) -> TurnResolutionV3 | None:
    """把请求里传来的结算值解析成 `TurnResolutionV3`。

    `scene_beats` 现在是结构化列表：字符串与 `SceneBeat` 都能被 Pydantic
    正常校验。认不出来就返回 None，让调用方重新推演一次，不编结果。
    """
    if value is None:
        return None
    if isinstance(value, TurnResolutionV3):
        return value
    data = value.model_dump(mode="json") if hasattr(value, "model_dump") else value
    if not isinstance(data, dict):
        return None
    try:
        return TurnResolutionV3.model_validate(data)
    except Exception:  # noqa: BLE001 - 坏结构退回"重新推演"
        return None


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

    # 5. 剧情线推进
    for tp in deltas.thread_progress_updates:
        thread = nt.threads.get(tp.thread_id) if nt else None
        if thread is None:
            continue
        if tp.update:
            thread.updates.append(tp.update)
            # 快照是 JSONB，一本 300 章的书不该为一条线攒下上千句话。
            del thread.updates[:-20]
            if thread.state == "open":
                thread.state = "advancing"
        # 百分比只在真的有人量出来时（旧响应 / 精确对账）才写
        if tp.new_progress is not None:
            thread.progress = tp.new_progress

    # 6. 伏笔操作
    for fo in deltas.foreshadow_ops:
        if nt and fo.foreshadow_id in nt.foreshadows:
            fs = nt.foreshadows[fo.foreshadow_id]
            if fo.action == "plant":
                fs.status = "active"
            elif fo.action in ("reveal", "close"):
                fs.status = "closed"
                fs.status = "closed"

    # 7. 岔口标记：没有路标了，`fulfills_waypoint_ids` 只剩旧响应的兜底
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
