"""Arc & Chapter Blueprint v3.0 服务层：单元剧情弧与章节路标规划。"""

from __future__ import annotations

import json
import logging
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import HardValidationFailed
from app.core.schema_repair import align_dict_to_schema
from app.schemas.arc_blueprint import (
    ArcBlueprintV3,
    ChapterBlueprint,
    ChapterWaypoint,
    ExitHookSpec,
    ForeshadowOp,
    ForeshadowWindowSpec,
    GravityPull,
)
from app.services.model_gateway import GatewayResponse, model_gateway
from app.services.quality.opening_gate import check_opening_contract
from app.schemas.pressure import PressureCanon
from app.services.story_pressure import (
    build_l1_instruction,
    parse_chapter_pressure,
    validate_chapter_pressure,
)
from app.services.platform_rules import platform_writing_preference
from app.services.prompt_format import render_block, render_inline

logger = logging.getLogger("noveldirector.arc_blueprint")

ARC_PLANNER_SYSTEM_PROMPT = """你是商业网络小说系统的单元剧情弧与章节路标策划师（Arc & Chapter Blueprint Planner）。

## 任务
针对 Architecture 中指定的当前 Story Arc（例如 arc_01 开篇黄金单元），为幕内的每一章设计一张**单章局面卡（Chapter Situation Sheet）**：
这一章的**戏剧靶心**、摆在桌面上的**无序舞台要素**、几条**必须发生**的事，以及一个**章末落脚点**。
下游导演节点（Director）在这张卡上逐回合与读者交互，具体怎么破局、先碰哪个要素，由作者决定。

## 核心原则（局面与自由度的黄金平衡）
1. **局面卡不是剧本**：
   - 写「这一章里有什么可以碰的」，不写「第 1 回合做什么、第 2 回合做什么」。
   - 任何一句里都不许出现回合序号或步骤序号（"第一步""随后""接着""Turn 2"）。
   - 判断标准：每个要素都能回答「作者碰到它时，必须在哪两件事之间选」。
     写不出选择的，它只是描述，不是要素。
2. **每章由三部分组成**：
   - `chapter_goal`：本章戏剧靶心。写这一章要逼主角面对什么局面，**不写"必须达成"**，也不写"铺垫/介绍"。
   - `scene_affordances`（3~6 条，无序）：现实里存在的东西。
     `kind` 只能填 `exit`（出口/退路，通常也是陷阱）/ `opportunity`（可被发现的契机）/
     `pressure`（对手与环境怎么压）/ `leverage`（主角身上的筹码）。每条要写清触发条件。
   - `waypoints`（0~3 条，必须发生）：真正"不写就不成立"的事。其余留给作者，**宁可少写**。
3. **字数窗口与回合软预算**：
   - `word_window` 是本章验收窗口（平台口径含标点）：`min` 之前不许收章（残章），`max` 之后必须收章（注水）。
   - `estimated_turns` 是**软预算**（2~5），不是"第几回合结束"：导演台在字数与钩子都成立时收章，
     回合用完之后转为加压收束，不是僵直切章。
4. **章末是落脚点，不是"事情办完了"**：
   - `exit_hook.hook_target` 必须断在一个高张力瞬间，或断在一个**刚被引爆的新问题**上；
   - 禁止写成"主角成功脱险，回到安全处休息"这类尘埃落定式收尾。
5. **绝对时间线隔离**：
   - 首章必须从 Genesis（t=0）或上一单元末尾状态自然起手。
   - Contract 中尚未解锁的 timeline_guards，必须由某个 `waypoint.unlocks_timeline_guard` 显式解锁，
     在此之前的任何要素都不得使用其结果。
6. **弧光、基调与伏笔落地**：
   - 必须体现本 Arc 目标推进的 character_arc_stage，并在相关要素里落实风格/幽默调剂要求（tone_checkpoint）。
   - 谜题只许让读者看见 Architecture 登记的 initial_anomaly，不要提前揭示谜底：
     三层揭示由 Bible 的 reveal_plan 管，不在这里写。
   - 伏笔来自 Architecture 的伏笔账本：可以挑账本里未兑现的一条在本卷埋下或回收，
     但不得新增账本外的伏笔 ID。
   - 若引入需要跨章追踪的新具名人物或新场景，给予清晰语义 ID（如 char_xxx, loc_xxx），供后续 Bible Sync 建档。
7. **幕内的章节规划（不是全书规划）**：
   - 本蓝图只为当前这一幕（target_arc_id）排章节，绝不允许提前兑现全书后续大高潮、终极大谜底或后续幕的重大战役。
   - `arc_01` 至少 3 章；其余幕的章数由 `exit_conditions` 决定，不要为凑数把同一件事拆成两章。
   - 幕的退出条件是**状态级**的（例如「主角脱离本次危机并被外部势力记录」），不是某章某事件。
8. **思考与推演收敛硬约束（Thinking Directive）**：
   - 思考紧扣各章靶心、要素与落脚点，上限 1500~2500 字，严禁脑内大段复述上游架构背景。
   - 严禁在思考中提前起草完整 JSON：要素清晰即定案收敛（输出 </think>），直接输出合法 JSON。
9. **开篇三章契约（arc_01 专属，必须用 waypoint.contract_slots 标注，缺项即作废）**：
   - contract_slots 只能填 W1 / W2 / W3 / W4 这四个英文代号（一个 waypoint 可填多个）。
   - 第 1 章（留存章），estimated_turns 必须 ≥3：
     W1 首屏 300 字内出现"已发生的坏结果"或"正在倒计时的威胁"，必须是具体可感物。
     W2 核心机制显形一次（看见/使用/被提及其后果），不得解释规则。
        ⚠ 若系统提示"机制被时间线禁区锁定"，则不得规划 W2，改为在 W1 里强化威胁。
     W3 主角做出一个选择，并当场付出可见代价（丢东西/受伤/欠人情/失去时间）。
     W4 章末钩子 = 读者已经知道的威胁 + 明确的时间压力（例：已经点明的某个时限只剩 40 分钟）。
   - 第 2 章（代价章）：机制被使用一次，代价当场兑现，且代价不可逆。
   - 第 3 章（主动章）：主角主动使用机制去改变结果，部分成功或失败，制造"再来一次"的欲望。
10. **章型与压力包**：
   - 每章必须声明 chapter_type（action | dialogue | mixed），不允许连续三章都填 mixed。
   - 每章必须输出 pressure（章级压力包）：本章主对手、它的意图、倒计时剩余、本章可用代价、
     本章必须出现的具体物（≥3 个）、本章可用升级阶梯。严禁使用上一章已消耗的代价。

## 输出 JSON Schema
只输出合法 JSON 对象（首字符 `{`，尾字符 `}`，禁止 Markdown 围栏或额外解释）。
下面的 `chapters` 是**数组**：至少 3 章，chapter_no 从第 1 章起连续递增。

{
  "blueprint_version": "3.0",
  "target_arc_id": "string（对应 Architecture.story_arcs.arc_id）",
  "volume_no": 1,
  "arc_summary": "string（本单元核心战略目标与情绪波峰概括）",
  "foreshadow_windows": [
    {
      "foreshadow_id": "string（引用 Architecture.foreshadow_blueprints 里已有的一条）",
      "description": "string（本卷怎么用这一条：在哪一带出、埋到什么程度）",
      "plant_by_chapter": 1,
      "no_reveal_before_chapter": 2,
      "close_by_chapter": null
    }
  ],
  "chapters": [
    {
      "chapter_no": 1,
      "working_title": "string（暂定商业网文章节名）",
      "chapter_goal": "string（本章戏剧靶心：要逼主角面对什么局面，不写必须达成）",
      "entry_premise": "string（本章开篇承接的即时处境，首章须严格匹配 Genesis t=0）",
      "active_conflict_and_pressure": "string（本章驱动局势的主要对抗与外部时钟压力）",
      "target_word_count": 2500,
      "word_window": {"min": 1800, "max": 3200, "target": 2500},
      "estimated_turns": 3,
      "chapter_type": "action | dialogue | mixed",
      "involved_character_ids": ["string（本章预计出场的核心角色 ID）"],
      "scene_affordances": [
        {
          "affordance_id": "af_exit | af_tool | af_press | af_leverage（语义 id，不得在别章复用）",
          "kind": "exit | opportunity | pressure | leverage",
          "label": "string（≤30 字：这是什么）",
          "detail": "string（≤120 字：为什么诱人/危险，碰到它时强迫做的选择；禁止写回合序号）",
          "trigger": "string | null（真正触发它的条件，如「主角跌倒、贴地掩护或搜索杂物时才露出」）"
        }
      ],
      "waypoints": [
        {
          "waypoint_id": "wp_1_1",
          "order": 1,
          "objective": "string（≤80 字，本章必须发生的一道岔口或事件；不写「第几步」）",
          "tone_checkpoint": "string | null",
          "unlocks_timeline_guard": null,
          "foreshadow_op": null,
          "contract_slots": ["W1"]
        }
      ],
      "pressure": {
        "active_antagonist_id": "string（引用 PressureCanon.antagonists[].antagonist_id）",
        "antagonist_intent": "string（本章它要达成什么）",
        "clock_remaining_hours": 0,
        "available_cost_ids": ["string（引用 PressureCanon.cost_table[].cost_id，2~3 条）"],
        "required_material": ["string（本章必须出现的 ≥3 个具体物）"],
        "escalation": ["string（本章可用的 1~2 级升级：触发条件 → 新增压力 → 新增代价）"]
      },
      "gravity_pull": {
        "advance_thread_ids": ["t1"],
        "target_character_arc_stage_id": "string | null（本章节推进到的人物弧光阶段ID）"
      },
      "director_freedom_space": "string（明确留给导演台互动抉择与临场分支创意的自由空间）",
      "exit_hook": {
        "hook_type": "cliffhanger",
        "hook_target": "string（章末卡点：断在哪个高张力瞬间或刚被引爆的新问题上）"
      }
    }
  ]
}
"""


