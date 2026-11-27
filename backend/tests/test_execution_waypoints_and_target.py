"""回合坐标的路标清单 + 渲染字数目标：两处"显示与计算对不上"的回归测试。

## 背景一：同一个路标显示两遍

`_restore_checkpoint` 以前用真值判断恢复路标清单：

    if state.get("pending_waypoints"):     # [] 是假值 → 跳过恢复
        ctx["pending_waypoints"] = state["pending_waypoints"]

"全部路标已达成"时断点里的 pending 正好是 `[]`，于是跳过恢复，初始化时播下的
全量 pending 留在原地——界面上 4 个路标同时出现在"已达成"和"推进中"两栏，
第 3/3 回合必现。修法有两层：恢复改用 `isinstance(..., list)`；再对旧断点做一次
去重（`_dedupe_waypoints`），因为老断点里两份清单可能已经都是全量。

## 背景二：渲染提示词里的 2500 字

蓝图里的 `target_word_count` 是**规划时**写死的：旧版生成蓝图没把作者填的字数
传进去，于是恒为默认值 2500。而渲染提示词、每回合预算、进度条、字数硬校验读的
都是这一个数。作者填 2800，正文仍按 2500 渲染，字数检查也按 2500 判。
现在打开章节时按「平台区间 + 本章档位 + 建书时填的字数」重新解析并覆盖。
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from app.schemas.arc_blueprint import (
    ChapterBlueprint,
    ChapterWaypoint,
    ExitHookSpec,
    GravityPull,
)
from app.services import chapter_execution as ce


def _blueprint(target_words: int = 2400, waypoints: int = 4) -> ChapterBlueprint:
    return ChapterBlueprint(
        chapter_no=3,
        working_title="第三章 静默站台",
        chapter_goal="在坍塌站台里付出代价换取逃生窗口",
        entry_premise="t=0，静默已经发生，两人在废弃站台前行。",
        active_conflict_and_pressure="站台结构持续坍塌，逃生窗口不断收窄。",
        target_word_count=target_words,
        estimated_turns=3,
        involved_character_ids=["c1"],
        waypoints=[
            ChapterWaypoint(
                waypoint_id=f"wp_3_{i}",
                order=i,
                objective=f"第 {i} 个路标：完成第 {i} 件事",
            )
            for i in range(1, waypoints + 1)
        ],
        gravity_pull=GravityPull(advance_thread_ids=["t1"]),
        director_freedom_space="怎么走、先救谁",
        exit_hook=ExitHookSpec(hook_type="cliffhanger", hook_target="闸门开始下沉"),
    )


def _ctx(target_words: int = 2400, waypoints: int = 4) -> dict:
    bp = _blueprint(target_words=target_words, waypoints=waypoints)
    return {
        "project_id": "p1",
        "chapter_id": "ch1",
        "chapter_no": bp.chapter_no,
        "working_title": bp.working_title,
        "blueprint": bp,
        "runtime_state": None,
        "contract": {},
        "bible": {},
        "architecture": {},
        "previous_chapter_tail": "",
        "current_turn": 1,
        "estimated_turns": bp.estimated_turns,
        "target_word_count": bp.target_word_count,
        "current_chars": 0,
        "current_hanzi": 0,
        "pending_waypoints": [w.model_dump(mode="json") for w in bp.waypoints],
        "completed_waypoints": [],
        "freedom_space": bp.director_freedom_space,
        "exit_hook": bp.exit_hook.model_dump(mode="json"),
        "current_options": [],
        "turn_history": [],
        "scene_summaries": [],
        "full_prose": "",
        "status": "in_progress",
        "review_result": None,
        "gate_detail": None,
        "editor_result": None,
        "reconciliation_result": None,
        "chapter_snapshot": None,
        "is_committed": False,
        "state_version": 0,
    }


# ---------------------------------------------------------------------------
# 1. 路标去重
# ---------------------------------------------------------------------------


def test_dedupe_drops_pending_entries_that_are_already_completed():
    """"全部达成"的旧断点：pending 里那 4 个已经达成的路标必须剔除。"""
    ctx = _ctx(waypoints=4)
    all_wp = [w.model_dump(mode="json") for w in ctx["blueprint"].waypoints]
    ctx["completed_waypoints"] = [dict(w) for w in all_wp]
    ctx["pending_waypoints"] = [dict(w) for w in all_wp]

    ce._dedupe_waypoints(ctx)

    assert ctx["pending_waypoints"] == []
    assert len(ctx["completed_waypoints"]) == 4, "已完成的那份不能被改动"


def test_dedupe_keeps_genuinely_unfinished_waypoints():
    """只剔除重复项，不能把"还没做到的"一起删掉。"""
    ctx = _ctx(waypoints=4)
    all_wp = [w.model_dump(mode="json") for w in ctx["blueprint"].waypoints]
    ctx["completed_waypoints"] = [dict(all_wp[0])]
    ctx["pending_waypoints"] = [dict(w) for w in all_wp[1:]]

    ce._dedupe_waypoints(ctx)

    assert [w["waypoint_id"] for w in ctx["pending_waypoints"]] == [
        "wp_3_2",
        "wp_3_3",
        "wp_3_4",
    ]


def test_dedupe_falls_back_to_objective_when_id_is_missing():
    """老断点的路标可能没有 waypoint_id，只能按 objective 认人。"""
    ctx = _ctx(waypoints=2)
    ctx["completed_waypoints"] = [{"objective": "第 1 个路标：完成第 1 件事"}]
    ctx["pending_waypoints"] = [
        {"objective": "第 1 个路标：完成第 1 件事"},
        {"objective": "第 2 个路标：完成第 2 件事"},
    ]

    ce._dedupe_waypoints(ctx)

    assert len(ctx["pending_waypoints"]) == 1
    assert "第 2 件事" in ctx["pending_waypoints"][0]["objective"]


def test_dedupe_is_a_noop_when_one_side_is_empty():
    """一边为空说明状态本来就干净（或信息不足），不猜、不改。"""
    ctx = _ctx()
    original = [dict(w) for w in ctx["pending_waypoints"]]
    ce._dedupe_waypoints(ctx)
    assert ctx["pending_waypoints"] == original

    ctx["completed_waypoints"] = [{"waypoint_id": "wp_3_1"}]
    ctx["pending_waypoints"] = []
    ce._dedupe_waypoints(ctx)
    assert ctx["pending_waypoints"] == []


# ---------------------------------------------------------------------------
# 2. 打开章节时把字数目标对齐到作者设定的值
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_opening_context_aligns_target_words_with_author_setting(monkeypatch):
    """蓝图写的是 2400（规划时的默认值），作者建书时填 2800 → 全链路都用 2800。"""
    ctx = _ctx(target_words=2400)
    ce.ensure_chapter_strategy(ctx)
    ce._EXECUTION_STATE_CACHE["p1:ch1"] = ctx

    monkeypatch.setattr(
        ce,
        "_load_chapter_and_blueprint",
        AsyncMock(return_value=({"status": "ready_to_render"}, ctx["blueprint"])),
    )
    monkeypatch.setattr(
        ce,
        "_length_plan_for",
        AsyncMock(
            return_value={
                "preset": "standard",
                "target_words": 2800,
                "range_min": 2600,
                "range_max": 3000,
                "beat_count": 8,
                "beat_words": 350,
            }
        ),
    )

    try:
        view = await ce.get_or_create_execution_context(AsyncMock(), "p1", "ch1")
    finally:
        ce._EXECUTION_STATE_CACHE.pop("p1:ch1", None)

    assert view.target_word_count == 2800
    # 蓝图对象本身也要改：渲染提示词读的是 `ctx["blueprint"].target_word_count`
    assert ctx["blueprint"].target_word_count == 2800
    assert ctx["target_word_count"] == 2800
    # 每回合预算按新目标算，不能还按 2400 摊
    assert view.turn_budget == 2800 // view.estimated_turns


@pytest.mark.asyncio
async def test_opening_context_dedupes_legacy_duplicated_waypoints(monkeypatch):
    """旧断点把全量路标塞进了两份清单，打开章节时就要修好，不用等再存一次盘。"""
    ctx = _ctx(waypoints=4)
    all_wp = [w.model_dump(mode="json") for w in ctx["blueprint"].waypoints]
    ctx["completed_waypoints"] = [dict(w) for w in all_wp]
    ctx["pending_waypoints"] = [dict(w) for w in all_wp]
    ce.ensure_chapter_strategy(ctx)
    ce._EXECUTION_STATE_CACHE["p1:ch1"] = ctx

    monkeypatch.setattr(
        ce,
        "_load_chapter_and_blueprint",
        AsyncMock(return_value=({"status": "ready_to_render"}, ctx["blueprint"])),
    )
    monkeypatch.setattr(ce, "_length_plan_for", AsyncMock(return_value=None))

    try:
        with patch.object(ce.settings, "chapter_strategy_enabled", False):
            view = await ce.get_or_create_execution_context(AsyncMock(), "p1", "ch1")
    finally:
        ce._EXECUTION_STATE_CACHE.pop("p1:ch1", None)

    assert view.pending_waypoints == []
    assert len(view.completed_waypoints) == 4
