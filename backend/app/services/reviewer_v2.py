"""Reviewer & ChapterEditor: 全章质检与定向精修闭环服务。

v4.0（P0-4）把判定从"0~10 打分"换成"9 条二值清单 + 代码层判定 + 失败分层路由"：

    Reviewer v3.0   只回答是/否并引用正文证据，verdict 由 gate.decide() 算
    fail-closed     模型挂掉时判 REJECT，绝不返回 overall_pass=True
    ROUTE           蓝图级病灶回蓝图，回合级回 Director，只有纯文字问题才交给 Editor
    Editor          先补 must_add，再改，最后才删——旧版只会删，于是把空转章节改得更通顺

旧版 `run_reviewer_v2` / `ChapterReviewOutputV2` 保留，供只读端点与历史数据使用。
"""

from __future__ import annotations

import json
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

from app.core.errors import HardValidationFailed
from app.core.model_config import model_config_manager
from app.services.model_gateway import GatewayResponse, model_gateway
from app.services.quality.gate import (
    CHECKLIST,
    UNANSWERED_EVIDENCE,
    build_checklist_prompt,
    check_metrics_into_items,
    decide,
    evidence_failures,
    evidence_probes,
    length_check,
    route,
    style_check,
)
from app.services.quality.metrics import metrics as prose_metrics
from app.services.quality.edits import apply_edits, find_all, parse_edits
from app.services.common import count_words
from app.services.length import accept_band
from app.services.prompt_format import render_inline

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
2. tone_and_emotion_fit：是否精准落实了作品核心基调（如反差、冷幽默或压迫感）与情绪曲线，而非千篇一律的苦大仇深或AI腔。
3. pacing_and_anti_water：节奏是否紧凑，是否存在场景原地打转、心理描写注水、段落重复。
4. payoff_and_tension：本章节的冲突张力、爽点/反转或羁绊推进是否扎实。
5. character_voice_and_ooc：各角色台词与行为是否符合其语言指纹，有无千人一面或叫出内部代号（如C1/C2）。
6. pov_consistency：视角是否稳定在主视角人物身上，无上帝视角跳切。
7. contract_and_waypoint_check：正文是否落在本章的局势与契约里。路标是可走的岔口，作者一条都没走不算失败；但正文不能与已声明的岔口互相矛盾（例如岔口写的是「拒绝对方递来的东西」，正文却写了接受）。有无提前剧透禁区或违背时间线禁区。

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
  "contract_violations": ["string（违背时间线、剧透禁区、出现内部代号，或正文与已声明的岔口矛盾，无则 []）"],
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

#: 旧 Editor 的完整重写路径。**已经不再是默认路径**——闸门里唯一会调用它的
#: 地方，是结构审查点名了 `must_add` 缺口（一场戏压根没写出来），全文换文本
#: 无论如何也补不出来。风格问题（C11/C12/C13）一律走 Style Editor 的定点编辑。
#:
#: 为什么保留而不是删：补一场不存在的戏，确实需要重新写一遍全文；定点编辑
#: 只能改已有的句子。两条路径的差别是"缺场戏"与"某句没写好"，不是风格偏好。
EDITOR_SYSTEM_PROMPT = """你是商业网文的「补戏医生」，不是校对，也不是改写者。

## 唯一授权
只补【必须新增的事件清单】里点名的那几场戏。清单没点名的段落，原样保留。

## 怎么补
每补一个事件，必须写清四步，缺一步这场戏就是空的：
1. 谁想要什么（具体的东西：进那扇门、拿到那张纸、让那个人闭嘴）
2. 谁阻止（有对手，不是环境描写）
3. 结果（赢了一半、还是输了）
4. 付出了什么（代价必须落在人物身上：钱、伤、暴露、失信、放弃另一个目标）

## 硬约束
- 补入的事件不得与既有事件重复：同一件事在全章只能发生一次。
- 不得引入 bible 之外的道具、地点、人物、设定。
- 不得解释核心机制的原理，只写它的表现。
- 不许用心理独白、环境铺陈、排比、比喻凑字数。
- 原有的每一拍都必须仍然在正文里。只许加，不许趁机删。
- 只输出正文。"""


