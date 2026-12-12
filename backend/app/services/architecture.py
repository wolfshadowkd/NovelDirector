"""Narrative Architecture：全书的宏观叙事设计（Stage 7）。

这一阶段接在 Genesis 之后、Plan 之前，三者分工：

    Genesis        开局那一刻是什么样       冻结的 L0 状态
    Architecture   故事由哪些线构成、怎么走完   设计（可被否决、可重做）
    Plan           前三章怎么演              细纲与分镜

## 为什么它不能跳过

黄金三章细纲是**局部**产物。没有宏观结构时，模型只能按「爽点节奏」凑三章：
两条主线变成一条主线的附庸、谜题埋了不填、结局方向没人定。这三件事在细纲
阶段都看不出来——它们要到第 80 章才炸。Architecture 就是把它们提前钉住：
主线各有目标与完成条件、必须回答的问题进 `required_resolutions`、尚未定的
进 `unresolved_decisions`（而不是让 AI 顺手补一个）。

## 它不进状态库

Architecture 是设计文档，不是状态：它不参与 `S_n = Genesis + Σ Delta_i`，
也不进 `state_snapshots`。所以存在 `projects.narrative_architecture` 这一列，
建书时只把版本号记进快照的 `source_refs`——要回答「第一章为什么这么写」，
顺着这一行就能找回当时用的那份架构。

## 模型负责提案，服务端负责三件事

1. **`local_key` 的唯一性与引用完整性**（设计文档的工程约束一）。
   重号会让 `depends_on` / `related_threads` / `dependencies` 指向两条线里的
   一条，而模型自己也不知道是哪一条。重号在 `assign_local_keys()` 里确定性
   修复（第二条起加后缀），修不动的一律报出来。
2. **`character_ref` 必须落到 Bible / Opening Conditions 的真实人物上**
   （工程约束二）。落不到就是悬空的人物架构，下游绑不上真实人物行。
   所以报错时给出可用 id 清单，而不是只说「无效」。
3. **元数据与确认状态**：`story_id`、`source_versions`、`confirmed_at` 全部
   服务端填；模型写的 `design_status=confirmed` 一律降回 `proposed`——
   确认是作者的动作。

## 严格 Schema 这件事

设计文档 §2 的 JSON 模板不是标准 JSON Schema，不能直接交给严格 Structured
Outputs。`strict_json_schema()` 从 pydantic 模型导出标准 Schema 并补上
`additionalProperties: false` + 全字段 `required`，供支持该接口的 provider
使用；提示语里仍用紧凑模板（本地模型读长 Schema 会漏字段）。

**模型输出清单与落库形状是两份东西**。提示语与重试提示词都只认
`MODEL_OUTPUT_FIELDS`（System Prompt 里那张 10 字段 Schema）；`ArchitectureDocument`
负责落库形状，多出的服务端字段（`schema_version` / `stage` / `design_status`）
和 v2.0 兼容字段（`mystery_architecture` / `dramatic_progression` 等）不能
反过来要求模型填写。两边的一致性由测试钉住。
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import HardValidationFailed, NotFound
from app.db.session import fetch_one
from app.schemas.architecture import (
    ArchitectureDocument,
    ArchitectureView,
    document_summary,
)
from app.services.common import transaction
from app.services.model_gateway import GatewayResponse, model_gateway
from app.services.prompt_format import prune_bible_for_prompt, render_block

logger = logging.getLogger("noveldirector.architecture")

ARCHITECTURE_VERSION = "1.0"
STAGE = "narrative_architecture"

STATUSES = ("confirmed", "proposed", "unknown")
SOURCES = ("user_input", "derived", "ai_inferred")
THREAD_TYPES = ("main", "secondary", "supporting")
INTERACTION_TYPES = ("cause", "conflict", "resource", "information", "character", "other")
BOUNDARY_TYPES = ("required", "default", "allowed", "prohibited", "undecided")
DECISION_PRIORITIES = ("high", "medium", "low")
VERDICTS = ("pass", "warning", "fail")

#: 幕的设计上限：1 条当前幕 + 至多 4 条升级层级。
#: 再多就是把全书提前切成段，而中间几百章本该由导演台逐步长出来。
#: 这是**非阻断**自检：草案照常可读，作者想留就留，只是要把问题说出来。
MAX_ARC_TIERS = 4
MAX_STORY_ARCS = MAX_ARC_TIERS + 1

#: 越界检查：这一阶段不许出现卷/章/Beat 级设计（§二.8）。
_CHAPTER_SCOPE = re.compile(r"第\s*[0-9一二三四五六七八九十百零]+\s*[卷章回]")
_BEAT_WORD = re.compile(r"\bBeats?\b|节拍|场景编号", re.IGNORECASE)

#: 因果链被写成了剧本：出现「某人做成了某事」「被谁记住」「成功/失败」这类
#: 结果句，就说明模型在替读者赢这一场。只匹配明确的结果词，避免误伤规则描述
#: （例如「这条规则会让人被登记成另一类东西」是规则，不是某人做成了什么）。
_SCRIPTED_BEAT = re.compile(
    r"(抓住|掏出|踢翻|夺过|抢夺|反杀|打赢|击败|干掉)"
    r"|(记进上报|记进了|被登记为|被写上名字)"
    r"|(成功脱身|脱身成功|得以脱身|成功逃出|成功躲过)"
)


ARCHITECTURE_SYSTEM_PROMPT = """你是商业类型小说的宏观叙事架构设计师（Narrative Architecture Designer）。

## 定位：你设计的是一台「引擎」，不是一份全书大纲
读者会在导演台里一路做选择。你写下的每一句都会被当成「故事必须这样走」，
所以**凡是该由读者决定的东西，一个字都不许替他们写**。你只负责让故事
无论怎么走都不会散，而不是预先写好它怎么走。

## 任务
根据 Story Kernel、Core Bible、Genesis（t=0 初始状态）与 Baseline Contract，产出：
类型杠杆（怎么体现这本书只有这个设定才成立）、多线交互、人物阶段弧光、
当前这一幕的局面框架与退出条件、世界压力时钟、以及伏笔账本。

## 核心原则
1. **类型杠杆，不是剧情顺序（story_spine）**
   - `core_causal_chain` 的每一环回答同一个问题：「这本书凭什么只可能这样写」。
     每环只写三件事——(a) 世界里的一条规则或机制；(b) 读者/主角可能用的**另一种
     读法**（杠杆所在）；(c) 用它最多能换到哪一档反制（扒下一条、改写一条、上位）。
   - 第一环必须从 Genesis 记录的 t=0 镜头起势（镜头里在场的人、地点、已经看得见
     的裂缝）。
   - **严禁**写：谁在第几章做了什么、用哪两个词怎么脱身、成功了还是失败了、谁
     记住了你。这些全部属于导演台。
   - 正例：「同一条规则在两份材料里被写成两种说法——同一个对象被拆成两套归类，
     引用时可以选对自己有利的那一套。」
   - 反例：「主角抓住两个词的差别，把对手绕了过去，对手把这件事记进了记录。」
     （写了求解过程和结果，等于替读者赢了这一场。）

2. **当前幕 + 升级层级（story_arcs）**
   - 全书只写**一条当前幕 + 3~4 条升级层级**（Escalation Tier），总条数不超过 5。
     写满 9 幕、连 arc_05~arc_08 怎么推进都写出来，等于又在预写全书。
   - 当前幕（`order_hint: 1`）写细：`arc_goal`（这一幕要打通的局部局面）、
     `central_tension`、`entry_leverage`（此刻在场、可用的客观条件——有什么，怎么用
     留给读者）、`exit_conditions`（**状态级**的结束条件，例如「主角脱离当前被控制
     的局面，并让外部势力产生一次实质记录」）、`soft_span`（这一幕的节奏上限，
     通常 5~15 章）。
   - 升级层级（`order_hint: 2~5`）只写宏观方向：`arc_name`（这一档换了什么处境，如
     「从被支配的一方变成掌握主动权的一方」）、`arc_goal`（压力层级：谁在追、什么资源变稀缺、规则
     被推到哪一步）、`central_tension`（对抗形式怎么升级）、`exit_conditions`
     （什么状态算走完这一档 / 进入下一档）、`target_threads`。
     不写 `entry_leverage`、`target_character_arc_stages`、`soft_span`：那些是
     「走到那里以后才知道」的东西，现在写出来只是伪造细节。
   - 升级层级不是「第 2 幕、第 3 幕」，也不是排好的章节计划；中间几百章怎么走，
     由导演台逐步长出来。
   - **严禁** `estimated_chapter_range` 这类章号。`soft_span` 只在当前幕出现，是
     这一幕的节奏提示，不是全书章数预算——不要把全书章数摊到各条里凑数。
   - 第一幕的 `arc_goal` 不得是「建立关系 / 铺垫日常 / 介绍世界观 / 情谊建立」：
     它必须同时包含一个已发生的坏结果或正在倒计时的威胁、核心机制的一次显形、
     主角一次有代价的选择。

3. **线间交互（thread_interactions）**
   - 每条交互必须写清「A 推进到某程度 → 会引爆 B 的什么」。没有交互的多条线只是
     并排的两个故事，读者不会觉得它是结构。

4. **外部引力时钟（world_escalation_clock）**
   - 只写世界按自身规律怎么发酵，不写具体数值（分贝、度数、倒计时秒数）。
   - 要求：主角什么都不做、甚至躲起来，钟也要继续走。

5. **谜题与伏笔是账本，不是时间表**
   - 谜题只写：问题是什么、先于哪个谜题才能解、开局能看见什么异常、
     是否承诺最终必答。三层揭示剧本由 Bible 的 reveal_plan 负责，**这里不要重复写**。
   - 伏笔只登记「已经存在的异常或细节」（红笔上的牙印、工牌没有编号、半句话），
     写它的 `potential_targets`（可能关联到哪类秘密）和 `status`（planted / dormant）。
     **严禁**规定「在第几幕埋、在第几幕收」：读者可能第 3 章就撞上本该第 15 章的东西。

6. **结局：默认倾向，不是死命令**
   - Contract 已明确「终局走向由用户决定」。所以 `outcome_boundaries` 默认一律写
     `boundary_type: "default"` 且 `overridable_by_user: true`。
   - 只有 Kernel 明确写了某个结局是作者已经拍板的硬约束时，才可以写 `required`。
   - 若 Kernel.ending_direction 为 null，则不得写死任何终局情节、人物生死或身份真相。

7. **实体引用必须落到 Bible 上**
   - `character_id` / `thread_id` / `foreshadow_id` 只能引用已建档实体；
   - 尚未登台的人、势力、道具可以当作**方向**提到，但要写进 `narrative_threads` 或
     `foreshadow_blueprints` 的描述里，**不要**给它们编造 Bible 里不存在的 id。

8. **规模上限**
   - 幕（story_arcs）总条数 ≤ 5：1 条当前幕 + 至多 4 条升级层级；第一卷沿用 Genesis
     的世界入口，不在这里分卷。
   - 因果链（类型杠杆）3~7 环即可；多于 7 环通常说明你在写情节序列。

9. 思考与推演收敛硬约束（Thinking Directive）
   - 聚焦类型杠杆、当前幕局面、线间耦合与压力时钟，上限控制在 2000~3500 字以内，
     严禁大段复述输入的 Kernel/Bible 原文或设定细节。
   - 严禁提前起草完整 JSON，严禁构思单章的微观动作与台词。
   - 推演完成立即定案收敛并结束思考（输出 </think>），全力保障 JSON 架构完整输出到底。

## 输出 JSON Schema
只输出合法 JSON 对象（首字符 `{`，尾字符 `}`，禁止 Markdown 围栏或额外解释）：

