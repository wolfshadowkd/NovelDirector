"""Bible 阶段的专用审计提示词。

## 为什么要拆

`PROMPT_B_SYSTEM` 是 Bible / Genesis / Architecture 共用的一份大杂烩：它既要说
"静态档案别偷跑剧情"，又要说"关系设定别矛盾"。Bible 的真正病灶是另一组：

- 谜题 truth_summary 写成了同义反复的废话；
- 全部角色的目标都和主角一致，开篇卷没有任何具名对手；
- 地点/道具只有抽象名词，正文里没法拍、没法交互；
- 主要配角复制了主角的核心技能与性格，主配没有区分度。

同时，旧审计把「受保护字段路径（user_input_paths）」塞进提示词——那是**修复**
环节的概念，审计只需要知道作者要求了什么。Bible 的 field_sources 本来就不记录
逐字段来源，喂一份空表只会让模型分神。

## 与生成提示词共用同一套判定口径

生成要求「开篇必须有对手 / 地点必须可感 / 谜底必须有实质真相」，审计就按同一组
标准判 blocking，否则生成时拼命补、审计时又放过去，两道闸门互相抵消。
"""

from __future__ import annotations

import json
from typing import Any

from app.services.bible_spec import (
    PHASE_EXPANSION,
    PHASE_SKELETON,
    classify_legacy_path,
)

#: Bible 审计的 System Prompt。
#:
#: 刻意不写 Thinking Directive：那类"先想一大堆再收敛"的段落本身就在提示模型
#: 烧预算。思考在网关层关（`no_think=True` → `chat_template_kwargs.enable_thinking=false`）。
BIBLE_AUDIT_SYSTEM = """你是商业网络小说设定集（Core Bible）的语义一致性审计专家。

## 任务
对照【已确认 Story Kernel】与【创作控制规格】，全面审查【待审计 Core Bible】，精准排查跨阶段违背、页内自相矛盾及开篇可演性缺陷。

## 分级判定标准
1. blocking_conflicts（阻断性硬冲突，必须修正后才可确认）：
   - 违背 Kernel 核心设定与边界：例如篡改主角开局身份、丢失 Kernel 核心能力/机制、违背 creative_boundaries 中的基调或禁忌；
   - 静动态混淆：把开篇后才会发生的剧情事件或中后期外挂写入静态档案或 common_knowledge_baseline；
   - 缺乏前期对抗性：全部角色的目标与主角一致，没有可在开篇卷直接制造冲突的具名对手；
   - 设定自相矛盾或无效：例如谜题真相与主角背景冲突、能力只有惩罚没有收益、出现“未知/不详/暂无”等占位符；
   - 跨文档同质化失误：主要配角复制了主角的核心技能或性格标签，导致主配无区分度。
2. warnings（非阻塞优化建议，供作者参考）：
   - 地点名称或环境过于抽象空泛，缺乏可供角色互动的具体场景元素；
   - 人物口头禅略显口号化，或个别描述略显模板化；
   - 谜题真相略显平淡，缺乏反转或悬念张力。

## 核心原则
0. 字段路径必须精确到具体子项：数组元素用下标定位（如 items[0].physical_appearance，不是 items）；嵌套对象用点号（如 characters.char_protagonist.appearance）。不要只写一层模块名。
1. 实事求是，宁缺毋滥：若文档忠实 Kernel、逻辑严密、可演性强，blocking_conflicts 与 warnings 均返回 []，passed 设为 true。
2. 凡是 blocking_conflicts 非空，passed 必须为 false。
3. 每条问题都必须给出明确可执行的 suggested_value（若需作者手动决策则填 null）。
4. 只输出合法 JSON 对象（首字符为 {，末字符为 }），纯简体中文输出，禁止 Markdown 代码块或任何额外解释。

## 输出 JSON Schema
{
  "passed": true,
  "blocking_conflicts": [
    {
      "field_paths": ["string（使用语义ID定位，如 characters.char_support_01.initial_abilities_or_skills；数组元素必须用下标定位，多个字段用数组）"],
      "issue": "string（一句话说明具体矛盾或违背点）",
      "suggested_value": "string | null（建议修改内容）"
    }
  ],
  "warnings": [
    {
      "field_paths": ["string（使用语义ID定位，数组元素必须用下标定位，如 items[0].physical_appearance）"],
      "issue": "string（一句话说明可优化点）",
      "suggested_value": "string | null（建议优化内容）"
    }
  ]
}
"""

BIBLE_AUDIT_USER_PROMPT = """请对照上游权威依据，审计以下 Core Bible 文档。

## 上游权威依据
- 原始创意：{raw_idea}
- 手动硬约束：{constraints}
- 已确认的 Story Kernel：
{kernel_json_pretty}

## 待审计的 Core Bible（本轮阶段：{phase_label}）
{bible_json_pretty}

请输出审计结果 JSON。
"""


# ---------------------------------------------------------------------------
# 阶段声明
# ---------------------------------------------------------------------------
#
# 没有这一段时，模型会把「扩写字段还是空的」当成「字段缺失」，在骨架期报出
# 十几条 blocking，把作者卡在闸门前——而按设计那些字段此刻就该是空的。
# 后端另有一道按字段集过滤的兜底（`split_expansion_blockers`），因为小参数
# 模型不保证听提示词。

