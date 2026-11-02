"""FR-DIR-14 阈值标定：判据必须来自 settings，不能写死在代码里。

`drift_ratio` / `drift_match_threshold` 是启发式阈值，只能在有真实数据后再调。
如果它们写死在模块里，标定就得改代码重新发布，等于标不了。这里锁住三件事：

1. 判定真的读 `settings.drift_ratio`（改设置就改行为）；
2. 提示里回报本次生效的阈值（否则事后无法判断一条历史提示是按什么标准给的）；
3. 阈值调高后同一批改动不再提示——这是标定的方向性证明。
"""

from __future__ import annotations

import pytest

from app.core.config import settings
from app.db.session import fetch_all, fetch_one
from app.services.drift import _corpus, _plan_reference, detect_drift
from app.services.facts import covers


async def _chapter_context(session_factory, project_id: str, chapter_id: str):
    """返回（视点角色 id，**名字不在本章规划里**的另一个角色 id）。

    第二个必须是计划外角色：实体名本身出现在规划里时，按 `drift._judge` 的判据
    「改的东西就在规划里」就算计划内。拿一个规划点到名的角色去构造「计划外改动」，
    测的就不是偏离判据了。
    """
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
        reference = await _plan_reference(session, project_id, chapter_id)
    corpus = _corpus(reference)
    pov_id = str(scene["pov_character"])
    for row in characters:
        if str(row["id"]) != pov_id and not covers(corpus, str(row["name"])):
            return pov_id, str(row["id"])
    raise AssertionError("测试项目里需要一个名字不出现在本章规划中的角色")


def _item(entity_id: str, field: str, to_value: str, reason: str) -> dict:
    return {
        "entity_type": "character",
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
async def test_drift_ratio_comes_from_settings(
    client, project, session_factory, monkeypatch
):
    pid = project["project"]["id"]
    cid = project["chapter_id"]
    pov_id, other_id = await _chapter_context(session_factory, pid, cid)

    # 视点角色的改动按设计算计划内；另两项与本章规划无关 -> 2/3 偏离
    items = [
        _item(pov_id, "current_goal", "绕开正门从侧巷摸进钟楼", "避免正面冲突"),
        _item(other_id, "current_goal", "去东海岸查一桩走私案", "临时改道出海"),
        _item(other_id, "emotion", "焦躁不安", "被夜里的钟声搅得心神不宁"),
    ]

    monkeypatch.setattr(settings, "drift_ratio", 0.5)
    hint = await _detect(session_factory, pid, cid, items)
    assert hint is not None, "0.667 >= 0.5，必须提示"
    assert hint["off_plan_count"] == 2
    assert hint["off_plan_ratio"] == 0.667
    # 提示要带上本次生效的阈值，否则历史事件无法回溯是按什么标准判的
    assert hint["threshold"] == 0.5

    # 阈值调到 0.7：同一批改动不再提示 —— 证明判定真的读设置
    monkeypatch.setattr(settings, "drift_ratio", 0.7)
    assert await _detect(session_factory, pid, cid, items) is None

    # 阈值调到 0.6：0.667 仍达标
    monkeypatch.setattr(settings, "drift_ratio", 0.6)
    assert await _detect(session_factory, pid, cid, items) is not None


@pytest.mark.asyncio
async def test_single_off_plan_item_needs_lower_threshold(
    client, project, session_factory, monkeypatch
):
    """3 项里 1 项偏离（0.333）：默认不提示，调低阈值后才提示。"""
    pid = project["project"]["id"]
    cid = project["chapter_id"]
    pov_id, other_id = await _chapter_context(session_factory, pid, cid)

    items = [
        _item(pov_id, "current_goal", "绕开正门从侧巷摸进钟楼", "避免正面冲突"),
        _item(pov_id, "emotion", "警觉", "听见石板路另一头有脚步声"),
        _item(other_id, "current_goal", "去东海岸查一桩走私案", "临时改道出海"),
    ]

    monkeypatch.setattr(settings, "drift_ratio", 0.5)
    assert await _detect(session_factory, pid, cid, items) is None

    monkeypatch.setattr(settings, "drift_ratio", 0.3)
    hint = await _detect(session_factory, pid, cid, items)
    assert hint is not None
    assert hint["off_plan_count"] == 1
    assert hint["threshold"] == 0.3


@pytest.mark.asyncio
async def test_match_threshold_comes_from_settings(
    client, project, session_factory, monkeypatch
):
    """字面重合阈值同样来自设置：拉到 1.0 后「换个说法」不再算计划内。

    用 3 项而不是 2 项：小分母（< `drift_min_items`）下即使比例是 0.5 也不提示，
    那是另一条规则，会把这里的阈值信号盖住。
    """
    pid = project["project"]["id"]
    cid = project["chapter_id"]
    pov_id, other_id = await _chapter_context(session_factory, pid, cid)

    items = [
        _item(pov_id, "current_goal", "绕开正门从侧巷摸进钟楼", "避免正面冲突"),
        _item(other_id, "current_goal", "先查清钟楼门锁是谁换的", "雾中勘察钟楼门锁"),
        _item(other_id, "emotion", "警觉", "听见石板路另一头有脚步声"),
    ]

    monkeypatch.setattr(settings, "drift_match_threshold", 0.0)
    assert await _detect(session_factory, pid, cid, items) is None, (
        "阈值 0 时任何改动都算有落点"
    )

    monkeypatch.setattr(settings, "drift_match_threshold", 1.0)
    hint = await _detect(session_factory, pid, cid, items)
    assert hint is not None, "阈值 1.0 时只有原文照抄才算计划内"
    assert hint["off_plan_count"] == 2
