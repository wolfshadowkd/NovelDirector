"""Style Auditor：只诊断，不改稿。

为什么不复用现有的打分 Reviewer：这个项目已经花了两版把 0~10 分的评分漂移
消掉（同一份稿 6->7，正文一个字没变）。风格问题如果用"风格 7 分"表达，就等于
把那个缺陷请回来。所以这里输出的是**可定位的问题清单**：每条问题必须带一段
正文里逐字存在的引文，程序会去正文里检索；检索不到的问题直接作废（不是降级、
不是保留，是删掉）。

为什么不交给现有的 Structural Reviewer 一起答：它已经要回答 9 个是/否，再加
6 类风格问题，小模型会把它们混成一句"整体尚可"。而且结构问题与风格问题的手术台
不同——结构不过要回蓝图，风格不过只需删几句话。

为什么"没有问题"必须是允许的出口：如果提示词里只写"找出问题"，模型一定会找到 3
个。`clean` 是一条明确的、优先的选项，下面还有两条硬约束兜着：不得因为个人偏好
要求修改；不得为了完成审查而强行生成问题。
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.style_quality import StyleAuditReport
from app.services.model_gateway import GatewayResponse, model_gateway
from app.services.quality.baseline import WRITING_QUALITY_BASELINE
from app.services.quality.edits import find_all
from app.services.quality.gate import build_style_checklist_prompt
from app.services.style_context import (
    STYLE_AUDITOR_PROMPT_VERSION,
    build_style_context,
    render_context_block,
)

logger = logging.getLogger("noveldirector.style_auditor")

STYLE_AUDITOR_SYSTEM_PROMPT = """你是商业网络小说的风格审校编辑。

## 你的职责
识别正文里**实际存在**的风格问题，并且为每一条问题给出可定位的原文证据。
你不修改正文，不写建议版本，不评判剧情好不好。

## 检查维度（只能使用这六种 issue_type）
- emotion_redundancy：动作、心理描写、气氛比喻在表达同一个情绪。已经"演"出来的情绪又被"说"了一遍。
- rhetorical_overuse：修辞堆叠。连续多个比喻本体与喻体同类，或比喻只服务于文采而不服务于人物/场景/冲突。
- dialogue_mechanical：对白机械化。人物像在读说明书、像在汇报设定、像在总结情绪；不同人物说话方式无法区分。
- over_explanation：过度解释。读者已经从前面的事实里看懂的东西，旁白又解释一遍。
- structural_repetition：相邻段落句式、节奏、收尾结构高度雷同（如连续段落都以“他知道……”结尾）。
- padding：为凑字数产生的无效扩写。删掉之后信息、情节、情绪一样也不少。

## 硬约束
1. 只报告能从原文**明确指认**的问题。每条必须给出 start_quote，且它是正文里
   **逐字存在**的片段（8~40 字）。程序会去正文里检索，检索不到这条作废。
2. 不要用孤例凑数；要报告的是成规律的问题。
3. 不得因为个人审美偏好要求修改。
4. 不得提出改变剧情、人物行为、事实、时间顺序、视角的修改建议。
5. 不得为了完成审校而强行生成问题。正文没有实质问题就返回 clean。
6. 比喻或重复如果具有明确的叙事目的（呼应、人物自我辨认、刻意重复），不算问题。
7. 只输出合法 JSON，不要解释。

## 输出格式
{"status": "clean | issues_found | blocked",
 "issues": [
   {"issue_id": "style_001",
    "issue_type": "emotion_redundancy",
    "severity": "critical | major | minor",
    "location": {"paragraph_index": 0, "start_quote": "正文原文", "end_quote": ""},
    "evidence": ["为什么这条算问题（一句话）"],
    "diagnosis": "问题是什么",
    "recommended_action": "怎么改（只写删除/压缩/替换方向，不要给成品句子）"}
 ],
 "summary": {"critical_count": 0, "major_count": 1, "minor_count": 0}}

## severity 标准
- critical：读者会因此出戏或看不懂。整段在自我解释、人物说话像 AI 客服。
- major：明显影响可读性，但删掉/压缩后能修好。这是最常见的。
- minor：局部口味差异，不值得让作者为它跑一轮精修。**大量标 minor 会让这一环变成噪音**。