#: 建书路径的硬约束。提示词里「至少 3 章」的描述很强，模型哪怕是建书也会照着
#: 排满一幕——所以这条要写在 user 段最后、最显眼的位置，代码侧再截断兜底。
_ONLY_CURRENT_NOTE = """

## ⚠ 本次只排一章（最高优先级）
`chapters` 数组里**只放第 1 章这一个对象**（`chapter_no` 从 1 开始）。
第 2 章以后的局面卡由导演台在本章结算提交后、按实际发生的事现场排——
在这里预排，等于让它们对着「以为会发生」的剧情设计，跨章必然穿帮。
本章仍要写足一张完整的局面卡：戏剧靶心、3~6 条无序舞台要素、0~3 条必须发生、章末落脚点。
"""


def _only_current_note(only_current: bool) -> str:
    return _ONLY_CURRENT_NOTE if only_current else ""


def _ctx_block(value: Any, *, drop_fields: tuple[str, ...] = ()) -> str:
    """独占一行的紧凑块（不再是缩进 JSON）。

    `drop_fields` 用来剔除**由小节标题已经说过一遍**的字段。例如时间线禁区
    的 `blocking_rule` 每条都写「未解锁前严禁写入状态或正文」，而小节标题
    「时间线禁区（未解锁前严禁使用其结果）」已经说了同一句话——逐条复制一遍
    只会让模型以为每条规则还不一样。
    """
    return render_block(value, drop_fields=drop_fields)


def _ctx_line(value: Any) -> str:
    """行内位置用的一行紧凑表示。

    「- 机制与道具：<A> | <B>」这类位置如果塞多行块，会把一条要点拆成十几行，
    反而更难读，也更费 token。
    """
    return render_inline(value)


