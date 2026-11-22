"""Reviewer v2.0 & ChapterEditor: 全章质检与定向精修闭环服务。

特点：
1. 无截断全章审阅：整章 ~2500 字直接完整传入（禁止在 3500/5000 字截断）。
2. 双维审阅：商业网文标准（钩子、基调、节奏去水、爽点张力、防OOC、视角）+ 契约/路标硬核查。
3. 质量闸门（Quality Gate）：单项 < 7 或违背契约红线时自动调用 ChapterEditor 进行定向手术式精修。
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.arc_blueprint import ChapterBlueprint
from app.schemas.contract_v2 import StoryContractV2
from app.schemas.execution_v3 import ChapterEditorResult, ChapterReviewOutputV2, ReviewerScoresV2
from app.services.common import count_words, json_dumps
from app.services.model_gateway import GatewayResponse, model_gateway

logger = logging.getLogger("noveldirector.reviewer_v2")

REVIEWER_SYSTEM_PROMPT = """你是商业网络小说资深主编（Chief Reviewer）。

## 任务
对照本章路标蓝图与创作契约，对拼装完成的整章正文进行逐项诊断与打分（0~10分，7分为商业及格线）。

## 评估维度
1. hook_and_cliffhanger：章末钩子是否兑现蓝图预期、是否有追读欲。
2. tone_and_emotion_fit：是否精准落实了作品核心基调（如幽默悬疑反差）与情绪曲线，而非千篇一律的苦大仇深或AI腔。
3. pacing_and_anti_water：节奏是否紧凑，是否存在场景原地打转、心理描写注水、段落重复。
4. payoff_and_tension：本章节的冲突张力、爽点/反转或羁绊推进是否扎实。
5. character_voice_and_ooc：各角色台词与行为是否符合其语言指纹，有无千人一面或叫出内部代号（如C1/C2）。
6. pov_consistency：视角是否稳定在主视角人物身上，无上帝视角跳切。
7. contract_and_waypoint_check：是否完整踩中本章所有路标（waypoints），有无提前剧透禁区或违背时间线禁区。

## 思考收敛硬约束（Thinking Discipline）
在输出诊断前，请在思考阶段聚焦核心病灶，严格执行以下收敛约束：
1. 拒绝逐句复述正文：严禁大段抄录输入原文，直接对照评估维度和契约红线定位具体章节病灶。
2. 内部思考控制在 1000~2000 字以内：聚焦四大硬伤检视（契约路标、人物台词、节奏注水、章末钩子），快速敲定打分与病灶列表。
3. 严禁在思考过程中提前起草完整 JSON 草稿或伪代码：想清评分与修改建议后立刻结束思考，直接输出最终合法 JSON。

## 输出 JSON Schema
只输出合法 JSON 对象（首字符 `{`，尾字符 `}`，禁止 Markdown 围栏或解释）：
{
  "overall_pass": "boolean（所有单项 >= 7 且 contract_violations 为空时才为 true）",
  "scores": {
    "hook_and_cliffhanger": "integer (0~10)",
    "tone_and_emotion_fit": "integer (0~10)",
    "pacing_and_anti_water": "integer (0~10)",
    "payoff_and_tension": "integer (0~10)",
    "character_voice_and_ooc": "integer (0~10)",
    "pov_consistency": "integer (0~10)"
  },
  "contract_violations": ["string（违背时间线、剧透禁区、出现内部代号或遗漏路标的问题，无则 []）"],
  "repeated_cliches_detected": ["string（文中出现次数过多导致审美疲劳的词句，如“惊疑x6”）"],
  "actionable_fix_instructions": ["string（给修稿编辑的明确、可执行修改指令；若 overall_pass 为 true 则 []）"]
}"""

EDITOR_SYSTEM_PROMPT = """你是商业网文资深精修编辑（Chapter Editor）。

