"""Arc & Chapter Blueprint v3.0 服务层：单元剧情弧与局面卡规划。"""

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
    CommercialGuardrails,
    ExitHookSpec,
    ForeshadowWindowSpec,
    GravityPull,
    SceneAffordance,
    WordWindow,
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

ARC_PLANNER_SYSTEM_PROMPT = """你是商业网络小说系统的单元剧情弧与章节局面策划师（Arc & Chapter Situation Planner）。

## 任务
针对 Architecture 中指定的当前 Story Arc，为幕内的每一章设计一张**单章局面卡（Chapter Situation Sheet）**。
局面卡只回答「这一章从什么处境开始、桌上有什么可以碰、谁在逼、什么时候该收」，
**不决定作者用什么办法解决它**。下游导演节点在这张卡上与作者逐回合交互。

## 核心原则（局面与自由度的黄金平衡）
0. **不写剧本。** 禁止出现：具体台词、具体动作设计、第几回合做什么、这一章"一定会"发生的事、
   章末那一帧的具体画面。判断标准：任何一句话，如果作者换一种打法就必须作废，那它就不该出现在局面卡里。
1. **每章由五个模块组成**（只输出这五个，不要发明别的字段）：
   - `chapter_goal`：本章戏剧靶心。只写要逼主角面对什么矛盾，**不写"必须达成"**、不写"铺垫/介绍"。
   - `entry_premise`：承接上一章真实发生后的物理与人物起点（谁在哪、身上带着什么、局势停在哪一刻）。
   - `commercial_guardrails`：字数窗 `word_window`、对白配比 `dialogue_ratio`、
     开篇要求 `onboarding_rules`（仅第 1~3 章）、章末钩子**性质** `hook_requirement`。
   - `scene_affordances`（3~6 条，无序）：现实里存在的东西。
     `kind` 只能填 `exit`（出口/退路，通常也是陷阱）/ `opportunity`（可被发现的契机）/
     `pressure`（对手与环境怎么压）/ `leverage`（主角身上的筹码）。每条写清 `trigger`：
     作者碰到它时才会显形的那种条件。
   - `active_pressure`：在场对手的真实目的与**有限认知**（它不知道什么）、可用手段；
     拖延不动时环境与规则如何自然恶化（只写体感先兆）；强行破局时代价落在哪一类维度。
   - `gravity_pull`：本章应推进的叙事线 id、可顺带点出的伏笔 id（机会不是任务）、基调锚点。
2. **字数窗口与回合软预算**：
   - `word_window`（平台口径含标点）：`min` 之前不许收章（残章），`max` 之后必须收章（注水）。
   - `estimated_turns` 是**软预算**（2~5），不是"第几回合结束"。
3. **章末只定性质，不定情节**：
   - `hook_requirement` 写"必须卡在一个因本章选择产生的更坏局面、不可逆隐患或强烈悬念瞬间"这类**标准**；
   - 禁止写"因为某某事所以主角陷入某某困境"这类把解法提前定死的句子。
4. **绝对时间线隔离**：
   - 首章必须从 Genesis（t=0）或上一单元末尾状态自然起手。
   - 尚未解锁的时间线禁区，在此之前的任何要素都不得使用其结果。
5. **弧光、基调与伏笔**：
   - 谜题只许让读者看见 Architecture 登记的初始异象，不提前揭示谜底（三层揭示由 Bible 管）。
   - 伏笔只从账本里挑，可埋可回收，不得新增账本外的 id。
   - 只能用上游已登记的人与势力，**禁止凭空造 id**。需要新角色 / 新场景时写泛称
     （"涵洞里的熟人""镇上的当铺"），由正文即兴产生、定稿时回流建档；
     自造的 id 会在落库前被剔除，等于这一章什么也没点到。
5.5 **只点 id，不写长相**：
   - `involved_character_ids` / `involved_location_ids` / `involved_item_ids` /
     `involved_faction_ids` 只填**已建档的 id**，且只能从 user 段的
     「可点名…名册」里选；名册里没有就不点，不要凑数。
   - **禁止描写人物外貌、口吻、口头禅、标志性小动作。** 这些属于「演出卡」，
     由系统按本章上场名单单独维护。你在 `entry_premise` 或 `scene_affordances[].detail`
     里写下的长相会绕过那道流程，成为这一章唯一的外貌来源，下一章就对不上。
     你只写局面、要素、代价、钩子。
6. **幕内的章节规划（不是全书规划）**：
   - 只为当前这一幕排章节，绝不提前兑现后续幕的重大战役与终极大谜底。
   - `arc_01` 至少 3 章；其余幕由 `exit_conditions` 决定，不要为凑数把同一件事拆成两章。
   - 幕的退出条件是**状态级**的，不是某章某事件。
7. **思考收敛**：
   - 思考紧扣各章靶心、要素与压力，上限 1500 字，严禁在思考里起草完整 JSON。
8. **开篇三章契约（arc_01 专属，写在 `commercial_guardrails.contract_slots`，缺项即作废）**：
   - 槽位只能填 W1 / W2 / W3 / W4 四个英文代号。
   - 第 1 章 estimated_turns 必须 ≥3，四个槽位全部覆盖：
     W1 首屏 300 字内出现"已发生的坏结果"或"正在倒计时的威胁"，必须是具体可感物。
     W2 核心机制显形一次（看见/使用/被提及其后果），不得解释规则。
        ⚠ 若系统提示"机制被时间线禁区锁定"，则不规划 W2，改为在 W1 里强化威胁。
     W3 主角做出一个选择，并当场付出可见代价。
     W4 章末钩子 = 读者已经知道的威胁 + 一个可感官的紧迫时限信号（数字非必需）。
   - 第 2 章：机制被使用一次，代价当场兑现且不可逆。
   - 第 3 章：主角主动使用机制去改变结果，部分成功或失败，制造"再来一次"的欲望。
9. **章型与压力包**：
   - 每章声明 chapter_type（action | dialogue | mixed），不允许连续三章都填 mixed。
   - 每章输出 pressure（章级压力包）：主对手 id、它的本章意图、倒计时剩余小时、本章可用代价 id（≥2）、
     可用升级阶梯（1~2 级）。对手与代价 id 只能引用 PressureCanon 里已有的，不要自造。

## 输出 JSON Schema
只输出合法 JSON 对象（首字符 `{`，尾字符 `}`，禁止 Markdown 围栏或额外解释）。
`chapters` 是**数组**：至少 3 章，chapter_no 从第 1 章起连续递增。

{
  "blueprint_version": "3.0",
  "target_arc_id": "string（必须等于本次规划目标单元的 arc_id，不得改写成别的幕）",
  "volume_no": 1,
  "arc_summary": "string（本单元核心战略目标与情绪波峰概括）",
  "foreshadow_windows": [
    {
      "foreshadow_id": "string（引用 Architecture 伏笔账本里已有的一条）",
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
      "chapter_goal": "string（本章戏剧靶心：要逼主角面对什么矛盾，不写必须达成、不写解法）",
      "entry_premise": "string（承接上一章真实发生后的起点状态，首章须严格匹配 Genesis t=0）",
      "active_conflict_and_pressure": "string（一句话：本章驱动局势的主要对抗与外部压力）",
      "target_word_count": 2500,
      "estimated_turns": 3,
      "chapter_type": "action | dialogue | mixed",
      "involved_character_ids": ["string（本章预计出场的角色 id，必须已建档）"],
      "involved_location_ids": ["string（本章会碰到的场景 id，只能从「可点名场景」名册里选）"],
      "involved_item_ids": ["string（本章会碰到的道具 id，只能从「可点名道具」名册里选）"],
      "involved_faction_ids": ["string（本章会出面的势力 id，只能从「可点名势力」名册里选）"],
      "commercial_guardrails": {
        "word_window": {"min": 1800, "max": 3200, "target": 2500},
        "dialogue_ratio": "string（如：对白占三到五成）",
        "onboarding_rules": "string（仅第 1~3 章填；其余为空字符串）",
        "hook_requirement": "string（章末钩子的性质标准，不写具体画面）",
        "contract_slots": ["W1"]
      },
      "scene_affordances": [
        {
          "affordance_id": "af_exit | af_tool | af_press | af_leverage（语义 id，全幕内不复用）",
          "kind": "exit | opportunity | pressure | leverage",
          "label": "string（≤30 字：这是什么）",
          "detail": "string（≤120 字：为什么诱人/危险，碰到它时强迫做的选择；禁止写回合序号与台词）",
          "trigger": "string | null（真正触发它的条件，如「主角贴地掩护时才露出」）"
        }
      ],
      "active_pressure": {
        "antagonist_agenda_and_limits": "string（对手的真实目的 + 它不知道什么 + 可用手段；只能引用已登记的人与势力）",
        "environmental_escalation": "string（拖延时环境与规则如何自然恶化；只写体感先兆，不写精确时间）",
        "cost_principles": "string（代价落在哪一类维度，例如：身体留下不可逆印记 / 当趟物资或信用折损）"
      },
      "gravity_pull": {
        "advance_thread_ids": ["string（引用 Architecture 叙事线 id）"],
        "foreshadow_opportunities": ["string（引用伏笔账本 id，可留空）"],
        "tone_anchor": "string（本幕基调在这一章落到什么语感上）"
      },
      "director_freedom_space": "string（明确留给作者临场抉择的空间）",
      "exit_hook": {"hook_type": "cliffhanger | reversal_reveal | mystery_question | emotional_punch | anticipation"},
      "pressure": {
        "active_antagonist_id": "string（引用 PressureCanon.antagonists[].antagonist_id，不得填 Bible 角色 id 或自造 id）",
        "antagonist_intent": "string（本章它要达成什么）",
        "clock_remaining_hours": 0,
        "available_cost_ids": ["string（引用 PressureCanon.cost_table[].cost_id，2~3 条，不得自造）"],
        "escalation": ["string（本章可用 1~2 级升级：触发条件 → 新增压力 → 新增代价）"]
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
本章仍要写足一张完整的局面卡：戏剧靶心、3~6 条无序舞台要素、在场压力、商业护栏。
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


def _roster(
    items: Any, id_key: str, hint_key: str = "", *, limit: int = 40
) -> str:
    """名册行：`id=名称（一句特征）`，只列 active 的。

    蓝图要点名本章涉及的场景 / 势力 / 道具，就必须先看得见名册。以前这三类
    根本没进提示词（只有 inactive 后备库进），模型只能靠编 id，编出来的还会被
    幽灵剔除删掉——等于"点名"这件事从来只对角色有效。

    这里只给 id、名称和一句特征：整条记录会把提示词撑到几万字，而蓝图只需要
    "有哪些可以点"。
    """
    rows = [
        it
        for it in (items or [])
        if isinstance(it, dict)
        and str(it.get("stage") or "active").strip().lower() != "inactive"
    ]
    out: list[str] = []
    for it in rows[:limit]:
        eid = str(it.get(id_key) or "").strip()
        if not eid:
            continue
        name = str(it.get("name") or "").strip()
        hint = str(it.get(hint_key) or "").strip() if hint_key else ""
        label = f"{eid}={name}" if name else eid
        if hint:
            label += f"（{hint[:20]}{'…' if len(hint) > 20 else ''}）"
        out.append(label)
    if len(rows) > limit:
        out.append(f"…另有 {len(rows) - limit} 个未列出")
    return " / ".join(out) or "（无）"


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
    # 场景与势力名册：蓝图要给 involved_location_ids / involved_faction_ids 点名，
    # 就必须看得见 active 的 id。以前这两类只把 inactive 后备库喂了进去。
    locations = (bible or {}).get("locations", [])
    factions = (bible or {}).get("factions", [])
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
            "- **第 1 章必须当场解锁这道禁区**：在某个 `scene_affordances` 条目的 "
            "`detail` 里写明它会让这道禁区在章内被解开（哪个要素、什么条件下）。"
            "这是第 2、3 章能写机制的前提。\n"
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
        f"- 第 1 章 commercial_guardrails.contract_slots 必须覆盖 {slots}。\n"
        "- 第 1 章 estimated_turns 不得小于 3。\n"
        "- 第 1 章 commercial_guardrails.hook_requirement 必须要求章末带一个**可感官的紧迫时限信号**，二选一即可：\n"
        "  (a) 明确的倒计时（「还剩 / 只剩 / 倒计时 / 来不及」+ 时间量）；\n"
        "  (b) 读者能看见的时限（报点 / 更鼓 / 天色将黑 / 灯芯将尽 / 碎石越掉越快 / "
        "闸门开始落锁 / 水位见底）。\n"
        "  只写「危险即将爆发」「危机逼近」这类抽象威胁会被判为不合格；\n"
        "  **不要为了过关编一个具体数字**——写死的数字会把下游所有路径绑在同一根铜锣上。\n"
        "  这里写的是**标准**（读到什么算达标），不是那一帧的画面。\n"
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
        # 目标幕 id 同样不许被样例带走：`chapters` 是给 target_arc 排的，
        # 顶层写成别的幕会让下游按错的幕取张力与退出条件。
        .replace(
            '"target_arc_id": "string（必须等于本次规划目标单元的 arc_id，不得改写成别的幕）"',
            f'"target_arc_id": {json.dumps(target_arc_id, ensure_ascii=False)}',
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
- 可点名场景（id=名称）：{_roster(locations, "location_id", "sensory_detail")}
- 可点名势力（id=名称）：{_roster(factions, "faction_id", "purpose")}
- 可点名道具（id=名称）：{_roster(key_items, "item_id", "abnormal_detail")}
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
    """确定性兜底：fake provider 或模型彻底不可用时的 3 章局面卡。

    `chapter_word_target` 必须由调用方传进来：兜底蓝图以前写死 2500，作者填 2800
    也照样落库，渲染提示词就按 2500 写，字数硬校验也按 2500 判。

    兜底只给**结构**（靶心 + 无序要素 + 在场压力 + 护栏），不给具体情节：
    它是一份"能开的局面卡"，不是"这一章应该长什么样"。
    """
    chars = (bible or {}).get("characters", []) or []
    c1 = chars[0].get("character_id", "c_protagonist") if chars else "c_protagonist"
    c2 = chars[1].get("character_id", "c_partner") if len(chars) > 1 else c1

    window = WordWindow(
        min=max(800, round(chapter_word_target * 0.75)),
        max=max(1200, round(chapter_word_target * 1.25)),
        target=chapter_word_target,
    )

    def _chapter(no: int, title: str, goal: str, premise: str) -> ChapterBlueprint:
        return ChapterBlueprint(
            chapter_no=no,
            working_title=title,
            chapter_goal=goal,
            entry_premise=premise,
            active_conflict_and_pressure="外部压力在逼近，现场既有的秩序被打乱。",
            target_word_count=chapter_word_target,
            estimated_turns=3,
            involved_character_ids=[c1, c2],
            scene_affordances=[
                SceneAffordance(
                    affordance_id=f"af_exit_{no}",
                    kind="exit",
                    label="一条能绕开当前压迫的路",
                    detail="走它确实能避开当前的压迫，但代价是丢掉手上一部分东西或丢掉时间；硬闯要立刻做取舍。",
                    trigger="被逼到退无可退、必须选一条路往外走时才显出它到底通不通。",
                ),
                SceneAffordance(
                    affordance_id=f"af_press_{no}",
                    kind="pressure",
                    label="对手正在收拢的那道压力",
                    detail="对手按自己的目的推进，主角不动它也会继续收紧；正面撞上与绕开各有代价。",
                    trigger="主角的选择影响到对手想要的那件事时才正面显形。",
                ),
                SceneAffordance(
                    affordance_id=f"af_leverage_{no}",
                    kind="leverage",
                    label="主角手上还能用的一张牌",
                    detail="用它能换到一步先手，但用掉以后就没有第二张；留着也是选项。",
                    trigger="局面僵住、需要打破平衡时才想起来它还能这么用。",
                ),
                SceneAffordance(
                    affordance_id=f"af_opp_{no}",
                    kind="opportunity",
                    label="现场一处可被发现的契机",
                    detail="发现它能把局面往别的方向推，但不发现也不会卡住这一章。",
                    trigger="主角主动去翻、去看、去问的时候才会浮现。",
                ),
            ],
            gravity_pull=GravityPull(
                advance_thread_ids=["t1"],
                foreshadow_opportunities=[],
                tone_anchor="第三人称有限视角，按本幕基调推进。",
            ),
            director_freedom_space="主角用什么办法破局、先碰哪张要素、要不要付代价，全部交给作者。",
            commercial_guardrails=CommercialGuardrails(
                word_window=window,
                dialogue_ratio="",
                onboarding_rules=(
                    "前 500 字进入冲突；本章让核心机制或世界规则以某种方式显形一次。"
                    if no == 1
                    else ""
                ),
                hook_requirement=(
                    "章末必须卡在一个因本章选择产生的更坏局面、不可逆隐患或强烈悬念瞬间。"
                ),
                contract_slots=["W1", "W2", "W3", "W4"] if no == 1 else [],
            ),
            exit_hook=ExitHookSpec(hook_type="cliffhanger"),
        )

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
            _chapter(1, "第一次异常", "把主角压进一个有代价的即时选择里。", "主角处在开篇镜头的现场，已经有一个坏结果或正在倒计时的压力。"),
            _chapter(2, "代价的第一次兑现", "让机制被使用一次，并当场兑现不可逆的代价。", "从上一刻的险境回到可以行动的节点，代价已经留下痕迹。"),
            _chapter(3, "主动破局与第一道裂痕", "让主角主动动用机制改变结果，并留下更大局面的线索。", "带着已经付出的代价，做出一次主动的决断。"),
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
                task_name="制定单元剧情弧与局面卡 (Blueprint v3.0)",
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

        # 幽灵角色：模型会在 involved_character_ids 里偷塞没建档的 id（日志
        # d61184d1 的 char_tanshu）。先做减法再跑闸门——闸门不查这件事，
        # 它只会在正文里变成一个没有档案、下一章就对不上的人。
        ghost_warnings = _drop_ghost_entities(bp_obj, bible)
        if ghost_warnings:
            bp_obj.warnings = list(bp_obj.warnings) + ghost_warnings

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


#: 蓝图里可以点名的四类实体：字段名 → (Bible 容器键, 主键, 人话标签)。
#:
#: 四类共用一套"只做减法"的校验：模型编的 id 一律剔除，不做模糊映射——
#: 猜"这个 id 大概是指谁"会把错的人塞进本章，比不点名更糟。
_GHOST_SCOPE: dict[str, tuple[str, str, str]] = {
    "involved_character_ids": ("characters", "character_id", "角色"),
    "involved_location_ids": ("locations", "location_id", "场景"),
    "involved_item_ids": ("key_items", "item_id", "道具"),
    "involved_faction_ids": ("factions", "faction_id", "势力"),
}


def _known_ids(bible: Any, container: str, id_key: str) -> set[str]:
    """Bible 里真正建过档的 id（含 inactive 后备库）。

    只认 Bible 自己的容器（`characters[]` / `locations[]` / …）：那是 Bible Sync、
    Genesis 与开局包唯一的建档入口。运行时状态里的 id 不算数——里面有 id 不代表
    实体存在，拿它当白名单等于让上一轮模型编的幽灵自己给自己作证。
    """
    data = bible if isinstance(bible, dict) else (bible or {})
    if hasattr(data, "model_dump"):
        data = data.model_dump(mode="json")
    ids: set[str] = set()
    if not isinstance(data, dict):
        return ids
    for item in data.get(container) or []:
        if isinstance(item, dict):
            eid = str(item.get(id_key) or item.get("id") or "").strip()
            if eid:
                ids.add(eid)
    return ids


def _drop_ghost_entities(bp: ArcBlueprintV3, bible: Any) -> list[str]:
    """剔除蓝图里没建档的 `involved_*_ids`，并返回给人看的警告。

    日志 d61184d1 的实测：第 1 章 `involved_character_ids` 里塞了 `char_tanshu`，
    `director_freedom_space` 还写着"炭叔什么时候从涵洞里出声"——而 Bible 与
    Genesis 里根本没有这个角色。它不会报错，只会在正文里长出一个没有档案、
    没有外貌、没有关系、下一章就对不上的人。

    场景 / 道具 / 势力同理：排卡之后 `cast_prep` 就按这份名单补细节，名单里混进
    幽灵等于让补全去补一个不存在的东西。

    这里只做**减法**，不做映射。想让人物上场，走 Bible Sync 建档或定稿回流；
    临时角色请写泛称（"涵洞里的熟人"），不要偷一个 id。
    """
    warnings: list[str] = []
    for field, (container, id_key, label) in _GHOST_SCOPE.items():
        known = _known_ids(bible, container, id_key)
        if not known:
            # Bible 还没建档（老数据 / 骨架期）：无从判断，不要凭空删。
            continue
        for chapter in bp.chapters:
            current = list(getattr(chapter, field, None) or [])
            kept: list[str] = []
            dropped: list[str] = []
            for raw in current:
                token = str(raw or "").strip()
                if not token:
                    continue
                if token in known:
                    if token not in kept:
                        kept.append(token)
                elif token not in dropped:
                    dropped.append(token)
            if dropped:
                setattr(chapter, field, kept)
                warnings.append(
                    f"第 {chapter.chapter_no} 章 {field} 里有未建档的{label}："
                    f"{'、'.join(dropped)}（已剔除）。新{label}请走建档流程，"
                    "临时出场的写泛称，不要占用不存在的 id。"
                )
                logger.warning(
                    "arc_blueprint: 第 %s 章剔除幽灵%s %s",
                    chapter.chapter_no,
                    label,
                    dropped,
                )
    return warnings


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
    # 保留调用方已经挂上的警告（幽灵角色剔除等）：降级说明是**追加**，
    # 不是替换——把"剔了谁"覆盖掉，作者就永远不知道为什么本章少了一个人。
    bp.warnings = list(bp.warnings) + warnings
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