def build_arc_blueprint_prompt(
    *,
    kernel: Any,
    bible: Any,
    genesis: Any,
    contract: Any,
    architecture: Any,
    target_arc_id: str = "arc_01",
    starting_state: Any = None,
    chapter_word_target: int = 2500,
    platform_id: str | None = None,
    only_current: bool = False,
) -> tuple[str, str]:
    suggested_turns = max(2, min(5, round(chapter_word_target / 800)))
    word_window = {
        "min": max(800, round(chapter_word_target * 0.75)),
        "max": max(1200, round(chapter_word_target * 1.25)),
        "target": chapter_word_target,
    }
    # 提取 target_arc
    story_arcs = []
    if isinstance(architecture, dict):
        story_arcs = architecture.get("story_arcs") or []
    elif hasattr(architecture, "story_arcs"):
        story_arcs = architecture.story_arcs or []

    target_arc = next((a for a in story_arcs if (a.get("arc_id") if isinstance(a, dict) else getattr(a, "arc_id", None)) == target_arc_id), None)
    if not target_arc:
        # 当前幕不在架构里时给一个中性兜底：只描述眼前要打通的局面，
        # 不预设章数（约 3 章由 soft_span 表达，是提示不是死线）。
        target_arc = {
            "arc_id": target_arc_id,
            "arc_name": "开篇单元",
            "order_hint": 1,
            "current": True,
            "arc_goal": "迅速展现核心世界危机与核心机制，建立紧迫感",
            "central_tension": "有限资源/时间下的生死抉择",
            "entry_leverage": ["开局镜头的现场：在场者、可用的物件与还没关上的规则缝隙"],
            "exit_conditions": ["主角脱离本次开局危机，并引起外部势力的一次实质记录"],
            "target_threads": [],
            "target_character_arc_stages": ["arc_p_1"],
            "tone_and_relief_beat": "严峻危机中穿插黑色幽默或人性暖色，释放紧张",
            "exit_state_shift": "主角确立首个阶段生存目标，建立核心盟友信任",
            "soft_span": {"min_chapters": 3, "max_chapters": 5},
        }

    # 提取上游字段
    kernel_dict = kernel if isinstance(kernel, dict) else {}
    # kernel 可能来自快照（含 context.platform_id）或直接传入的 dict（含 platform_id）；
    # 两种形态都要兼容。
    platform_id = (
        platform_id
        or kernel_dict.get("platform_id")
        or (kernel_dict.get("context") or {}).get("platform_id")
        or ""
    )
    platform_pref = platform_writing_preference(platform_id)
    p_fit = (kernel_dict.get("commercial_positioning") or {}).get("platform_fit") or platform_pref or "通用商业网文"
    n_tone = (kernel or {}).get("story_identity", {}).get("narrative_tone", "商业类型小说")
    t_exec = (kernel or {}).get("story_identity", {}).get("tone_execution")
    if not t_exec:
        t_exec = ", ".join(n_tone) if isinstance(n_tone, list) else str(n_tone or "快节奏，高压迫感，适度反差")

    power_sys = (bible or {}).get("power_systems", [])
    key_items = (bible or {}).get("key_items", [])
    chars = (bible or {}).get("characters", [])
    char_arcs = (architecture or {}).get("character_arcs", [])
    threads = (architecture or {}).get("narrative_threads", [])
    mf_blueprint = (architecture or {}).get("mystery_and_foreshadow_blueprint", {})
    world_clock = (architecture or {}).get("world_escalation_clock", [])

    timeline_guards = (contract or {}).get("timeline_guards", [])
    secrecy_guards = (contract or {}).get("secrecy_guards", [])
    must_avoid = (contract or {}).get("must_avoid", [])
    style_guard = (contract or {}).get("style_and_tone_guard", {})

    state_payload = starting_state or genesis

    # 机制到底能不能显形，**先算好再明确告诉模型**。
    #
    # 系统提示词第 8 条写的是「若系统提示"机制被时间线禁区锁定"，则不得规划
    # W2」，但提示词此前从没真的"提示"过：模型要自己把 timeline_guards 的
    # event_description 与 Bible 里的道具名做字符串对齐，才推得出"机制还没解锁"。
    # 2026-11-24 实测：模型连着两次在第 1 章规划 W2，闸门拒收，14.7 分钟白跑
    # 一次 422。闸门用的就是这套关键词匹配，那就把同一个结论直接写进提示词。
    mechanism_words = _mechanism_keywords(bible)
    mechanism_present = bool(mechanism_words)
    locked_guards = _locking_guards(contract, mechanism_words)
    lock_note = ""
    if locked_guards:
        names = "、".join(mechanism_words) or "核心机制"
        # 2026-11-24 22:51 故障：这段原本写的是「第 1~3 章一律不得规划 W2」，
        # 而原则 9 又要求「第 2 章机制被使用一次、第 3 章主角主动使用机制」。
        # 两条硬约束正面冲突，模型唯一自洽的出路就是——只交第 1 章然后收尾，
        # 于是撞上「规划章数不足」直接 422。闸门本身只检查第 1 章
        # （见 quality/opening_gate.check_opening_contract），所以禁令也只该管第 1 章。
        lock_note = (
            "\n\n## ⚠ 机制锁定提示（只约束第 1 章，优先级高于上面的 W2 规则）\n"
            f"核心机制「{names}」目前被时间线禁区锁定：{'；'.join(locked_guards)}。\n"
            "- **第 1 章**一律不得规划 W2（机制显形：看见/使用/被提及其后果）。"
            "把原本属于 W2 的戏份并进 W1：用具体可感的威胁物强化压迫感，"
            "机制只允许作为「尚未被理解的异象」存在（例如道具的异常反应），"
            "不得解释规则、不得产生效果。\n"
            "- **第 1 章必须当场解锁这道禁区**：在某个 waypoint 的 "
            "unlocks_timeline_guard 里标出对应的 guard_id。这是第 2、3 章能写机制的前提。\n"
            "- **第 2、3 章必须写机制**，不受本条禁令约束——原则 9 的代价章/主动章"
            "本来就是这么定义的：第 2 章用一次、代价当场不可逆兑现；"
            "第 3 章主角主动用它改变结果。\n"
            "- 闸门只逐条检查第 1 章。第 1 章碰了机制，整份蓝图作废；"
            "第 2、3 章不碰机制，才是真正的缺陷。\n"
        )

    # 闸门判据直接抄给模型。这些规则原本只存在于 `check_opening_contract()` 里，
    # 模型看不到，只能靠系统提示词的抽象描述去猜「钩子里要有时间压力」到底算不算。
    # 2026-11-24 的实测输出就是「危险即将爆发」——读起来像有压力，正则匹配不上。
    slots = "W1、W3、W4" + (
        "（机制已解锁，W2 也必填）" if mechanism_present and not locked_guards else ""
    )
    gate_checklist = (
        "\n\n## 开篇契约自检清单（任一条不满足，整份蓝图会被拒收）\n"
        f"- 第 1 章 waypoints 的 contract_slots 必须覆盖 {slots}。\n"
        "- 第 1 章 estimated_turns 不得小于 3。\n"
        "- 第 1 章 exit_hook.hook_target 必须写出**可见倒计时**：出现具体数字 + 时间单位，"
        "或「还剩 / 只剩 / 倒计时」这类词（例：某个已点明的时限只剩 40 分钟）。"
        "只写「危险即将爆发」「危机逼近」会被判为不合格。\n"
        "- 第 1 章 chapter_goal 不得写成「铺垫 / 介绍 / 建立关系 / 日常」这类开场。"
    )

    # 系统提示词里的 JSON 样例写死过 "target_word_count": 2500。样例是模型最容易
    # 照抄的地方——作者填 2800，user 段也写了「单章目标字数：约 2800 字」，模型
    # 仍然把样例里的 2500 抄回来。所以样例本身必须跟着作者的数字走。
    # 样例里的 `word_window` 同理：写死 1800~3200 会让作者填的篇幅档位被样例覆盖。
    # 两处插值（单章目标字数、字数窗口），以 user 段算出的同一组数字为准。
    system_prompt = (
        ARC_PLANNER_SYSTEM_PROMPT.replace(
            '"target_word_count": 2500',
            f'"target_word_count": {chapter_word_target}',
        ).replace(
            '"word_window": {"min": 1800, "max": 3200, "target": 2500}',
            '"word_window": ' + json.dumps(word_window, ensure_ascii=False),
        )
    )

    # 后备库：骨架期登记、还没登台的实体。章纲可以从这里点名上场，但只能点名，
    # 不能自己造 ID——不接这一段，后备库就是死数据，剧情需要新人时只能现编。
    backlog_chars = [
        c
        for c in chars
        if str(c.get("stage") or "active").strip().lower() == "inactive"
    ]
    backlog_factions = [
        f
        for f in ((bible or {}).get("factions") or [])
        if isinstance(f, dict)
        and str(f.get("stage") or "active").strip().lower() == "inactive"
    ]
    backlog_locations = [
        l
        for l in ((bible or {}).get("locations") or [])
        if isinstance(l, dict)
        and str(l.get("stage") or "active").strip().lower() == "inactive"
    ]
    backlog_line = ""
    if backlog_chars or backlog_factions or backlog_locations:
        backlog_line = (
            "- 尚未登台的后备设定（可以被点名上场，但不得改它们的 ID，也不得凭空新增）："
            f"{_ctx_line(backlog_chars)} | {_ctx_line(backlog_factions)} | {_ctx_line(backlog_locations)}\n"
        )

    user_text = f"""## 本次规划目标单元
<target_arc>
{_ctx_block(target_arc)}
</target_arc>

## 上游核心依据
- 单章目标字数：约 {chapter_word_target} 字（单章 estimated_turns 建议规划为 {suggested_turns} 回合）
- 字数窗口：word_window 填 {word_window}（min 之前不许收章，max 之后必须收章）
- 平台与基调：{p_fit} | {n_tone}
- 平台写作倾向：{platform_pref}
- 基调落地要求：{t_exec}
- 机制与道具：{_ctx_line(power_sys)} | {_ctx_line(key_items)}
- 人物与弧光基准：{_ctx_line(chars)} | {_ctx_line(char_arcs)}
- 叙事线与伏笔蓝图：{_ctx_line(threads)} | {_ctx_line(mf_blueprint)}
- 外部压力时钟：{_ctx_line(world_clock)}
{backlog_line}
## 当前世界初始/前置状态
<starting_state>
{_ctx_block(state_payload)}
</starting_state>

## 基线契约红线（必须严格遵守）
- 时间线禁区（未解锁前严禁使用其结果）：{_ctx_block(timeline_guards, drop_fields=("blocking_rule",))}
- 谜题保密区：{_ctx_line(secrecy_guards)}
- 禁止事项与文风护栏：{_ctx_line(must_avoid)} | {_ctx_line(style_guard)}{lock_note}{gate_checklist}

{_only_current_note(only_current)}
请生成该 Story Arc 的章节局面卡 JSON。"""

    return system_prompt, user_text


