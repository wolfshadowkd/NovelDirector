"""Style Editor：只按审计报告修病灶，不重写整章，也不只许删。

三个约束同时成立，缺一个就会跑偏：

    只处理报告里的问题     否则它就是第二个 Reviewer，会顺手把好句子改坏
    删除优先于改写         否则它会把"重复"换成"另一种重复"
    允许有效扩写           否则它会退化成只会砍字的机器：409 到了
                           narrator 那一层，"把戏写开"才是正解；但
                           "这一段三个人物只说了两句功能台词"这种亏欠，
                           在原文里补一行动作与反应，是删除做不到的

所以第三点有边界：**扩写只能落在报告指出的、字数不足或表达扁平的病灶处**，
不得引入新事件、新人物、新事实、新的因果。新增的字如果是"又描写了一遍
同样的紧张"，就不算扩写，算注水，程序会把它判回来。

怎么判回来：改动前后的长度差 + 报告给出的推荐方向。若报告全部推荐
删除/压缩，而结果显著变长，按 `whole_text` 的原文替换处理（即拒绝这次
"顺势写飞"）。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.style_quality import (
    RejectedIssue,
    StyleAuditReport,
    StyleEditResult,
    StyleEditorView,
)
from app.services.common import count_words
from app.services.model_gateway import GatewayResponse, model_gateway
from app.services.quality.baseline import WRITING_QUALITY_BASELINE
from app.services.quality.edits import find_all, off_target_changes
from app.services.quality.gate import style_check
from app.services.style_auditor import run_style_auditor
from app.services.style_context import (
    STYLE_EDITOR_PROMPT_VERSION,
    build_style_context,
    render_context_block,
)

logger = logging.getLogger("noveldirector.style_editor")

#: 允许的上浮比例（相对原文）。超过它，且报告没有点名"扩写"类病灶，判写飞。
_GROWTH_ALLOWANCE = 0.12

STYLE_EDITOR_SYSTEM_PROMPT = """你是商业网络小说的风格编辑。

## 你的职责
根据 Style Audit Report，对正文做**针对性**精修。报告没有指出的地方，你没有授权去改。

## 编辑原则
1. 只处理审查报告中确认的问题。报告里没有的问题，一律不动。
2. 优先删除，其次压缩，再次调整语序与用词，最后才做局部重写。
3. 不得为了体现修改效果而改写没有问题的内容。
4. 必须保留原文中有效的描写、对白、人物声音和独特表达。
5. 不得改变剧情事实、人物行为、事件因果、时间顺序与视角。
6. 不得创造原文不存在的新事件、新人物、新设定、新道具。
7. 不要机械地用动作替换心理描写。
8. 不要机械地用停顿、眼神、语气词替换原有对白。
9. 不要把一种重复换成一个固定模板（这是另一种 AI 腔）。
10. 如果某项诊断不成立，保留原文，把它写进 rejected_issues 并说明理由。
11. 原文已经符合质量要求，就原样返回。

## 关于扩写（仅在报告明确要求时使用）
- 只有当某条诊断指出"这一处缺少必要的人物反应 / 交流 / 具体细节，导致表达扁平
  或逻辑断裂"，才允许在这些位置补少量文字。
- 补的内容必须是**当场能看到的东西**：一个动作、一句对白、一个具体物件细节。
  不得补心理独白、不得补解释、不得补环境铺陈。
- 补的内容不得改变任何已确认事实，不得引入新人物或新事件。
- 每条扩写都要在 change_summary 里标 `addition` 并写明它对应哪条诊断。