REVIEWER_SYSTEM_PROMPT_LEGACY = REVIEWER_SYSTEM_PROMPT


def _hook_requirement_of(bp_dict: dict[str, Any]) -> str:
    """章末钩子的**性质标准**（旧快照回退到写死的 hook_target）。

    waypoints 删除后，旧版那句"预期章末钩子：<某一句具体画面>"不该再出现在
    质检提示词里——它会把审稿人引向"正文有没有照着那句话演"，而不是"断得够不够狠"。
    """
    guardrails = bp_dict.get("commercial_guardrails") or {}
    if isinstance(guardrails, dict) and guardrails.get("hook_requirement"):
        return str(guardrails["hook_requirement"])
    hook = bp_dict.get("exit_hook") or {}
    return str(hook.get("hook_target") or "") if isinstance(hook, dict) else ""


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

    affordances = bp_dict.get("scene_affordances", []) or []
    aff_list = [
        f"- 要素：{a.get('label', '')}（{a.get('detail', '')}）"
        for a in affordances
        if isinstance(a, dict)
    ]
    exit_hook = _hook_requirement_of(bp_dict)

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
- 预期章末钩子：{render_inline(exit_hook)}
- 本章可以撞上的岔口（作者可能一条都没走；没走到不算失败，只作为「这段戏有没有落在局势里」的参照）：
{chr(10).join(aff_list)}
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
            # 真实模型失败不拿假评分顶替：网关重试耗尽后由调用方走显式重试 /
            # `model_degraded`。fallback 只留给 fake provider 测试替身。
            fallback_fn=(
                _fallback_review
                if model_config_manager.get_config().provider == "fake"
                else None
            ),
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
        logger.warning("Reviewer v2 审阅失败: %s", exc)
        if model_config_manager.get_config().provider != "fake":
            raise HardValidationFailed(
                f"Reviewer v2 审阅失败：{exc}，请重试"
            ) from exc

    # fake provider 的确定性审查报告（真实 provider 已在上面抛错）。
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
            reasoning_effort_cap="low",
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
    length_plan: dict[str, Any] | None = None,
    user_id: str | None = None,
) -> ChapterReviewOutputV3:
    """二值清单审查（Reviewer v3.0）。

    `verdict` 由代码算，不由模型说。模型只回答 9 个是/否并引用原文。

    `length_plan`（`length.beat_plan()` 的产物）给定时，会在模型答完后由代码补
    一条 `C10_length`。它**不参与证据校验**——证据是"实际 1200 字 / 区间
    2000–2500"，这句话不在正文里，交给 `evidence_failures` 会判成编造。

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

    exit_hook = _hook_requirement_of(bp_dict)
    affordances = bp_dict.get("scene_affordances", []) or []
    wp_list = "\n".join(
        f"- 要素：{a.get('label', '')}（{a.get('detail', '')}）"
        for a in affordances
        if isinstance(a, dict)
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
- 预期章末钩子：{render_inline(exit_hook)}
- 本章可以撞上的岔口（不是必答题；作者可能一条都没走，没走到不算失败）：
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
                # 封顶到 low：日志显示 medium 2/2 把 32768 预算烧在思考里并截断，
                # low 2/2 正常返回（1747 thinking tokens / 62s）。只封顶不强制，
                # 配置里更低的档位（minimal）仍会生效。
                reasoning_effort_cap="low",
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
                        evidence=UNANSWERED_EVIDENCE,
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

        # 字数：代码数，不问模型。放在证据校验**之后**——它的 evidence 是
        # "实际 N 字 / 目标 M 字"，不是正文片段，进了校验就会被判成编造。
        #
        # 判定口径是"目标 ±10%"，不是平台区间：作者要 2500 字，2707 字就是合格的
        # 2500 字。见 `length.accept_band()`。
        if length_plan and int(length_plan.get("target_words") or 0) > 0:
            checks.append(
                CheckItem(
                    **length_check(
                        count_words(chapter_text),
                        target_words=int(length_plan.get("target_words") or 0),
                        accept_min=int(length_plan.get("accept_min") or 0),
                        accept_max=int(length_plan.get("accept_max") or 0),
                    )
                )
            )
        # 风格指标：**代码算，不问模型**。和字数同理——比喻密度与对白占比是数
        # 出来的，交给模型回答就会得到第二个"字数护栏"：一个可数的指标配一个
        # 不可数的裁判，且答案随温度漂移。阈值来自项目契约（作者已确认），
        # 没配就是没配，不拿平台默认值偷偷拦稿。
        try:
            style_item = style_check(
                chapter_text,
                chapter_type=bp_dict.get("chapter_type") or "mixed",
                contract=c_dict,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("风格指标计算失败，跳过 C11：%s", exc)
        else:
            checks.append(CheckItem(**style_item))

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

def build_editor_context_summary(
    blueprint: ChapterBlueprint | dict[str, Any] | None,
    bible: dict[str, Any] | None,
) -> str:
    """给 ChapterEditor 的三行背景：主角 / 世界 / 本章目标。

    只给这三行，不给整份 Bible：编辑器要改的是正文，喂进全量设定只会让它
    把设定复述进正文。抽成函数是因为「终审自动闭环」与「一键精修」两条路径
    必须喂同一份背景，否则同一次精修在两条入口下会改出两种结果。
    """
    bp_dict = (
        blueprint.model_dump()
        if isinstance(blueprint, ChapterBlueprint)
        else (blueprint or {})
    )
    b_chars = (bible or {}).get("characters", []) if isinstance(bible, dict) else []
    mc_names = [
        c.get("name")
        for c in b_chars
        if isinstance(c, dict)
        and (c.get("role_tier") == "protagonist" or c.get("role") == "protagonist")
    ]
    mc_str = mc_names[0] if mc_names else "主角"
    world_desc = (
        (bible or {}).get("world", {}).get("world_name", "")
        if isinstance(bible, dict)
        else ""
    )
    return (
        f"- 主角：{mc_str}\n"
        f"- 世界观与发生环境：{world_desc or '当前故事环境'}，"
        f"{bp_dict.get('entry_premise', '')}\n"
        f"- 本章目标：{bp_dict.get('chapter_goal', '')}"
    )


def _editor_repair_sections(
    review: ChapterReviewOutputV2 | ChapterReviewOutputV3,
) -> tuple[str, str, str, str, str]:
    """把评审报告拆成 Editor 要的几段：病灶指令、证据、补/改/删三张清单。

    「一键精修」和闸门闭环共用同一份拆法，否则同一次精修在两条入口下会改出
    两种结果。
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

    add_section = (
        "\n".join(f"{i + 1}. {x}" for i, x in enumerate(must_add)) or "（无需新增事件）"
    )
    change_section = "\n".join(f"- {x}" for x in must_change) or "（无）"
    cut_section = "\n".join(f"- {x}" for x in must_cut) or "（无）"
    return instructions, violations, add_section, change_section, cut_section