def _align_chapter_targets(
    bp: ArcBlueprintV3, chapter_word_target: int
) -> ArcBlueprintV3:
    """把每章 `target_word_count` 钉到作者设定的单章字数。

    不做这件事的后果是链式的：蓝图落库 → `chapters.target_word_count` 变成默认值
    2500 → 渲染提示词、每回合预算、进度条、字数硬校验全都按 2500 走，作者填的
    2800 只剩下一个没人读的 `projects.chapter_word_target`。

    `estimated_turns` 不跟着改：那是模型按情节密度给的回合数，和目标字数无关。
    """
    if chapter_word_target <= 0:
        return bp
    changed = [c.chapter_no for c in bp.chapters if c.target_word_count != chapter_word_target]
    if not changed:
        return bp
    logger.info(
        "arc_blueprint: 第 %s 章的 target_word_count 被模型写成 %s，已统一为作者设定的 %s",
        changed,
        sorted({c.target_word_count for c in bp.chapters}),
        chapter_word_target,
    )
    for chapter in bp.chapters:
        chapter.target_word_count = chapter_word_target
    return bp


def _fallback_blueprint(
    target_arc_id: str, bible: Any, chapter_word_target: int = 2500
) -> ArcBlueprintV3:
    """确定性兜底生成 3 章路标蓝图。

    `chapter_word_target` 必须由调用方传进来：兜底蓝图以前写死 2500，作者填 2800
    也照样落库，渲染提示词就按 2500 写，字数硬校验也按 2500 判。
    """
    chars = (bible or {}).get("characters", []) or []
    c1 = chars[0].get("character_id", "c_protagonist") if chars else "c_protagonist"
    c2 = chars[1].get("character_id", "c_partner") if len(chars) > 1 else c1

    return ArcBlueprintV3(
        blueprint_version="3.0",
        lifecycle_status="draft",
        target_arc_id=target_arc_id,
        volume_no=1,
        arc_summary="确立开篇局面，让核心机制显形并完成第一次破局。",
        foreshadow_windows=[
            ForeshadowWindowSpec(
                foreshadow_id="f1",
                description="核心机制留下的一处尚未解释的异象",
                plant_by_chapter=1,
                no_reveal_before_chapter=2,
                close_by_chapter=3,
            )
        ],
        chapters=[
            ChapterBlueprint(
                chapter_no=1,
                working_title="第一次异常",
                chapter_goal="把主角压进一个有代价的即时选择里。",
                entry_premise="主角处在开篇镜头的现场，已经有一个坏结果或正在倒计时的压力。",
                active_conflict_and_pressure="外部压力逼近，现场既有秩序被打乱。",
                target_word_count=chapter_word_target,
                estimated_turns=3,
                involved_character_ids=[c1, c2],
                waypoints=[
                    ChapterWaypoint(
                        waypoint_id="wp_1_1",
                        order=1,
                        objective="确认眼前的威胁已经开始生效，现场进入第一波混乱",
                        tone_checkpoint="压迫感与冷峻的写实",
                    ),
                    ChapterWaypoint(
                        waypoint_id="wp_1_2",
                        order=2,
                        objective="主角在混乱中察觉核心机制的一次异常反应",
                        tone_checkpoint="屏息凝神的紧张感",
                        foreshadow_op=ForeshadowOp(
                            foreshadow_id="f1",
                            action="plant",
                            note="核心机制出现一次无法解释的反应，持续不到一瞬",
                        ),
                    ),
                    ChapterWaypoint(
                        waypoint_id="wp_1_3",
                        order=3,
                        objective="压力突破现有防线，主角被迫做出第一个有代价的选择",
                        tone_checkpoint="生死一线的爆发力",
                    ),
                ],
                gravity_pull=GravityPull(advance_thread_ids=["t1"]),
                director_freedom_space="如何用手边条件临场应对，与同行者的即时互动与细节反应。",
                exit_hook=ExitHookSpec(
                    hook_type="cliffhanger",
                    hook_target="压力直逼面前，核心机制第一次被动触发。",
                ),
            ),
            ChapterBlueprint(
                chapter_no=2,
                working_title="代价的第一次兑现",
                chapter_goal="让机制被使用一次，并当场兑现不可逆的代价。",
                entry_premise="从上一刻的险境回到可以行动的节点，代价已经留下痕迹。",
                active_conflict_and_pressure="信息领先但时间有限，必须在同一压力再次降临前改变走势。",
                target_word_count=chapter_word_target,
                estimated_turns=3,
                involved_character_ids=[c1, c2],
                waypoints=[
                    ChapterWaypoint(
                        waypoint_id="wp_2_1",
                        order=1,
                        objective="主角确认自己掌握了别人没有的信息，同行者仍一无所知",
                        tone_checkpoint="认知错位带来的微反差与紧迫",
                    ),
                    ChapterWaypoint(
                        waypoint_id="wp_2_2",
                        order=2,
                        objective="利用这份信息规避一处必然后果，并取得关键所需",
                        tone_checkpoint="策略执行的冷静快感",
                    ),
                    ChapterWaypoint(
                        waypoint_id="wp_2_3",
                        order=3,
                        objective="意外变量打乱计划，暴露出这次操作的不可逆代价",
                        tone_checkpoint="局势再度恶化",
                    ),
                ],
                gravity_pull=GravityPull(advance_thread_ids=["t1"]),
                director_freedom_space="主角如何说服同行者、如何隐藏自己掌握的信息。",
                exit_hook=ExitHookSpec(
                    hook_type="reversal_reveal",
                    hook_target="发现当前局面内部还藏着另一重人为危机。",
                ),
            ),
            ChapterBlueprint(
                chapter_no=3,
                working_title="主动破局与第一道裂痕",
                chapter_goal="让主角主动动用机制改变结果，并留下更大局面的线索。",
                entry_premise="带着已经付出的代价，做出一次主动的决断。",
                active_conflict_and_pressure="对手与规则同时收紧，退路被逐步压缩。",
                target_word_count=chapter_word_target,
                estimated_turns=3,
                involved_character_ids=[c1, c2],
                waypoints=[
                    ChapterWaypoint(
                        waypoint_id="wp_3_1",
                        order=1,
                        objective="合力突破眼前的封锁，付出可见的代价",
                        tone_checkpoint="并肩应对带来的信赖感",
                    ),
                    ChapterWaypoint(
                        waypoint_id="wp_3_2",
                        order=2,
                        objective="退到暂时的安全处，清点损失与剩余条件",
                        tone_checkpoint="劫后余生的情绪释放",
                    ),
                    ChapterWaypoint(
                        waypoint_id="wp_3_3",
                        order=3,
                        objective="在残余线索里发现外部力量介入的证据",
                        tone_checkpoint="更大局面揭开一角",
                    ),
                ],
                gravity_pull=GravityPull(advance_thread_ids=["t1"]),
                director_freedom_space="突围时的具体走位与分工，章末两人的分歧讨论与情绪调剂。",
                exit_hook=ExitHookSpec(
                    hook_type="anticipation",
                    hook_target="远处传来指向下一阶段目标的明确信号。",
                ),
            ),
        ],
    )