## 输出
只输出合法 JSON，不要 Markdown 围栏，不要解释。
{"status": "revised" | "unchanged" | "blocked",
 "revised_text": "完整精修后的正文（status=revised 时必填，不得只返回片段）",
 "processed_issue_ids": ["style_001"],
 "rejected_issues": [{"issue_id": "style_002", "reason": "该表达具有明确的人物塑造价值"}],
 "change_summary": [{"change_type": "deletion | compression | rewrite | addition | none",
                     "description": "删除重复的情绪解释",
                     "related_issue_ids": ["style_001"]}],
 "integrity_check": {"plot_changed": false, "canon_changed": false,
                     "timeline_changed": false, "character_state_changed": false,
                     "beat_coverage_changed": false, "text_truncated": false}}"""


def _allow_growth(report: StyleAuditReport) -> bool:
    """报告中是否有"需要补内容"的诊断。

    这里用宽度而不是精确关键字：模型写"表达扁平""缺少反应""信息密度低"
    都算要扩；写"重复""冗余""堆叠""解释过度"都不算。
    """
    growth_markers = ("扁平", "缺", "单薄", "密度低", "重复解释", "同义")
    flatten_markers = ("冗余", "重复", "堆叠", "过度", "机械", "注水")
    for issue in report.blocking_issues():
        action = f"{issue.diagnosis}{issue.recommended_action}"
        if any(m in action for m in growth_markers) and not any(
            m in action for m in flatten_markers
        ):
            return True
    return False


async def run_style_editor(
    session: AsyncSession,
    *,
    chapter_text: str,
    audit: StyleAuditReport,
    contract: Any = None,
    bible: dict[str, Any] | None = None,
    kernel: dict[str, Any] | None = None,
    beats: list[dict[str, Any]] | None = None,
    canon_constraints: list[str] | None = None,
    user_id: str | None = None,
) -> StyleEditResult:
    """按审计报告精修一次。**只调用一次**，不循环。"""
    if audit.status != "issues_found" or not audit.blocking_issues():
        return StyleEditResult(status="unchanged", revised_text=chapter_text)

    style_ctx = build_style_context(
        task_type="style_editor",
        contract=contract,
        bible=bible,
        kernel=kernel,
    )
    context_block = render_context_block(style_ctx)

    issue_lines = "\n".join(
        f"- {i.issue_id} [{i.severity}/{i.issue_type}] 原文：{i.location.start_quote}\n"
        f"  诊断：{i.diagnosis}\n"
        f"  建议方向：{i.recommended_action}"
        for i in audit.blocking_issues()
    )
    beat_block = ""
    if beats:
        beat_block = "\n## 原 Beats（**不改**，用来核对事件一个都不能少）\n" + "\n".join(
            f"- {b.get('beat_no', i + 1)}：{b.get('action') or b.get('text') or ''}"
            for i, b in enumerate(beats or [])
            if isinstance(b, dict)
        )
    canon_block = ""
    if canon_constraints:
        canon_block = "\n## Canon 约束（**不得改**）\n" + "\n".join(
            f"- {c}" for c in canon_constraints if str(c).strip()
        )

    growth_note = (
        "报告里有病灶要求**补充反应或交流**：只在这些位置补当场看得见的动作/对白/细节，"
        "其余位置仍然以删除和压缩为主。"
        if _allow_growth(audit)
        else "报告全部是冗余类病灶：**只能删和压缩**，不许新增任何情节、动作或对白。"
    )

    user_prompt = f"""## Writing Quality Baseline
{WRITING_QUALITY_BASELINE}

## 当前风格上下文
{context_block or '（无项目级风格配置）'}
{canon_block}{beat_block}

## Style Audit Report（只修这些）
{issue_lines}

## 编辑要求
1. 按 issue_id 逐条处理，只改报告指出的位置及其直接上下文。
2. 优先删除和压缩，其次调整语序与用词，必要时局部重写。
3. {growth_note}
4. 保留原文有效的剧情、描写、人物表达与视角。
5. 不得改变任何已确认事实、事件结果与人物状态。
6. 处理完后返回**完整正文**，不得只返回修改片段。
7. minor 问题不要求处理；你处理了也不必报。
8. 如果某条诊断在原文里不成立，保留原文并写进 rejected_issues。