def _editor_length_section(
    draft_text: str, length_plan: dict[str, Any] | None
) -> tuple[str, bool]:
    """字数硬要求。返回 (提示段, 是否需要扩写)。

    `need_expand` 供调用方做缩水保护：需要扩写却写短了，这一稿必然还是不达标。

    区间用 `accept_min/accept_max`（目标 ±10%），不用平台区间——否则 2707 字的
    稿子会被要求"至少删 207 字"，而它其实只比目标多 8%。
    """
    words_now = count_words(draft_text)
    if not length_plan:
        return "", False
    target = int(length_plan.get("target_words") or 0)
    low = int(length_plan.get("accept_min") or 0)
    high = int(length_plan.get("accept_max") or 0)
    if low <= 0 or high <= 0:
        low, high = accept_band(target)
    if high <= 0:
        return "", False
    if words_now < low:
        return (
            "## 字数硬要求（这一条不满足，其它改得再好也不算过）\n"
            f"当前 {words_now} 字；本章目标 {target} 字，可接受 {low}–{high} 字。\n"
            f"这一稿必须补到区间内：**至少还要写约 {max(0, target - words_now)} 字**。\n"
            "扩写只能靠新的动作、对话与冲突；不许用环境描写、心理独白、排比和比喻凑字数。\n\n",
            True,
        )
    if words_now > high:
        return (
            "## 字数硬要求（这一条不满足，其它改得再好也不算过）\n"
            f"当前 {words_now} 字；本章目标 {target} 字，可接受 {low}–{high} 字。\n"
            f"这一稿必须删到区间内：至少删 {words_now - high} 字，"
            "**只删重复桥段与空转描写，不许删事件**。\n\n",
            False,
        )
    return "", False