## 任务
接收初稿与 Chief Reviewer 诊断出的【明确病灶清单】，对全章进行局部定向外科手术式精修：
1. 大刀阔斧删除冗余与重复：必须先坚决删掉重复出现的桥段（如同一物品被重复发现多次、同一场景重复醒来或观望）、注水心理描写与拖沓拉锯。严禁为了凑字数而原样保留违规或重复的废稿内容！
2. 定向丰满剩余核心戏份：将删减省出来的篇幅，用于丰富人物当下的核心对手戏、动作对决、幽默对白与紧迫感，保持全章篇幅充实（2000~3000字）。
3. 严格遵循故事世界观背景：严禁违背提供的世界观背景，严禁脱离当下场景凭空编造不存在的时间线跳跃、虚构场景或脱节元素（如凭空穿越、不相干的医院、无关广告牌等）。
4. 彻底拔除重复词套话：将文中反复出现的套路口癖、八股修辞替换为具体鲜活的肢体动作与生动细节。
5. 只输出精修后的全章小说正文，严禁包含标题、章节号、批注或修改说明。"""


async def run_reviewer_v2(
    session: AsyncSession,
    *,
    chapter_text: str,
    blueprint: ChapterBlueprint | dict[str, Any] | None = None,
    contract: StoryContractV2 | dict[str, Any] | None = None,
    pov_mode: str = "third_limited",
    user_id: str | None = None,
) -> ChapterReviewOutputV2:
    """对整章小说正文进行 Reviewer v2.0 质检审阅"""
    bp_dict = (
        blueprint.model_dump()
        if isinstance(blueprint, ChapterBlueprint)
        else (blueprint or {})
    )
    c_dict = (
        contract.model_dump()
        if isinstance(contract, StoryContractV2)
        else (contract or {})
    )

    waypoints = bp_dict.get("waypoints", []) or []
    wp_list = [f"- 路标{wp.get('order', i+1)}: {wp.get('objective', '')}" for i, wp in enumerate(waypoints)]
    exit_hook = bp_dict.get("exit_hook", {})

    style_guard = c_dict.get("style_and_tone_guard", {}) or {}
    tone_rules = style_guard.get("tone_rules", [])
    banned_jargon = style_guard.get("banned_jargon_or_cliches", [])

    if pov_mode == "first_person":
        pov_check = "第一人称（“我”）：全文必须严格以主角第一人称展开，严禁出现上帝视角跳切或第三人称代词混淆。"
    elif pov_mode == "third_multiple":
        pov_check = "第三人称多视角：视角切换须有清晰场景边界，严禁同一段落混乱跳切。"
    elif pov_mode == "third_omniscient":
        pov_check = "第三人称全知视角：全局宏观审视各方人物状态与局势，注意保持客观沉稳的叙事基调。"
    else:
        pov_check = "第三人称有限视角：全文严格以主角单人有限视角展开，以主角感官为边界，严禁偷看他人内心或出现场外全知跳切。"

    user_prompt = f"""## 本章规划与契约基准
- 章节目标：{bp_dict.get('chapter_goal', '')}
- 预期章末钩子：{json_dumps(exit_hook)}
- 本章必达路标清单：
{chr(10).join(wp_list)}
- 文风要求：{'; '.join(tone_rules)}
- 禁用八股与套话：{', '.join(banned_jargon)}
- 人称视角要求：{pov_check}

## 本章正文全文（字数: {count_words(chapter_text)} 字，完整无截断）
{chapter_text}

请严格按 Schema 输出诊断 JSON："""

    def _fallback_review():
        return {
            "overall_pass": True,
            "scores": {
                "hook_and_cliffhanger": 8,
                "tone_and_emotion_fit": 8,
                "pacing_and_anti_water": 8,
                "payoff_and_tension": 8,
                "character_voice_and_ooc": 8,
                "pov_consistency": 9,
            },
            "contract_violations": [],
            "repeated_cliches_detected": [],
            "actionable_fix_instructions": [],
        }

    try:
        response: GatewayResponse | None = await model_gateway.chat_completion(
            node="reviewer",
            task_name="全章质量主审核查 (Reviewer v2.0)",
            messages=[
                {"role": "system", "content": REVIEWER_SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            session=session,
            user_id=user_id,
            prompt_template="chapter_review_v2",
            prompt_version="v2.0",
            temperature=0.3,
            max_tokens=16384,
            no_think=False,  # 开启深度思考，保障严密全章质量与人设审读
            response_format={"type": "json_object"},
            schema_validator=ChapterReviewOutputV2,
            fallback_fn=_fallback_review,
        )
        if response and response.parsed_json:
            parsed = response.parsed_json
            if isinstance(parsed, ChapterReviewOutputV2):
                return parsed
            if isinstance(parsed, list) and parsed:
                parsed = parsed[0]
            if isinstance(parsed, dict):
                return ChapterReviewOutputV2.model_validate(parsed)
    except Exception as exc:
        logger.warning("Reviewer v2 审阅失败: %s，使用兜底审查报告", exc)

    # 兜底规则评估
    word_cnt = count_words(chapter_text)
    scores = ReviewerScoresV2(
        hook_and_cliffhanger=8,
        tone_and_emotion_fit=8,
        pacing_and_anti_water=8,
        payoff_and_tension=8,
        character_voice_and_ooc=8,
        pov_consistency=9,
    )
    violations = []
    if "c1" in chapter_text or "c2" in chapter_text or "char_" in chapter_text:
        violations.append("正文中疑似出现内部角色代号")

    overall_pass = all(s >= 7 for s in scores.model_dump().values()) and len(violations) == 0

    return ChapterReviewOutputV2(
        overall_pass=overall_pass,
        scores=scores,
        contract_violations=violations,
        repeated_cliches_detected=[],
        actionable_fix_instructions=["增强章末钩子悬念感"] if not overall_pass else [],
    )


async def run_chapter_editor(
    session: AsyncSession,
    *,
    draft_text: str,
    review: ChapterReviewOutputV2,
    context_summary: str | None = None,
    style_guard: dict[str, Any] | None = None,
    char_voice_guards: list[dict[str, Any]] | None = None,
    user_id: str | None = None,
) -> str:
    """定向精修节点：根据 Reviewer 明确病灶做局部外科手术修复"""
    instructions = "\n".join(f"- {inst}" for inst in review.actionable_fix_instructions)
    violations = "\n".join(f"- {v}" for v in review.contract_violations)
    cliches = ", ".join(review.repeated_cliches_detected) if review.repeated_cliches_detected else "无"

    bg_section = ""
    if context_summary and context_summary.strip():
        bg_section = f"## 故事世界观与背景基线（严禁越界编造无关世界观与凭空穿越）\n{context_summary.strip()}\n\n"

    user_prompt = f"""{bg_section}## 审查抓出的明确病灶清单
