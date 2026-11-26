"""Reviewer & ChapterEditor: 全章质检与定向精修闭环服务。

v4.0（P0-4）把判定从"0~10 打分"换成"9 条二值清单 + 代码层判定 + 失败分层路由"：

    Reviewer v3.0   只回答是/否并引用正文证据，verdict 由 gate.decide() 算
    fail-closed     模型挂掉时判 REJECT，绝不返回 overall_pass=True
    ROUTE           蓝图级病灶回蓝图，回合级回 Director，只有纯文字问题才交给 Editor
    Editor          先补 must_add，再改，最后才删——旧版只会删，于是把空转章节改得更通顺

旧版 `run_reviewer_v2` / `ChapterReviewOutputV2` 保留，供只读端点与历史数据使用。
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.arc_blueprint import ChapterBlueprint
from app.schemas.contract_v2 import StoryContractV2
from app.schemas.execution_v3 import (
    ChapterEditorResult,
    ChapterReviewOutputV2,
    ChapterReviewOutputV3,
    CheckItem,
    ReviewerScoresV2,
)
from app.services.common import count_words, json_dumps
from app.services.model_gateway import GatewayResponse, model_gateway
from app.services.quality.gate import (
    CHECKLIST,
    build_checklist_prompt,
    check_metrics_into_items,
    decide,
    evidence_failures,
    route,
)
from app.services.quality.metrics import metrics as prose_metrics

logger = logging.getLogger("noveldirector.reviewer_v2")

#: 语义失败的重试上限。语义失败 = 拿不到可解析 JSON / 检查项不足 / 证据不可验证。
#:
#: 与网关内部的截断重试**分开计数**：截断重试是同一份提示词的重发，网关自己会
#: 用满 `max_retries`；语义失败才需要重新组织一次审查。旧代码把两者塞进同一个
#: `for attempt in range(2)`，于是一次 440s 的截断 + 62s 的成功就用掉了唯一一轮，
#: 紧接着一条被误判的证据把整章审查重跑了一遍（2026-11-26 日志）。
_MAX_SEMANTIC_ATTEMPTS = 2
#: 证据检索不到时，先只重问出错的那几条，最多补问一次。
_MAX_EVIDENCE_REASKS = 1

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

REVIEWER_V3_SYSTEM_PROMPT = """你是商业网文的质量闸门审查员。

## 任务
你只做一件事：对下面 9 个问题逐条回答"是/否"，并为每个"否"引用正文原文。

## 铁律
1. 不要打分，不要给"总体评价"。分数会漂移，是与非不会。
2. 每个 passed=false 必须附 evidence，且**必须是正文里逐字存在的片段**（≤60 字）。
   系统会在正文里检索这段文字，检索不到整份结果作废重跑。
   需要引用多处时（例如 C6 判"重复"，必须给出两处），用「；」分隔多条独立片段，
   **不要**用「……」把两处不相邻的句子拼成一条。
3. 拿不准时判 false。放一份有问题的稿子过关，比误杀一份好稿代价大得多。
4. 思考收敛：不要在思考阶段复述正文，直接定位病灶。

"""

EDITOR_SYSTEM_PROMPT = """你是商业网文的「补稿医生」，不是校对。你的任务不是把文字改干净，而是**把缺的戏补上**。

## 执行顺序（不可颠倒）
1. 先补 must_add：按【必须新增的事件清单】逐条写成场景。每补一个事件，
   必须写清：谁想要什么 → 谁阻止 → 结果 → 付出了什么。
   补完后再看字数，不够就用新事件扩，严禁用心理描写和比喻凑。
2. 再改 must_change：把"说明"改成"动作"，把"情绪标签"改成"身体反应"。
3. 最后才删 must_cut：删重复桥段、删无信息对白、删空转比喻。