async def run_chapter_editor(
    session: AsyncSession,
    *,
    draft_text: str,
    review: ChapterReviewOutputV2 | ChapterReviewOutputV3,
    context_summary: str | None = None,
    style_guard: dict[str, Any] | None = None,
    char_voice_guards: list[dict[str, Any]] | None = None,
    full_repair: bool = False,
    length_plan: dict[str, Any] | None = None,
    user_id: str | None = None,
) -> str:
    """定向精修：**先补 must_add，再改 must_change，最后才删 must_cut**。

    旧版 7 条指令全是"删除/合并/压缩"，于是模型把 3 个空转回合拼成一章——
    这正是日志里"改完还是没事件"的原因。补戏和删水是两件不同的事，顺序不能反。

    `full_repair=True` 是作者手动点「一键精修」时用的：此时**不看 route**，
    结构层的问题也要求在正文里补出来。闸门自动闭环不这么做（Editor 拿着正文
    补不出一场不存在的戏），但作者明确要求"全都修掉"时，值得先花一次编辑调用
    试一次——补不出来再回上游也不迟。

    `length_plan` 给定时会把"当前 N 字 / 目标 M 字"写进提示词。以前只把字数
    当客观指标给 Reviewer 参考，Editor 完全不知道目标字数，于是"补完戏"的稿子
    还是 1200 字——字数不达标从来没被真正修过。
    """
    instructions, violations, add_section, change_section, cut_section = (
        _editor_repair_sections(review)
    )
    cliches = ", ".join(getattr(review, "repeated_cliches_detected", []) or []) or "无"

    bg_section = ""
    if context_summary and context_summary.strip():
        bg_section = f"## 故事世界观与背景基线（严禁越界编造）\n{context_summary.strip()}\n\n"

    repair_section = ""
    if full_repair:
        repair_section = (
            "## 本次是「一键全文精修」\n"
            "作者要求把下面列出的问题**全部**在这一稿里解决。属于结构层的缺口"
            "（缺事件、缺钩子、核心机制没显形）也要在现有正文里补写出来："
            "插入新场景，写清「谁想要什么 → 谁阻止 → 结果 → 付出什么」；"
            "不许只改措辞，不许用心理描写和比喻凑字数。\n"
            "保留已有的人物、地点、道具和已经发生的事件，只做加法修复病灶。\n\n"
        )

    words_now = count_words(draft_text)
    length_section, need_expand = _editor_length_section(draft_text, length_plan)

    user_prompt = f"""{bg_section}{repair_section}{length_section}## 第一步：必须补上的事件（先做这一步）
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

    async def _invoke(temperature: float, suffix: str = "") -> str | None:
        try:
            response: GatewayResponse | None = await model_gateway.chat_completion(
                node="editor",
                task_name="正文定向精修 (ChapterEditor)",
                messages=[
                    {"role": "system", "content": EDITOR_SYSTEM_PROMPT},
                    {"role": "user", "content": user_prompt + suffix},
                ],
                session=session,
                user_id=user_id,
                prompt_template="chapter_editor_v3",
                prompt_version="v3.0",
                temperature=temperature,
                max_tokens=16384,
                no_think=True,
                # 精修失败就是没修成，返回 None 让调用方保留原稿：
                # 拿原稿当"精修结果"会让作者以为改过了。
                fallback_fn=(
                    (lambda: draft_text)
                    if model_config_manager.get_config().provider == "fake"
                    else None
                ),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("ChapterEditor 精修失败: %s，保留原稿", exc)
            return None
        content = (response.content or "").strip() if response else ""
        return content or None

    edited = await _invoke(0.6)
    if full_repair and (edited is None or edited == draft_text.strip()):
        # 模型把原文原样返回（或返回空）——这是"一键精修点了没反应"的主因。
        # 再试一次，明确告诉它上一版没改，并把 temperature 抬高一档。
        logger.info("ChapterEditor 全量精修未产出改动，带提示重试一次")
        edited = await _invoke(
            0.85,
            "\n\n## 补充要求\n你上一版把原文原样返回了（或返回为空）。"
            "这一稿必须真的改写：把上面每一条病灶都落到正文里，"
            "字数不足时用新的动作与冲突把篇幅写开。",
        )

    if edited is None:
        return draft_text
    # 缩水保护：结果比原稿短一半以上、且不到 1200 字，说明模型在"压缩"而不是
    # "精修"，宁可保留原稿。
    if len(edited) < 1200 and len(edited) < len(draft_text) * 0.5:
        logger.warning("ChapterEditor 精修后字数严重缩水 (%d -> %d)，保留原稿", len(draft_text), len(edited))
        return draft_text
    # 该扩写却写短了：这一稿必然还是字数不达标，留着只会让作者再点一次。
    if need_expand and count_words(edited) < words_now:
        logger.warning(
            "ChapterEditor 需要扩写却写短了 (%d -> %d)，保留原稿",
            words_now,
            count_words(edited),
        )
        return draft_text
    return edited


EDITOR_EDITS_SYSTEM_PROMPT = """你是商业网文的「补稿医生」。这一轮你**不重写整章**，只提交一组最小编辑。

