"""Kernel 阶段的专用审计提示词。

## 为什么要拆

`PROMPT_B_SYSTEM` 是给 Bible / Genesis / Architecture 用的：那些文档里最要命的
是「静态档案偷跑了开篇后的剧情」「角色定位与关系设定互相矛盾」。Kernel 不一样，
它只有二十来行字，病灶是**另一组**：

- 用户要轻松搞笑，文档里却塞进绝症倒计时；
- 用户只改了主角身份，`core_payoffs` / `central_conflict` 还留着旧身份；
- `core_mechanism` 只写「用一次亏一次」，没有给主角任何破局收益；
- 全书规划 50 万字，核心矛盾却是一次性解决就完结的短篇结构。

一份大杂烩提示词同时伺候两种文档，模型会把注意力平均分配：Kernel 里根本不存在的
字段（`characters` / `power_systems`）占了提示词篇幅，真正的硬伤反而看漏。

## 与生成提示词共用同一套「控制参数」口径

审计要拿第一屏的完整配置去对照，否则它无从判断「基调被擅自加重」——只给
`platform_id: fanqie` 时，"轻松" 与 "沉重" 哪个算违背用户意图是没有依据的。
格式化与缺省文案直接复用 `app.services.kernel` 里那一份，避免两处各说各话。
"""

from __future__ import annotations

import json
from typing import Any, Sequence

from app.schemas.creative_config import (
    OPENING_STYLE_LABEL,
    POV_MODE_LABEL,
    STORY_SCALE_LABEL,
    genre_label,
    normalize_story_scale,
)
from app.services.kernel import (
    DEFAULT_AVOID,
    DEFAULT_CONSTRAINTS,
    DEFAULT_GENRE,
    DEFAULT_SCALE,
    DEFAULT_TONE,
    as_text,
    join_tags,
    wan_words,
)
from app.services.platform_rules import platform_name, platform_pacing_guide

#: Kernel 审计的 System Prompt。
#:
#: 刻意**不写** Thinking Directive：这一段（"快速比对核心/拒绝细枝末节/立即收敛"）
#: 本身就在提示模型"先想一大堆再收敛"，在小参数模型上反而容易把预算烧在思考里。
#: 该关的思考在网关层关（`no_think=True` → `chat_template_kwargs.enable_thinking=false`），
#: 提示词只负责说清判定标准。
KERNEL_AUDIT_SYSTEM = """你是商业网络小说故事核心（Story Kernel）的质量与一致性审计专家。

## 任务
对照【用户原始输入与规格约束】，审查当前【待审计的 Story Kernel】，找出两类问题：
1. 违背用户原始意图、基调或约束的偏差；
2. Story Kernel 内部各字段之间的逻辑矛盾、设定分裂或商业机制硬伤（包括用户单字段修改后未同步导致的残留冲突）。

## 分级判定标准
1. blocking_conflicts（阻断性硬冲突，必须修正后才建议确认）：
- 违背用户意象或基调：例如擅自删改用户明确要求的元素，或向轻松向创意中强行塞入未要求的沉重悲情、绝症倒计时等压抑设定；
- 跨字段自相矛盾：例如 creative_boundaries.must_avoid 禁止的内容，却出现在 protagonist_core、story_premise 或 central_conflict 中；或 protagonist_core.role / primary_goal 与 story_premise、ending_direction 描述不一致（含局部修改后残留的旧设定）；
- 核心机制无正反馈：narrative_engine.core_mechanism 只有惩罚/代价，没有写出主角可主动利用的破局收益或爽点；
- 越权命名：未经作者原始创意点名，就给人、地点、势力、组织或道具起了专有名词；命名是 Bible 阶段的产出，Kernel 只能用「主角」「当地执法机构」这类职能称呼；
- 体量不匹配：全书规划为长篇连载，但核心矛盾是一次性解决即完结的短篇结构，缺乏持续推进空间；
- 存在“未知/未定/暂无/...”等占位符，或书名直接使用宽泛题材大类词、带冒号的拼接标题。
2. warnings（非阻塞优化建议，供作者参考）：
- core_payoffs 之间存在明显内容重叠或区分度不够；
- 存在“在A中感受B、在B中感受A”等空洞车轱辘话；
- story_identity.narrative_mechanisms 在不需要特殊叙事结构时强行填入了未在正文中使用的多余机制；
- 人物行动动机、幽默/风格落点过于抽象，缺少可落地抓手；
- 结局或破局方向写了却左右摇摆、同时给出多个互斥落点。

## 核心原则
0. 字段路径必须精确到具体子项：数组元素用下标定位（如 core_payoffs[1]、open_questions[0]、story_identity.narrative_mechanisms[0]，不是 core_payoffs）；嵌套对象用点号（如 protagonist_core.stakes）。不要只写一层模块名。
1. 实事求是，宁缺毋滥：若文档忠实用户意图、内部自洽且无上述硬伤，blocking_conflicts 与 warnings 均返回 []，passed 设为 true。
2. 凡是 blocking_conflicts 非空，passed 必须为 false。
3. `suggested_fix` 是**针对这条问题的具体修改方案**，不是「改成什么值」：
   - 写清「保留哪一处、把哪一处往哪个方向改」（如「保留主角身份，把 story_premise 里的旧身份同步掉」）；
   - 一条问题牵连多个字段时，就在同一段里分别说明，不要硬凑一个单字段的替换值；
   - 涉及宏观方向需作者自行拍板、或该字段属于用户原文事实时，只描述方向，不要替作者写定稿；确实没有方案就填 null。
4. 分辨留白与含糊：resolution_direction / ending_direction 为 null 属于合法留白，不报任何问题；把它们写成「或A或B」「最终如何尚未可知」这种既要又要的句子，才是应该报的缺陷。
5. 只输出合法 JSON 对象（首字符为 {，末字符为 }），纯简体中文输出（JSON 键名和字段路径除外），禁止 Markdown 代码块或任何额外解释。
   字符串内部不要使用英文双引号（"）：需要引述原文或术语时用「」。裸引号会被 JSON 语法当成字符串结束，`issue` 会只剩半句。

## 输出 JSON Schema
{
  "passed": true,
  "blocking_conflicts": [
    {
      "field_paths": ["string（精确到问题字段路径，如 protagonist_core.stakes、core_payoffs[0]；数组元素必须用下标定位，多个字段用数组）"],
      "issue": "string（一句话指明违背了哪条用户约束或与哪个字段矛盾）",
      "suggested_fix": "string | null（针对这条问题的具体修改方案，可自然语言、可涉及多个字段；无明确方案填 null）"
    }
  ],
  "warnings": [
    {
      "field_paths": ["string（精确到问题字段路径，数组元素必须用下标定位，如 core_payoffs[1]）"],
      "issue": "string（一句话说明冗余、重叠或可优化点）",
      "suggested_fix": "string | null（同上：针对这条问题的具体修改方向，不是要写回字段的值）"
    }
  ]
}
"""

