"""回合坐标的路标清单 + 渲染字数目标：两处"显示与计算对不上"的回归测试。

## 背景一：岔口清单恢复时不能被当成空

`_restore_checkpoint` 以前用真值判断恢复清单：

    if state.get("pending_waypoints"):     # [] 是假值 → 跳过恢复
        ctx["pending_waypoints"] = state["pending_waypoints"]

"全部岔口都碰过了"时断点里的 pending 正好是 `[]`，于是跳过恢复，初始化时播下的
全量清单留在原地。现在改为 `isinstance(..., list)` 判断。

（waypoints 删除后不再有"去重"这一步：沿用 old schema 的 waypoint_id 键名，但
清单直接来自局面要素，只播种一次。）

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
    ExitHookSpec,
    GravityPull,
    SceneAffordance,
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
        scene_affordances=[
            SceneAffordance(affordance_id=f"af_{i}", label=f"可碰的要素 {i}")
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
        "pending_waypoints": ce._affordance_items(bp),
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


def test_pending_affordances_come_straight_from_the_card():
    """界面读的「可撞上的岔口」直接来自局面要素，不再经过路标摊窗。"""
    ctx = _ctx(waypoints=3)
    items = ce._affordance_items(ctx["blueprint"])
    assert [i["waypoint_id"] for i in items] == ["af_1", "af_2", "af_3"]
    assert all(i["objective"] for i in items)


@pytest.mark.asyncio
async def test_checkpoint_does_not_resurrect_waypoints_from_an_old_plan(monkeypatch):
    """重排过计划之后，旧断点里的 `wp_*` 路标不能再出现在界面上。

    真实事故（2026-12-12）：第 2 章重排后蓝图只剩 `af_*` 局面要素，但断点还揣着
    上一张卡的三条 `wp_2_*` 路标。恢复时照抄断点，作者看到的仍是三条早就不存在
    的路标——而且它们被当成"局面要素"渲染，像是这一章真的还有这些靶子。
    """
    ctx = _ctx(waypoints=3)
    ctx["pending_waypoints"] = [
        {"waypoint_id": "wp_2_1", "objective": "开篇三百字内，读者要看见一只凉透的手", "order": 1},
        {"waypoint_id": "wp_2_2", "objective": "回溯在本章显形一次", "order": 2},
    ]
    ctx["completed_waypoints"] = []

    async def _fetch_one(session, sql, **kwargs):  # noqa: ANN001
        return {
            "turn_no": 1,
            "state": {
                "pending_waypoints": [
                    {"waypoint_id": "wp_2_1", "objective": "开篇三百字内，读者要看见一只凉透的手", "order": 1}
                ],
                "completed_waypoints": [],
            },
        }

    monkeypatch.setattr(ce, "fetch_one", _fetch_one)
    await ce._restore_checkpoint(None, ctx)  # type: ignore[arg-type]

    ids = [w["waypoint_id"] for w in ctx["pending_waypoints"]]
    assert ids == ["af_1", "af_2", "af_3"], "旧计划的路标必须被丢掉，换成当前蓝图的要素"
    assert all(w.get("order") is None for w in ctx["pending_waypoints"])


def test_anchor_pool_is_rederived_when_the_card_changed():
    """锚点池是 (蓝图, 场景预算) 的纯函数，池子里有蓝图没有的锚点就整池重派生。

    重排计划后，旧池子里还留着上一张卡的锚点，界面会拿旧卡的长标题标注新要素，
    导演也会照着一个已经不存在的锚点出牌。
    """
    ctx = _ctx(waypoints=3)
    ctx["anchor_pool"] = [
        {"anchor_id": "af_1", "label": "旧卡的长标题：一整段解释", "window": [1, 3], "must_hit": False, "substitutes": []},
        {"anchor_id": "af_gone", "label": "已经删掉的要素", "window": [1, 3], "must_hit": False, "substitutes": []},
    ]
    ce._resync_affordance_lists(ctx)
    ids = [a["anchor_id"] for a in ctx["anchor_pool"]]
    assert ids == ["af_1", "af_2", "af_3"], "整池按当前蓝图重派生"
    assert "旧卡的长标题" not in ctx["anchor_pool"][0]["label"]


def test_anchor_pool_is_kept_when_it_still_matches():
    """池子与蓝图一致时不动它：窗口是按当时的场景预算算的，重算会改掉它。"""
    ctx = _ctx(waypoints=3)
    ctx["anchor_pool"] = [
        {"anchor_id": "af_1", "label": "自定义标注", "window": [1, 2], "must_hit": False, "substitutes": []},
    ]
    ce._resync_affordance_lists(ctx)
    assert ctx["anchor_pool"][0]["label"] == "自定义标注"
    assert ctx["anchor_pool"][0]["window"] == [1, 2]


@pytest.mark.asyncio
async def test_checkpoint_keeps_the_affordances_already_touched(monkeypatch):
    """同一张卡上的断点要尊重：已经碰过的要素仍在"已碰"那一栏。"""
    ctx = _ctx(waypoints=3)
    ctx["pending_waypoints"] = ce._affordance_items(ctx["blueprint"])

    async def _fetch_one(session, sql, **kwargs):  # noqa: ANN001
        return {
            "turn_no": 1,
            "state": {
                "pending_waypoints": [{"waypoint_id": "af_2"}, {"waypoint_id": "af_3"}],
                "completed_waypoints": [{"waypoint_id": "af_1"}],
            },
        }

    monkeypatch.setattr(ce, "fetch_one", _fetch_one)
    await ce._restore_checkpoint(None, ctx)  # type: ignore[arg-type]

    assert [w["waypoint_id"] for w in ctx["completed_waypoints"]] == ["af_1"]
    assert [w["waypoint_id"] for w in ctx["pending_waypoints"]] == ["af_2", "af_3"]


@pytest.mark.asyncio
async def test_checkpoint_restores_an_empty_pending_list(monkeypatch):
    """全部碰过的断点：pending 是空列表，也必须当真恢复，而不是跳过。"""
    ctx = _ctx(waypoints=2)
    ctx["pending_waypoints"] = [{"waypoint_id": "stale", "objective": "过期的那份"}]
    ctx["completed_waypoints"] = []

    async def _fetch_one(session, sql, **kwargs):  # noqa: ANN001
        return {"turn_no": 2, "state": {"pending_waypoints": [], "completed_waypoints": [{"waypoint_id": "af_1"}]}}

    monkeypatch.setattr(ce, "fetch_one", _fetch_one)
    await ce._restore_checkpoint(None, ctx)  # type: ignore[arg-type]

    assert ctx["pending_waypoints"] == []
    assert ctx["completed_waypoints"] == [{"waypoint_id": "af_1"}]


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
async def test_opening_context_shows_affordances_as_pending(monkeypatch):
    """局面要素是「可以碰的东西」：刚打开章节时它们全在待碰清单里，不排顺序。"""
    ctx = _ctx(waypoints=4)
    ce._EXECUTION_STATE_CACHE.pop("p1:ch1", None)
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

    assert [w["waypoint_id"] for w in view.pending_waypoints] == ["af_1", "af_2", "af_3", "af_4"]
    assert view.completed_waypoints == []