## 输出格式（只输出 JSON，不要解释）
{"edits": [
  {"check_id": "C6_repeat", "op": "delete", "anchor": "像怕吵醒走廊里那些不该被吵醒的东西", "occurrence": "all_but_first", "reason": "重复比喻只保留第一次"},
  {"check_id": "C1_hook", "op": "insert_after", "anchor": "危机落幕了，但他知道，它还会再来。", "text": "（新写的一段）", "reason": "章末要有可见倒计时"}
]}

## 四个动作
- replace：把 anchor 整段换成 text
- delete：删掉 anchor
- insert_after：在 anchor 之后插入 text（anchor 本身一个字不动）
- insert_before：在 anchor 之前插入 text
- occurrence：first / last / all / all_but_first / 数字（同一句话在正文出现多次时指定第几次）

## 铁律（违反任何一条，这一轮就白做）
1. anchor 必须是正文里**逐字存在**的一段话，8~40 字，不许改写、不许省略中间的字。
   系统按 anchor 定位；找不到就丢弃这条编辑，不会退化成"整章重写"。
2. **锚点要对齐句子边界**：
   - delete / insert_after 的 anchor 必须收在句末（句号 / 问号 / 叹号 / 省略号）；
   - insert_before 的 anchor 必须从句子开头起。
   插到半句中间会把句子截断（「…显形他的手指僵了半秒。，但他…」），系统会丢弃这条编辑。
