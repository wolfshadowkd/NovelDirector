"""质量校验器集合（v4.0）。

四个模块各管一层，互不替代：

    opening_gate   开局蓝图能不能进 Director（结构校验，不看模型自述）
    bible_gate     Bible 有没有把世界写空（留白 vs 空白的区别）
    metrics        正文的客观指标（比喻密度/对白占比/字数双口径）
    gate           整章质量闸门（二值清单 + 代码判定 + 失败分层路由）

设计原则：**能确定性验证的，绝不交给模型自评。** 模型只负责定位，代码负责判定。
"""

from app.services.quality.baseline import (
    BASELINE_RULE_IDS,
    BASELINE_VERSION,
    WRITING_QUALITY_BASELINE,
)
from app.services.quality.bible_gate import (
    GateReport,
    check_bible,
    check_bible_blueprint_report,
    check_bible_report,
)
from app.services.quality.gate import (
    CHECKLIST,
    HARD_CHECKS,
    ROUTE,
    build_checklist_prompt,
    decide,
    evidence_failures,
    route,
    validate_evidence,
)
from app.services.quality.metrics import (
    dialogue_ratio,
    hanzi,
    metrics,
    platform_words,
    simile_density,
)
from app.services.quality.opening_gate import check_guard_compat, check_opening_contract

__all__ = [
    "BASELINE_RULE_IDS",
    "BASELINE_VERSION",
    "CHECKLIST",
    "HARD_CHECKS",
    "ROUTE",
    "WRITING_QUALITY_BASELINE",
    "GateReport",
    "build_checklist_prompt",
    "check_bible",
    "check_bible_blueprint_report",
    "check_bible_report",
    "check_guard_compat",
    "check_opening_contract",
    "decide",
    "dialogue_ratio",
    "evidence_failures",
    "hanzi",
    "metrics",
    "platform_words",
    "route",
    "simile_density",
    "validate_evidence",
]