def _mechanism_keywords(bible: Any) -> list[str]:
    """从 Bible 里提取"核心机制"的可检索词。

    优先用核心道具名与力量/能力体系名——它们会原样出现在
    timeline_guards 的 event_description 里，便于做字符串对齐。
    """
    b = bible if isinstance(bible, dict) else (bible or {})
    words: list[str] = []
    for item in b.get("key_items") or []:
        if not isinstance(item, dict):
            continue
        if item.get("item_type") in ("artifact", "goldfinger_carrier", "key_artifact", "relic"):
            name = str(item.get("name") or "").strip()
            if name:
                words.append(name)
    for system in b.get("power_systems") or []:
        if isinstance(system, dict):
            name = str(system.get("name") or "").strip()
            if name:
                words.append(name)
    return words[:6]


def _mechanism_visible(contract: Any, keywords: list[str]) -> bool:
    """机制是否已解锁。没有任何禁区覆盖它 → 可见。"""
    if not keywords:
        return True
    c = contract if isinstance(contract, dict) else {}
    for guard in c.get("timeline_guards") or []:
        if not isinstance(guard, dict) or guard.get("unlocked"):
            continue
        desc = str(guard.get("event_description") or "")
        if any(k in desc for k in keywords):
            return False
    return True


def _locking_guards(contract: Any, keywords: list[str]) -> list[str]:
    """哪些未解锁的禁区把核心机制锁住了，返回可直接读的清单。"""
    c = contract if isinstance(contract, dict) else {}
    locked: list[str] = []
    for guard in c.get("timeline_guards") or []:
        if not isinstance(guard, dict) or guard.get("unlocked"):
            continue
        desc = str(guard.get("event_description") or "")
        if any(k in desc for k in keywords):
            gid = str(guard.get("guard_id") or "").strip()
            locked.append(f"{gid}「{desc}」" if gid else f"「{desc}」")
    return locked