3. **没有病灶的文字一个字都不许碰。** 你改的每一处都必须对应下面某一条检查项。
   顺手润色、删氛围句、合并段落，都算越界。
4. 补事件用 insert_after，写清「谁想要什么 → 谁阻止 → 结果 → 付出什么」。
5. 不许用环境描写、心理独白、排比、比喻凑字数；不许解释机制原理。
6. 改不动的病灶就不要提交，绝不用无关改动充数。宁可少改，不可乱改。"""


def _evidence_hint(text: str, quote: str, limit: int = 3) -> str:
    """证据在正文里出现多次时，把每处的上下文列出来。

    评审给的证据常常是一句短话（「膝盖微微一软」在正文出现 3 次）。只说
    「这里有问题」，模型不知道该改哪一处，就会自己挑一句顺眼的改——这正是
    病灶外改动的来源之一。
    """
    if not quote:
        return ""
    spans = find_all(text, quote)
    if len(spans) <= 1:
        return ""
    bits: list[str] = []
    for index, (begin, end) in enumerate(spans[:limit], 1):
        context = text[max(0, begin - 12) : min(len(text), end + 12)].replace("\n", " ")
        bits.append(f"第{index}处：…{context}…")
    more = "" if len(spans) <= limit else f"（共 {len(spans)} 处）"
    return f"　证据在正文出现 {len(spans)} 次{more}：{'；'.join(bits)}"


async def run_chapter_editor_edits(
    session: AsyncSession,
    *,
    draft_text: str,
    review: ChapterReviewOutputV2 | ChapterReviewOutputV3,
    context_summary: str | None = None,
    length_plan: dict[str, Any] | None = None,
    user_id: str | None = None,
) -> tuple[str, dict[str, Any]]:
    """定点精修：模型只提交编辑清单，由代码回贴到原文。

    返回 `(新正文, 审计报告)`。**没有被编辑覆盖的文字逐字节保留**——这不是对
    模型的期望，是 `apply_edits()` 的实现方式。

    报告字段：`edits`（实际应用）、`skipped`（锚点对不上 / 重叠）、`errors`
    （解析失败）、`applied_checks`、`before_words` / `after_words`。
    """
    instructions, _violations, add_section, _change, _cut = _editor_repair_sections(review)
    failed_items = [
        c for c in getattr(review, "checks", []) if not getattr(c, "passed", True)
    ]

    bg_section = ""
    if context_summary and context_summary.strip():
        bg_section = f"## 故事世界观与背景基线（严禁越界编造）\n{context_summary.strip()}\n\n"

    length_section, _need_expand = _editor_length_section(draft_text, length_plan)

    # 超上限时，评审的 `must_add` 与「必须删到区间内」是**直接冲突**的两条指令：
    # 编辑照着补事件，稿子必然更长，随后被 `_refine_guard` 整轮丢掉，连它同时
    # 修对的去重编辑一起丢（2026-12-08 01:38 / 01:41 两次都是这么没的）。
    # 这一轮只做删减与病灶修复；新增事件等字数回到区间之后再补。
    if (
        not _need_expand
        and length_section
        and add_section
        and "无需新增事件" not in add_section
    ):
        add_section = (
            "（本轮**一条事件都不要新增**：本章已经超出字数上限，这一稿必须变短。"
            "下面这些事件先记着，等字数回到区间后再补——现在补上去，整稿会被退回，"
            "连同你这一轮修对的其它病灶一起作废：\n"
            + add_section
            + "）"
        )

    evidence_lines: list[str] = []
    for item in failed_items:
        quote = (getattr(item, "evidence", "") or "").strip()
        fix_text = getattr(item, "fix", "") or getattr(item, "question", "")
        probes = evidence_probes(quote) if quote else []
        if len(probes) > 1:
            # 评审常把两处原文用「；」拼成一条证据。照着拼出来的字符串找锚点必然
            # 找不到，所以这里拆开、逐段给上下文，并明说"分别提交"。
            body = "".join(
                f"\n　· 「{probe}」{_evidence_hint(draft_text, probe)}" for probe in probes
            )
            evidence_lines.append(
                f"- {item.check_id}：{fix_text}\n　评审给了 {len(probes)} 段证据"
                f"（是 {len(probes)} 处不同的地方，分别提交编辑，**不要拼成一个 anchor**）：{body}"
            )
        else:
            one = probes[0] if probes else quote
            evidence_lines.append(
                f"- {item.check_id}：{fix_text}"
                f"\n　证据原文：{one[:60] or '（评审未给）'}{_evidence_hint(draft_text, one)}"
            )
    evidence_block = "\n".join(evidence_lines) or "（无）"

    user_prompt = f"""{bg_section}## 本次是「一键定点精修」