`blocked` 只在输入不完整（没有正文、正文少于 200 字）时使用。blocked 不等于通过，
它会阻塞提交流程，请不要为了偷懒用它。"""


def _paragraph_index(text: str, quote: str) -> int:
    """把引文映射到段落下标。模型给的下标常常差一，以引文为准重算。"""
    position = text.find(quote)
    if position < 0:
        return 0
    return text[:position].count("\n\n")


def _verify_issues(report: StyleAuditReport, chapter_text: str) -> StyleAuditReport:
    """逐字校验引文；校验不过的问题整个丢掉。

    为什么是丢掉而不是"降级为 minor"：一条被编造出来的证据说明模型在凭想象
    写，基于它的诊断与建议同样不可信。宁可这一轮少看见一个问题，也不要让
    Style Editor 拿着一段不存在的话去删一段真实的话。

    顺带把重叠的引文去重：同一句话被三个维度各报一次，Editor 会改三遍。
    """
    if report.status == "blocked":
        return report

    taken: list[tuple[int, int]] = []
    kept = []
    for issue in report.issues:
        quote = (issue.location.start_quote or "").strip()
        spans = find_all(chapter_text, quote) if quote else []
        if not spans:
            logger.warning(
                "丢弃风格问题 %s：引文在正文中不存在 %r", issue.issue_id, quote[:40]
            )
            continue
        start, end = spans[0]
        if any(start < taken_end and taken_start < end for taken_start, taken_end in taken):
            logger.info("跳过与已保留问题重叠的风格问题 %s", issue.issue_id)
            continue
        issue.location.paragraph_index = _paragraph_index(chapter_text, quote)
        kept.append(issue)
        if issue.severity in ("critical", "major"):
            taken.append((start, end))

    return StyleAuditReport(status="issues_found" if kept else "clean", issues=kept)


async def run_style_auditor(
    session: AsyncSession,
    *,
    chapter_text: str,
    contract: Any = None,
    bible: dict[str, Any] | None = None,
    kernel: dict[str, Any] | None = None,
    beats: list[dict[str, Any]] | None = None,
    violations: list[dict[str, Any]] | None = None,
    user_id: str | None = None,
) -> StyleAuditReport:
    """审一次风格。返回的问题已经过引文校验。

    `violations` 是结构审查已判不通过且**在正文中能定位**的项（带 evidence 的），
    交给模型只是为了避免同一件事被报两遍，不要求它去发现这些项。
    """
    if not chapter_text or len(chapter_text.strip()) < 200:
        return StyleAuditReport(status="blocked", issues=[])

    style_ctx = build_style_context(
        task_type="style_auditor",
        contract=contract,
        bible=bible,
        kernel=kernel,
    )
    context_block = render_context_block(style_ctx)

    beat_block = ""
    if beats:
        lines = [
            f"- beat {b.get('beat_no', i + 1)}：{b.get('action') or b.get('text') or ''}"
            for i, b in enumerate(beats)
            if isinstance(b, dict)
        ]
        beat_block = "\n\n## 本章 Beats（判断情绪重复时用来排除有意重复）\n" + "\n".join(lines)

    violation_block = ""
    if violations:
        items = [
            f"- {v.get('check_id', '?')}：{v.get('evidence', '')}"
            for v in violations
            if isinstance(v, dict) and v.get("evidence")
        ]
        if items:
            violation_block = (
                "\n\n## 结构审查已发现的问题（不要重复报告，只补风格问题）\n"
                + "\n".join(items)
            )

    user_prompt = f"""{context_block}

## Writing Quality Baseline（摘要）
{WRITING_QUALITY_BASELINE}

## 二值清单（这两条以外的问题，用上面的 issue 格式定位）
{build_style_checklist_prompt()}
{beat_block}{violation_block}

## 待审正文
{chapter_text}

请按规定的 JSON 格式输出风格审校报告。"""

    try:
        response: GatewayResponse | None = await model_gateway.chat_completion(
            node="reviewer",
            task_name="风格审校 (Style Auditor v1.0)",
            messages=[
                {"role": "system", "content": STYLE_AUDITOR_SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            session=session,
            user_id=user_id,
            prompt_template="style_auditor_v1",
            prompt_version=STYLE_AUDITOR_PROMPT_VERSION,
            temperature=0.2,
            max_tokens=8192,
            response_format={"type": "json_object"},
            # 和 Reviewer v3 同一条日志证据：medium 会把预算烧在思考里并截断
            reasoning_effort_cap="low",
        )
    except Exception as exc:  # noqa: BLE001
        # 审校挂了不能当"没问题"：返回 blocked，由调用方决定是否放行。
        logger.warning("Style Auditor 调用失败: %s", exc)
        return StyleAuditReport(status="blocked", issues=[])

    raw = response.parsed_json if response is not None else None
    if isinstance(raw, list) and raw:
        raw = raw[0]
    if not isinstance(raw, dict):
        logger.warning("Style Auditor 未返回可解析 JSON，按 blocked 处理")
        return StyleAuditReport(status="blocked", issues=[])

    try:
        report = StyleAuditReport.model_validate(raw)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Style Auditor 输出不符合 Schema，按 blocked 处理: %s", exc)
        return StyleAuditReport(status="blocked", issues=[])

    return _verify_issues(report, chapter_text)


__all__ = ["STYLE_AUDITOR_PROMPT_VERSION", "STYLE_AUDITOR_SYSTEM_PROMPT", "run_style_auditor"]