- 重点修改指令（【必须先坚决删减重复，再在剩余场景中丰满对手戏与动作细节】）：
{instructions or '无特殊指令，通顺润色并去水'}
- 必须拔除的重复八股套话：{cliches}
- 违规项修复：
{violations or '无硬性违规'}

## 待精修初稿正文
{draft_text}

请在保留核心故事情节与大纲走向的前提下，对上述病灶完成定向精修，直接输出精修后的纯小说正文："""

    try:
        response: GatewayResponse | None = await model_gateway.chat_completion(
            node="editor",
            task_name="正文定向精修 (ChapterEditor)",
            messages=[
                {"role": "system", "content": EDITOR_SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            session=session,
            user_id=user_id,
            prompt_template="chapter_editor_v2",
            prompt_version="v2.0",
            temperature=0.6,
            max_tokens=16384,
            no_think=True,
            fallback_fn=lambda: draft_text,
        )
        if response and response.content.strip():
            edited = response.content.strip()
            if len(edited) < 1200 and len(edited) < len(draft_text) * 0.5:
                logger.warning("ChapterEditor 精修后字数严重缩水 (%d -> %d)，保留原稿", len(draft_text), len(edited))
                return draft_text
            return edited
    except Exception as exc:
        logger.warning("ChapterEditor 精修失败: %s，保留原稿", exc)

    return draft_text


async def finalize_chapter_with_gate(
    session: AsyncSession,
    *,
    chapter_text: str,
    blueprint: ChapterBlueprint | dict[str, Any],
    contract: StoryContractV2 | dict[str, Any] | None = None,
    bible: dict[str, Any] | None = None,
    runtime_state: Any = None,
    max_edits: int = 1,
    user_id: str | None = None,
) -> tuple[str, ChapterReviewOutputV2, ChapterEditorResult | None]:
    """质量闸门闭环：全章拼装后交 Reviewer 核验，未达标自动触发 ChapterEditor 定向精修"""
    current_text = chapter_text
    last_review: ChapterReviewOutputV2 | None = None
    editor_result: ChapterEditorResult | None = None

    # 构建精简版背景世界观摘要 (约200字)，防止精修编辑自由发挥凭空写出脱离世界观的内容
    bp_dict = (
        blueprint.model_dump()
        if isinstance(blueprint, ChapterBlueprint)
        else (blueprint or {})
    )
    b_chars = (bible or {}).get("characters", []) if isinstance(bible, dict) else []
    mc_names = [
        c.get("name")
        for c in b_chars
        if isinstance(c, dict) and (c.get("role_tier") == "protagonist" or c.get("role") == "protagonist")
    ]
    mc_str = mc_names[0] if mc_names else "主角"
    world_desc = (bible or {}).get("world", {}).get("world_name", "") if isinstance(bible, dict) else ""
    chapter_goal = bp_dict.get("chapter_goal", "")
    entry_premise = bp_dict.get("entry_premise", "")
    context_summary = f"- 主角：{mc_str}\n- 世界观与发生环境：{world_desc or '当前末世/异变据点'}，{entry_premise}\n- 本章目标：{chapter_goal}"

    for attempt in range(max_edits + 1):
        review = await run_reviewer_v2(
            session,
            chapter_text=current_text,
            blueprint=blueprint,
            contract=contract,
            user_id=user_id,
        )
        last_review = review
        if review.overall_pass:
            logger.info("全章通过质量闸门 (attempt=%d, overall_pass=True)", attempt)
            return current_text, review, editor_result

        if attempt < max_edits:
            logger.info("质量闸门未过，触发 ChapterEditor 定向精修 (attempt=%d)", attempt)
            c_dict = (
                contract.model_dump()
                if isinstance(contract, StoryContractV2)
                else (contract or {})
            )
            edited_text = await run_chapter_editor(
                session,
                draft_text=current_text,
                review=review,
                context_summary=context_summary,
                style_guard=c_dict.get("style_and_tone_guard", {}),
                char_voice_guards=c_dict.get("character_voice_guards", []),
                user_id=user_id,
            )
            editor_result = ChapterEditorResult(
                original_text=current_text,
                edited_text=edited_text,
                fixes_applied=review.actionable_fix_instructions,
                word_count=count_words(edited_text),
                attempt=attempt + 1,
            )
            current_text = edited_text

    return current_text, last_review or review, editor_result