作者要求把下面列出的问题全部解决，但你**不许重写整章**：只提交一组最小编辑，
系统按锚点定位后替换 / 删除 / 插入。锚点之外的文字会被逐字保留，所以你多改
一句，那一句就会真的被改坏。

## 病灶清单（每条都要落到编辑里，没有对应病灶的字一个都不许碰）
{evidence_block}

## 必须补上的事件（用 insert_after 插到合适位置，不要改写成新的章末）
{add_section}

{length_section}## 待精修正文
{draft_text}

请只输出 JSON 编辑清单："""

    async def _invoke(temperature: float, suffix: str = "") -> Any | None:
        try:
            response: GatewayResponse | None = await model_gateway.chat_completion(
                node="editor",
                task_name="正文定点精修 (ChapterEditor · edits)",
                messages=[
                    {"role": "system", "content": EDITOR_EDITS_SYSTEM_PROMPT},
                    {"role": "user", "content": user_prompt + suffix},
                ],
                session=session,
                user_id=user_id,
                prompt_template="chapter_editor_edits_v1",
                prompt_version="v1.0",
                temperature=temperature,
                no_think=True,
                response_format={"type": "json_object"},
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("ChapterEditor(edits) 调用失败: %s", exc)
            return None
        if response is None:
            return None
        if response.parsed_json is not None:
            return response.parsed_json
        content = (response.content or "").strip()
        if not content:
            return None
        try:
            return json.loads(_strip_json_fence(content))
        except Exception:  # noqa: BLE001
            return content  # 交给 parse_edits 报"不是编辑清单"

    payload = await _invoke(0.4)
    edits, errors = parse_edits(payload)
    if not edits:
        logger.info("ChapterEditor(edits) 没有给出可用编辑，带提示重试一次：%s", errors[:2])
        payload = await _invoke(
            0.7,
            "\n\n【重试】上一版没有给出合法的 JSON 编辑清单。"
            "请严格按 {\"edits\": [...]} 输出，每条必须有 op / anchor；"
            "anchor 必须是正文里逐字存在的一句话（delete 要整句）。",
        )
        edits, errors = parse_edits(payload)

    result = apply_edits(draft_text, edits)
    report = {
        "mode": "edits",
        "edits": result.applied,
        # 原始编辑清单（纯 dict）：`_refine_guard` 拦下时，调用方要能摘掉
        # 「把字数推向错误方向」的那几条重新贴一次，而不是把整轮丢掉。
        "parsed": [edit.to_dict() for edit in edits],
        "skipped": result.skipped,
        "errors": errors,
        "applied_checks": result.applied_checks,
        "before_words": count_words(draft_text),
        "after_words": count_words(result.text),
    }
    if not result.applied:
        logger.info("ChapterEditor(edits) 应用后无改动：skipped=%d", len(result.skipped))
    return result.text, report


def _strip_json_fence(content: str) -> str:
    """去掉 ```json 包裹。弱模型经常带围栏，直接 json.loads 会失败。"""
    body = content.strip()
    if not body.startswith("```"):
        return body
    body = body.split("\n", 1)[-1]
    if body.rstrip().endswith("```"):
        body = body.rstrip()[:-3]
    return body.strip()


