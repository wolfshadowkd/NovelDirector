"""存盘时序：正文一旦写完，必须**先落库**，再去预生成下一轮选项。

## 这次为什么补这个测试

`execute_turn_select_and_render` 原来把顺序写反了：

    推进回合 → 生成下一轮选项（await 模型） → 落断点

模型在「生成选项」这一步超时 / 返回坏 JSON / 被终止时，异常会在这个 await 处
抛出，而 `_persist_checkpoint` 还在后面——于是**刚写完的那一回合正文连同回合
推进一起丢失**。作者刷新后从上一回合重演，一回合的模型钱和时间白花。

这个测试锁的是**顺序**，不是结果：即使选项生成失败，断点里也必须已经有
「这一回合已完成」和它的正文。

（这里刻意不依赖 `test_execution_v3.py` 的模块内 fixture——那些跨文件拿不到，
把状态引擎整个打桩反而让测试只验证调用顺序，正好是我们要锁的东西。）
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.schemas.arc_blueprint import (
    ChapterBlueprint,
    ExitHookSpec,
    GravityPull,
    SceneAffordance,
)
from app.schemas.execution_v3 import SceneBeat
from app.services.chapter_execution import (
    _EXECUTION_STATE_CACHE,
    _IN_FLIGHT_OPTION_GENERATIONS,
    execute_turn_select_and_render,
)
from app.services.director_v3 import _fallback_director_options


@pytest.fixture
def blueprint() -> ChapterBlueprint:
    return ChapterBlueprint(
        chapter_no=1,
        working_title="第一章 静默站台",
        chapter_goal="在坍塌站台里付出代价换取逃生窗口",
        entry_premise="t=0，静默已经发生，两人在废弃站台前行。",
        active_conflict_and_pressure="站台结构持续坍塌，逃生窗口不断收窄。",
        target_word_count=2500,
        estimated_turns=3,
        involved_character_ids=["char_mc"],
        scene_affordances=[
SceneAffordance(affordance_id="wp_1_1", label="站台顶棚砸落，林澈抓住护栏避开落石"),
SceneAffordance(affordance_id="wp_1_2", label="林澈为救同伴丢下背包，肩头被钢筋划开"),
],
        gravity_pull=GravityPull(advance_thread_ids=["thread_01"]),
        director_freedom_space="落石的具体形态与逃生路线的选择",
        exit_hook=ExitHookSpec(hook_type="cliffhanger", hook_target="应急灯只剩 40 分钟"),
        chapter_type="action",
    )


@pytest.fixture
def seeded_context(blueprint):
    project_id = "test_p_checkpoint"
    chapter_id = "test_c_checkpoint"
    cache_key = f"{project_id}:{chapter_id}"

    options = _fallback_director_options(blueprint, current_turn=1)
    _EXECUTION_STATE_CACHE[cache_key] = {
        "project_id": project_id,
        "chapter_id": chapter_id,
        "chapter_no": 1,
        "working_title": blueprint.working_title,
        "blueprint": blueprint,
        # 状态引擎整体打桩：本测试只关心「什么时候落库」，不关心状态怎么推。
        "runtime_state": MagicMock(),
        "contract": {},
        "bible": {},
        "architecture": {},
        "current_turn": 1,
        "estimated_turns": 3,
        "target_word_count": 2500,
        "current_chars": 0,
        "pending_waypoints": [w.model_dump(mode="json") for w in blueprint.scene_affordances],
        "completed_waypoints": [],
        "freedom_space": blueprint.director_freedom_space,
        "exit_hook": blueprint.exit_hook.model_dump(mode="json"),
        "current_options": [o.model_dump(mode="json") for o in options],
        "turn_history": [],
        "full_prose": "",
        "status": "in_progress",
        "state_version": 0,
    }
    _IN_FLIGHT_OPTION_GENERATIONS.clear()
    yield project_id, chapter_id, cache_key, options[0].option_id
    _EXECUTION_STATE_CACHE.pop(cache_key, None)
    _IN_FLIGHT_OPTION_GENERATIONS.clear()


def _patched_engine(render_prose: str):
    """把渲染、结算与状态引擎都换成桩，只留存盘时序这条真实路径。

    强制关掉摘要先行：这些用例锁的是「正文写完先落断点」的时序，
    走旧的逐回合渲染路径。摘要先行由 tests/test_scene_summary_first.py 覆盖。

    选后结算（`resolve_turn_v3`）也必须打桩：它是一次模型调用，而且要吃
    真实的 RuntimeState——这里的状态引擎整体是 MagicMock，喂进去只会一路
    递归取值。本测试不关心它推演出什么，只关心什么时候落库。
    """
    from app.schemas.execution_v3 import DraftDeltasV3, TurnResolutionV3

    render_res = SimpleNamespace(
        prose=render_prose, word_count=len(render_prose), timeline_event_summary=""
    )
    resolution = TurnResolutionV3(
        outcome="partial_success",
        scene_beats=[
            SceneBeat(beat_no=1, action="林澈扑到闸门前", weight=2),
            SceneBeat(beat_no=2, action="他把手伸进缝隙去够插销", weight=2),
        ],
        draft_deltas=DraftDeltasV3(timeline_event_summary="林澈够到了插销"),
    )
    return (
        patch("app.services.chapter_execution.settings.chapter_summary_first", False),
        patch(
            "app.services.chapter_execution.render_turn_scene_v3",
            AsyncMock(return_value=render_res),
        ),
        patch("app.services.chapter_execution._chapter_pressure_for", AsyncMock(return_value=None)),
        patch(
            "app.services.chapter_execution.apply_state_deltas_v3",
            side_effect=lambda state, *a, **kw: state,
        ),
        patch("app.services.chapter_execution.resolve_turn_v3", AsyncMock(return_value=resolution)),
    )


@pytest.mark.asyncio
async def test_turn_is_persisted_before_next_options_are_generated(seeded_context, blueprint):
    project_id, chapter_id, _cache_key, option_id = seeded_context
    snapshots: list[dict] = []

    async def fake_persist(session, pid, cid, ctx):
        snapshots.append(
            {
                "completed_turn": ctx.get("_last_completed_turn"),
                "full_prose": ctx.get("full_prose"),
                "current_turn": ctx.get("current_turn"),
                "current_options": list(ctx.get("current_options") or []),
            }
        )

    async def boom(*args, **kwargs):
        raise RuntimeError("下一轮选项生成失败：模型超时")

    mode_patch, render_patch, pressure_patch, deltas_patch, resolve_patch = _patched_engine(
        "林澈扑到闸门前，铁屑落进领口，他把手伸进缝隙去够插销。"
    )

    with (
        mode_patch,
        render_patch,
        pressure_patch,
        deltas_patch,
        resolve_patch,
        patch("app.services.chapter_execution._persist_checkpoint", fake_persist),
        patch("app.services.chapter_execution.generate_director_turn_options", boom),
        pytest.raises(RuntimeError, match="模型超时"),
    ):
        await execute_turn_select_and_render(
            session=AsyncMock(),
            project_id=project_id,
            chapter_id=chapter_id,
            option_id=option_id,
        )

    # 关键断言：选项生成炸了，但断点已经写过一次，内容是「第 1 回合已完成」
    assert snapshots, "正文写完后必须先落一次断点，否则选项生成失败会丢稿"
    first = snapshots[0]
    assert first["completed_turn"] == 1
    assert first["current_turn"] == 2
    assert first["full_prose"], "断点里必须带上刚写好的正文"
    assert "铁屑" in first["full_prose"]


@pytest.mark.asyncio
async def test_options_are_persisted_after_they_are_generated(seeded_context, blueprint):
    """正常路径：选项生成成功后要再落一次，恢复时不必重新生成。"""
    project_id, chapter_id, _cache_key, option_id = seeded_context
    snapshots: list[dict] = []

    async def fake_persist(session, pid, cid, ctx):
        snapshots.append({"current_options": list(ctx.get("current_options") or [])})

    async def fake_options(*args, **kwargs):
        return _fallback_director_options(blueprint, current_turn=2)

    async def stop_after_persist(*args, **kwargs):
        raise RuntimeError("stop-after-persist")

    mode_patch, render_patch, pressure_patch, deltas_patch, resolve_patch = _patched_engine(
        "林澈扑到闸门前，铁屑落进领口。"
    )

    with (
        mode_patch,
        render_patch,
        pressure_patch,
        deltas_patch,
        resolve_patch,
        patch("app.services.chapter_execution._persist_checkpoint", fake_persist),
        patch("app.services.chapter_execution.generate_director_turn_options", fake_options),
        patch(
            "app.services.chapter_execution.get_or_create_execution_context",
            stop_after_persist,
        ),
        pytest.raises(RuntimeError, match="stop-after-persist"),
    ):
        await execute_turn_select_and_render(
            session=AsyncMock(),
            project_id=project_id,
            chapter_id=chapter_id,
            option_id=option_id,
        )

    assert len(snapshots) == 2, "应当落两次断点：回合完成一次、选项生成后一次"
    assert not snapshots[0]["current_options"], "第一次落库时选项还没生成"
    assert snapshots[1]["current_options"], "第二次落库要带上新生成的选项"