## 硬约束
- 补入的新事件不得与既有事件重复（同一件事只能发生一次）。
- 不得引入 bible 之外的道具、地点、人物。
- 不得解释核心机制的原理，只写它的表现。
- 只输出正文。"""


#: 保留旧版提示词给历史调用方（`/review` 等只读端点）。
REVIEWER_SYSTEM_PROMPT_LEGACY = REVIEWER_SYSTEM_PROMPT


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


async def _reask_evidence(
    *,
    session: AsyncSession,
    user_id: str | None,
    chapter_text: str,
    checks: list[CheckItem],
    failures: list[dict[str, str]],
) -> list[CheckItem]:
    """只重问证据检索不到的那几条，不重跑整章审查。

    2026-11-26 的日志里，9 条清单答对 8 条，只因为 C6 用「……」把两处原文并成
    一条引用，整份 500 秒的审查被判无效重跑。补问 1~2 条的比例子便宜一个量级，
    而且把模型自己写的片段回显给它，命中率比"重读一遍全章再答 9 条"高。
    """
    questions = {item["check_id"]: item["question"] for item in CHECKLIST}
    lines: list[str] = []
    for failure in failures:
        cid = failure["check_id"]
        lines.append(f"- {cid}：{questions.get(cid, '')}")
        if failure.get("evidence"):
            lines.append(f"  你上一轮引用的证据：{failure['evidence']}")
        lines.append(f"  问题：{failure['message']}")
    failed_block = "\n".join(lines)

    user_prompt = f"""## 只重答下面这几条
你上一轮的下列检查项没能通过正文检索：

{failed_block}

## 要求
1. `evidence` 必须是正文里**连续存在**的一段原文（≤60 字）。
2. 需要引用多处时（例如 C6 判"重复"），用「；」分隔多条独立片段，
   **不要**用「……」把两处不相邻的句子拼成一条。
3. 如果这条本来应该判 true，直接改判 true 并把 evidence 留空。
4. 只输出 JSON，不要解释：{{"checks": [{{"check_id": "...", "passed": false, "evidence": "..."}}]}}

## 本章正文全文（{count_words(chapter_text)} 字，完整无截断）
{chapter_text}
"""

    try:
        response = await model_gateway.chat_completion(
            node="reviewer",
            task_name="清单审查证据补正 (Reviewer v3.0)",
            messages=[
                {"role": "system", "content": REVIEWER_V3_SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            session=session,
            user_id=user_id,
            prompt_template="chapter_review_v3_evidence_reask",
            prompt_version="v3.0",
            temperature=0.2,
            max_tokens=4096,
            response_format={"type": "json_object"},
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("Reviewer v3 证据补正调用失败，按原结果判定: %s", exc)
        return checks

    raw = response.parsed_json if response is not None else None
    if isinstance(raw, list) and raw:
        raw = raw[0]
    if not isinstance(raw, dict):
        return checks

    patched: dict[str, CheckItem] = {}
    for item in raw.get("checks") or []:
        if not isinstance(item, dict) or not item.get("check_id"):
            continue
        payload = dict(item)
        # 模型可能把多处证据写成数组；拼成 `；` 分隔的字符串，校验器会逐段检索。
        if isinstance(payload.get("evidence"), list):
            payload["evidence"] = "；".join(str(x) for x in payload["evidence"] if x)
        try:
            patched[str(payload["check_id"])] = CheckItem.model_validate(payload)
        except Exception:  # noqa: BLE001
            continue
    if not patched:
        return checks
    logger.info("Reviewer v3 证据补正：重答 %s 条（%s）", len(patched), "、".join(patched))
    return [patched.get(c.check_id, c) for c in checks]


async def run_reviewer_v3(
    session: AsyncSession,
    *,
    chapter_text: str,
    blueprint: ChapterBlueprint | dict[str, Any] | None = None,
    contract: StoryContractV2 | dict[str, Any] | None = None,
    pressure: dict[str, Any] | None = None,
    pov_mode: str = "third_limited",
    user_id: str | None = None,
) -> ChapterReviewOutputV3:
    """二值清单审查（Reviewer v3.0）。

    `verdict` 由代码算，不由模型说。模型只回答 9 个是/否并引用原文。

    证据在正文里检索不到时，先**只补问出错的那几条**（`_reask_evidence`），补问
    仍不成立才整份重来；整份重来的次数由 `_MAX_SEMANTIC_ATTEMPTS` 控制，且与
    网关内部的截断重试分开计数——这一条直接消灭评分漂移，又不会把一份有效审查
    因为一条证据写歪就整章重跑。
    """
    bp_dict = (
        blueprint.model_dump() if isinstance(blueprint, ChapterBlueprint) else (blueprint or {})
    )
    c_dict = (
        contract.model_dump() if isinstance(contract, StoryContractV2) else (contract or {})
    )
    secrecy_items: list[str] = []
    for guard in c_dict.get("secrecy_guards", []) or []:
        items = guard.get("must_hide_items") if isinstance(guard, dict) else None
        if items:
            secrecy_items.extend(str(i) for i in items)
    required_material = list((pressure or {}).get("required_material") or [])

    stats = prose_metrics(chapter_text)
    hints = check_metrics_into_items(stats)
    metrics_block = (
        "## 客观指标（事实基准，不是判定依据）\n- " + "\n- ".join(hints) if hints else ""
    )
    checklist = build_checklist_prompt(
        required_material=required_material,
        secrecy_items=secrecy_items,
        metrics_block=metrics_block,
    )

    exit_hook = bp_dict.get("exit_hook", {})
    waypoints = bp_dict.get("waypoints", []) or []
    wp_list = "\n".join(
        f"- 路标{wp.get('order', i + 1)}: {wp.get('objective', '')}"
        for i, wp in enumerate(waypoints)
    )

    if pov_mode == "first_person":
        pov_check = "第一人称（“我”）：严格以主角第一人称展开，出现上帝视角即 C8 失败。"
    elif pov_mode == "third_multiple":
        pov_check = "第三人称多视角：视角切换须有清晰场景边界。"
    elif pov_mode == "third_omniscient":
        pov_check = "第三人称全知：允许全局视角，C8 一般应判 true。"
    else:
        pov_check = "第三人称有限视角：以主角感官为边界，写他人内心即 C8 失败。"

    user_prompt = f"""## 本章规划