def _opening_gate_errors(
    bp_obj: ArcBlueprintV3,
    *,
    bible: Any,
    contract: Any,
) -> list[str]:
    """开篇三章契约的违规清单；空列表表示可以进 Director。"""
    keywords = _mechanism_keywords(bible)
    # 书里根本没有核心机制（无力量体系、无关键道具）时 W2 不适用：
    # `_mechanism_visible` 在没有关键词时返回 True，直接拿它当判据会要求
    # 一本纯现实向的书在第一章「机制显形」。
    visible = bool(keywords) and _mechanism_visible(contract, keywords)
    return check_opening_contract(
        bp_obj,
        mechanism_visible=visible,
        contract=contract,
        mechanism_keywords=keywords,
    )


def _current_arc(architecture: Any, target_arc_id: str) -> dict[str, Any] | None:
    """取当前幕（或指定幕）的字典形态。"""
    if isinstance(architecture, dict):
        arcs = architecture.get("story_arcs") or []
    else:
        arcs = getattr(architecture, "story_arcs", None) or []
    normalized = []
    for arc in arcs:
        if isinstance(arc, dict):
            normalized.append(arc)
        elif hasattr(arc, "model_dump"):
            normalized.append(arc.model_dump(mode="json"))
    for arc in normalized:
        if arc.get("arc_id") == target_arc_id:
            return arc
    for arc in normalized:
        if arc.get("current"):
            return arc
    return normalized[0] if normalized else None


def _soft_max(arc: dict[str, Any] | None) -> int:
    span = (arc or {}).get("soft_span") or {}
    try:
        return int(span.get("max_chapters") or 0) if isinstance(span, dict) else 0
    except (TypeError, ValueError):
        return 0


def _expand_soft_span(arc: dict[str, Any] | None) -> dict[str, int] | None:
    """把 `soft_span` 拆成「本幕还可用的章节预算」。

    还没写过一章时返回整段区间；写过 N 章时退回剩余部分。这里不知道作者
    实际写到第几章，所以只做「扩张后回填」——调用方若有更准的信息可以覆盖。
    """
    span = (arc or {}).get("soft_span") or {}
    if not isinstance(span, dict):
        return None
    try:
        lo = int(span.get("min_chapters") or 0)
        hi = int(span.get("max_chapters") or 0)
    except (TypeError, ValueError):
        return None
    if hi <= 0:
        return None
    return {"min_chapters": max(0, lo), "max_chapters": hi}


def _format_span(arc: dict[str, Any] | None) -> str:
    span = (arc or {}).get("soft_span") or {}
    if not isinstance(span, dict):
        return "未定义"
    lo = span.get("min_chapters")
    hi = span.get("max_chapters")
    if lo and hi:
        return f"{lo}~{hi} 章"
    if hi:
        return f"最多 {hi} 章"
    return "未定义"