#: 骨架期本来就该为空的字段清单。与 `bible_spec.expansion_fields()` 同源，
#: 这里只是写成人能读的路径，方便模型对上号。
SKELETON_EMPTY_PATHS = """- world.era / world.era_and_tech_level / world.civilization / world.spatial_structure / world.macro_environment
- characters[*].appearance / personality / speech_style / voice_profile / stable_traits / initial_abilities_or_skills / background
- relationships[*].emotional_foundation / interaction_chemistry
- factions[*].doctrine / social_status / structure / methods / limitations
- locations[*].terrain_and_climate / features / stable_traits / access_conditions / sensory_detail
- key_items[*].physical_appearance / abnormal_detail / origin_lore / usage_conditions / limitations
- power_systems[*].activation_and_rules / progression_description / tier_system / hard_rules
- mystery_registry[*].reveal_plan / must_hide_until_reveal
- common_knowledge_baseline"""

PHASE_SKELETON_RULES = f"""
## 本轮审计阶段：骨架（Phase 1）

这份 Bible 只完成了**骨架**：它回答「世界是什么、有哪些人、彼此什么关系、有哪些规则与悬念」，
细节留给下一轮扩写。因此：

1. 下列字段**此刻本来就该是空的**。空不是缺陷，既不要写进 blocking_conflicts，
   也不要写进 warnings（作者会在扩写阶段补，现在提出来只会造成重复噪音）：
{SKELETON_EMPTY_PATHS}
2. 只审「已经写出来的骨架字段」：彼此是否自相矛盾、是否违背 Kernel 的核心设定与
   creative_boundaries、谜题 truth_summary 是否只是同义反复、角色目标是否全与主角一致
   （开篇卷没有具名对手）。
3. 字段路径必须落在骨架字段上（world.name / world.core_premise / characters[*].public_identity
   / characters[*].baseline_goal / relationships[*].relation_label / mystery_registry[*].truth_summary …）。
"""

PHASE_EXPANSION_RULES = f"""
## 本轮审计阶段：完整稿（Phase 2 已完成）

这份 Bible 已经过扩写，全部字段都在审计范围内。判定分级时注意：

1. blocking_conflicts 只收**真冲突**：违背 Kernel、静动态混淆、页内自相矛盾、
   开篇卷没有具名对手、主配同质化。
2. 下列字段只是**没填满**，属于「还差细节」而不是「矛盾」，一律进 warnings：
{SKELETON_EMPTY_PATHS}
3. 若某处扩写内容与骨架字段（world.core_premise、角色 public_identity、谜题 truth_summary）
   冲突，那才是 blocking —— 冲突点在骨架字段上。
"""


def build_bible_audit_system(phase: str = PHASE_SKELETON) -> str:
    """按阶段拼审计 System Prompt。"""
    rules = PHASE_EXPANSION_RULES if phase == PHASE_EXPANSION else PHASE_SKELETON_RULES
    return BIBLE_AUDIT_SYSTEM + rules


def split_expansion_blockers(
    issues: list[Any], phase: str
) -> tuple[list[Any], list[Any]]:
    """骨架期把「只落在扩写字段上」的 blocking 降级为 warning。

    提示词已经说了一遍，但小参数模型会照旧犯规（实测 Inkling 系在 15k 字
    提示词后仍把空字段报成 blocking）。这一层不依赖模型服从：按字段集判定，
    只要一条 issue 的**所有**路径都归到扩写阶段，它就不可能是骨架缺陷。

    任何一条路径认不出阶段（`classify_legacy_path` 返回 None）就保持原判——
    宁可多拦一次，也不要把真冲突降级。
    """
    if phase != PHASE_SKELETON:
        return issues, []

    kept: list[Any] = []
    downgraded: list[Any] = []
    for issue in issues:
        paths = list(getattr(issue, "field_paths", None) or [])
        phases = {classify_legacy_path(path) for path in paths}
        if paths and phases == {PHASE_EXPANSION}:
            downgraded.append(issue)
        else:
            kept.append(issue)
    return kept, downgraded


def build_bible_audit_user_prompt(
    *,
    raw_idea: str | None,
    constraints: str | None = None,
    kernel: dict[str, Any] | None = None,
    bible: dict[str, Any] | None = None,
    phase: str = PHASE_SKELETON,
) -> str:
    """拼 Bible 审计的 user prompt。

    与 Kernel 审计同样用 `indent=2` 展开：Bible 动辄上千行，一行压缩 JSON 会让
    小参数模型看漏字段；但 Bible 是审计对象本身，展开的 token 花得值。

    阶段写进 user prompt 的标题行，不只写在 system：模型的注意力会落在「待审计
    文档」附近，标题行是它唯一一定会读到的一行。
    """
    return BIBLE_AUDIT_USER_PROMPT.format(
        raw_idea=(raw_idea or "").strip() or "（未提供）",
        constraints=(constraints or "").strip() or "（未提供）",
        kernel_json_pretty=json.dumps(kernel or {}, ensure_ascii=False, indent=2),
        bible_json_pretty=json.dumps(bible or {}, ensure_ascii=False, indent=2),
        phase_label="完整稿，全字段审计" if phase == PHASE_EXPANSION else "骨架，扩写字段尚未填充",
    )


__all__ = [
    "BIBLE_AUDIT_SYSTEM",
    "BIBLE_AUDIT_USER_PROMPT",
    "PHASE_EXPANSION_RULES",
    "PHASE_SKELETON_RULES",
    "SKELETON_EMPTY_PATHS",
    "build_bible_audit_system",
    "build_bible_audit_user_prompt",
    "split_expansion_blockers",
]