- 章节目标：{bp_dict.get('chapter_goal', '')}
- 预期章末钩子：{json_dumps(exit_hook)}
- 本章必达路标：
{wp_list or "- （无）"}
- 人称视角要求：{pov_check}

{checklist}

## 本章正文全文（{count_words(chapter_text)} 字，完整无截断）
{chapter_text}
"""

    def _fail_closed(reason: str) -> ChapterReviewOutputV3:
        """模型不可用时**不能**判通过。

        旧版在这里返回 `overall_pass=True` + 全 8 分，于是"LLM 挂了"被静默变成
        "本章合格"。正确做法是判 REJECT 并把原因写进证据位，让作者看到真实情况。
        """
        logger.error("Reviewer v3 无法完成审查，按 REJECT 处理：%s", reason)
        checks = [
            CheckItem(
                check_id=item["check_id"],
                question=item["question"],
                passed=False,
                evidence=f"（审查未完成：{reason[:40]}）",
                fix="模型服务不可用，请重试本章质检",
            )
            for item in CHECKLIST
        ]
        return ChapterReviewOutputV3(
            verdict="REJECT",
            checks=checks,
            rewrite_brief={"must_add": [], "must_cut": [], "must_change": []},
            route="blueprint",
        )

    semantic_attempts = 0
    evidence_reasks = 0
    while semantic_attempts < _MAX_SEMANTIC_ATTEMPTS:
        semantic_attempts += 1
        try:
            response: GatewayResponse | None = await model_gateway.chat_completion(
                node="reviewer",
                task_name="全章二值清单审查 (Reviewer v3.0)",
                messages=[
                    {"role": "system", "content": REVIEWER_V3_SYSTEM_PROMPT},
                    {"role": "user", "content": user_prompt},
                ],
                session=session,
                user_id=user_id,
                prompt_template="chapter_review_v3",
                prompt_version="v3.0",
                temperature=0.2,
                max_tokens=8192,
                response_format={"type": "json_object"},
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Reviewer v3 调用失败（第 %s 次语义尝试）: %s", semantic_attempts, exc)
            return _fail_closed(str(exc))

        if response is None or not response.parsed_json:
            if response is not None and response.provider == "fake":
                return _fail_closed("provider=fake，没有真实审查结果")
            logger.warning("Reviewer v3 第 %s 次尝试没有可解析的 JSON，重试", semantic_attempts)
            continue

        raw = response.parsed_json
        if isinstance(raw, list) and raw:
            raw = raw[0]
        if not isinstance(raw, dict):
            continue

        checks = []
        for item in raw.get("checks") or []:
            if not isinstance(item, dict) or not item.get("check_id"):
                continue
            payload = dict(item)
            if isinstance(payload.get("evidence"), list):
                payload["evidence"] = "；".join(str(x) for x in payload["evidence"] if x)
            try:
                checks.append(CheckItem.model_validate(payload))
            except Exception:  # noqa: BLE001
                continue
        if len(checks) < 4:
            logger.warning("Reviewer v3 返回的检查项不足（%s 条），重试", len(checks))
            continue

        # 缺项按 false 处理：模型漏答不等于通过
        answered = {c.check_id for c in checks}
        for item in CHECKLIST:
            if item["check_id"] not in answered:
                checks.append(
                    CheckItem(
                        check_id=item["check_id"],
                        question=item["question"],
                        passed=False,
                        evidence="（未回答）",
                        fix="审查漏答，请人工复核该条",
                    )
                )

        failures = evidence_failures(checks, chapter_text)
        if failures:
            logger.warning(
                "Reviewer v3 证据无法在正文中检索到：%s",
                [f["message"] for f in failures][:3],
            )
            # 先补问出错的那几条，别把整份审查丢掉重来。
            if evidence_reasks < _MAX_EVIDENCE_REASKS:
                evidence_reasks += 1
                checks = await _reask_evidence(
                    session=session,
                    user_id=user_id,
                    chapter_text=chapter_text,
                    checks=checks,
                    failures=failures,
                )
                failures = evidence_failures(checks, chapter_text)
            if failures:
                # 作废前把已经得到的结论记下来：这 9 条里有价值的不能只活在内存里。
                logger.warning(
                    "Reviewer v3 本轮结论（作废）：%s",
                    "；".join(
                        f"{c.check_id}={'true' if c.passed else 'false'}" for c in checks
                    ),
                )
                if semantic_attempts >= _MAX_SEMANTIC_ATTEMPTS:
                    return _fail_closed(
                        "证据不可验证：" + "；".join(f["message"] for f in failures[:2])
                    )
                continue

        failed = {c.check_id for c in checks if not c.passed}
        verdict = decide(failed)
        scores = None
        if isinstance(raw.get("scores"), dict):
            try:
                scores = ReviewerScoresV2.model_validate(raw["scores"])
            except Exception:  # noqa: BLE001
                scores = None
        brief = raw.get("rewrite_brief") if isinstance(raw.get("rewrite_brief"), dict) else {}
        return ChapterReviewOutputV3(
            verdict=verdict,
            checks=checks,
            rewrite_brief={
                "must_add": [str(x) for x in (brief.get("must_add") or [])],
                "must_cut": [str(x) for x in (brief.get("must_cut") or [])],
                "must_change": [str(x) for x in (brief.get("must_change") or [])],
            },
            scores=scores,
            route=route(failed),
        )

    return _fail_closed("连续两次没有拿到可验证的检查结果")

async def run_chapter_editor(
    session: AsyncSession,
    *,
    draft_text: str,
    review: ChapterReviewOutputV2 | ChapterReviewOutputV3,
    context_summary: str | None = None,
    style_guard: dict[str, Any] | None = None,
    char_voice_guards: list[dict[str, Any]] | None = None,
    user_id: str | None = None,
) -> str:
    """定向精修：**先补 must_add，再改 must_change，最后才删 must_cut**。

    旧版 7 条指令全是"删除/合并/压缩"，于是模型把 3 个空转回合拼成一章——
    这正是日志里"改完还是没事件"的原因。补戏和删水是两件不同的事，顺序不能反。
    """
    brief = getattr(review, "rewrite_brief", {}) or {}
    must_add = [str(x) for x in (brief.get("must_add") or [])]
    must_cut = [str(x) for x in (brief.get("must_cut") or [])]
    must_change = [str(x) for x in (brief.get("must_change") or [])]

    failed_items = [
        c for c in getattr(review, "checks", []) if not getattr(c, "passed", True)
    ]
    if failed_items:
        instructions = "\n".join(
            f"- {c.check_id}：{c.fix or c.question}" for c in failed_items
        )
        violations = "\n".join(
            f"- {c.check_id}：{(c.evidence or '')[:40]}" for c in failed_items
        )
    else:  # 兼容旧的 V2 报告
        instructions = "\n".join(
            f"- {inst}" for inst in getattr(review, "actionable_fix_instructions", [])
        )
        violations = "\n".join(
            f"- {v}" for v in getattr(review, "contract_violations", [])
        )
    cliches = ", ".join(getattr(review, "repeated_cliches_detected", []) or []) or "无"

    bg_section = ""
    if context_summary and context_summary.strip():
        bg_section = f"## 故事世界观与背景基线（严禁越界编造）\n{context_summary.strip()}\n\n"

    add_section = (
        "\n".join(f"{i + 1}. {x}" for i, x in enumerate(must_add)) or "（无需新增事件）"
    )
    change_section = "\n".join(f"- {x}" for x in must_change) or "（无）"
    cut_section = "\n".join(f"- {x}" for x in must_cut) or "（无）"

    user_prompt = f"""{bg_section}## 第一步：必须补上的事件（先做这一步）
{add_section}

