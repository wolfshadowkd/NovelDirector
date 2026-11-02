"""FR-DIR-14 判定语义：三种结论、分母只算判得了的、小分母要绝对条数。

这三件事都来自同一类线上误报：`thread.progress` 的取值是 `0.25` 这种数字，
字面匹配永远找不到落点，于是每一轮都被记成「偏离」，3 项里再凑一条就压到
2/3，提示变成每轮必响的噪音。

- `test_numeric_progress_is_not_counted_as_drift`：作者报的那一例的形状。
- `test_unverifiable_items_stay_out_of_the_denominator`：提示照出，但分母干净。
- `test_entity_named_in_plan_is_on_plan`：模块文档承诺的第三条落点（实体名）。
- `test_small_denominator_needs_two_off_plan_points`：2 项里 1 项不再压线。
- `test_fully_off_plan_delta_still_hints`：全部偏离时，再小也提示。
"""

from __future__ import annotations

import pytest

from app.core.config import settings
from app.db.session import fetch_all, fetch_one
from app.services.drift import (
    OFF_PLAN,
    ON_PLAN,
    _corpus,
    _judge,
    _plan_reference,
    detect_drift,
)
from app.services.facts import covers


async def _context(session_factory, project_id: str, chapter_id: str) -> dict:
    """挑出判定需要的几类实体，并保证「计划外」的确实不在规划里。"""
    async with session_factory() as session:
        scene = await fetch_one(
            session,
            "SELECT pov_character FROM scenes "
            "WHERE project_id = :pid AND chapter_id = :cid ORDER BY seq LIMIT 1",
            pid=project_id,
            cid=chapter_id,
        )
        characters = await fetch_all(
            session,
            "SELECT id, name FROM characters WHERE project_id = :pid ORDER BY name",
            pid=project_id,
        )
        threads = await fetch_all(
            session,
            "SELECT id, name FROM plot_threads WHERE project_id = :pid ORDER BY name",
            pid=project_id,
        )
        reference = await _plan_reference(session, project_id, chapter_id)
    corpus = _corpus(reference)
    pov = str(scene["pov_character"])

    def named(rows):
        return next(r for r in rows if covers(corpus, str(r["name"])))

    def unnamed(rows):
        return next(str(r["id"]) for r in rows if not covers(corpus, str(r["name"])))

    named_character = named(characters)
    return {
        "corpus": corpus,
        "pov": pov,
        "named_character": str(named_character["id"]),
        "named_character_label": str(named_character["name"]),
        "off_plan_character": unnamed([r for r in characters if str(r["id"]) != pov]),
        "off_plan_thread": unnamed(threads),
    }


def _character(entity_id: str, field: str, to_value, reason: str) -> dict:
    return {
        "entity_type": "character",
        "entity_id": entity_id,
        "entity_key": None,
        "field": field,
        "to_value": to_value,
        "reason": reason,
    }


def _thread(entity_id: str, field: str, to_value, reason: str) -> dict:
    return {
        "entity_type": "thread",
        "entity_id": entity_id,
        "entity_key": None,
        "field": field,
        "to_value": to_value,
        "reason": reason,
    }


async def _detect(session_factory, project_id, chapter_id, items):
    async with session_factory() as session:
        return await detect_drift(
            session, project_id, chapter_id, items, "本轮改动", scene_id=None
        )


@pytest.mark.asyncio
async def test_numeric_progress_is_not_counted_as_drift(
    client, project, session_factory
):
    """线上那一例：1 项计划内 + 1 项 progress 数字 + 1 项真偏离 -> 不提示。"""
    pid = project["project"]["id"]
    cid = project["chapter_id"]
    ctx = await _context(session_factory, pid, cid)

    items = [
        _character(ctx["pov"], "current_goal", "绕开正门从侧巷摸进钟楼", "避免正面冲突"),
        _thread(ctx["off_plan_thread"], "progress", 0.25, "主线推进一格"),
        _character(
            ctx["off_plan_character"],
            "current_goal",
            "去东海岸查一桩走私案",
            "临时改道出海",
        ),
    ]

    assert await _detect(session_factory, pid, cid, items) is None, (
        "progress 是数字，判不了，不能算成偏离的一半"
    )