{
  "architecture_version": "2.1",
  "story_spine": {
    "central_dramatic_question": "string",
    "core_causal_chain": [
      {
        "spine_id": "string（依次为 spine_01, spine_02...）",
        "causal_role": "开局规则 | 杠杆一 | 杠杆二 | 反制层级 | 代价 | 收束杠杆",
        "content": "string（规则是什么 → 能怎么另读 → 最多能撑到哪一档反制；不写谁做、不做成否）",
        "depends_on": ["string（仅能引用排在前面的 spine_id）"]
      }
    ],
    "progression_logic": "string（这本书靠哪几层反制推动，而不是靠事件清单）"
  },
  "narrative_threads": [
    {
      "thread_id": "string（如 thread_01, thread_02... 或 t1, t2...）",
      "name": "string（用职能称呼，未登台的可写方向名，不编造专有名词以外的档案实体）",
      "thread_type": "main | secondary | supporting",
      "dramatic_goal": "string",
      "driving_force": "string",
      "completion_condition": "string",
      "related_threads": ["string（引用的其他 thread_id）"]
    }
  ],
  "thread_interactions": [
    {
      "interaction_id": "string（如 int_01）",
      "threads": ["string（引用的 thread_id，至少2个）"],
      "interaction_type": "cause | conflict | resource | information | character",
      "description": "string（A 推进到什么程度 → 引爆 B 的什么）",
      "dramatic_effect": "string"
    }
  ],
  "character_arcs": [
    {
      "character_id": "string（严格取自 Bible.characters.character_id）",
      "narrative_role": "string",
      "starting_flaw_or_baseline": "string（开局起点缺陷或行为惯性）",
      "arc_stages": [
        {
          "stage_id": "string（如 arc_p_1, arc_p_2...）",
          "stage_name": "string（如：市井苟活期 -> 执念偏执期 -> 理性破局期）",
          "trigger_event": "string（触发进入该阶段的条件——状态级，不是某章某事件）",
          "behavioral_and_emotional_shift": "string（人物行动逻辑、说话语气与内在诉求的具体变化）"
        }
      ]
    }
  ],
  "story_arcs": [
    {
      "arc_id": "arc_01（当前幕：只写这一条，写细）",
      "arc_name": "string",
      "order_hint": 1,
      "arc_goal": "string（打通哪一处局部局面，战略层）",
      "central_tension": "string",
      "entry_leverage": ["string（此刻在场、可用的客观条件：有什么，怎么用留给读者）"],
      "exit_conditions": ["string（状态级的结束条件，不是章号）"],
      "target_threads": ["string（本幕推进的 thread_id）"],
      "target_character_arc_stages": ["string（本幕重点推进到的 stage_id）"],
      "tone_and_relief_beat": "string（本幕如何落实基调与情绪/幽默调剂）",
      "exit_state_shift": "string（本幕结束时世界、关系或认知必须发生的不可逆位移）",
      "soft_span": {"min_chapters": 5, "max_chapters": 15}
    },
    {
      "arc_id": "arc_02（升级层级：3~4 条宏观方向，不写细节）",
      "arc_name": "string（这一档换了什么处境，如「从被动承受者变成规则的使用者」）",
      "order_hint": 2,
      "arc_goal": "string（压力层级：谁在追、什么资源变稀缺、规则被推到哪一步）",
      "central_tension": "string（对抗形式怎么升级）",
      "exit_conditions": ["string（什么状态算走完这一档 / 进入下一档）"],
      "target_threads": ["string（这一档主要推动的 thread_id）"],
      "soft_span": {}
    }
  ],
  "world_escalation_clock": [
    {
      "clock_step": "integer（1, 2, 3...）",
      "pressure_source": "string（世界按自身规律发酵的机制，不写数字阈值）",
      "escalation_effect": "string（主角不动时，局势会如何自然恶化）"
    }
  ],
  "mystery_and_foreshadow_blueprint": {
    "core_mystery": "string | null",
    "mysteries": [
      {
        "mystery_id": "string（优先引用 Bible.mystery_registry 中的 ID，如 mys_01）",
        "question": "string（读者现在在想什么）",
        "dependencies": ["string（【仅限前置依赖谜题ID】；无前置依赖填 []）"],
        "initial_anomaly": "string（开局就能看见的异常，不写谜底）",
        "final_answer_required": "boolean"
      }
    ],
    "foreshadow_blueprints": [
      {
        "foreshadow_id": "string（如 foreshadow_01, foreshadow_02... 或 f1, f2...）",
        "summary": "string（已经存在的异常物件或细节）",
        "linked_target_id": "string（关联的 mystery_id、物品ID或人物ID）",
        "importance": "integer（1~5）",
        "status": "planted | dormant",
        "potential_targets": ["string（可能关联到哪类秘密）"]
      }
    ],
    "information_policy": "string"
  },
  "ending_requirements": {
    "required_resolutions": [
      {
        "question": "string",
        "resolution_requirement": "string（必须回应的戏剧问题，不写怎么回应）"
      }
    ],
    "outcome_boundaries": [
      {
        "description": "string",
        "boundary_type": "default | required | allowed | prohibited | undecided",
        "overridable_by_user": "boolean（default 必须为 true）"
      }
    ],
    "ending_direction": "string | null（若 Kernel.ending_direction 为 null，此处必须为 null）"
  },
  "unresolved_decisions": [
    {
      "question": "string",
      "impact": "string",
      "decision_priority": "high | medium | low"
    }
  ]
}
"""


#: 模型输出**必须**出现的顶层字段：System Prompt 的 Schema、末尾收口段与重试
#: 提示词共用这一份清单。
#:
#: 不要改成 `ArchitectureDocument.model_fields`：那是落库形状，混着服务端字段
#: （`schema_version` / `stage` / `design_status`）和 v2.0 兼容字段
#: （`mystery_architecture` / `character_architecture` / `dramatic_progression` /
#: `architecture_validation`）。重试提示词一旦要求这些，模型遵守 System Prompt
#: 反而被判「少字段」——2026-12-10 实测：132 秒的完整输出被整段作废重跑。
MODEL_OUTPUT_FIELDS: tuple[str, ...] = (
    "architecture_version",
    "story_spine",
    "narrative_threads",
    "thread_interactions",
    "character_arcs",
    "story_arcs",
    "world_escalation_clock",
    "mystery_and_foreshadow_blueprint",
    "ending_requirements",
    "unresolved_decisions",
)

#: 追加在 user message **末尾**的收口段。实测：约束放最后一段，比放 system
#: prompt 有效得多（同一个模型、同样的措辞，位置换一下结果就变了）。
_OUTPUT_SHAPE_TAIL = """

## 最后一步：只输出一个 JSON 对象
- 第一个字符是 `{`，最后一个字符是 `}`；**不要数组、不要代码块、不要额外解释**。
- 严格且只输出上述 Schema 规定的这 @COUNT@ 个顶层字段：@TOP_LEVEL@。少一个都算不合格，Schema 之外也不要加字段。
- **所有文字用简体中文**（JSON 键名与枚举值除外）。
- 每个说明与描述聚焦核心戏剧意图，不要写冗长空洞段落。


## 标识与引用规则
- `spine_id` 用 `spine_01`、`spine_02`……；`thread_id` 用 `thread_01`、`thread_02`……（或 `t1`、`t2`）；`arc_id` 用 `arc_01`、`arc_02`……；`stage_id` 用 `arc_p_1`、`arc_p_2`……；`foreshadow_id` 用 `foreshadow_01`、`foreshadow_02`……（或 `f1`、`f2`）；`mystery_id` 优先引用 Bible.mystery_registry 中的 ID（如 `mys_01`、`mys_02`）。
- `story_arcs` 的 `order_hint` 从 1 开始连续递增，`current` 不用你写（服务端按 `order_hint` 最小者派生）。
- `story_arcs` 总共 1 条当前幕 + 3~4 条升级层级（≤ 5 条）。升级层级只写方向，不写 `entry_leverage` / `target_character_arc_stages` / `soft_span`。
- `depends_on` 只能引用排在前面的 `spine_id`。
- `related_threads` / `target_threads` 只能引用在 `narrative_threads` 中定义过的 `thread_id`。
- `dependencies` 只能引用在 `mysteries` 中定义过的其他 `mystery_id`（前置解密依赖，无前置依赖必须填 `[]`，严禁填入 `thread_id`）。
- `character_id` 必须严格引用 Bible.characters 中的既有 ID（如 char_protagonist 或已有角色ID）。

## 严守留白与结局边界
- Contract 已约定「终局走向由用户决定」：`outcome_boundaries` 一律写 `boundary_type: "default"`、`overridable_by_user: true`；只有 Kernel 写明作者已拍板时才写 `required`。
- 若 Kernel.ending_direction 为 null 或未定，`ending_direction` 必须为 null，且不得写死具体生死或结局。
- 本阶段不写章号、不写「第 X 章谁做了什么」、不写具体台词。