## 原文
{chapter_text}
"""

    try:
        response: GatewayResponse | None = await model_gateway.chat_completion(
            node="editor",
            task_name="风格精修 (Style Editor v1.0)",
            messages=[
                {"role": "system", "content": STYLE_EDITOR_SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            session=session,
            user_id=user_id,
            prompt_template="style_editor_v1",
            prompt_version=STYLE_EDITOR_PROMPT_VERSION,
            temperature=0.5,
            # 全文重写必然接近原文字数：预算按原文现算，不写死 8192——日志里
            # 那次 editor 截断就是"重写整章却只给 8192"。
            max_tokens=max(8192, min(32768, int(count_words(chapter_text) * 3.2))),
            response_format={"type": "json_object"},
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("Style Editor 调用失败，保留原文: %s", exc)
        return StyleEditResult(status="blocked", revised_text="")

    raw = response.parsed_json if response is not None else None
    if isinstance(raw, list) and raw:
        raw = raw[0]
    if not isinstance(raw, dict):
        logger.warning("Style Editor 未返回可解析 JSON，保留原文")
        return StyleEditResult(status="blocked", revised_text="")

    try:
        result = StyleEditResult.model_validate(raw)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Style Editor 输出不符合 Schema，保留原文: %s", exc)
        return StyleEditResult(status="blocked", revised_text="")

    if result.status != "revised":
        return result

    revised = (result.revised_text or "").strip()
    original_words = count_words(chapter_text)
    revised_words = count_words(revised)

    # 1. 丢稿：只有两种信号可信——模型自己承认截断（text_truncated），
    #    或者结果被砍到原文 40% 以下（这不像"删注水"，像"只写了一部分"）。
    #    没有 beats 可核对时（独立精修入口），只能信自报的截断标记。
    lost_draft = result.integrity_check.text_truncated or (
        revised_words < original_words * 0.4
    )
    if lost_draft:
        logger.warning(
            "Style Editor 结果疑似截断（%s -> %s 字），保留原文", original_words, revised_words
        )
        # 不能标成 blocked：status=blocked 会被调用方当成"没过闸"处理，
        # 而这里其实是"精修没做成、原文安全"。改为 unchanged，并留一条记录。
        return StyleEditResult(
            status="unchanged",
            revised_text="",
            rejected_issues=[
                RejectedIssue(
                    issue_id="__truncated__",
                    reason=f"精修结果疑似截断（{revised_words}/{original_words} 字），已保留原文",
                )
            ],
        )

    # 2. 顺势写飞：报告只要求删，结果却增长超过允许比例。
    allowed_growth = _allow_growth(audit)
    if not allowed_growth and revised_words > original_words * (1 + _GROWTH_ALLOWANCE):
        logger.warning(
            "Style Editor 结果比原文增长 %.0f%%（报告只要求删除/压缩），保留原文",
            (revised_words / max(1, original_words) - 1) * 100,
        )
        return StyleEditResult(status="blocked", revised_text="")

    # 报告要求补戏 != 可以加新事件。此时上浮只允许落在表达层：把平句拆开、
    # 补一个当场看得见的动作或细节。超过 35% 说明它开始写额外的剧情了。
    if allowed_growth and revised_words > original_words * 1.35:
        logger.warning(
            "Style Editor 在要求补写的情况下增长 %.0f%%，超出表达层扩写上限，保留原文",
            (revised_words / max(1, original_words) - 1) * 100,
        )
        return StyleEditResult(status="blocked", revised_text="")

    # 3. 越界：改了报告病灶以外的句子。
    evidence = [i.location.start_quote for i in audit.blocking_issues()]
    off = off_target_changes(chapter_text, revised, evidence)
    if off:
        logger.warning("Style Editor 改动了病灶之外的 %d 句，例如：%s", len(off), off[:2])

    return result


@dataclass
class StylePassResult:
    """风格精修一轮的全部产出，交还调用方决定怎么过闸。

        text               最终正文（精修后，或退回的原文）
        audit              Auditor 第一轮报告，是"要不要动笔"的唯一授权来源
        edit               Editor 结果（没动笔时为 None）
        checks             {check_id: CheckItem 形状}，复检产出，只含未通过的项
        version_snapshot   §十二 要求的报告 / 编辑结果 / 复检结果
    """

    text: str
    audit: StyleAuditReport
    edit: StyleEditResult | None
    checks: dict[str, dict[str, Any]] = field(default_factory=dict)
    version_snapshot: dict[str, Any] = field(default_factory=dict)


def _integrity_flags(edit: StyleEditResult, beats: list[dict[str, Any]] | None) -> list[str]:
    """把完整性自检里为 false 的项翻成人话。

    模型自报的 integrity_check 是**提示**，不是结论：它很容易在删掉一整段后
    仍然填 text_truncated=false。所以这里补一层确定性的核对——每个 beat 的
    动作开头（前 12 字）至少要能在正文里找到，找不到就说明这一拍被删掉了。
    这一层只用于"是否退回原文"，不用于判断写法好坏。
    """
    check = edit.integrity_check
    flags: list[str] = []
    if check.plot_changed:
        flags.append("剧情事实被改动")
    if check.canon_changed:
        flags.append("Canon 设定被改动")
    if check.timeline_changed:
        flags.append("时间顺序被改动")
    if check.character_state_changed:
        flags.append("人物状态被改动")
    if check.beat_coverage_changed:
        flags.append("Beat 覆盖被改动")
    if check.text_truncated:
        flags.append("正文被截断")

    if not beats or not edit.revised_text:
        return flags
    for index, beat in enumerate(beats, start=1):
        if not isinstance(beat, dict):
            continue
        action = str(beat.get("action") or beat.get("text") or "").strip()
        if len(action) < 12:
            continue
        if not find_all(edit.revised_text, action[:12]):
            flags.append(
                f"beat {beat.get('beat_no', index)} 的关键动作在精修后找不到了（{action[:12]}…）"
            )
            break
    return flags


async def run_style_pass(
    session: AsyncSession,
    *,
    chapter_text: str,
    contract: Any = None,
    bible: dict[str, Any] | None = None,
    kernel: dict[str, Any] | None = None,
    beats: list[dict[str, Any]] | None = None,
    violations: list[dict[str, Any]] | None = None,
    max_editor_rounds: int = 1,
    structure_passed: bool = False,
    chapter_type: str = "mixed",
    user_id: str | None = None,
) -> StylePassResult:
    """Auditor -> 分流 -> Editor -> Final 复检。

    三条设计约定：

    1. Editor 最多跑 `max_editor_rounds` 次，默认 1。方案 §11.1。多跑一次，报告
       还是同一份，模型只会越来越接近"每句话都改一点"。
    2. 精修后的复检**只跑两样**：`style_quality`（风格有没有修好）与
       `text_integrity`（修的时候有没有把别的东西弄坏），外加一条代码算的
       `style_metrics`。不重跑 9 条结构审查——结构在进这一环之前已经有了结论，
       重跑等于同一章审两遍，成本翻倍而结论几乎不变。
    3. 任何一步出问题都退回原文。作者能看到的最坏情况是"精修没生效"，
       绝不是"精修把稿子弄坏了"。
    """
    audit = await run_style_auditor(
        session,
        chapter_text=chapter_text,
        contract=contract,
        bible=bible,
        kernel=kernel,
        beats=beats,
        violations=violations,
        user_id=user_id,
    )
    result = StylePassResult(text=chapter_text, audit=audit, edit=None)
    result.version_snapshot = {
        "style_audit_report": audit.model_dump(mode="json"),
        "style_editor_output": None,
        "final_review_result": None,
    }

    if audit.status == "blocked":
        # Auditor 跑不动 != 正文有问题。记下来，但不据此拦稿。
        logger.warning("Style Auditor blocked：跳过风格精修，保留原文")
        return result

    if not structure_passed:
        logger.info("结构审查未通过，跳过 Style Editor（病灶不在文字层）")
        return result

    if audit.status == "clean" or not audit.blocking_issues():
        return result

    edit = await run_style_editor(
        session,
        chapter_text=chapter_text,
        audit=audit,
        contract=contract,
        bible=bible,
        kernel=kernel,
        beats=beats,
        user_id=user_id,
    )
    result.edit = edit
    result.version_snapshot["style_editor_output"] = edit.model_dump(mode="json")
    if edit.status != "revised":
        return result

    # 两层完整性核对：程序在正文里找 beat 关键动作（_integrity_flags），
    # 以及模型自己填的 integrity_check。任何一层说不成立，就退回原文。
    broken = _integrity_flags(edit, beats)
    announced = [
        name
        for name, flag in (
            ("plot_changed", edit.integrity_check.plot_changed),
            ("canon_changed", edit.integrity_check.canon_changed),
            ("timeline_changed", edit.integrity_check.timeline_changed),
            ("character_state_changed", edit.integrity_check.character_state_changed),
            ("beat_coverage_changed", edit.integrity_check.beat_coverage_changed),
            ("text_truncated", edit.integrity_check.text_truncated),
        )
        if flag
    ]
    if announced:
        # 模型自己承认改了剧情/Canon/时间线/人物状态/Beat 覆盖：自报即拒，
        # 不必等程序去找。程序那层只用来兜住"改了但没承认"。
        broken = broken + [f"模型自检报告 {name}" for name in announced]

    if broken:
        logger.warning("Style Editor 产物完整性不通过（%s），退回原文", "；".join(broken))
        result.version_snapshot["final_review_result"] = {
            "style_quality": "unverified",
            "text_integrity": "failed",
            "reasons": broken,
        }
        result.checks["style_quality"] = {
            "check_id": "style_quality",
            "question": "精修之后，正文的风格与完整性是否都成立？",
            "passed": False,
            "evidence": (
                "精修产物破坏了完整性：" + "；".join(broken)
                + f"（审计报告共 {len(audit.blocking_issues())} 项阻断问题）"
            ),
            "fix": "完整性优先于风格：只改报告指出的原文片段，不许删事件、不许改人物状态。",
        }
        return result

    new_text = edit.revised_text.strip()
    if new_text == chapter_text:
        return result

    final_audit = await run_style_auditor(
        session,
        chapter_text=new_text,
        contract=contract,
        bible=bible,
        kernel=kernel,
        beats=beats,
        violations=violations,
        user_id=user_id,
    )
    result.text = new_text
    result.version_snapshot["final_review_result"] = {
        "style_quality": "passed" if final_audit.status == "clean" else final_audit.status,
        "text_integrity": "passed",
        "remaining_issues": [i.model_dump(mode="json") for i in final_audit.blocking_issues()],
    }

    if final_audit.status == "blocked":
        result.checks["style_quality"] = {
            "check_id": "style_quality",
            "question": "精修之后，正文的风格问题是否已经消除？",
            "passed": False,
            "evidence": "风格复检未能完成（模型不可用），无法确认精修是否有效。",
            "fix": "重试复检；若持续失败，人工复核这一轮精修的改动。",
        }
    elif final_audit.status == "issues_found":
        counts = final_audit.summary
        top = "；".join(
            f"{i.issue_id} {i.diagnosis or i.issue_type}".strip()
            for i in final_audit.blocking_issues()[:3]
        )
        result.checks["style_quality"] = {
            "check_id": "style_quality",
            "question": "精修之后，正文的风格问题是否已经消除？",
            "passed": False,
            "evidence": f"精修后仍有 critical {counts.critical_count} 项 / major {counts.major_count} 项：{top}",
            "fix": (
                "残留问题说明病灶在主事件而不是文字：交给 Director 修对应 beat，"
                "不要在正文上反复改第二遍。"
            ),
        }

    metric = style_check(new_text, chapter_type=chapter_type, contract=contract)
    if not metric.get("passed"):
        result.checks["style_metrics"] = metric

    return result


async def propose_style_edit(
    session: AsyncSession,
    *,
    chapter_text: str,
    contract: Any = None,
    bible: dict[str, Any] | None = None,
    kernel: dict[str, Any] | None = None,
    beats: list[dict[str, Any]] | None = None,
    chapter_type: str = "mixed",
    user_id: str | None = None,
) -> StyleEditorView:
    """独立编辑器入口：审计 → 精修 → 完整性核对，**不落库**。

    与 `run_style_pass` 的区别在于谁做决定：`run_style_pass` 是闸门里的一步，
    改坏了就退回原文、结论由闸门说了算；这里是作者点「AI 精修」后的**建议稿**，
    返回给前端放进编辑框，作者看一眼、改一改，再自己点保存走事实对账落新版本。

    所以这里没有 `structure_passed` 这个开关——独立入口没有结构结论可用，
    只能信「报告点名的引文在正文里找得到」（`StyleIssue` 的定位靠程序逐字检索），
    以及精修产物的完整性核对。
    """
    audit = await run_style_auditor(
        session,
        chapter_text=chapter_text,
        contract=contract,
        bible=bible,
        kernel=kernel,
        beats=beats,
        user_id=user_id,
    )
    view = StyleEditorView(
        audit=audit,
        version_snapshot={"style_audit_report": audit.model_dump(mode="json")},
    )
    if audit.status == "blocked":
        view.blocked_reason = "风格审计没能跑完（模型不可用），这一轮没有可参考的问题单。"
        return view
    if audit.status == "clean" or not audit.blocking_issues():
        view.blocked_reason = "风格审计没有发现需要处理的病灶，正文保持原样。"
        return view

    edit = await run_style_editor(
        session,
        chapter_text=chapter_text,
        audit=audit,
        contract=contract,
        bible=bible,
        kernel=kernel,
        beats=beats,
        user_id=user_id,
    )
    view.edit = edit

    # 程序侧先核对一遍：编辑器说"改好了"，但把某一拍删掉了，这样的建议稿
    # 摆到作者面前只会误导——他点了保存还会被事实对账拦回来。
    broken = _integrity_flags(edit, beats)
    broken += [
        f"模型自检报告 {name}"
        for name, flag in (
            ("plot_changed", edit.integrity_check.plot_changed),
            ("canon_changed", edit.integrity_check.canon_changed),
            ("timeline_changed", edit.integrity_check.timeline_changed),
            ("character_state_changed", edit.integrity_check.character_state_changed),
            ("beat_coverage_changed", edit.integrity_check.beat_coverage_changed),
            ("text_truncated", edit.integrity_check.text_truncated),
        )
        if flag
    ]
    if edit.status != "revised":
        view.blocked_reason = "编辑器这一轮没有给出可用改稿，正文保持原样。"
    elif broken:
        view.blocked_reason = "建议稿破坏了完整性，已丢弃：" + "；".join(broken)
    elif edit.revised_text.strip() == chapter_text:
        view.blocked_reason = "编辑器没有改动任何内容，正文保持原样。"

    view.version_snapshot["style_editor_output"] = edit.model_dump(mode="json")
    return view


__all__ = [
    "STYLE_EDITOR_SYSTEM_PROMPT",
    "StylePassResult",
    "propose_style_edit",
    "run_style_editor",
    "run_style_pass",
]