async def _apply_style_pass(
    session: AsyncSession,
    *,
    current_text: str,
    review: ChapterReviewOutputV3,
    contract: StoryContractV2 | dict[str, Any] | None,
    bible: dict[str, Any] | None,
    beats: list[dict[str, Any]] | None,
    chapter_type: str,
    user_id: str | None,
    kernel: dict[str, Any] | None = None,
) -> tuple[str, ChapterReviewOutputV3]:
    """结构闸门过了之后，再跑一遍风格审计与精修，把结论并回 review。

    为什么是"合并"而不是"替换"：结构那 9 条的结论仍然成立——精修不许改事件。
    作者需要看到的是"结构过了昔日，风格卡在哪一项"，而不是一份忽然只剩两行的报告。

    延迟导入：`style_editor` 里也用到本模块的 review 类型，模块级互相 import
    会在加载期成环。
    """
    from app.services.style_editor import run_style_pass

    style_result = await run_style_pass(
        session,
        chapter_text=current_text,
        contract=contract,
        bible=bible,
        kernel=kernel,
        beats=beats,
        structure_passed=review.verdict == "PASS",
        chapter_type=chapter_type,
        user_id=user_id,
    )

    style_checks = [
        CheckItem(
            check_id=cid,
            question=str(payload.get("question") or ""),
            passed=bool(payload.get("passed")),
            evidence=str(payload.get("evidence") or ""),
            fix=str(payload.get("fix") or ""),
        )
        for cid, payload in style_result.checks.items()
    ]

    checks = list(review.checks) + style_checks
    failed = {c.check_id for c in checks if not c.passed}
    return style_result.text, ChapterReviewOutputV3(
        verdict=decide(failed),
        checks=checks,
        rewrite_brief=review.rewrite_brief,
        scores=review.scores,
        route=route(failed),
    )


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
    length_plan: dict[str, Any] | None = None,
    user_id: str | None = None,
    style_pass: bool = False,
    chapter_type: str = "mixed",
    beats: list[dict[str, Any]] | None = None,
    kernel: dict[str, Any] | None = None,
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

    # 背景三行与「一键精修」共用同一个构造器，两条入口喂同一份背景。
    context_summary = build_editor_context_summary(blueprint, bible)

    for attempt in range(max_edits + 1):
        review = await run_reviewer_v3(
            session,
            chapter_text=current_text,
            blueprint=blueprint,
            contract=contract,
            pressure=pressure,
            length_plan=length_plan,
            user_id=user_id,
        )
        last_review = review
        if review.verdict == "PASS":
            logger.info("全章通过质量闸门 (attempt=%d)", attempt)
            if style_pass and attempt == 0:
                current_text, review = await _apply_style_pass(
                    session,
                    current_text=current_text,
                    review=review,
                    contract=contract,
                    bible=bible,
                    kernel=kernel,
                    beats=beats,
                    chapter_type=chapter_type,
                    user_id=user_id,
                )
                if review.verdict != "PASS":
                    last_review = review
                    continue
            return current_text, review, editor_result

        # 病灶在上游：Editor 改不动，交给调用方按 route 回蓝图 / 回 Director。
        # 唯一例外是 C11_style / C12_ai_smell——它们点名的是正文里的具体句子，
        # 不需要改事件就能修。但**不能**因此把整章打到 Style Editor：
        # 前者是"比喻太多/对白太少"，后者是"某句像 AI"，两者都不改变剧情，
        # 所以照旧回上游（Director 重排 beat 配额是最省力也最根本的修法）。
        #
        # C5_voice 走的是 `bible` 路由，但它的证据同样是一句正文（"他说这句的
        # 语气不对"）——能靠改这一句解决，就不该把整章退回上游重写设定。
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
                length_plan=length_plan,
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