## 第二步：必须改写的地方（说明→动作，情绪标签→身体反应）
{change_section}

## 第三步：最后才删（重复桥段 / 无信息对白 / 空转比喻）
{cut_section}
- 必须拔除的重复八股套话：{cliches}

## 病灶清单（供参考）
{instructions or '（无）'}
{violations}

## 待精修初稿正文
{draft_text}

请按上面三步的顺序精修，直接输出精修后的纯小说正文："""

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
            prompt_template="chapter_editor_v3",
            prompt_version="v3.0",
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
    pressure: dict[str, Any] | None = None,
    user_id: str | None = None,
) -> tuple[str, ChapterReviewOutputV3, ChapterEditorResult | None]:
    """质量闸门闭环。

    v4.0 起，**未通过就是未通过**：循环结束后返回的 review 一定是非 PASS 的，
    调用方必须据此走 `needs_human`，不许再当成功 finalize。旧版在最后一行
    无条件 `return current_text, review, editor_result`，于是"两轮不过照样定稿"。

    修稿只修 editor 级病灶：blueprint / director 级的问题，Editor 拿着正文也补不出
    一场不存在的戏——日志里 Reviewer 报"事件为 0"，Editor 只能删 7 处比喻。
    """
    current_text = chapter_text
    last_review: ChapterReviewOutputV3 | None = None
    editor_result: ChapterEditorResult | None = None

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
        review = await run_reviewer_v3(
            session,
            chapter_text=current_text,
            blueprint=blueprint,
            contract=contract,
            pressure=pressure,
            user_id=user_id,
        )
        last_review = review
        if review.verdict == "PASS":
            logger.info("全章通过质量闸门 (attempt=%d)", attempt)
            return current_text, review, editor_result

        # 病灶在上游：Editor 改不动，交给调用方按 route 回蓝图 / 回 Director
        if review.route in ("blueprint", "director"):
            logger.info(
                "质量闸门未过且病灶在 %s 层（失败项 %s），不交给 Editor 硬改",
                review.route,
                sorted(review.failed_ids),
            )
            return current_text, review, editor_result

        if attempt < max_edits:
            logger.info("质量闸门未过（文字级），触发 ChapterEditor 先补后删 (attempt=%d)", attempt)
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
                fixes_applied=[
                    c.fix or c.question for c in review.checks if not c.passed
                ],
                word_count=count_words(edited_text),
                attempt=attempt + 1,
            )
            current_text = edited_text

    # 走到这里说明没通过。返回真实结果，由调用方置 needs_human——
    # 绝不在这里"算了就这样吧"。
    assert last_review is not None
    return current_text, last_review, editor_result