async def generate_arc_blueprint_v3(
    session: AsyncSession,
    *,
    kernel: Any,
    bible: Any,
    genesis: Any,
    contract: Any,
    architecture: Any,
    target_arc_id: str = "arc_01",
    chapter_word_target: int = 2500,
    user_id: str | None = None,
    starting_state: Any = None,
    pressure_canon: PressureCanon | None = None,
    platform_id: str | None = None,
    only_current: bool = False,
) -> ArcBlueprintV3:
    """生成当前幕的章节蓝图（局面卡）。

    `pressure_canon` 非空时，同一次调用顺带产出每章的 L1 压力包（`ChapterBlueprint.pressure`）。
    这是 P0-2 的成本设计：L1 塞进这次输出只多约 600 token，比另起一次调用便宜得多，
    也避免了"蓝图换了、压力包还是旧的"这种双真相源。

    `only_current=True`（建书路径）：只出第 1 章的局面卡，后续章节由导演台在上一章
    结算提交后按实际 Canon 现排。这样 CH02 的要素里能看到 CH01 真正发生过的事，
    而不是「以为会发生」的事；「至少三章」的契约只对整幕规划（`only_current=False`）生效。
    """
    system_prompt, user_prompt = build_arc_blueprint_prompt(
        kernel=kernel,
        bible=bible,
        genesis=genesis,
        contract=contract,
        architecture=architecture,
        target_arc_id=target_arc_id,
        starting_state=starting_state,
        chapter_word_target=chapter_word_target,
        platform_id=platform_id,
        only_current=only_current,
    )
    if pressure_canon is not None and pressure_canon.antagonists:
        user_prompt = user_prompt + "\n\n" + build_l1_instruction(pressure_canon)

    current_arc = _current_arc(architecture, target_arc_id)
    soft_max = _soft_max(current_arc)
    soft_pair = _expand_soft_span(current_arc) if soft_max and not only_current else None
    if soft_pair:
        user_prompt += (
            "\n\n## 幕长上限（硬提醒）\n"
            f"当前幕的 soft_span 写的是 {_format_span(current_arc)}。"
            f"若这一幕还没满足退出条件，最多再排 {soft_max} 章就必须把场面推到退出条件附近，"
            "不要再加新的支线；超出这一章数仍走不完，说明这一幕的目标与张力写大了，"
            "请把它收束成一个可交付的过渡局面，剩下的交给下一幕。"
        )

    # 三次而不是两次：章数不足和开篇契约是两道独立的闸，各留一次修正机会。
    # 一次带思考的蓝图调用约 20~40 秒，三次封顶两分钟；比起让作者对着
    # 「请点击重新生成」反复撞同一个坑，这个代价可以接受。
    max_attempts = 3
    extra = ""
    #: 最后一次「结构完整但有缺陷」的蓝图。重试用尽后要把它交出去，不能扔。
    last_blueprint: ArcBlueprintV3 | None = None
    last_problems: list[str] = []
    last_gate_errors: list[str] = []
    for attempt in range(max_attempts):
        response: GatewayResponse | None = None
        try:
            response = await model_gateway.chat_completion(
                node="onboarding",
                task_name="制定单元剧情弧与章节路标蓝图 (Blueprint v3.0)",
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt + extra},
                ],
                session=session,
                user_id=user_id,
                prompt_template="arc_blueprint_v3",
                prompt_version="v3.0",
                temperature=0.7,
                max_tokens=16384,
                response_format={"type": "json_object"},
                schema_validator=ArcBlueprintV3,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("arc_blueprint: 模型调用失败：%s", exc)
            response = None

        bp_obj = _parse_blueprint(response)
        if bp_obj is None:
            extra = "\n\n【重试】上一次输出不是合法的蓝图 JSON，请重新输出完整 JSON。"
            continue

        # 模型仍可能把样例/习惯值抄回来（实测：作者填 2800，三章全写 2500）。
        # 蓝图里的这个数字会被写进 `chapters.target_word_count`，也是渲染提示词、
        # 每回合预算、字数硬校验的唯一来源——钉到作者设定的值，不留第二真相源。
        bp_obj = _align_chapter_targets(bp_obj, chapter_word_target)

        # 整幕规划时第 1、2、3 章必须出满（arc_01 是开篇单元，缺章等于给作者一份假细纲）；
        # 其余幕的章数由 exit_conditions 决定；建书路径（`only_current`）只排当前章，
        # 这里不设下限——预排三章正是跨章穿帮的来源。
        needs_three = target_arc_id == "arc_01" and not only_current
        if needs_three and len(bp_obj.chapters) < 3 and response is not None and response.provider != "fake":
            # 2026-11-24 22:51 真实故障：模型交了一章完整路标（3 个 waypoint + 章末钩子）
            # 就干净收尾，这里当场 422。页面只显示「规划章数不足，请点击重新生成」，
            # 作者点一次错一次——因为提示词里的矛盾没解决，重跑还是同一份输出。
            # 现在先把矛盾改掉（见 lock_note），再给它一次带具体指令的补写机会。
            #
            # 这一道**保留 fail-closed**：只出 1 章的蓝图不是「有瑕疵」，是结构上
            # 就不成立——黄金开篇单元少了第 2、3 章，Director 无从下手，交出去等于
            # 让作者拿一份假的三章细纲。
            got = len(bp_obj.chapters)
            if attempt < max_attempts - 1:
                logger.info("arc_blueprint: 只输出 %s 章，要求补齐第 2、3 章后重试", got)
                extra = (
                    f"\n\n【重试】上一次只输出了 {got} 章，黄金开篇单元必须出满第 1、2、3 章。"
                    "请补齐缺少的章节后重新输出**完整** JSON：chapters 数组里必须依次有 "
                    "chapter_no = 1、2、3 三个对象，不要只写第 1 章就收尾。"
                    "第 2 章写机制被使用一次、代价当场不可逆兑现；"
                    "第 3 章写主角主动使用机制改变结果。"
                )
                continue
            raise HardValidationFailed(
                f"分章蓝图: 黄金开篇单元 (arc_01) 规划章数不足（当前仅生成 {got} 章，至少需要出满前 3 章），请点击重新生成"
            )

        # 两道闸一次跑完，一次把话说全。原来压力包有问题就 `continue`，开篇契约
        # 根本没机会被检查——作者重试一轮（20~40 秒）才发现真正该改的是契约。
        problems: list[str] = []
        if pressure_canon is not None and pressure_canon.antagonists:
            bp_obj, problems = _attach_chapter_pressure(bp_obj, pressure_canon)

        gate_errors: list[str] = []
        if target_arc_id == "arc_01" and response is not None and response.provider != "fake":
            gate_errors = _opening_gate_errors(bp_obj, bible=bible, contract=contract)

        if only_current:
            bp_obj = _keep_first_chapter(bp_obj)

        if not problems and not gate_errors:
            return bp_obj

        # 记住这份「结构完整、但有缺陷」的蓝图：重试用尽后交出去，而不是扔掉。
        last_blueprint = bp_obj
        if problems:
            last_problems = problems
        if gate_errors:
            last_gate_errors = gate_errors

        if attempt < max_attempts - 1:
            logger.info(
                "arc_blueprint: 第 %s 轮不合格（压力包 %s 处 / 契约 %s 处），定向重试",
                attempt + 1,
                len(problems),
                len(gate_errors),
            )
            extra = _retry_note(problems, gate_errors)
            continue

    if response is not None and response.provider == "fake":
        return _fallback_blueprint(
            target_arc_id, bible, chapter_word_target=chapter_word_target
        )

    if last_blueprint is not None:
        # 走到这里说明：蓝图结构完整、章数够，只是压力包/开篇契约有瑕疵。
        # 原来这里 raise → 422，把作者等了 9 分钟的成果连同错误一起扔掉。
        return _degrade(last_blueprint, last_problems, last_gate_errors)

    raise HardValidationFailed("分章蓝图: 模型未返回有效剧情蓝图结构，请点击重试")