KERNEL_AUDIT_USER_PROMPT = """请根据以下上游用户意图与控制规格，对当前的 Story Kernel 进行一致性与质量审计。

## 上游用户意图与规格约束
- 原始创意：{raw_idea}
- 手动硬约束：{constraints}
- 核心题材：{selected_genre}
- 叙事基调标签：{tone_tags}
- 明确避雷事项：{avoid_tags}
- 投放平台与节奏要求：{platform_name}（{platform_pacing_guide}）
- 全书体量规划：{volume_tier}
- 目标规模：{scale_line}
- 叙事视角：{pov_mode}
- 开局切入偏好：{opening_preference}

## 待审计的 Story Kernel
{kernel_json_pretty}

请输出审计结果 JSON。"""


def _scale_line(total_words: int | None, chapter_words: int | None) -> str:
    """字数预期拼成一句；两项都没填就明说未指定，不留半句空话。"""
    parts: list[str] = []
    total = wan_words(total_words)
    if total:
        parts.append(f"预计总字数约 {total} 万字")
    if chapter_words:
        parts.append(f"单章建议约 {int(chapter_words)} 字")
    return "，".join(parts) or "未指定"


def build_kernel_audit_user_prompt(
    *,
    raw_idea: str | None,
    constraints: str | None = None,
    selected_genre: str | None = None,
    tone_tags: Sequence[str] | None = None,
    avoid_tags: Sequence[str] | None = None,
    platform_id: str | None = None,
    volume_tier: str | None = None,
    target_total_words: int | None = None,
    target_chapter_words: int | None = None,
    pov_mode: str | None = None,
    opening_preference: str | None = None,
    kernel: dict[str, Any] | None = None,
) -> str:
    """拼 Kernel 审计的 user prompt。

    两点刻意为之：
    - 不再喂「已确认上游 Kernel」（当前审计对象就是它自己）和「受保护字段路径」
      （那是修复环节的概念，审计只需要知道作者要求了什么）。
    - 待审计文档用 `indent=2` 展开：小参数模型对着一行压缩 JSON 会看漏字段，
      而 Kernel 只有二十来行，展开的代价很小。
    """
    scale = normalize_story_scale(volume_tier) if volume_tier else ""
    return KERNEL_AUDIT_USER_PROMPT.format(
        raw_idea=as_text(raw_idea) or "（未提供）",
        constraints=as_text(constraints) or DEFAULT_CONSTRAINTS,
        selected_genre=genre_label(selected_genre) or DEFAULT_GENRE,
        tone_tags=join_tags(tone_tags, DEFAULT_TONE),
        avoid_tags=join_tags(avoid_tags, DEFAULT_AVOID),
        platform_name=platform_name(platform_id),
        platform_pacing_guide=platform_pacing_guide(platform_id),
        volume_tier=STORY_SCALE_LABEL.get(scale, DEFAULT_SCALE),
        scale_line=_scale_line(target_total_words, target_chapter_words),
        pov_mode=POV_MODE_LABEL.get(str(pov_mode or ""), "未指定"),
        opening_preference=OPENING_STYLE_LABEL.get(str(opening_preference or ""), "未指定"),
        kernel_json_pretty=json.dumps(kernel or {}, ensure_ascii=False, indent=2),
    )


__all__ = [
    "KERNEL_AUDIT_SYSTEM",
    "KERNEL_AUDIT_USER_PROMPT",
    "build_kernel_audit_user_prompt",
]
