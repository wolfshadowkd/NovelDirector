"""风格审校与精修的数据结构（Style Auditor / Style Editor）。

与 `quality/gate.py` 的二值清单不同，这里处理的是**可定位的文本问题**：
每条问题必须带原文引文，程序会去正文里逐字检索；检索不到的问题直接作废。
这条规则来自已经踩过的坑——旧 Reviewer 会返回"AI 味较重"这种无法执行的
描述，Editor 拿到后只能把整段重写一遍。
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator

#: 六类风格问题。分类固定，不允许模型自创类型——自创类型意味着下游无法
#: 决定"这一类该删还是该留"。
StyleIssueType = Literal[
    "emotion_redundancy",     # 动作/心理/比喻重复表达同一情绪
    "rhetorical_overuse",     # 修辞堆叠、无效描写
    "dialogue_mechanical",    # 对白机械化、设定灌输
    "over_explanation",       # 已表达的信息被再次解释
    "structural_repetition",  # 相邻句式、段落结构高度重复
    "padding",                # 为凑字数产生的无效扩写
]

Severity = Literal["critical", "major", "minor"]
AuditStatus = Literal["clean", "issues_found", "blocked"]


class StyleLocation(BaseModel):
    """问题在正文中的位置。

    `paragraph_index` 由程序重新计算（模型给的下标经常差一两个），
    引文才是唯一可信的定位依据。
    """

    paragraph_index: int = 0
    start_quote: str = ""
    end_quote: str = ""


class StyleIssue(BaseModel):
    issue_id: str
    issue_type: StyleIssueType
    severity: Severity = "major"
    location: StyleLocation = Field(default_factory=StyleLocation)
    evidence: list[str] = Field(default_factory=list)
    diagnosis: str = ""
    recommended_action: str = ""

    @model_validator(mode="after")
    def _require_quote(self) -> StyleIssue:
        # 没有 start_quote 的问题无法定位，等同于"我觉得这里不好"。
        if not self.location.start_quote.strip():
            raise ValueError(f"{self.issue_id}: 缺少 start_quote，无法定位")
        return self


class StyleAuditSummary(BaseModel):
    critical_count: int = 0
    major_count: int = 0
    minor_count: int = 0


class StyleAuditReport(BaseModel):
    status: AuditStatus = "clean"
    issues: list[StyleIssue] = Field(default_factory=list)
    summary: StyleAuditSummary = Field(default_factory=StyleAuditSummary)

    @model_validator(mode="after")
    def _normalize(self) -> StyleAuditReport:
        """用问题列表反算 summary，不信模型自报的计数。"""
        counts = {"critical": 0, "major": 0, "minor": 0}
        for issue in self.issues:
            counts[issue.severity] += 1
        self.summary = StyleAuditSummary(
            critical_count=counts["critical"],
            major_count=counts["major"],
            minor_count=counts["minor"],
        )
        # 有 critical/major 却自称 clean，按 issues_found 处理。
        if self.status == "clean" and (counts["critical"] or counts["major"]):
            self.status = "issues_found"
        if self.status == "issues_found" and not self.issues:
            self.status = "clean"
        return self

    def blocking_issues(self) -> list[StyleIssue]:
        """必须处理的问题：critical + major。minor 允许保留。"""
        return [i for i in self.issues if i.severity in ("critical", "major")]

    def must_fix_ids(self) -> list[str]:
        return [i.issue_id for i in self.blocking_issues()]


class RejectedIssue(BaseModel):
    issue_id: str
    reason: str = ""


class ChangeSummaryItem(BaseModel):
    change_type: Literal["deletion", "compression", "rewrite", "addition", "none"] = "none"
    description: str = ""
    related_issue_ids: list[str] = Field(default_factory=list)


class StyleIntegrityCheck(BaseModel):
    """精修的完整性自检。

    这些字段由模型填写，但程序必须复核其中能复核的部分（`text_truncated`
    用长度对比、`beat_coverage_changed` 用 beat 关键词覆盖），模型自报
    不作为放行依据。
    """

    plot_changed: bool = False
    canon_changed: bool = False
    timeline_changed: bool = False
    character_state_changed: bool = False
    beat_coverage_changed: bool = False
    text_truncated: bool = False

    def any_broken(self) -> bool:
        return any(
            (
                self.plot_changed,
                self.canon_changed,
                self.timeline_changed,
                self.character_state_changed,
                self.beat_coverage_changed,
                self.text_truncated,
            )
        )


class StyleEditorView(BaseModel):
    """`POST /editor` 的返回体：编辑器的「问题单 → 建议全文」，不落库。

    与 `StylePassResult` 的区别：那个是闸门内部的流程结果（会自己决定退回原文），
    这个只回答「这一轮编辑器看到了什么、改成了什么」，保存与否由作者点按钮决定。
    """

    audit: StyleAuditReport
    edit: StyleEditResult | None = None
    #: 编辑器没动笔 / 被程序退回时，这里写人话原因；动笔成功时为空。
    blocked_reason: str = ""
    version_snapshot: dict = Field(default_factory=dict)


class StyleEditResult(BaseModel):
    status: Literal["revised", "unchanged", "blocked"] = "unchanged"
    revised_text: str = ""
    processed_issue_ids: list[str] = Field(default_factory=list)
    rejected_issues: list[RejectedIssue] = Field(default_factory=list)
    change_summary: list[ChangeSummaryItem] = Field(default_factory=list)
    integrity_check: StyleIntegrityCheck = Field(default_factory=StyleIntegrityCheck)

    def usable_text(self, original: str) -> str:
        """返回可继续使用的正文。

        `blocked` 或完整性自检失败时一律退回原文：宁可保留有瑕疵的稿子，
        也不能让一次"修好了但改坏了剧情"的精修进入定稿。
        """
        if self.status != "revised":
            return original
        if self.integrity_check.any_broken():
            return original
        text = (self.revised_text or "").strip()
        return text or original


__all__ = [
    "AuditStatus",
    "ChangeSummaryItem",
    "RejectedIssue",
    "Severity",
    "StyleAuditReport",
    "StyleAuditSummary",
    "StyleEditResult",
    "StyleEditorView",
    "StyleIntegrityCheck",
    "StyleIssue",
    "StyleIssueType",
    "StyleLocation",
]