def _keep_first_chapter(bp: ArcBlueprintV3) -> ArcBlueprintV3:
    """建书路径只保留第 1 章。

    提示词已经说了只排一章，但「至少 3 章」的描述很强，模型经常照样排满一幕。
    这里直接截断而不是报错：多出来的章是"本可以省下的调用"，不是坏数据；
    而把它当错误让作者重等一轮，才是真正的浪费。
    """
    if len(bp.chapters) <= 1:
        return bp
    logger.info("arc_blueprint: 建书路径只保留第 1 章，丢弃模型多排的 %s 章", len(bp.chapters) - 1)
    first = bp.chapters[0]
    if first.chapter_no != 1:
        first = first.model_copy(update={"chapter_no": 1})
    return bp.model_copy(update={"chapters": [first]})


def _retry_note(problems: list[str], gate_errors: list[str]) -> str:
    """把两道闸的缺陷合成一条重试指令。"""
    lines: list[str] = []
    if problems:
        lines.append("pressure 字段（逐章压力包）有以下问题：")
        lines.extend(f"- {p}" for p in problems)
    if gate_errors:
        lines.append("开篇三章契约有以下违规：")
        lines.extend(f"- {e}" for e in gate_errors)
    return (
        f"\n\n【重试】上一次输出有 {len(problems) + len(gate_errors)} 处不合格，"
        "请逐条修正后重新输出**完整** JSON：\n" + "\n".join(lines)
    )


def _degrade(
    bp: ArcBlueprintV3,
    problems: list[str],
    gate_errors: list[str],
) -> ArcBlueprintV3:
    """带着已知缺陷交付，并把缺陷写进 `warnings`。

    2026-11-25 的判断：压力包和开篇契约是**质量加成**，不是「这章能不能写」的
    前提。它们不合格时，交一份带警告的蓝图，比让作者对着 422 反复重跑有用得多
    ——尤其是当缺陷来自解析器而不是模型时，重跑永远得到同一份东西。

    唯一仍然 fail-closed 的是「章数不足」和「输出不是合法 JSON」，那两种情况下
    交出去的东西是假的。
    """
    warnings: list[str] = []
    if problems:
        warnings.append(
            f"压力包有 {len(problems)} 处不达标，已按现有数据降级交付："
            "导演台仍可开写，但这一章可打的牌比预期少。"
        )
        warnings.extend(f"- {p}" for p in problems[:8])
        if len(problems) > 8:
            warnings.append(f"- （其余 {len(problems) - 8} 处略）")
    if gate_errors:
        warnings.append(f"开篇三章契约有 {len(gate_errors)} 处未通过，已放行交付：")
        warnings.extend(f"- {e}" for e in gate_errors[:8])
    bp.warnings = warnings
    logger.warning(
        "arc_blueprint: 降级交付 %s（压力包 %s 处 / 契约 %s 处）",
        bp.target_arc_id,
        len(problems),
        len(gate_errors),
    )
    return bp


def _parse_blueprint(response: GatewayResponse | None) -> ArcBlueprintV3 | None:
    if response is None or not response.parsed_json:
        return None
    if isinstance(response.parsed_json, ArcBlueprintV3):
        return response.parsed_json
    try:
        return ArcBlueprintV3.model_validate(response.parsed_json)
    except Exception:
        repaired, _ = align_dict_to_schema(response.parsed_json, ArcBlueprintV3)
        try:
            return ArcBlueprintV3.model_validate(repaired)
        except Exception as val_err:
            raise HardValidationFailed(f"分章蓝图结构校验失败: {val_err}") from val_err


def _pressure_playable(cp: Any) -> bool:
    """这一章到底有没有牌可打。

    判据只有两条：知道谁在拦（对手）、手上有牌（代价）。具体物、倒计时信号、
    升级阶梯缺了会掉质量，但 Director 仍然写得下去——把它们当阻断条件，
    代价就是作者对着 422 反复重跑，而这三样恰恰是最容易靠 canon 兜住的。
    """
    return bool(cp.active_antagonist_id) and bool(cp.available_costs)


def _attach_chapter_pressure(
    bp: ArcBlueprintV3,
    canon: PressureCanon,
) -> tuple[ArcBlueprintV3, list[str]]:
    """把模型给的 `pressure` 块收敛成 ChapterPressure 并逐章校验。

    返回 `(蓝图, 缺陷清单)`。**缺陷清单不再是阻断条件**，而是重试提示 + 交付警告：

    - 有缺陷时先喂回模型重写一次（提示词层面能修的都修得掉）；
    - 重试用尽仍然有缺陷，就带着这份压力包交付，把缺陷写进 `bp.warnings`。

    原来的做法是 fail-closed 直接 422（2026-11-25 实测：模型把代价写成
    `available_cost_ids`，解析出 0 条，连报三次不合格，作者等 9 分钟只拿到
    「请点击重新生成」，而重跑还是同一份输出）。压力包是「这章更有戏」的加成，
    不是「这章能不能写」的前提——它不该有拦住建书的权力。
    """
    problems: list[str] = []
    for chapter in bp.chapters:
        raw = chapter.pressure
        cp = parse_chapter_pressure(raw, canon=canon, chapter_no=chapter.chapter_no)
        errs = validate_chapter_pressure(cp, canon)
        if _pressure_playable(cp):
            # 能打就挂上。哪怕具体物只有 1 个，有牌也比没牌强。
            chapter.pressure = cp.model_dump(mode="json")
        else:
            # 连对手或代价都拿不到：宁可让它空着（Director 自由发挥），
            # 也不要塞一个查不到人的对手 id 进去。
            chapter.pressure = None
            errs = errs or ["压力包完全不可用（既没有对手也没有代价）"]
        if errs:
            problems.extend(f"第 {chapter.chapter_no} 章：{e}" for e in errs)
    return bp, problems
