"""权威归属与冲突裁决。

方案第十八部分把「谁是唯一权威」写成 20 条不可违反原则。这些原则不能只存在
于文档里：一旦两个对象对同一件事给出不同答案，代码必须知道该信谁、该把谁标
成过期、以及什么时候必须停下来交作者裁决。

本模块只做三件事：
1. 给出对象类型到权威等级的映射（`AUTHORITY`）。
2. 给出冲突矩阵（`resolve_conflict`），按「冲突类型」而不是「全局优先级」判断。
3. 给出严重度的单调规则（`monotonic_severity`）：模型可以降级，不能升级。
"""

from __future__ import annotations

from typing import Any, Final

#: 对象类型。与 `dependency_edges.object_type` / `unknown_items.source_object_type` 共用。
STORY_KERNEL: Final = "story_kernel"
STORY_BIBLE: Final = "story_bible"
GENESIS: Final = "genesis"
CANON_EVENT: Final = "canon_event"
STORY_PLANNING: Final = "story_planning"
STORY_CONTRACT: Final = "story_contract"
CHAPTER_SPEC: Final = "chapter_spec"
CHAPTER: Final = "chapter"
DELTA_DRAFT: Final = "delta_draft"
WORLD_STATE: Final = "world_state"
NARRATIVE_STATE: Final = "narrative_state"
FORESHADOW: Final = "foreshadow"
UNKNOWN_ITEM: Final = "unknown_item"
VALIDATION: Final = "validation"

#: 每个数据域只有一个权威。值是「回答这个问题的那张表/那份文档」。
#: 注意：Canon 的**事实**权威是 Delta 日志，Canon Event 只是它的语义索引；
#: 方案原文写「Canon Events 是唯一权威」，但按事件重建不了字段状态，
#: 所以这里把事实与语义分成两行，投影只吃 Delta。
AUTHORITY: Final[dict[str, str]] = {
    "story_identity": "projects.kernel",
    "world_definition": "story_bibles.document",
    "initial_state": "projects.genesis",
    "committed_facts": "state_deltas + delta_items",
    "committed_semantics": "canon_events",
    "future_intent": "plan_versions + project_snapshots(planning)",
    "constraints": "world_bibles.rules + world_bibles.contract",
    "current_world_state": "state_snapshots（可重建投影，不是事实源）",
    "narrative_signals": "narrative_state_entries（派生，永不阻断）",
    "foreshadow_lifecycle": "foreshadows + foreshadow_events",
    "pending_questions": "unknown_items（派生索引）",
    "dependency_tracking": "dependency_edges（派生索引）",
    "interaction": "director_sessions + director_turns（不写权威事实）",
}

#: 违反权威归属时禁止的动作。用于审计与报错文案。
FORBIDDEN: Final[dict[str, str]] = {
    "story_identity": "不得在 Kernel 中存卷章结构",
    "world_definition": "不得把实时状态写入 Bible",
    "initial_state": "不得随剧情推进直接修改 Genesis",
    "committed_facts": "不得静默覆盖或删除已提交 Delta",
    "committed_semantics": "不得用事件反推状态",
    "future_intent": "不得把未来事件当作已发生事实",
    "constraints": "不得复制完整上游设定",
    "current_world_state": "不得把投影当第二事实源",
    "narrative_signals": "不得用叙事信号阻断提交",
    "foreshadow_lifecycle": "不得代替 Planning 的未来承诺",
    "pending_questions": "不得自动把 unknown 变成 confirmed",
    "dependency_tracking": "不得直接修改业务对象",
    "interaction": "不得由 Director 直接写入权威事实",
}

#: 严重度从高到低。只允许沿这个方向下降。
SEVERITY_ORDER: Final = {"blocking": 3, "warning": 2, "advisory": 1}
SEVERITY_BY_RANK: Final = {rank: name for name, rank in SEVERITY_ORDER.items()}

#: 冲突矩阵：`(冲突类型) -> 处理方式`。对应方案 §14.2。
#: 刻意不做「全局优先级排序」：人物错误认知不是事实错误，读者信息差不是剧情 bug。
CONFLICT_MATRIX: Final[dict[str, str]] = {
    "canon_vs_bible_hard": "blocking_author_decision",
    "canon_internal_incompatible": "blocking_unless_branch_or_retcon",
    "canon_vs_planning": "planning_stale",
    "bible_change_vs_history": "compatibility_review",
    "contract_vs_upstream": "contract_compile_failed",
    "narrative_signal_vs_fact": "fix_signal",
    "character_belief_vs_truth": "not_an_error",
    "reader_knowledge_vs_truth": "not_an_error",
}


def authority_for(domain: str) -> str:
    """返回某个数据域的权威载体；未知域直接报错，避免静默按「谁最后写」处理。"""
    try:
        return AUTHORITY[domain]
    except KeyError as exc:  # pragma: no cover - 编程错误
        raise KeyError(f"未登记的数据域：{domain}") from exc


def resolve_conflict(conflict_type: str) -> dict[str, Any]:
    """按冲突类型给出处理动作，而不是给一个全局优先级。

    返回 `{action, blocking, authoritative}`：
    - `blocking=True` 只表示「必须由作者裁决后才能提交」；
    - 语义类冲突（人物认知、读者认知）永远不是错误。
    """
    action = CONFLICT_MATRIX.get(conflict_type)
    if action is None:
        return {
            "action": "author_review",
            "blocking": True,
            "authoritative": "undecided",
            "conflict_type": conflict_type,
        }
    return {
        "action": action,
        "blocking": action.startswith("blocking") or action in {
            "contract_compile_failed",
            "compatibility_review",
        },
        "authoritative": _authoritative_for(action),
        "conflict_type": conflict_type,
    }


def _authoritative_for(action: str) -> str:
    if action in {"planning_stale", "contract_compile_failed"}:
        return "upstream"
    if action in {"fix_signal", "not_an_error"}:
        return "fact"
    if action.startswith("blocking"):
        return "author"
    return "upstream"


def monotonic_severity(proposed: str | None, ceiling: str = "warning") -> str:
    """把模型给的严重度收进合法区间，且**只降不升**。

    模型没有权限把任何一条问题升级为 blocking：blocking 必须由代码根据确定
    性违规计算（见 `validation.py`）。这里再兜一层，防止某条 Prompt 漏改。
    """
    rank = SEVERITY_ORDER.get(str(proposed or "").lower(), SEVERITY_ORDER["advisory"])
    cap = SEVERITY_ORDER[ceiling]
    return SEVERITY_BY_RANK[min(rank, cap)]


def is_blocking_authority(domain: str) -> bool:
    """只有事实现场才允许阻断：投影、信号、索引都不许。"""
    return domain in {"committed_facts", "committed_semantics", "constraints", "initial_state"}