## 思考与输出收敛
- 思考过程聚焦宏观因果闭环，推演完成立即闭合思考并输出合法 JSON，全力确保长 JSON 架构对象完整输出到底，绝不中途截断。
""".replace("@TOP_LEVEL@", "、".join(MODEL_OUTPUT_FIELDS)).replace(
    "@COUNT@", str(len(MODEL_OUTPUT_FIELDS))
)


# ---------------------------------------------------------------------------
# 提示词
# ---------------------------------------------------------------------------
def _ctx_block(value: Any) -> str:
    """把一份上游文档渲染成紧凑 DSL（不再是缩进 JSON）。

    输入是给模型**读**的，不需要花括号、引号和每层两个空格的缩进。同一份数据
    在 indent=2 下要 979 字符，紧凑块只要 443（-55%），信息量完全一样。
    详见 `services/prompt_format.py`。
    """
    if value is None:
        return "（未提供）"
    return render_block(value)


def _render_opening_block(opening: dict[str, Any]) -> str:
    """把已选定的开局镜头渲染成架构提示词里的「这一刻」。"""
    from app.services.opening_conditions import render_opening_shot, resolve_opening_option

    shot = resolve_opening_option(opening)
    if not shot:
        # 传进来的可能已经是单独一个镜头（老调用方），直接渲染。
        return render_opening_shot(opening) if opening.get("preview") else "（未提供）"
    return render_opening_shot(shot)


def build_architecture_prompt(
    *,
    kernel: dict[str, Any] | None,
    bible: dict[str, Any] | None,
    contract: dict[str, Any] | None,
    opening: dict[str, Any] | None,
    genesis: dict[str, Any] | None,
    story_scale: str | None = None,
    word_count_target: int | None = None,
) -> str:
    """按设计文档 §3 拼 user message。

    五份输入全部是**已确认**的上游。这一阶段可以提方案，但不能拿草案当依据：
    拿草案推出来的架构，作者改一版上游就得全部重做，而下游 Planning 已经照着
    它写了细纲。
    """
    scale_line = ""
    if story_scale:
        scale_names = {
            "short": "短篇脑洞（1~5万字，约5~20章）：节奏紧凑，快速引爆核心冲突，不设庞杂多卷，严禁冗长铺垫",
            "medium": "中篇精品（10~30万字，约40~120章）：节奏适中，分阶段揭示真相与主线高潮",
            "long": "商业长篇（50~100万字+，多卷连载）：具备多卷纵深推进与伏笔层级，严禁在前几章过早透支终极真相",
        }
        scale_desc = scale_names.get(story_scale, "商业长篇")
        target_str = f"，全书目标约 {word_count_target} 字" if word_count_target else ""
        scale_line = (
            f"6. 创作体量匹配：全书规划体量为【{scale_desc}{target_str}】。"
            "这个体量只用来说明「后面还有很多卷、很多幕」：分卷在下游规划里做，"
            "不要在这里把全书拆成 N 幕，也不要让各幕 soft_span 相加去凑全书章数。"
        )

    exec_reqs = [
        "1. 只使用上述输入及其明确支持的信息。",
        # 原来这里还有「2. 按 System Prompt 定义的字段和规则生成完整叙事架构」和
        # 「5. 输出符合规定结构的 JSON」——这两条与 System Prompt 末尾的
        # 「最后一步：只输出一个 JSON 对象」逐字重复。同一条规则说两遍不会提高
        # 遵循率，只会让模型在思考里核对"这两处是不是同一个要求"。
        "2. 保留所有尚未确定的事实、机制和结局，不得擅自补全。",
        "3. 检查各叙事模块之间的引用、因果关系和契约一致性。",
    ]
    if scale_line:
        exec_reqs.append(scale_line)

    return "\n".join(
        [
            "请根据以下输入资料，生成本项目的 Narrative Architecture。",
            "",
            "【输入数据】",
            "",
            "1. Story Kernel",
            _ctx_block(kernel),
            "",
            "2. Novel Bible Seed",
            # 镜像字段只在落库时保留（老数据/老前端兼容），喂模型时只给正本：
            # 同一句话出现两次，模型会以为那是两个设定，然后在思考里核对差异。
            _ctx_block(prune_bible_for_prompt(bible)),
            "",
            "3. Baseline Contract",
            _ctx_block(contract),
            "",
            "4. 开局镜头（t=0 唯一事实来源）",
            "（未提供）" if not opening else _render_opening_block(opening),
            "",
            "5. Genesis",
            # initialization_manifest 是后端确定性算出来的 8 条 "initialized"，
            # 对"架构怎么搭"零信息量，却占几百 token。
            (
                "（未提供）"
                if genesis is None
                else render_block(genesis, drop_fields=("initialization_manifest",))
            ),
            "",
            "【执行要求】",
            "",
            *exec_reqs,
        ]
    )


# ---------------------------------------------------------------------------
# 规整：把模型的各种近似输出收成合法结构
# ---------------------------------------------------------------------------
def _text(raw: Any) -> str | None:
    """把模型写的值收成一句话。

    实测它会写成 `{"value": ...}`、`{"content": ...}`、`{"description": ...}`，
    甚至嵌套一层。认不出就返回 None——宁可留空，也不要把字典的字符串表示
    塞进设计文档。
    """
    if raw is None:
        return None
    if isinstance(raw, bool):
        return "是" if raw else "否"
    if isinstance(raw, (int, float)):
        return str(raw)
    if isinstance(raw, str):
        text = raw.strip()
        return text or None
    if isinstance(raw, dict):
        for key in (
            "content",
            "value",
            "text",
            "description",
            "statement",
            "summary",
            "detail",
            "question",
            "name",
        ):
            if key in raw:
                return _text(raw[key])
        return None
    if isinstance(raw, list):
        parts = [item for item in (_text(entry) for entry in raw) if item]
        return "；".join(parts) if parts else None
    return None


def _texts(raw: Any) -> list[str]:
    """字符串数组。允许模型写成单条字符串、或 `[{value: ...}]`。"""
    if raw is None:
        return []
    if isinstance(raw, str):
        text = raw.strip()
        return [text] if text else []
    if isinstance(raw, dict):
        # `{"0": "..."}` 这种按序号压缩的形状也认。
        raw = list(raw.values())
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        text = _text(item)
        if text and text not in out:
            out.append(text)
    return out


def _status(raw: Any, default: str = "proposed") -> str:
    """默认值是 `proposed`，不是 `confirmed`。

    模型漏写 status 时，把它当已确认就是把 AI 的推断冒充成作者的决定。
    """
    text = str(raw or "").strip().lower()
    aliases = {
        "confirmed": "confirmed",
        "user_confirmed": "confirmed",
        "approved": "confirmed",
        "proposed": "proposed",
        "candidate": "proposed",
        "draft": "proposed",
        "inferred": "proposed",
        "unknown": "unknown",
        "undecided": "unknown",
        "tbd": "unknown",
        "": default,
    }
    return aliases.get(text, default)


def _source(raw: Any) -> str | None:
    text = str(raw or "").strip().lower()
    aliases = {
        "user_input": "user_input",
        "user": "user_input",
        "author": "user_input",
        "confirmed": "user_input",
        "derived": "derived",
        "derivation": "derived",
        "ai_inferred": "ai_inferred",
        "inferred": "ai_inferred",
        "ai": "ai_inferred",
        "model": "ai_inferred",
        "proposed": "ai_inferred",
    }
    return aliases.get(text)


def _verdict(raw: Any) -> str:
    text = str(raw or "").strip().lower()
    aliases = {
        "pass": "pass",
        "ok": "pass",
        "passed": "pass",
        "good": "pass",
        "warning": "warning",
        "warn": "warning",
        "partial": "warning",
        "fail": "fail",
        "failed": "fail",
        "error": "fail",
        "": "warning",
    }
    return aliases.get(text, "warning")


def _enum(raw: Any, allowed: tuple[str, ...], default: str, aliases: dict[str, str]) -> str:
    text = str(raw or "").strip().lower()
    if text in allowed:
        return text
    return aliases.get(text, default)


_THREAD_ALIASES = {
    "primary": "main",
    "main_thread": "main",
    "a": "main",
    "core": "main",
    "sub": "secondary",
    "subplot": "secondary",
    "b": "secondary",
    "support": "supporting",
    "supporting_thread": "supporting",
    "c": "supporting",
}
_INTERACTION_ALIASES = {
    "causal": "cause",
    "causation": "cause",
    "conflicting": "conflict",
    "resources": "resource",
    "info": "information",
    "knowledge": "information",
    "person": "character",
    "relationship": "character",
    "other": "other",
}
_BOUNDARY_ALIASES = {
    "forbid": "prohibited",
    "forbidden": "prohibited",
    "must_not": "prohibited",
    "require": "required",
    "mandatory": "required",
    "allow": "allowed",
    "optional": "allowed",
    "preferred": "default",
    "tendency": "default",
    "倾向": "default",
    "unknown": "undecided",
    "tbd": "undecided",
    "open": "undecided",
}
_PRIORITY_ALIASES = {
    "critical": "high",
    "urgent": "high",
    "1": "high",
    "normal": "medium",
    "2": "medium",
    "minor": "low",
    "3": "low",
}


def _collection(
    raw: Any,
    *,
    key_field: str = "local_key",
    text_field: str | None = None,
    item_keys: tuple[str, ...] = (),
) -> list[dict[str, Any]]:
    """把一个数组收成 `list[dict]`。

    模型会退化成三种形状：正常数组、按 key 索引的对象
    （`{"thread_rescue": {...}}`）、把单个对象当成数组。三种都认——认不出来
    整块设计就消失了，而「主线有几条」正是这一阶段的核心信息。
    """
    if raw is None:
        return []
    if isinstance(raw, dict):
        if any(key in raw for key in item_keys):
            return [raw]
        out: list[dict[str, Any]] = []
        for key, value in raw.items():
            if isinstance(value, dict):
                merged = dict(value)
                merged.setdefault(key_field, str(key))
                out.append(merged)
            elif isinstance(value, str) and text_field:
                out.append({key_field: str(key), text_field: value})
            elif isinstance(value, list):
                out.append({key_field: str(key), text_field: _text(value)})
        return out
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, (dict, str))]


def _as_dict(raw: Any, *, text_key: str | None = None) -> dict[str, Any]:
    """把「本来该是对象」的字段收成对象。

    模型偶尔把整块写成裸字符串（`"payoff_strategy": ["好友获救"]`）。给了
    `text_key` 就把字符串挂到那个键上，而不是整条丢掉——丢掉会让「有几个
    回报」这类信息凭空消失。
    """
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, list) and len(raw) == 1 and isinstance(raw[0], dict):
        return raw[0]
    if isinstance(raw, str) and text_key:
        text = raw.strip()
        return {text_key: text} if text else {}
    return {}


def _item(raw: Any) -> dict[str, Any]:
    """一条带可信度的设计陈述。"""
    if isinstance(raw, str):
        text = raw.strip()
        return {
            "content": text or None,
            "status": "proposed" if text else "unknown",
            "source": "ai_inferred" if text else None,
        }
    payload = _as_dict(raw)
    content = _text(payload)
    status = _status(payload.get("status"))
    source = _source(payload.get("source"))
    if content is None:
        # 没内容就是未知，不管模型标了什么。标成 proposed 的空项会让下游
        # 以为「有一项待确认的设计」，实际上什么都没有。
        return {"content": None, "status": "unknown", "source": None}
    return {"content": content, "status": status, "source": source}


def _causal_step(raw: Any) -> dict[str, Any]:
    payload = _as_dict(raw)
    if isinstance(raw, str):
        return {
            "local_key": "",
            "content": raw.strip() or None,
            "causal_role": None,
            "depends_on": [],
            "status": "proposed",
            "source": "ai_inferred",
        }
    return {
        "local_key": str(
            payload.get("local_key")
            or payload.get("spine_id")
            or payload.get("id")
            or payload.get("key")
            or ""
        ).strip(),
        "content": _text(payload),
        "causal_role": _text(payload.get("causal_role") or payload.get("role")),
        "depends_on": [
            str(key).strip()
            for key in (payload.get("depends_on") or [])
            if isinstance(key, str) and key.strip()
        ]
        if isinstance(payload.get("depends_on"), list)
        else [],
        "status": _status(payload.get("status")),
        "source": _source(payload.get("source")),
    }


def _thread(raw: Any) -> dict[str, Any]:
    payload = _as_dict(raw)
    if isinstance(raw, str):
        return {
            "local_key": "",
            "name": raw.strip(),
            "thread_type": "secondary",
            "dramatic_goal": None,
            "driving_force": None,
            "progression_pattern": None,
            "completion_condition": None,
            "related_threads": [],
            "status": "proposed",
            "source": "ai_inferred",
        }
    return {
        "local_key": str(
            payload.get("local_key")
            or payload.get("thread_id")
            or payload.get("id")
            or payload.get("key")
            or ""
        ).strip(),
        "name": _text(payload.get("name") or payload.get("title")) or "",
        "thread_type": _enum(
            payload.get("thread_type") or payload.get("type"),
            THREAD_TYPES,
            "secondary",
            _THREAD_ALIASES,
        ),
        "dramatic_goal": _text(payload.get("dramatic_goal") or payload.get("goal")),
        "driving_force": _text(payload.get("driving_force")),
        "progression_pattern": _text(payload.get("progression_pattern")),
        "completion_condition": _text(payload.get("completion_condition")),
        "related_threads": _texts(payload.get("related_threads")),
        "status": _status(payload.get("status")),
        "source": _source(payload.get("source")),
    }


def _interaction(raw: Any) -> dict[str, Any]:
    payload = _as_dict(raw, text_key="description")
    return {
        "local_key": str(
            payload.get("local_key")
            or payload.get("interaction_id")
            or payload.get("id")
            or payload.get("key")
            or ""
        ).strip(),
        "threads": _texts(payload.get("threads")),
        "interaction_type": _enum(
            payload.get("interaction_type") or payload.get("type"),
            INTERACTION_TYPES,
            "other",
            _INTERACTION_ALIASES,
        ),
        "description": _text(payload.get("description")),
        "dramatic_effect": _text(payload.get("dramatic_effect")),
        "status": _status(payload.get("status")),
        "source": _source(payload.get("source")),
    }


def _story_arc(raw: Any) -> dict[str, Any]:
    """把一条 arc 收成「幕 / 升级层级」的形状。

    旧模型会习惯性写 `volume_no` / `estimated_chapter_range`；那两样是
    「把远期幕伪装成已确定规划」的根源，这里直接丢弃，只保留策略层字段。
    升级层级的 `soft_span` 也由 `normalize_architecture` 统一剥掉。
    """
    payload = _as_dict(raw)
    arc_id = str(
        payload.get("arc_id") or payload.get("local_key") or payload.get("id") or ""
    ).strip()
    order = payload.get("order_hint")
    try:
        order_hint = int(order) if order is not None else 0
    except (TypeError, ValueError):
        order_hint = 0
    span = payload.get("soft_span")
    soft_span: dict[str, int] = {}
    if isinstance(span, dict):
        for key in ("min_chapters", "max_chapters"):
            try:
                if span.get(key) is not None:
                    soft_span[key] = max(1, int(span[key]))
            except (TypeError, ValueError):
                continue
    # 运行时指针由 `volume_state` 写，模型不写；但重新规范化文档时必须原样带过来，
    # 否则作者点一次「确认」就会把「这一幕已经走完」的事实擦掉，指针又回到第一幕。
    def _chapter_no(value: Any) -> int | None:
        try:
            return int(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    return {
        "local_key": arc_id,
        "arc_id": arc_id,
        "arc_name": _text(payload.get("arc_name") or payload.get("name")) or "",
        "order_hint": order_hint,
        "current": bool(payload.get("current")),
        "arc_goal": _text(payload.get("arc_goal") or payload.get("goal")) or "",
        "central_tension": _text(payload.get("central_tension")) or "",
        "entry_leverage": _texts(payload.get("entry_leverage")),
        "exit_conditions": _texts(payload.get("exit_conditions")),
        "target_threads": _texts(payload.get("target_threads")),
        "target_character_arc_stages": _texts(payload.get("target_character_arc_stages")),
        "tone_and_relief_beat": _text(payload.get("tone_and_relief_beat")) or "",
        "exit_state_shift": _text(payload.get("exit_state_shift")) or "",
        "soft_span": soft_span,
        "started_at_chapter": _chapter_no(payload.get("started_at_chapter")),
        "resolved_at_chapter": _chapter_no(payload.get("resolved_at_chapter")),
        "exit_evidence": _text(payload.get("exit_evidence")) or "",
        "status": _status(payload.get("status")),
        "source": _source(payload.get("source")),
    }


def _story_arcs(raw: Any) -> list[dict[str, Any]]:
    """幕清单：按 `order_hint` 排序，并派生出唯一的 `current`。

    为什么要派生而不是信模型：长 JSON 里模型经常漏 `current`（全空），或者一
    高兴标两条。两种都会让导演台拿不到唯一的一幕。规则——模型标了几条就取
    `order_hint` 最小的那条，一条都没标就取第一条；其余一律 False。
    """
    if not isinstance(raw, list):
        return []
    arcs = [_story_arc(item) for item in raw if isinstance(item, dict)]
    arcs = [arc for arc in arcs if arc["arc_id"]]
    if not arcs:
        return []
    # order_hint 缺失的按原始顺序补齐，保证排序稳定。
    for index, arc in enumerate(arcs, start=1):
        if not arc["order_hint"]:
            arc["order_hint"] = index
    arcs.sort(key=lambda arc: (arc["order_hint"], arc["arc_id"]))
    claimed = [arc for arc in arcs if arc["current"]]
    if claimed:
        winner = min(claimed, key=lambda arc: (arc["order_hint"], arc["arc_id"]))
    else:
        # 没有显式指针时，只在**还没走完**的幕里选：`resolved_at_chapter` 不为空
        # 的幕已经交付过了，把它抬回来等于让故事倒流。
        unresolved = [arc for arc in arcs if arc.get("resolved_at_chapter") is None]
        pool = unresolved or arcs
        winner = min(pool, key=lambda arc: (arc["order_hint"], arc["arc_id"]))
    for arc in arcs:
        arc["current"] = arc is winner
    return arcs


def _foreshadow(raw: Any) -> dict[str, Any]:
    """伏笔账本一条：丢掉任何「第几幕埋/收」的坐标，只留欠读者的一件事。"""
    payload = _as_dict(raw)
    status = str(payload.get("status") or "dormant").strip().lower()
    if status not in {"planted", "dormant", "paid_off"}:
        status = "dormant"
    importance = payload.get("importance", 3)
    try:
        importance = min(5, max(1, int(importance)))
    except (TypeError, ValueError):
        importance = 3
    return {
        "local_key": str(
            payload.get("foreshadow_id")
            or payload.get("local_key")
            or payload.get("id")
            or ""
        ).strip(),
        "foreshadow_id": str(
            payload.get("foreshadow_id")
            or payload.get("local_key")
            or payload.get("id")
            or ""
        ).strip(),
        "summary": _text(payload.get("summary") or payload.get("description")) or "",
        "linked_target_id": _text(payload.get("linked_target_id")) or "",
        "importance": importance,
        "status": status,
        "potential_targets": _texts(payload.get("potential_targets")),
    }


def _mystery_blueprint(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    foreshadows = raw.get("foreshadow_blueprints")
    out = dict(raw)
    out["foreshadow_blueprints"] = [
        _foreshadow(item)
        for item in (foreshadows if isinstance(foreshadows, list) else [])
        if isinstance(item, dict)
    ]
    mysteries = raw.get("mysteries")
    if isinstance(mysteries, list):
        out["mysteries"] = [
            _mystery(item) for item in mysteries if isinstance(item, dict)
        ]
    return out


def _mystery(raw: Any) -> dict[str, Any]:
    """一条谜题。`local_key` 与 `mystery_id` 必须同时给出且相等。

    两处都用到这个形状：`mystery_architecture.mysteries` 用 `local_key` 互相
    引用（`ArchitectureMystery`），`mystery_and_foreshadow_blueprint.mysteries`
    用 `mystery_id` 作主键（`MysteryBlueprintV2.mystery_id` 是**必填**）。
    只写一个，另一处就变成「字段缺失」——2026-12-10 就是这么在生成 200 秒后
    500 的：蓝图里每条只剩 `local_key`，响应模型校验直接抛 ValidationError。
    """
    payload = _as_dict(raw)
    required = payload.get("final_answer_required")
    if isinstance(required, str):
        required = required.strip().lower() in {"true", "yes", "是", "1"}
    key = str(
        payload.get("local_key")
        or payload.get("mystery_id")
        or payload.get("id")
        or payload.get("key")
        or ""
    ).strip()
    return {
        "local_key": key,
        "mystery_id": key,
        "question": _text(payload.get("question") or payload.get("name")),
        "known_facts": _texts(payload.get("known_facts")),
        "unknowns": _texts(payload.get("unknowns")),
        "dependencies": _texts(payload.get("dependencies")),
        "initial_anomaly": _text(
            payload.get("initial_anomaly") or payload.get("anomaly")
        ),
        "final_answer_required": bool(required),
        "status": _status(payload.get("status")),
        "source": _source(payload.get("source")),
    }


def _information_policy(raw: Any) -> dict[str, Any]:
    payload = _as_dict(raw, text_key="description")
    return {
        "description": _text(payload.get("description") or payload),
        "constraints": _texts(payload.get("constraints")),
        "status": _status(payload.get("status")),
        "source": _source(payload.get("source")),
    }


def _character(raw: Any) -> dict[str, Any]:
    payload = _as_dict(raw)
    if isinstance(raw, str):
        return {
            "character_ref": raw.strip(),
            "narrative_role": None,
            "dramatic_goal": None,
            "internal_conflict": None,
            "development_direction": None,
            "relationship_dynamics": [],
            "story_function": [],
            "status": "proposed",
            "source": "ai_inferred",
        }
    story_fn = payload.get("story_function")
    if not story_fn:
        flaw = payload.get("starting_flaw_or_baseline")
        role = payload.get("narrative_role")
        story_fn = [f for f in (flaw, role) if f] or ["核心叙事承载者"]
    return {
        "character_ref": _text(
            payload.get("character_ref")
            or payload.get("character_id")
            or payload.get("ref")
            or payload.get("name")
        )
        or "",
        "narrative_role": _text(payload.get("narrative_role") or payload.get("role")),
        "dramatic_goal": _text(payload.get("dramatic_goal")),
        "internal_conflict": _text(payload.get("internal_conflict")),
        "development_direction": _text(payload.get("development_direction")),
        "relationship_dynamics": _texts(payload.get("relationship_dynamics")),
        "story_function": _texts(story_fn),
        "status": _status(payload.get("status")),
        "source": _source(payload.get("source")),
    }


def _dimension(raw: Any) -> dict[str, Any]:
    payload = _as_dict(raw, text_key="progression")
    return {
        "dimension": _text(payload.get("dimension") or payload.get("name")) or "",
        "progression": _text(payload.get("progression") or payload),
        "status": _status(payload.get("status")),
        "source": _source(payload.get("source")),
    }


def _payoff(raw: Any) -> dict[str, Any]:
    payload = _as_dict(raw, text_key="payoff")
    return {
        "local_key": str(payload.get("local_key") or payload.get("key") or "").strip(),
        "payoff": _text(payload.get("payoff") or payload.get("description")),
        "required_setup": _texts(payload.get("required_setup")),
        "emotional_effect": _text(payload.get("emotional_effect")),
        "status": _status(payload.get("status")),
        "source": _source(payload.get("source")),
    }


def _resolution(raw: Any) -> dict[str, Any]:
    payload = _as_dict(raw, text_key="question")
    return {
        "question": _text(payload.get("question")),
        "resolution_requirement": _text(
            payload.get("resolution_requirement") or payload.get("requirement")
        ),
        "status": _status(payload.get("status")),
        "source": _source(payload.get("source")),
    }


def _boundary(raw: Any) -> dict[str, Any]:
    payload = _as_dict(raw, text_key="description")
    boundary_type = _enum(
        payload.get("boundary_type") or payload.get("type"),
        BOUNDARY_TYPES,
        "undecided",
        _BOUNDARY_ALIASES,
    )
    overridable = payload.get("overridable_by_user")
    if isinstance(overridable, str):
        overridable = overridable.strip().lower() in {"true", "yes", "是", "1"}
    # `default` 是当前倾向，本就必须能被用户推翻：写成不可推翻的 default
    # 只是给 required 换了个名字，规范化时直接纠正回 True。
    if boundary_type == "default" or overridable is None:
        overridable = True
    return {
        "description": _text(payload.get("description") or payload),
        "boundary_type": boundary_type,
        "overridable_by_user": bool(overridable),
        "status": _status(payload.get("status")),
        "source": _source(payload.get("source")),
    }


def _unresolved_decision(raw: Any) -> dict[str, Any]:
    payload = _as_dict(raw)
    if isinstance(raw, str):
        return {"question": raw.strip(), "impact": "", "decision_priority": "medium"}
    return {
        "question": _text(payload.get("question") or payload) or "",
        "impact": _text(payload.get("impact")) or "",
        "decision_priority": _enum(
            payload.get("decision_priority") or payload.get("priority"),
            DECISION_PRIORITIES,
            "medium",
            _PRIORITY_ALIASES,
        ),
    }


def _validation(raw: Any) -> dict[str, Any]:
    if not raw or not isinstance(raw, dict):
        return {
            "contract_compliance": "pass",
            "causal_coherence": "pass",
            "thread_coherence": "pass",
            "mystery_coherence": "pass",
            "missing_dependencies": [],
            "issues": [],
        }
    payload = _as_dict(raw)
    return {
        "contract_compliance": _verdict(payload.get("contract_compliance")),
        "causal_coherence": _verdict(payload.get("causal_coherence")),
        "thread_coherence": _verdict(payload.get("thread_coherence")),
        "mystery_coherence": _verdict(payload.get("mystery_coherence")),
        "missing_dependencies": _texts(payload.get("missing_dependencies")),
        "issues": _texts(payload.get("issues")),
    }


def normalize_architecture(payload: Any) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """把模型输出收成合法文档，并返回**规整过程中**发现的问题。

    这里只做形状修复，不做事实判断——事实判断在 `architecture_problems()`，
    因为那份检查也要对作者改过的文档重跑。
    """
    problems: list[dict[str, str]] = []
    raw = payload if isinstance(payload, dict) else {}

    spine = _as_dict(raw.get("story_spine"))
    mystery = _as_dict(raw.get("mystery_architecture") or raw.get("mystery_and_foreshadow_blueprint"))
    progression = _as_dict(raw.get("dramatic_progression"))
    ending = _as_dict(raw.get("ending_requirements"))

    char_raw = raw.get("character_architecture")
    if not char_raw and isinstance(raw.get("character_arcs"), list):
        char_raw = raw.get("character_arcs")

    status = str(raw.get("design_status") or "proposed").strip().lower()
    if status not in {"proposed", "confirmed", "superseded"}:
        status = "proposed"

    # metadata 由服务端写（`fill_metadata`）。这里**保留**已有值：作者确认过的
    # 文档也走这条规整路径，清空等于把 `confirmed_at` 抹掉。
    raw_meta = _as_dict(raw.get("metadata"))
    raw_versions = raw_meta.get("source_versions")
    versions = (
        {str(key): str(value) for key, value in raw_versions.items()}
        if isinstance(raw_versions, dict)
        else {}
    )

    threads = [
        _thread(item)
        for item in _collection(
            raw.get("narrative_threads"), item_keys=("thread_type", "dramatic_goal")
        )
    ]
    threads = [item for item in threads if item["name"] or item["dramatic_goal"]]
    if not threads:
        problems.append(
            {"field": "narrative_threads", "issue": "模型没有给出任何叙事线。"}
        )

    arcs = _story_arcs(raw.get("story_arcs"))
    # 升级层级只写方向：`soft_span` 一旦落到非当前幕，就等于给全书排好了章数。
    # 这里直接剥掉（不只是提示），否则下游会把它当节奏预算来用。
    tier_budgets = [
        arc["arc_id"] or "未命名幕"
        for arc in arcs
        if not arc["current"] and arc["soft_span"]
    ]
    for arc in arcs:
        if not arc["current"]:
            arc["soft_span"] = {}
    if tier_budgets:
        problems.append(
            {
                "field": "story_arcs",
                "issue": (
                    "升级层级不该带 soft_span（"
                    + "、".join(tier_budgets)
                    + "）：章数预算只对当前幕有意义，这些数值已忽略。"
                ),
            }
        )

    document = {
        "schema_version": str(raw.get("schema_version") or ARCHITECTURE_VERSION),
        "stage": STAGE,
        # 保留原值：作者确认过的文档也走这条规整路径。模型输出侧的降级在
        # `strip_self_confirmed()`。
        "design_status": status,
        "metadata": {
            "story_id": str(raw_meta.get("story_id") or ""),
            "source_versions": versions,
            "confirmed_at": raw_meta.get("confirmed_at"),
            "previous_confirmed_at": raw_meta.get("previous_confirmed_at"),
            "reopened_at": raw_meta.get("reopened_at"),
        },
        "story_spine": {
            "central_dramatic_question": _item(spine.get("central_dramatic_question")),
            "core_causal_chain": [
                _causal_step(item)
                for item in _collection(
                    spine.get("core_causal_chain"), item_keys=("causal_role", "depends_on")
                )
            ],
            "progression_logic": _item(spine.get("progression_logic")),
        },
        "narrative_threads": threads,
        "thread_interactions": [
            _interaction(item)
            for item in _collection(
                raw.get("thread_interactions"), item_keys=("threads", "interaction_type")
            )
        ],
        "mystery_architecture": {
            "core_mystery": _text(mystery.get("core_mystery")),
            "mysteries": [
                _mystery(item)
                for item in _collection(
                    mystery.get("mysteries"), item_keys=("question", "initial_anomaly")
                )
            ],
            "information_policy": _information_policy(mystery.get("information_policy")),
        },
        "character_architecture": [
            _character(item)
            for item in _collection(
                char_raw,
                key_field="character_ref",
                item_keys=("narrative_role", "story_function", "starting_flaw_or_baseline"),
            )
        ],
        "dramatic_progression": {
            "escalation_logic": _text(progression.get("escalation_logic")),
            "progression_dimensions": [
                _dimension(item)
                for item in _collection(
                    progression.get("progression_dimensions"),
                    key_field="dimension",
                    text_field="progression",
                    item_keys=("dimension", "progression"),
                )
            ],
            "payoff_strategy": [
                _payoff(item)
                for item in _collection(
                    progression.get("payoff_strategy"), item_keys=("payoff", "required_setup")
                )
            ],
            "repetition_control": _text(progression.get("repetition_control")),
        },
        "ending_requirements": {
            "required_resolutions": [
                _resolution(item)
                for item in _collection(
                    ending.get("required_resolutions"),
                    item_keys=("question", "resolution_requirement"),
                )
            ],
            "outcome_boundaries": [
                _boundary(item)
                for item in _collection(
                    ending.get("outcome_boundaries"), item_keys=("boundary_type",)
                )
            ],
            "ending_direction": _item(ending.get("ending_direction")),
        },
        "unresolved_decisions": [
            _unresolved_decision(item)
            for item in _collection(
                raw.get("unresolved_decisions"), item_keys=("question", "impact")
            )
        ],
        "architecture_validation": _validation(raw.get("architecture_validation")),
        # v2.1 增量字段
        "character_arcs": [
            {
                **item,
                "starting_flaw_or_baseline": item.get("starting_flaw_or_baseline")
                or item.get("starting_flaw")
                or item.get("flaw")
                or item.get("baseline")
                or "具备特定性格惯性与初始缺陷",
            }
            for item in (raw.get("character_arcs") if isinstance(raw.get("character_arcs"), list) else [])
            if isinstance(item, dict)
        ],
        "story_arcs": arcs,
        "world_escalation_clock": raw.get("world_escalation_clock") if isinstance(raw.get("world_escalation_clock"), list) else [],
        "mystery_and_foreshadow_blueprint": _mystery_blueprint(
            raw.get("mystery_and_foreshadow_blueprint")
        ),
    }

    # 谜题丢了问题就没意义了；交互少于两条线也不算交互；回报没有内容同理。
    document["mystery_architecture"]["mysteries"] = [
        item
        for item in document["mystery_architecture"]["mysteries"]
        if item["question"]
    ]
    # 规整与自愈：模型有时会把叙事线（thread_id，如 t1, t2, thread_01）误填入谜题的 dependencies。
    # 真正的 dependencies 仅限前置解谜依赖（其他 mystery_id）。
    # 将误填的叙事线 ID 剔除，避免产生悬空引用与虚假的自检报错。
    thread_key_set = {
        str(item.get("local_key") or "")
        for item in document.get("narrative_threads") or []
        if item.get("local_key")
    }
    for m in document["mystery_architecture"]["mysteries"]:
        if m.get("dependencies"):
            m["dependencies"] = [
                d for d in m["dependencies"]
                if d and d not in thread_key_set
            ]
    _mf = _mystery_blueprint(document.get("mystery_and_foreshadow_blueprint"))
    # 谜题留空问题、伏笔留空摘要都是没意义的一条；谜题丢了问题等于没登记。
    _mf["mysteries"] = [
        item
        for item in _mf.get("mysteries") or []
        if isinstance(item, dict) and item.get("question")
    ]
    _mf["foreshadow_blueprints"] = [
        item
        for item in _mf.get("foreshadow_blueprints") or []
        if isinstance(item, dict) and item.get("summary")
    ]
    document["mystery_and_foreshadow_blueprint"] = _mf
    document["thread_interactions"] = [
        item for item in document["thread_interactions"] if len(item["threads"]) >= 2
    ]
    document["dramatic_progression"]["payoff_strategy"] = [
        item
        for item in document["dramatic_progression"]["payoff_strategy"]
        if item["payoff"]
    ]
    document["character_architecture"] = [
        item for item in document["character_architecture"] if item["character_ref"]
    ]
    document["ending_requirements"]["required_resolutions"] = [
        item
        for item in document["ending_requirements"]["required_resolutions"]
        if item["question"]
    ]
    document["story_spine"]["core_causal_chain"] = [
        item for item in document["story_spine"]["core_causal_chain"] if item["content"]
    ]
    return document, problems


# ---------------------------------------------------------------------------
# 服务端负责的部分：local_key、元数据、状态
# ---------------------------------------------------------------------------
#: 需要 `local_key` 的集合：(路径, 前缀)。
_KEYED_COLLECTIONS: tuple[tuple[str, str], ...] = (
    ("story_spine.core_causal_chain", "spine"),
    ("narrative_threads", "thread"),
    ("thread_interactions", "interaction"),
    ("mystery_architecture.mysteries", "mystery"),
    ("dramatic_progression.payoff_strategy", "payoff"),
    ("story_arcs", "arc"),
)


def _keyed_items(document: dict[str, Any]) -> list[tuple[str, list[dict[str, Any]], str]]:
    out: list[tuple[str, list[dict[str, Any]], str]] = []
    for path, prefix in _KEYED_COLLECTIONS:
        if path == "story_spine.core_causal_chain":
            items = (document.get("story_spine") or {}).get("core_causal_chain") or []
        elif path == "mystery_architecture.mysteries":
            items = (document.get("mystery_architecture") or {}).get("mysteries") or []
        elif path == "dramatic_progression.payoff_strategy":
            items = (document.get("dramatic_progression") or {}).get("payoff_strategy") or []
        else:
            items = document.get(path) or []
        out.append((path, [item for item in items if isinstance(item, dict)], prefix))
    return out


def _assign_keys(
    items: list[dict[str, Any]],
    *,
    prefix: str,
    path: str,
    key_fields: tuple[str, ...] = ("local_key",),
) -> list[dict[str, str]]:
    """给一组条目补齐并去重主键，同时写进 `key_fields` 里的每个字段。

    `key_fields` 多于一个时它们被强制取同一个值：同一批条目在两处被引用
    （`local_key` 与 `mystery_id`），两个值一旦不一致，引用就指向不存在的东西。
    """
    problems: list[dict[str, str]] = []
    seen: dict[str, int] = {}
    for index, item in enumerate(items, start=1):
        raw_key = ""
        for field in key_fields:
            raw_key = str(item.get(field) or "").strip()
            if raw_key:
                break
        key = re.sub(r"\s+", "_", raw_key).replace("-", "_")
        if not key:
            key = f"{prefix}_{index:02d}"
        if key in seen:
            seen[key] += 1
            renamed = f"{key}_{seen[key]}"
            problems.append(
                {
                    "field": f"{path}.{key_fields[0]}",
                    "issue": (
                        f"`{key}` 重复出现，第 {index} 条已改名为 `{renamed}`："
                        "引用它的地方仍指向第一条，请确认那是你要的。"
                    ),
                }
            )
            key = renamed
        else:
            seen[key] = 1
        for field in key_fields:
            item[field] = key
    return problems


def assign_local_keys(document: dict[str, Any]) -> list[dict[str, str]]:
    """补齐并去重 `local_key`（§工程约束一）。

    模型会重号（两个 `thread_main`），也会漏写。重号不修，`depends_on` /
    `related_threads` / `dependencies` 就永久说不清指的是哪一条；漏写不补，
    引用完整性检查连对象都找不到。

    去重规则：第一次出现保留原 key，后续加 `_2`、`_3`。**引用仍指向第一次
    出现的那条**——这是唯一不猜的选择，并且会在自检里报出来让作者看见。

    `mystery_and_foreshadow_blueprint.mysteries` 单独走一遍：它的主键叫
    `mystery_id`（`MysteryBlueprintV2.mystery_id` 必填），不在这张 keyed 表里，
    漏补就只剩 `local_key`，响应模型直接拒收。
    """
    problems: list[dict[str, str]] = []
    for path, items, prefix in _keyed_items(document):
        problems.extend(_assign_keys(items, prefix=prefix, path=path))
    blueprint = document.get("mystery_and_foreshadow_blueprint")
    if isinstance(blueprint, dict):
        blueprint_items = [
            item for item in blueprint.get("mysteries") or [] if isinstance(item, dict)
        ]
        problems.extend(
            _assign_keys(
                blueprint_items,
                prefix="mystery",
                path="mystery_and_foreshadow_blueprint.mysteries",
                key_fields=("mystery_id", "local_key"),
            )
        )
    return problems


def fill_metadata(
    document: dict[str, Any],
    *,
    project_id: str,
    source_versions: dict[str, str] | None = None,
) -> dict[str, Any]:
    """整块覆盖 metadata（`story_id` 不能由模型生成）。"""
    document["metadata"] = {
        "story_id": str(project_id),
        "source_versions": dict(source_versions or {}),
        "confirmed_at": None,
    }
    document["design_status"] = "proposed"
    document["schema_version"] = str(document.get("schema_version") or ARCHITECTURE_VERSION)
    document["stage"] = STAGE
    return document


def strip_self_confirmed(document: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """模型擅自把文档标成 confirmed → 降回 proposed，并记一条。

    只在**模型输出**这条路径上调用。作者确认过的文档也走
    `normalize_architecture`，在那里降级等于抹掉作者的确认。
    """
    problems: list[dict[str, str]] = []
    if document.get("design_status") not in (None, "proposed"):
        problems.append(
            {
                "field": "design_status",
                "issue": (
                    "模型自己把叙事架构标成已确认，已改回 proposed："
                    "确认是作者的动作。"
                ),
            }
        )
        document["design_status"] = "proposed"
    return document, problems


# ---------------------------------------------------------------------------
# 确定性自检
# ---------------------------------------------------------------------------
def _normalized(text: str) -> str:
    return re.sub(r"[\s，。、；：！？,.!?;:\"'（）()「」『』]", "", text or "")


def _similar(left: str, right: str, *, threshold: float = 0.2) -> bool:
    """两句话是不是在问同一件事（字符二元组重合度）。

    谜题与「必须回答的问题」常常是同一个问题换一种说法：
    「为什么好友仍然死亡」与「好友为什么会在反复回溯后仍然死亡」互相都不包含，
    但显然是同一件事。用包含关系判会稳定误报，所以这里用重合度，且阈值取低
    ——这一项只用来确认「确实有一条对应」，误报比漏报更烦人。
    """
    one, two = _normalized(left), _normalized(right)
    if len(one) < 6 or len(two) < 6:
        return False
    if one in two or two in one:
        return True
    grams_one = {one[index : index + 2] for index in range(len(one) - 1)}
    grams_two = {two[index : index + 2] for index in range(len(two) - 1)}
    if not grams_one or not grams_two:
        return False
    shared = len(grams_one & grams_two)
    return shared / min(len(grams_one), len(grams_two)) >= threshold


def _iter_texts(document: dict[str, Any]) -> list[tuple[str, str]]:
    """(字段路径, 正文) —— 用于越界检查与矛盾检查。"""
    out: list[tuple[str, str]] = []

    def add(path: str, value: Any) -> None:
        text = _text(value)
        if text:
            out.append((path, text))

    spine = document.get("story_spine") or {}
    add("story_spine.central_dramatic_question", (spine.get("central_dramatic_question") or {}).get("content"))
    add("story_spine.progression_logic", (spine.get("progression_logic") or {}).get("content"))
    for index, step in enumerate(spine.get("core_causal_chain") or []):
        add(f"story_spine.core_causal_chain[{index}]", step.get("content"))
        add(f"story_spine.core_causal_chain[{index}].causal_role", step.get("causal_role"))
    for index, thread in enumerate(document.get("narrative_threads") or []):
        for key in ("name", "dramatic_goal", "driving_force", "progression_pattern", "completion_condition"):
            add(f"narrative_threads[{index}].{key}", thread.get(key))
    for index, interaction in enumerate(document.get("thread_interactions") or []):
        add(f"thread_interactions[{index}]", interaction.get("description"))
    mystery = document.get("mystery_architecture") or {}
    add("mystery_architecture.core_mystery", mystery.get("core_mystery"))
    for index, item in enumerate(mystery.get("mysteries") or []):
        add(f"mystery_architecture.mysteries[{index}].question", item.get("question"))
        add(f"mystery_architecture.mysteries[{index}].initial_anomaly", item.get("initial_anomaly"))
    for index, character in enumerate(document.get("character_architecture") or []):
        add(f"character_architecture[{index}].development_direction", character.get("development_direction"))
    progression = document.get("dramatic_progression") or {}
    add("dramatic_progression.escalation_logic", progression.get("escalation_logic"))
    for index, item in enumerate(progression.get("progression_dimensions") or []):
        add(f"dramatic_progression.progression_dimensions[{index}]", item.get("progression"))
    for index, item in enumerate(progression.get("payoff_strategy") or []):
        add(f"dramatic_progression.payoff_strategy[{index}]", item.get("payoff"))
    add("dramatic_progression.repetition_control", progression.get("repetition_control"))
    ending = document.get("ending_requirements") or {}
    for index, item in enumerate(ending.get("required_resolutions") or []):
        add(f"ending_requirements.required_resolutions[{index}]", item.get("resolution_requirement"))
    for index, item in enumerate(ending.get("outcome_boundaries") or []):
        add(f"ending_requirements.outcome_boundaries[{index}]", item.get("description"))
    add("ending_requirements.ending_direction", (ending.get("ending_direction") or {}).get("content"))
    return out


def _bible_character_index(bible: dict[str, Any] | None) -> tuple[set[str], dict[str, str]]:
    """Bible 人物索引：`(正式 id 集合, 别名 → id)`。

    别名是为了宽容：模型常拿人物姓名（`林岸`）当 `character_ref`，那不是错，
    只是没对齐键名。但**覆盖检查**必须按正式 id 算——拿姓名算的话，
    「架构里已经写了 friend，只是写成了林岸」会被误报成「friend 没有叙事功能」。
    """
    ids: set[str] = set()
    alias: dict[str, str] = {}
    if not isinstance(bible, dict):
        return ids, alias
    for item in bible.get("characters") or []:
        if not isinstance(item, dict):
            continue
        canonical = str(item.get("character_id") or item.get("id") or "").strip()
        name = ""
        identity = item.get("identity")
        if isinstance(identity, dict):
            name = _text(identity.get("value")) or ""
        elif isinstance(item.get("name"), str):
            name = item["name"].strip()
        if not canonical:
            canonical = name
        if not canonical:
            continue
        ids.add(canonical)
        alias[canonical] = canonical
        if name:
            alias[name] = canonical
    return ids, alias


def _opening_character_ids(opening: dict[str, Any] | None) -> set[str]:
    if not isinstance(opening, dict):
        return set()
    return {
        str(item.get("character_id") or "").strip()
        for item in opening.get("character_states") or []
        if isinstance(item, dict) and str(item.get("character_id") or "").strip()
    }


def _contract_users_own_ending(contract: dict[str, Any] | None) -> bool:
    """契约是否约定「终局走向由用户决定」。

    看的是正文措辞而不是某个字段名：契约 v2 把这类决定写成条款
    （`aut_user_owns_major_decisions`），模型每次的表述略有不同，所以按
    「终局 / 结局」+「由用户 / 由作者 / 由读者」的组合识别。
    """
    if not isinstance(contract, dict):
        return False
    texts: list[str] = []
    for key in ("creative_authority", "rules", "must_avoid"):
        for item in contract.get(key) or []:
            if isinstance(item, dict):
                texts.append(
                    " ".join(
                        str(item.get(field) or "")
                        for field in ("statement", "description", "rule", "text", "name")
                    )
                )
            else:
                texts.append(str(item or ""))
    for statement in texts:
        if any(word in statement for word in ("终局", "结局", "大结局")) and any(
            word in statement for word in ("用户", "作者", "读者", "玩家")
        ) and any(word in statement for word in ("决定", "拍板", "定", "选择")):
            return True
    return False


def _forbidden_contract_statements(contract: dict[str, Any] | None) -> list[str]:
    """契约里「不得…」这类硬约束，用来检查架构有没有反着写。"""
    if not isinstance(contract, dict):
        return []
    out: list[str] = []
    for rule in contract.get("rules") or []:
        if not isinstance(rule, dict):
            continue
        if rule.get("rule_type") != "hard" and rule.get("severity") != "blocking":
            continue
        statement = str(rule.get("statement") or "").strip()
        if any(marker in statement for marker in ("不得", "禁止", "不能", "不可", "不允许")):
            out.append(statement)
    return out


def _find_cycle(nodes: dict[str, list[str]]) -> list[str] | None:
    """`depends_on` 成环检查：A 依赖 B、B 又依赖 A，因果链就没有起点。"""
    state: dict[str, int] = {}

    def visit(node: str, path: list[str]) -> list[str] | None:
        if state.get(node) == 1:
            # 回到路径上已经走过的节点：把环截出来，报错时能看懂是哪几环。
            return [*path[path.index(node):], node] if node in path else [node, node]
        if state.get(node) == 2:
            return None
        state[node] = 1
        for neighbour in nodes.get(node, []):
            if neighbour not in nodes:
                continue
            found = visit(neighbour, [*path, node])
            if found:
                return found
        state[node] = 2
        return None

    for node in nodes:
        found = visit(node, [])
        if found:
            return found
    return None


def architecture_problems(
    document: dict[str, Any] | ArchitectureDocument,
    *,
    bible: dict[str, Any] | None = None,
    opening: dict[str, Any] | None = None,
    contract: dict[str, Any] | None = None,
) -> list[dict[str, str]]:
    """对一份叙事架构跑确定性检查。**不阻断**，但每条都要能看懂。

    分五类：结构是否存在、引用是否完整、人物是否落地、状态/来源是否自洽、
    是否越界到 Planning 的活。
    """
    doc = (
        document.model_dump(mode="json")
        if isinstance(document, ArchitectureDocument)
        else document
    )
    problems: list[dict[str, str]] = []

    spine = doc.get("story_spine") or {}
    threads = [item for item in doc.get("narrative_threads") or [] if isinstance(item, dict)]
    interactions = [
        item for item in doc.get("thread_interactions") or [] if isinstance(item, dict)
    ]
    mystery_block = doc.get("mystery_architecture") or {}
    mysteries = [
        item for item in mystery_block.get("mysteries") or [] if isinstance(item, dict)
    ]
    progression = doc.get("dramatic_progression") or {}
    payoffs = [
        item for item in progression.get("payoff_strategy") or [] if isinstance(item, dict)
    ]
    ending = doc.get("ending_requirements") or {}
    resolutions = [
        item for item in ending.get("required_resolutions") or [] if isinstance(item, dict)
    ]
    boundaries = [
        item for item in ending.get("outcome_boundaries") or [] if isinstance(item, dict)
    ]
    characters = [
        item for item in doc.get("character_architecture") or [] if isinstance(item, dict)
    ]

    # --- 一、结构是否存在 ---------------------------------------------------
    chain = [item for item in spine.get("core_causal_chain") or [] if isinstance(item, dict)]
    if not (spine.get("central_dramatic_question") or {}).get("content"):
        problems.append(
            {
                "field": "story_spine.central_dramatic_question",
                "issue": "没有核心戏剧问题：全书没有一句话能说清「读者在等什么」。",
            }
        )
    if len(chain) < 3:
        problems.append(
            {
                "field": "story_spine.core_causal_chain",
                "issue": (
                    f"因果链只有 {len(chain)} 环：少于三环通常只是事件顺序，"
                    "不足以支撑全书推进。"
                ),
            }
        )
    if not threads:
        problems.append({"field": "narrative_threads", "issue": "没有任何叙事线。"})
    main_threads = [item for item in threads if item.get("thread_type") == "main"]
    if threads and not main_threads:
        problems.append(
            {
                "field": "narrative_threads",
                "issue": "没有 main 线程：全书没有主线，下游规划会自己挑一条当主线。",
            }
        )
    for thread in threads:
        if not thread.get("dramatic_goal"):
            problems.append(
                {
                    "field": f"narrative_threads.{thread.get('local_key')}",
                    "issue": f"叙事线「{thread.get('name') or thread.get('local_key')}」没有戏剧目标。",
                }
            )
        if thread.get("thread_type") == "main" and not thread.get("completion_condition"):
            problems.append(
                {
                    "field": f"narrative_threads.{thread.get('local_key')}",
                    "issue": (
                        f"主线「{thread.get('name') or thread.get('local_key')}」没有完成条件："
                        "写到一半会悬着，结局也无法判断它算不算收束。"
                    ),
                }
            )
    if len(threads) >= 2 and not interactions:
        problems.append(
            {
                "field": "thread_interactions",
                "issue": (
                    f"有 {len(threads)} 条叙事线却没有任何交互："
                    "它们只是并排的两个故事，不是双线结构。"
                ),
            }
        )
    if not mysteries:
        problems.append(
            {"field": "mystery_architecture.mysteries", "issue": "没有任何谜题结构。"}
        )
    if not resolutions:
        problems.append(
            {
                "field": "ending_requirements.required_resolutions",
                "issue": "没有「必须回答的问题」：结局边界无从谈起，写到后面会烂尾。",
            }
        )
    if not characters:
        problems.append(
            {"field": "character_architecture", "issue": "没有任何人物叙事功能设计。"}
        )

    # --- 二、local_key 唯一与引用完整（工程约束一） ------------------------
    for path, items, _prefix in _keyed_items(doc):
        keys = [str(item.get("local_key") or "") for item in items]
        duplicates = {key for key in keys if key and keys.count(key) > 1}
        for key in sorted(duplicates):
            problems.append(
                {
                    "field": f"{path}.local_key",
                    "issue": f"`{key}` 在本集合里出现了不止一次：引用它的地方会指向哪一条无法确定。",
                }
            )

    spine_keys = {str(item.get("local_key") or "") for item in chain}
    thread_keys = {str(item.get("local_key") or "") for item in threads}
    mystery_keys = {str(item.get("local_key") or "") for item in mysteries}

    for step in chain:
        key = str(step.get("local_key") or "")
        for dependency in step.get("depends_on") or []:
            if dependency not in spine_keys:
                problems.append(
                    {
                        "field": f"story_spine.core_causal_chain.{key}.depends_on",
                        "issue": f"依赖的 `{dependency}` 不在因果链里。",
                    }
                )
            elif dependency == key:
                problems.append(
                    {
                        "field": f"story_spine.core_causal_chain.{key}.depends_on",
                        "issue": "因果链有一环依赖自己。",
                    }
                )
    cycle = _find_cycle(
        {
            str(step.get("local_key") or ""): [
                str(item) for item in step.get("depends_on") or []
            ]
            for step in chain
        }
    )
    if cycle:
        problems.append(
            {
                "field": "story_spine.core_causal_chain",
                "issue": "因果链成环（" + " → ".join(cycle) + "）：没有起点，就不是因果链。",
            }
        )

    for thread in threads:
        key = str(thread.get("local_key") or "")
        for related in thread.get("related_threads") or []:
            if related not in thread_keys:
                problems.append(
                    {
                        "field": f"narrative_threads.{key}.related_threads",
                        "issue": f"关联的 `{related}` 不是已定义的叙事线。",
                    }
                )
            elif related == key:
                problems.append(
                    {
                        "field": f"narrative_threads.{key}.related_threads",
                        "issue": "叙事线关联了自己。",
                    }
                )

    for interaction in interactions:
        key = str(interaction.get("local_key") or "")
        for thread_key in interaction.get("threads") or []:
            if thread_key not in thread_keys:
                problems.append(
                    {
                        "field": f"thread_interactions.{key}.threads",
                        "issue": f"交互引用了未定义的叙事线 `{thread_key}`。",
                    }
                )

    for item in mysteries:
        key = str(item.get("local_key") or "")
        for dependency in item.get("dependencies") or []:
            if dependency in thread_keys:
                problems.append(
                    {
                        "field": f"mystery_architecture.mysteries.{key}.dependencies",
                        "issue": (
                            f"依赖项 `{dependency}` 是叙事线（thread_id）而非前置谜题。"
                            "谜题 dependencies 仅用于声明前置解密谜题（如 mys_01）；若无前置解谜依赖请设为空列表 []。"
                        ),
                    }
                )
            elif dependency not in mystery_keys:
                problems.append(
                    {
                        "field": f"mystery_architecture.mysteries.{key}.dependencies",
                        "issue": f"依赖的谜题 `{dependency}` 不在 mysteries 里（可选谜题：{'、'.join(sorted(mystery_keys)) if mystery_keys else '无'}）。",
                    }
                )
            elif dependency == key:
                problems.append(
                    {
                        "field": f"mystery_architecture.mysteries.{key}.dependencies",
                        "issue": "谜题依赖了自己。",
                    }
                )
        if not item.get("initial_anomaly"):
            problems.append(
                {
                    "field": f"mystery_architecture.mysteries.{key}",
                    "issue": (
                        "谜题没有 initial_anomaly：开局就得有一条读者能看见的异常，"
                        "否则这条谜题在正文里无法入场，只能等到揭露时才凭空出现。"
                    ),
                }
            )
        # 三层揭示剧本归 Bible 的 reveal_plan 管。架构这边再写一遍，两处迟早
        # 打架，而且等于把「什么时候揭哪层」提前钉死。
        if item.get("reveal_layers"):
            problems.append(
                {
                    "field": f"mystery_architecture.mysteries.{key}.reveal_layers",
                    "issue": (
                        "架构里又写了一遍三层揭示剧本：那是 Bible.mystery_registry.reveal_plan "
                        "的活。这里只登记问题与开局可见的异常。"
                    ),
                }
            )

    # --- 三、人物必须落到真实实体上（工程约束二） -------------------------
    bible_ids, bible_alias = _bible_character_index(bible)
    valid_refs = set(bible_alias) | _opening_character_ids(opening)
    for character in characters:
        ref = str(character.get("character_ref") or "").strip()
        if not ref:
            problems.append(
                {"field": "character_architecture", "issue": "有一条人物设计没有 character_ref。"}
            )
            continue
        if valid_refs and ref not in valid_refs:
            problems.append(
                {
                    "field": f"character_architecture.{ref}",
                    "issue": (
                        f"`{ref}` 映射不到 Bible / Opening Conditions 的人物"
                        f"（可用：{'、'.join(sorted(valid_refs))}）。"
                        "下游无法把叙事功能绑到真实人物行上。"
                    ),
                }
            )
    # 覆盖检查按**正式 id** 算：写成姓名也算覆盖（别名会映射回来），
    # 否则「架构里明明写了 friend，只是写成林岸」会被误报。
    covered = {
        bible_alias.get(str(item.get("character_ref") or "").strip(),
                        str(item.get("character_ref") or "").strip())
        for item in characters
        if str(item.get("character_ref") or "").strip()
    }
    missing = sorted(bible_ids - covered)
    if missing:
        problems.append(
            {
                "field": "character_architecture",
                "issue": (
                    "Bible 里有、架构里没有的人物：" + "、".join(missing)
                    + "。没有叙事功能的人物，在正文里只会是道具。"
                ),
            }
        )

    # --- 四、状态与来源是否自洽 -------------------------------------------
    # 单值设计项（核心问题 / 推进逻辑 / 结局取向）也要查：它们的 content 允许
    # 为 null，但 null 必须配 unknown，不能配 proposed。
    for path, entry in (
        ("story_spine.central_dramatic_question", spine.get("central_dramatic_question") or {}),
        ("story_spine.progression_logic", spine.get("progression_logic") or {}),
        ("ending_requirements.ending_direction", ending.get("ending_direction") or {}),
    ):
        status = entry.get("status")
        source = entry.get("source")
        content = _text(entry.get("content"))
        if status == "unknown" and content:
            problems.append(
                {
                    "field": path,
                    "issue": "标成 unknown 却带着正文：未知项不应该有内容，否则下游会当成一条设计。",
                }
            )
        if status in {"confirmed", "proposed"} and not content:
            problems.append(
                {"field": path, "issue": f"标成 {status} 却是空内容：不得用空值冒充设计。"}
            )
        if status == "confirmed" and not source:
            problems.append(
                {
                    "field": path,
                    "issue": (
                        "标成 confirmed 却没有 source："
                        "确认必须说清是作者给的（user_input）还是推导出来的（derived）。"
                    ),
                }
            )

    for path, items in (
        ("story_spine.core_causal_chain", chain),
        ("narrative_threads", threads),
        ("thread_interactions", interactions),
        ("mystery_architecture.mysteries", mysteries),
        ("character_architecture", characters),
        ("dramatic_progression.payoff_strategy", payoffs),
        ("ending_requirements.required_resolutions", resolutions),
    ):
        for item in items:
            status = item.get("status")
            source = item.get("source")
            has_text = any(
                _text(item.get(key))
                for key in (
                    "content",
                    "name",
                    "dramatic_goal",
                    "question",
                    "description",
                    "character_ref",
                    "payoff",
                    "resolution_requirement",
                )
            )
            if status == "unknown" and has_text:
                problems.append(
                    {
                        "field": path,
                        "issue": "标成 unknown 却带着正文：未知项不应该有内容，否则下游会当成一条设计。",
                    }
                )
            if status in {"confirmed", "proposed"} and not has_text:
                problems.append(
                    {
                        "field": path,
                        "issue": f"标成 {status} 却是空内容：不得用空值冒充设计。",
                    }
                )
            if status == "confirmed" and not source:
                problems.append(
                    {
                        "field": path,
                        "issue": (
                            "标成 confirmed 却没有 source："
                            "确认必须说清是作者给的（user_input）还是推导出来的（derived）。"
                        ),
                    }
                )

    # --- 四之一、类型杠杆 vs 剧情顺序（spine 不许写成剧本） -----------------
    # 每一环写的是「规则 → 另一种读法 → 可达反制层级」。一旦出现「某人做了某事、
    # 成功了、被谁记住」，那就是导演台的活，提前写死等于替读者赢了那一场。
    for step in chain:
        key = str(step.get("local_key") or "")
        content = str(step.get("content") or "")
        hit = _SCRIPTED_BEAT.search(content)
        if hit:
            problems.append(
                {
                    "field": f"story_spine.core_causal_chain.{key}",
                    "issue": (
                        f"因果链写成了具体情节（「{hit.group(0)}」）："
                        "这里只写规则、另一种读法与可达的反制层级，"
                        "谁在哪一刻做了什么由导演台和读者决定。"
                    ),
                }
            )

    # --- 四之二、结局边界必须与「用户决定权」一致 ---------------------------
    # Contract 的 aut_user_owns_major_decisions 说终局由用户决定；架构再把具体
    # 结局标成 required，下游就只能在两份上游之间二选一。
    user_owns_ending = _contract_users_own_ending(contract)
    required_boundaries = [
        item for item in boundaries if item.get("boundary_type") == "required"
    ]
    for item in boundaries:
        if item.get("boundary_type") == "default" and not item.get("overridable_by_user"):
            problems.append(
                {
                    "field": "ending_requirements.outcome_boundaries",
                    "issue": (
                        f"「{str(item.get('description') or '')[:20]}」被标成默认倾向却不可推翻："
                        "不可推翻的 default 就是 required 换了个名字。"
                    ),
                }
            )
    if user_owns_ending and required_boundaries:
        for item in required_boundaries:
            problems.append(
                {
                    "field": "ending_requirements.outcome_boundaries",
                    "issue": (
                        f"「{str(item.get('description') or '')[:20]}」被写成 required，"
                        "但契约已约定终局由用户决定：应改为 boundary_type=default、"
                        "overridable_by_user=true，或登记为待作者拍板的问题。"
                    ),
                }
            )

    # --- 四之三、当前幕唯一 -------------------------------------------------
    arcs = [item for item in doc.get("story_arcs") or [] if isinstance(item, dict)]
    current_arcs = [item for item in arcs if item.get("current")]
    if len(current_arcs) > 1:
        problems.append(
            {
                "field": "story_arcs",
                "issue": (
                    f"有 {len(current_arcs)} 幕同时标成当前幕：导演台不知道该按哪一幕取叙事引力。"
                ),
            }
        )
    if len(arcs) > MAX_STORY_ARCS:
        problems.append(
            {
                "field": "story_arcs",
                "issue": (
                    f"story_arcs 有 {len(arcs)} 条：当前幕 1 条 + 升级层级最多 "
                    f"{MAX_ARC_TIERS} 条。写到第 6 幕以后，等于又在预写全书分幕——"
                    "中间几百章应该由导演台逐步长出来。"
                ),
            }
        )

    # --- 五、谜题与结局必须对得上 -----------------------------------------
    required_mysteries = [item for item in mysteries if item.get("final_answer_required")]
    if len(required_mysteries) > len(resolutions):
        problems.append(
            {
                "field": "ending_requirements.required_resolutions",
                "issue": (
                    f"有 {len(required_mysteries)} 个谜题要求最终必须回答，"
                    f"但 required_resolutions 只列了 {len(resolutions)} 条："
                    "数量上就答不完。"
                ),
            }
        )
    for item in required_mysteries:
        question = str(item.get("question") or "")
        hit = any(
            _similar(question, str(entry.get("question") or "")) for entry in resolutions
        )
        if not hit:
            problems.append(
                {
                    "field": f"mystery_architecture.mysteries.{item.get('local_key')}",
                    "issue": (
                        "这个谜题要求最终必须回答，但 required_resolutions 里没有对应条目："
                        "埋了不填就是烂尾。"
                    ),
                }
            )

    # --- 六、越界：卷 / 章 / Beat 不属于本阶段 -----------------------------
    for path, content in _iter_texts(doc):
        if _CHAPTER_SCOPE.search(content):
            problems.append(
                {
                    "field": path,
                    "issue": f"写到了卷章划分（「{content[:20]}」）：那是 Macro Planning 的活。",
                }
            )
        elif _BEAT_WORD.search(content):
            problems.append(
                {
                    "field": path,
                    "issue": f"写到了 Beat / 场景编号（「{content[:20]}」）：那是 Scene Plan 的活。",
                }
            )

    # --- 七、内部矛盾与自评自洽 -------------------------------------------
    prohibited = [
        str(item.get("description") or "")
        for item in boundaries
        if item.get("boundary_type") == "prohibited"
    ]
    for ban in prohibited:
        for payoff in payoffs:
            # 用重合度而不是包含：矛盾往往是「同一件事换一种说法」，
            # 例如禁止「永远无法改变」而回报写成「永远无法改变死亡结果」。
            if _similar(ban, str(payoff.get("payoff") or ""), threshold=0.34):
                problems.append(
                    {
                        "field": f"dramatic_progression.payoff_strategy.{payoff.get('local_key')}",
                        "issue": (
                            f"这个回报与一条 prohibited 结局边界冲突（「{ban[:20]}」）："
                            "一边禁止、一边承诺兑现。"
                        ),
                    }
                )
    for statement in _forbidden_contract_statements(contract):
        for payoff in payoffs:
            if _similar(statement, str(payoff.get("payoff") or ""), threshold=0.34):
                problems.append(
                    {
                        "field": f"dramatic_progression.payoff_strategy.{payoff.get('local_key')}",
                        "issue": (
                            f"这个回报撞上了契约里的硬约束（「{statement[:24]}」）："
                            "架构不得设计违反 Baseline Contract 的情节。"
                        ),
                    }
                )

    validation = doc.get("architecture_validation") or {}
    verdicts = {
        key: validation.get(key)
        for key in ("contract_compliance", "causal_coherence", "thread_coherence", "mystery_coherence")
    }
    bad = [key for key, value in verdicts.items() if value in {"warning", "fail"}]
    if bad and not (validation.get("issues") or []):
        problems.append(
            {
                "field": "architecture_validation",
                "issue": (
                    "自评有 " + "、".join(bad) + " 不是 pass，却没给任何 issue："
                    "作者看不出问题在哪。"
                ),
            }
        )
    if not bad and (validation.get("missing_dependencies") or []):
        problems.append(
            {
                "field": "architecture_validation",
                "issue": "自评全部 pass，却列了缺失依赖：两者矛盾，请重新检查。",
            }
        )

    # 未决事项：自评说缺依赖，就必须有对应的待作者决定项。
    if validation.get("missing_dependencies") and not (doc.get("unresolved_decisions") or []):
        problems.append(
            {
                "field": "unresolved_decisions",
                "issue": "自评列出了缺失依赖，却没有 unresolved_decisions：下一步不知道该问作者什么。",
            }
        )

    return problems


def validate_document(
    raw: Any,
    *,
    bible: dict[str, Any] | None = None,
    opening: dict[str, Any] | None = None,
    contract: dict[str, Any] | None = None,
) -> tuple[ArchitectureDocument, list[dict[str, str]]]:
    """收成 pydantic 模型并重排 local_key。作者改过的文档也要走这一条。"""
    document, problems = normalize_architecture(raw)
    problems = [*problems, *assign_local_keys(document)]
    model = ArchitectureDocument.model_validate(document)
    problems = [
        *problems,
        *architecture_problems(model, bible=bible, opening=opening, contract=contract),
    ]
    return model, problems


def strict_json_schema() -> dict[str, Any]:
    """从 pydantic 模型导出**标准** JSON Schema（设计文档 §2 的实现注意点）。

    提示语里的模板不是严格 Schema，不能直接交给 Structured Outputs：
    pydantic 默认不写 `additionalProperties`，也不要求全字段必填。这里补上
    两件事，供支持该接口的 provider 使用；本地模型仍走紧凑模板（长 Schema
    会漏字段），两边的一致性由测试钉住。
    """
    schema = ArchitectureDocument.model_json_schema()

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            # 只收「有固定字段的对象」。`dict[str, str]`（source_versions）也是
            # type=object，但它的 additionalProperties 是一份子 Schema——
            # 一律改成 false 会把它变成一个不许有任何键的空对象。
            if isinstance(node.get("properties"), dict):
                node["additionalProperties"] = False
                node["required"] = list(node["properties"].keys())
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(schema)
    return schema


# ---------------------------------------------------------------------------
# 模型调用
# ---------------------------------------------------------------------------
def _close_unterminated_strings(text: str) -> str | None:
    """把「字符串里出现裸换行」补成合法 JSON；没有这种错误就返回 None。

    本地模型在长输出里偶发：`"decision_priority": "high` 直接换行，下一行接
    `},`。JSON 不允许字符串跨行，`json.loads` 于是整段失败——三万多字、跑了两
    分钟的架构就此作废。这里只在**已经确定非法**的文本上动手：遇到字符串内部
    的换行就补一个闭合引号。补完解析不通过就放弃，不猜内容。
    """
    out: list[str] = []
    in_string = False
    escaped = False
    changed = False
    for char in text:
        if in_string:
            if escaped:
                out.append(char)
                escaped = False
            elif char == "\\":
                out.append(char)
                escaped = True
            elif char == '"':
                out.append(char)
                in_string = False
            elif char in "\r\n":
                out.append('"')
                in_string = False
                changed = True
                out.append(char)
            else:
                out.append(char)
            continue
        if char == '"':
            in_string = True
        out.append(char)
    return "".join(out) if changed else None


def _parse_json_text(raw: Any) -> Any:
    if isinstance(raw, (dict, list)):
        return raw
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    if text.startswith("```"):
        lines = [line for line in text.splitlines() if not line.strip().startswith("```")]
        text = "\n".join(lines).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    # 裸换行落进字符串：先补引号再试一次，别让一个手滑吞掉整份输出。
    repaired = _close_unterminated_strings(text)
    if repaired is not None:
        try:
            return json.loads(repaired)
        except json.JSONDecodeError:
            pass
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(text[start : end + 1])
        except json.JSONDecodeError:
            return None
    return None


def _coerce_payload(raw: Any) -> dict[str, Any] | None:
    """把模型可能给的几种形状收成文档对象，认不出就返回 None。"""
    value = _parse_json_text(raw)
    if isinstance(value, dict):
        for key in ("architecture", "document", "data", "result"):
            inner = value.get(key)
            if isinstance(inner, dict) and inner.get("narrative_threads") is not None:
                return inner
        if (
            value.get("narrative_threads") is not None
            or value.get("story_spine") is not None
        ):
            return value
        return None
    if isinstance(value, list) and len(value) == 1 and isinstance(value[0], dict):
        inner = value[0]
        if inner.get("type") == "text" and "text" in inner:
            return _coerce_payload(inner["text"])
        if inner.get("narrative_threads") is not None:
            return inner
    return None


def _salvage_truncated(text: str) -> str | None:
    """把被硬截断的 JSON 修到「最后一个完整顶层成员」为止。

    与 opening / genesis 同一套做法：本地模型长输出会截在 8195 字符，前半部分
    其实完整。只认 `}` 会漏掉以数组结尾的顶层成员，所以 `]` 也认。
    """
    if not text.startswith("{"):
        return None
    stack: list[str] = []
    in_string = False
    escaped = False
    candidates: list[int] = []
    for index, char in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char in "{[":
            stack.append(char)
        elif char in "}]":
            if stack:
                stack.pop()
            if len(stack) == 1:
                candidates.append(index)
    for cut in reversed(candidates):
        try:
            value = json.loads(text[: cut + 1] + "}")
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return text[: cut + 1] + "}"
    return None


def _retry_json_directive() -> str:
    """第二次尝试追加的收口指令。

    字段清单只能来自 `MODEL_OUTPUT_FIELDS`（= System Prompt 里那张 Schema）。
    从 `ArchitectureDocument.model_fields` 取会把服务端字段（schema_version /
    stage / design_status）和 v2.0 兼容字段（mystery_architecture /
    character_architecture / dramatic_progression / architecture_validation）
    一起列出来：模型「照做」就得写一堆没人读的块，不照做就被判少字段。
    """
    return (
        "\n\n【重试】上一次的输出不合格。只输出一个 JSON **对象**："
        "第一个字符必须是 `{`，不能是 `[`；不要代码块、不要说明文字。"
        f"顶层必须同时有这 {len(MODEL_OUTPUT_FIELDS)} 个字段："
        f"{'、'.join(MODEL_OUTPUT_FIELDS)}。"
        "story_arcs 只写 1 条当前幕 + 3~4 条升级层级（≤ 5 条），升级层级不写 "
        "entry_leverage / target_character_arc_stages / soft_span。"
        "narrative_threads 至少两条、其中至少一条 thread_type=main，"
        "每个 local_key 唯一且被引用的 key 必须存在。"
        "输出要紧凑：每条 content 控制在 40 字以内，不要写长段落——"
        "上一次有可能是太长被截断的，而截断丢掉的正好是结尾要求那一整块。"
    )


async def compile_architecture(
    *,
    kernel: dict[str, Any] | None,
    bible: dict[str, Any] | None = None,
    contract: dict[str, Any] | None = None,
    opening: dict[str, Any] | None = None,
    genesis: dict[str, Any] | None = None,
    project_id: str | None = None,
    source_versions: dict[str, str] | None = None,
    session: Any | None = None,
    user_id: str | None = None,
) -> dict[str, Any]:
    """生成一份叙事架构草案。**不写库**：产物是作者要确认的设计。"""
    scale = None
    target_words = None
    if session and project_id:
        try:
            from app.db.session import fetch_one
            p_row = await fetch_one(
                session,
                "SELECT story_scale, word_count_target FROM projects WHERE id = CAST(:pid AS UUID)",
                pid=project_id,
            )
            if p_row:
                scale = p_row.get("story_scale")
                target_words = p_row.get("word_count_target")
        except Exception:
            pass

    prompt = build_architecture_prompt(
        kernel=kernel,
        bible=bible,
        contract=contract,
        opening=opening,
        genesis=genesis,
        story_scale=scale,
        word_count_target=target_words,
    )
    prompt = prompt + _OUTPUT_SHAPE_TAIL
    system_message = {"role": "system", "content": ARCHITECTURE_SYSTEM_PROMPT}

    async def _ask(extra: str = "") -> GatewayResponse | None:
        try:
            return await model_gateway.chat_completion(
                node="architecture",
                task_name="构建叙事架构 (Architecture)",
                messages=[system_message, {"role": "user", "content": prompt + extra}],
                session=session,
                user_id=user_id,
                prompt_template="onboarding_architecture",
                prompt_version="v1",
                # 0.5 黄金平衡点：既保持宏观结构因果稳健收敛，又赋予情节对抗与反转张力
                temperature=0.5,
                max_tokens=None,
                # 思考模型配合全局 Thinking Directive 进行深度因果推演，不注入底层语法锁避免截断
                response_format=None,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("architecture: 模型调用失败或返回非 JSON：%s", exc)
            return None

    attempts = (
        "",
        _retry_json_directive(),
    )

    def _finish(
        document: dict[str, Any], problems: list[dict[str, str]]
    ) -> dict[str, Any]:
        """补 key、补 metadata、跑自检。所有成功出口都走这里，避免漏步。"""
        problems = [*problems, *assign_local_keys(document)]
        fill_metadata(
            document, project_id=project_id or "", source_versions=source_versions
        )
        problems = [
            *problems,
            *architecture_problems(
                document, bible=bible, opening=opening, contract=contract
            ),
        ]
        return {"document": document, "source": "model", "problems": problems}

    reasons: list[str] = []
    #: 截断的半成品：先留着，重试也不成时才拿它交差。
    salvaged_result: dict[str, Any] | None = None
    for index, extra in enumerate(attempts):
        res = await _ask(extra)
        if session is not None:
            try:
                await session.commit()
            except Exception:  # noqa: BLE001
                await session.rollback()
        if res is None:
            reasons.append("模型没有返回可解析的 JSON（空响应或非 JSON）")
            continue

        payload = _coerce_payload(res.parsed_json)
        if payload is None:
            payload = _coerce_payload(res.content)
        salvaged = False
        if payload is None and isinstance(res.content, str):
            repaired = _salvage_truncated(res.content.strip())
            if repaired is not None:
                payload = _coerce_payload(repaired)
                salvaged = payload is not None
        if payload is None:
            reasons.append(
                f"模型返回的内容不是架构 JSON（开头：{(res.content or '空').strip()[:40]!r}）"
            )
            if res.provider == "fake":
                document, problems = normalize_architecture({})
                assign_local_keys(document)
                fill_metadata(
                    document, project_id=project_id or "", source_versions=source_versions
                )
                return {"document": document, "source": "fallback", "problems": problems}
            continue

        document, problems = normalize_architecture(payload)
        document, locked = strip_self_confirmed(document)
        problems = [*problems, *locked]
        if salvaged:
            problems = [
                {
                    "field": "architecture",
                    "issue": "模型输出被截断，后半部分已丢弃；建议重新生成一次再确认。",
                },
                *problems,
            ]
            # 截断丢掉的是结尾那一整块（"最后必须交付什么"），而它恰好是下一步
            # 细纲的硬约束。所以先重试一次；重试也截断，才退而用这份半成品。
            salvaged_result = _finish(document, problems)
            if index + 1 < len(attempts):
                logger.info("architecture: 第 %s 次输出被截断，重试", index + 1)
                reasons.append("模型输出被截断（缺结尾要求）")
                continue
            return salvaged_result
        if not document["narrative_threads"]:
            reasons.append("模型给了 JSON，但没有任何叙事线")
            if res.provider == "fake":
                assign_local_keys(document)
                fill_metadata(
                    document, project_id=project_id or "", source_versions=source_versions
                )
                return {"document": document, "source": "fallback", "problems": problems}
            if index + 1 < len(attempts):
                logger.info("architecture: 第 %s 次没有叙事线，重试", index + 1)
            continue

        return _finish(document, problems)

    if salvaged_result is not None:
        logger.warning("architecture: 两次输出都被截断，返回带标注的半成品")
        return salvaged_result

    raise HardValidationFailed(
        "模型连续两次没有给出可用的叙事架构："
        f"{'；'.join(reasons) or '原因不明'}。请稍后重试；这次没有写入任何数据。",
        details={"label": "Narrative Architecture", "reasons": reasons},
    )


# ---------------------------------------------------------------------------
# 落库、读回、确认
# ---------------------------------------------------------------------------
async def collect_source_versions(
    session: AsyncSession,
    project_id: str,
    *,
    kernel: dict[str, Any] | None = None,
    opening: dict[str, Any] | None = None,
    genesis: dict[str, Any] | None = None,
) -> dict[str, str]:
    """按库里真实的版本号填 `metadata.source_versions`。

    拿不到就留空字符串——写一个编造的版本号比留空更糟：审计链会指向一个
    不存在的版本。
    """
    row = await fetch_one(
        session,
        """
        SELECT p.contract_version,
               p.genesis,
               COALESCE(
                   (SELECT max(version) FROM bibles
                     WHERE project_id = p.id AND lifecycle_status = 'confirmed')::text,
                   p.bible_version::text
               ) AS bible_version
          FROM projects p
         WHERE p.id = :pid
        """,
        pid=project_id,
    )
    versions = {
        "kernel": str((kernel or {}).get("kernel_version") or (kernel or {}).get("version") or ""),
        "bible": "",
        "contract": "",
        "opening_conditions": "",
        "genesis": "",
    }
    if row:
        versions["bible"] = str(row["bible_version"] or "")
        versions["contract"] = str(row["contract_version"] or "")
        stored_genesis = row["genesis"]
        if isinstance(stored_genesis, str):
            try:
                stored_genesis = json.loads(stored_genesis)
            except json.JSONDecodeError:
                stored_genesis = None
        if isinstance(stored_genesis, dict):
            versions["genesis"] = str(stored_genesis.get("genesis_version") or "")
    if isinstance(genesis, dict) and not versions["genesis"]:
        versions["genesis"] = str(genesis.get("genesis_version") or "")
    if isinstance(opening, dict):
        versions["opening_conditions"] = str(opening.get("opening_conditions_version") or "")
    return versions


async def write_architecture(
    session: AsyncSession,
    project_id: str,
    document: ArchitectureDocument | dict[str, Any],
    *,
    allow_confirmed_overwrite: bool = False,
) -> dict[str, Any]:
    """写进 `projects.narrative_architecture`。**调用方负责事务边界**。

    已确认的架构拒绝被草案覆盖：下游 Planning 与 Core Bible 都是照着它写的，
    覆盖会让已经写好的细纲指向一份不存在的设计。
    """
    model = (
        document
        if isinstance(document, ArchitectureDocument)
        else validate_document(document)[0]
    )
    payload = model.model_dump(mode="json")
    # 确认时间是服务端的审计字段：作者确认时写过一次，这里是兜底
    # （例如客户端把文档原样传回来建书，中间没走确认接口）。
    if payload.get("design_status") == "confirmed" and not payload["metadata"].get(
        "confirmed_at"
    ):
        payload["metadata"]["confirmed_at"] = _now_iso()

    existing = await fetch_one(
        session,
        "SELECT narrative_architecture FROM projects WHERE id = :pid",
        pid=project_id,
    )
    if not existing:
        raise NotFound("project not found", details={"project_id": project_id})
    current = existing["narrative_architecture"]
    if isinstance(current, str):
        try:
            current = json.loads(current)
        except json.JSONDecodeError:
            current = None
    if (
        isinstance(current, dict)
        and current.get("design_status") == "confirmed"
        and not allow_confirmed_overwrite
        and payload.get("design_status") != "confirmed"
    ):
        raise HardValidationFailed(
            "叙事架构已确认，不能被新的草案覆盖；要改请开修订版本。",
            details={"project_id": project_id},
        )

    await session.execute(
        text(
            """
            UPDATE projects
               SET narrative_architecture = CAST(:doc AS JSONB), updated_at = now()
             WHERE id = :pid
            """
        ),
        {"doc": json.dumps(payload, ensure_ascii=False), "pid": project_id},
    )
    return payload


async def get_architecture(
    session: AsyncSession, project_id: str
) -> dict[str, Any] | None:
    row = await fetch_one(
        session,
        "SELECT narrative_architecture FROM projects WHERE id = :pid",
        pid=project_id,
    )
    if not row:
        raise NotFound("project not found", details={"project_id": project_id})
    value = row["narrative_architecture"]
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return None
    return value if isinstance(value, dict) else None


def _now_iso() -> str:
    from datetime import UTC, datetime

    return datetime.now(UTC).isoformat()


async def confirm_architecture(
    session: AsyncSession,
    project_id: str,
    *,
    document: dict[str, Any] | None = None,
    bible: dict[str, Any] | None = None,
    opening: dict[str, Any] | None = None,
    contract: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """草案 → 已确认。幂等：已确认且内容相同就直接返回那一份。

    确认前重跑一遍自检并把问题一起返回：作者按下「确认」时应该看见「还有哪些
    问题没解决」，而不是确认完才发现某个谜题埋了不填。

    `document` 是作者眼前那一份。给一份与已确认版本不同的文档会被拒绝：
    下游已经照着它写了细纲，覆盖等于让那些细纲指向一份不存在的设计。
    """
    stored = await get_architecture(session, project_id)
    if stored and stored.get("design_status") == "confirmed":
        base = json.loads(json.dumps(stored))
        base.setdefault("metadata", {})["confirmed_at"] = None
        # 比较内容时不看 design_status：作者连点两次「确认」送回来的还是那份
        # 草案，那是同一份内容，不是新版本。真正该拒绝的是**内容**变了。
        base["design_status"] = "confirmed"
        if document is not None:
            incoming = validate_document(
                document, bible=bible, opening=opening, contract=contract
            )[0].model_dump(mode="json")
            incoming.setdefault("metadata", {})["confirmed_at"] = None
            incoming["design_status"] = "confirmed"
            if incoming != base:
                raise HardValidationFailed(
                    "叙事架构已确认，不能被新版本覆盖；要改只能开修订版本。",
                    details={"project_id": project_id},
                )
        _, problems = validate_document(
            stored, bible=bible, opening=opening, contract=contract
        )
        return {"document": stored, "problems": problems, "confirmed": True, "already": True}

    current = document or stored
    if not current:
        raise HardValidationFailed(
            "还没有叙事架构草案可以确认：请先生成叙事架构。",
            details={"project_id": project_id},
        )
    model, problems = validate_document(
        current, bible=bible, opening=opening, contract=contract
    )
    payload = model.model_dump(mode="json")
    payload["design_status"] = "confirmed"
    payload["metadata"]["confirmed_at"] = _now_iso()
    # 这个函数只在接口里调用（建书走 `write_architecture`），没有外层事务；
    # 不自己提交，`get_session` 不会替它提交，确认结果会静默丢掉。
    async with transaction(session):
        await session.execute(
            text(
                """
                UPDATE projects
                   SET narrative_architecture = CAST(:doc AS JSONB), updated_at = now()
                 WHERE id = :pid
                """
            ),
            {"doc": json.dumps(payload, ensure_ascii=False), "pid": project_id},
        )
    return {"document": payload, "problems": problems, "confirmed": True, "already": False}


async def architecture_lock_reason(
    session: AsyncSession, project_id: str
) -> str | None:
    """已确认架构还能不能退回草案。

    「确认即冻结」保护的是下游：细纲、卷结构、章节都是照这份设计写的。
    所以只要已经有章节或正式规划版本，覆盖它就等于让下游指向一份不存在的设计。
    立项期（只有 7B/7C 草稿）不在此列——那些草稿本来就会跟着重跑。
    """
    row = await fetch_one(
        session,
        """
        SELECT p.current_plan_version_id,
               (SELECT count(*) FROM chapters c WHERE c.project_id = p.id) AS chapter_count
          FROM projects p
         WHERE p.id = :pid
        """,
        pid=project_id,
    )
    if not row:
        return None
    chapter_count = int(row.get("chapter_count") or 0)
    if chapter_count:
        return (
            f"这本书已经有 {chapter_count} 章：章节是照着这份架构写的，"
            "覆盖设计等于让正文指向一份不存在的结构。"
        )
    if row.get("current_plan_version_id"):
        return "这本书已经生成了正式规划：要改结构必须先处理已有规划，不能直接覆盖。"
    return None


async def reopen_architecture(
    session: AsyncSession, project_id: str
) -> dict[str, Any]:
    """把已确认的叙事架构退回草案，交给作者重新生成。

    只改状态，不动内容：作者眼前还是那一份，改不改由他决定。已建书的项目
    直接拒绝——`architecture_lock_reason` 会给出原因。
    """
    stored = await get_architecture(session, project_id)
    if not stored:
        raise HardValidationFailed(
            "还没有叙事架构可以退回：请先生成一份草案。",
            details={"project_id": project_id},
        )
    if stored.get("design_status") != "confirmed":
        # 已经是草案：幂等返回，不重复记审计时间。
        return {
            "document": stored,
            "problems": [],
            "confirmed": False,
            "already": True,
        }

    reason = await architecture_lock_reason(session, project_id)
    if reason:
        raise HardValidationFailed(reason, details={"gate": "architecture_locked"})

    payload = json.loads(json.dumps(stored))
    metadata = payload.setdefault("metadata", {})
    metadata["previous_confirmed_at"] = metadata.get("confirmed_at")
    metadata["confirmed_at"] = None
    metadata["reopened_at"] = _now_iso()
    payload["design_status"] = "proposed"
    async with transaction(session):
        await session.execute(
            text(
                """
                UPDATE projects
                   SET narrative_architecture = CAST(:doc AS JSONB), updated_at = now()
                 WHERE id = :pid
                """
            ),
            {"doc": json.dumps(payload, ensure_ascii=False), "pid": project_id},
        )
    return {
        "document": payload,
        "problems": [],
        "confirmed": False,
        "already": False,
    }


def enforce_confirmed(
    document: ArchitectureDocument | dict[str, Any],
) -> ArchitectureDocument:
    """建书硬门：没有已确认的叙事架构就不许建书。

    细纲是照着这份架构生成的。架构没确认就建书，等于把一份没人看过的设计
    变成这本书的既定事实。
    """
    model = (
        document
        if isinstance(document, ArchitectureDocument)
        else validate_document(document)[0]
    )
    if model.design_status != "confirmed":
        raise HardValidationFailed(
            "叙事架构还没确认：细纲是照着它生成的，必须先由作者确认。",
            details={"design_status": model.design_status},
        )
    return model


def build_view(
    document: dict[str, Any] | None,
    *,
    bible: dict[str, Any] | None = None,
    opening: dict[str, Any] | None = None,
    contract: dict[str, Any] | None = None,
    can_reopen: bool = False,
    locked_reason: str | None = None,
) -> ArchitectureView:
    """`GET /architecture` 的返回体。自检每次都重跑，不只生成时跑一次。"""
    if not document:
        return ArchitectureView(can_reopen=False, locked_reason=locked_reason)
    model, problems = validate_document(
        document, bible=bible, opening=opening, contract=contract
    )
    threads = model.narrative_threads
    return ArchitectureView(
        document=model,
        confirmed=model.design_status == "confirmed",
        design_status=model.design_status,
        main_threads=len([item for item in threads if item.thread_type == "main"]),
        thread_count=len(threads),
        mystery_count=len(model.mystery_architecture.mysteries),
        open_decisions=len(model.unresolved_decisions),
        problems=problems,
        can_reopen=can_reopen,
        locked_reason=locked_reason,
    )


__all__ = [
    "ARCHITECTURE_SYSTEM_PROMPT",
    "architecture_lock_reason",
    "architecture_problems",
    "assign_local_keys",
    "build_architecture_prompt",
    "build_view",
    "collect_source_versions",
    "compile_architecture",
    "confirm_architecture",
    "document_summary",
    "enforce_confirmed",
    "fill_metadata",
    "get_architecture",
    "normalize_architecture",
    "reopen_architecture",
    "strict_json_schema",
    "strip_self_confirmed",
    "validate_document",
    "write_architecture",
]