@pytest.mark.asyncio
async def test_unverifiable_items_stay_out_of_the_denominator(
    client, project, session_factory
):
    """提示该出的时候照出，但分母只数判得了的条目。"""
    pid = project["project"]["id"]
    cid = project["chapter_id"]
    ctx = await _context(session_factory, pid, cid)

    items = [
        _character(ctx["pov"], "current_goal", "绕开正门从侧巷摸进钟楼", "避免正面冲突"),
        _thread(ctx["off_plan_thread"], "progress", 0.25, "主线推进一格"),
        _character(
            ctx["off_plan_character"],
            "current_goal",
            "去东海岸查一桩走私案",
            "临时改道出海",
        ),
        _character(
            ctx["off_plan_character"],
            "emotion",
            "焦躁不安",
            "被夜里的钟声搅得心神不宁",
        ),
    ]

    hint = await _detect(session_factory, pid, cid, items)
    assert hint is not None
    assert hint["item_count"] == 4
    assert hint["unverifiable_count"] == 1
    assert hint["judged_count"] == 3
    assert hint["off_plan_count"] == 2
    assert hint["off_plan_ratio"] == 0.667
    # 判不了的条目要单独回报，不能假装检查过
    assert hint["unverifiable"] == [{"entity_type": "thread", "field": "progress"}]


@pytest.mark.asyncio
async def test_entity_named_in_plan_is_on_plan(client, project, session_factory):
    """改的是本章规划点到名的角色，算计划内——这是模块文档一直写着的判据。"""
    pid = project["project"]["id"]
    cid = project["chapter_id"]
    ctx = await _context(session_factory, pid, cid)

    item = _character(ctx["named_character"], "status", "dead", "他决定不再等了")
    # 取值 'dead' 与理由都不在规划里；只有实体名在。
    assert _judge(ctx["corpus"], item, pov_character=None, label=None) == OFF_PLAN
    assert (
        _judge(
            ctx["corpus"],
            item,
            pov_character=None,
            label=ctx["named_character_label"],
        )
        == ON_PLAN
    )

    assert await _detect(session_factory, pid, cid, [item]) is None


@pytest.mark.asyncio
async def test_small_denominator_needs_two_off_plan_points(
    client, project, session_factory, monkeypatch
):
    """2 项里 1 项偏离（0.5）不再压线；这条规则也读设置。"""
    pid = project["project"]["id"]
    cid = project["chapter_id"]
    ctx = await _context(session_factory, pid, cid)

    one_of_two = [
        _character(ctx["pov"], "current_goal", "绕开正门从侧巷摸进钟楼", "避免正面冲突"),
        _character(
            ctx["off_plan_character"],
            "current_goal",
            "去东海岸查一桩走私案",
            "临时改道出海",
        ),
    ]
    monkeypatch.setattr(settings, "drift_ratio", 0.5)
    assert await _detect(session_factory, pid, cid, one_of_two) is None

    # 放宽绝对条数，同一批改动重新提示：证明兜底读的是设置，不是写死的
    monkeypatch.setattr(settings, "drift_min_off_plan", 1)
    hint = await _detect(session_factory, pid, cid, one_of_two)
    assert hint is not None
    assert hint["judged_count"] == 2
    assert hint["off_plan_ratio"] == 0.5


@pytest.mark.asyncio
async def test_fully_off_plan_delta_still_hints(client, project, session_factory):
    """全部偏离时再小也提示：单条 1/1 不该被小分母兜底吞掉。"""
    pid = project["project"]["id"]
    cid = project["chapter_id"]
    ctx = await _context(session_factory, pid, cid)

    items = [
        _character(
            ctx["off_plan_character"],
            "current_goal",
            "去东海岸查一桩走私案",
            "临时改道出海",
        )
    ]
    hint = await _detect(session_factory, pid, cid, items)
    assert hint is not None
    assert hint["off_plan_ratio"] == 1.0
    assert hint["judged_count"] == 1
