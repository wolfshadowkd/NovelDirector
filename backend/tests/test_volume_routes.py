"""卷的两个作者入口：看现在第几卷、手动把这一卷收了。

这两个接口是「卷状态机」唯一能被作者直接看见的部分，所以钉四件事：
空项目不报错、阶梯与事实分开报、封卷时章号范围在这一刻成为事实、
没有活跃卷时封卷要 409 而不是静默成功。

注意夹具：`POST /api/projects` 建的是「可跑的 demo 基线」，已经带一卷
（`第一卷：停摆的钟`，`start_chapter=1`）和第一章。所以这里的 `_seed` 只补
阶梯与后续章节，不重复建卷——重复建会撞 `chapters(project_id, chapter_no)`。
"""

from __future__ import annotations

import json
import uuid
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import text

LADDER = [
    {
        "volume_no": 1,
        "title": "第一卷：停摆的钟",
        "arena": "第十三钟楼",
        "goal": "确认时间正在重复",
        "central_conflict": "守夜人不许他上楼",
        "exit_criteria": ["他亲眼看见划痕在钟声后重排"],
        "exit_state": "他不再怀疑自己在重复",
        "soft_chapter_budget": {"min_chapters": 8, "max_chapters": 20},
    },
    {
        "volume_no": 2,
        "title": "第二卷：雾港回响",
        "arena": "雾港",
        "goal": "在钟楼再次响起前找出改时间的人",
        "central_conflict": "每个人都在替别人记时间",
        "exit_criteria": ["钟楼的第十四声被拦下"],
        "exit_state": "时间重新属于活人",
        "soft_chapter_budget": {"min_chapters": 10, "max_chapters": 24},
    },
]


async def _seed(session, project_id: str, *, extra_chapters: int = 0) -> None:
    """补阶梯 + 额外章节（章号接在 demo 的第 1 章后面）。"""
    await session.execute(
        text("UPDATE projects SET volume_ladder = CAST(:ladder AS JSONB) WHERE id = :pid"),
        {"pid": project_id, "ladder": json.dumps(LADDER)},
    )
    volume = await session.execute(
        text(
            "SELECT id FROM goals WHERE project_id = :pid AND level = 'volume' "
            "ORDER BY ref_no LIMIT 1"
        ),
        {"pid": project_id},
    )
    volume_id = volume.scalar_one()
    await session.execute(
        text(
            "UPDATE goals SET completion_detail = CAST(:detail AS JSONB) WHERE id = :gid"
        ),
        {
            "gid": volume_id,
            "detail": json.dumps(
                {
                    "arena": LADDER[0]["arena"],
                    "central_conflict": LADDER[0]["central_conflict"],
                    "exit_criteria": LADDER[0]["exit_criteria"],
                    "soft_chapter_budget": LADDER[0]["soft_chapter_budget"],
                    "source": "ladder",
                }
            ),
        },
    )
    for no in range(2, 2 + extra_chapters):
        goal = str(uuid.uuid4())
        await session.execute(
            text(
                """
                INSERT INTO goals (id, project_id, parent_id, level, ref_no, title,
                                   description, status)
                VALUES (:gid, :pid, :parent, 'chapter', :no, :title, '本章目标', 'active')
                """
            ),
            {"gid": goal, "pid": project_id, "parent": volume_id, "no": no, "title": f"第 {no} 章"},
        )
        await session.execute(
            text(
                """
                INSERT INTO chapters (id, project_id, chapter_no, title, status, goal_id)
                VALUES (:cid, :pid, :no, :title, 'finalized', :gid)
                """
            ),
            {
                "cid": str(uuid.uuid4()),
                "pid": project_id,
                "no": no,
                "title": f"第 {no} 章",
                "gid": goal,
            },
        )
    await session.commit()


@pytest.mark.asyncio
async def test_a_fresh_project_reports_its_first_volume_and_an_empty_ladder(client, project):
    """demo 基线只物化第一阶、没有阶梯：接口要如实说「后面还有 0 阶」。"""
    pid = project["project"]["id"]
    res = await client.get(f"/api/projects/{pid}/volumes")
    assert res.status_code == 200, res.text
    body = res.json()

    assert body["active_volume"]["ref_no"] == 1
    assert body["active_volume"]["start_chapter"] == 1
    assert body["active_volume"]["end_chapter"] is None
    assert body["ladder"] == []
    assert body["remaining_tiers"] == 0


@pytest.mark.asyncio
async def test_lists_the_active_volume_and_how_many_tiers_are_left(client, project, session_factory):
    pid = project["project"]["id"]
    async with session_factory() as session:
        await _seed(session, pid, extra_chapters=2)

    body = (await client.get(f"/api/projects/{pid}/volumes")).json()

    assert body["active_volume"]["ref_no"] == 1
    assert body["active_volume"]["chapters"] == 3
    # demo 的第 1 章是 `outlined`（还没开始写），补的两章是 finalized
    assert body["active_volume"]["finalized"] == 2
    # 阶梯是设计（2 阶），物化是事实（1 卷）——剩 1 阶
    assert len(body["ladder"]) == 2
    assert body["remaining_tiers"] == 1
    # 阶梯里没被抬上来的那一阶带着自己的毕业条件，作者能提前看到
    assert body["ladder"][1]["exit_criteria"] == ["钟楼的第十四声被拦下"]


@pytest.mark.asyncio
async def test_manual_close_stamps_the_chapter_range_and_lifts_the_next_tier(
    client, project, session_factory
):
    pid = project["project"]["id"]
    async with session_factory() as session:
        await _seed(session, pid, extra_chapters=4)  # 共 5 章

    res = await client.post(
        f"/api/projects/{pid}/volumes/close", json={"summary": "他看见了划痕在钟声后重排"}
    )
    assert res.status_code == 200, res.text
    body = res.json()

    assert body["closed"]["ref_no"] == 1
    assert body["next_volume"]["ref_no"] == 2
    assert body["next_volume"]["start_chapter"] == 6

    # 章号范围在这一刻成为事实：第 5 章是这一卷的最后一章
    view = (await client.get(f"/api/projects/{pid}/volumes")).json()
    first = next(v for v in view["volumes"] if v["ref_no"] == 1)
    assert first["status"] == "achieved"
    assert first["start_chapter"] == 1
    assert first["end_chapter"] == 5
    assert first["completion_detail"]["close_summary"] == "他看见了划痕在钟声后重排"
    assert first["completion_detail"]["close_evidence"] == "作者手动封卷"
    # 抬上来的第二阶带着阶梯里的舞台与毕业条件
    assert view["active_volume"]["ref_no"] == 2
    assert view["active_volume"]["completion_detail"]["arena"] == "雾港"
    assert view["remaining_tiers"] == 0


@pytest.mark.asyncio
async def test_closing_twice_walks_up_the_ladder_instead_of_409ing(
    client, project, session_factory
):
    """阶梯走完还有新卷要写：按全书目标补一个兜底卷，不能让作者卡在 409 上。"""
    pid = project["project"]["id"]
    async with session_factory() as session:
        await _seed(session, pid, extra_chapters=2)

    assert (await client.post(f"/api/projects/{pid}/volumes/close", json={})).status_code == 200
    assert (await client.post(f"/api/projects/{pid}/volumes/close", json={})).status_code == 200

    view = (await client.get(f"/api/projects/{pid}/volumes")).json()
    assert view["active_volume"]["ref_no"] == 3
    assert view["active_volume"]["completion_detail"]["source"] == "book_goal"
    assert [v["status"] for v in view["volumes"]] == ["achieved", "achieved", "active"]


@pytest.mark.asyncio
async def test_closing_without_an_active_volume_is_a_conflict(client, project, monkeypatch):
    """没有任何卷在写时封卷：必须 409，不能静默返回 200 让作者以为封上了。

    这条分支正常走不到（封完一卷立刻抬下一阶），但它是「只封卷没抬阶」的
    最后一道防线：真出现了，要吵，不要装作成功。
    """
    from app.services import volume_state as volume_state_service

    pid = project["project"]["id"]
    monkeypatch.setattr(
        volume_state_service, "active_volume", AsyncMock(return_value=None)
    )

    res = await client.post(f"/api/projects/{pid}/volumes/close", json={})
    assert res.status_code == 409, res.text
    assert "没有正在写的卷" in res.json()["error"]["message"]


@pytest.mark.asyncio
async def test_volumes_of_someone_elses_project_are_not_readable(client, project, session_factory):
    """归属校验必须在读卷之前——否则卷的章号范围会跨账号泄漏。"""
    pid = project["project"]["id"]
    async with session_factory() as session:
        await _seed(session, pid, extra_chapters=1)

    res = await client.get("/api/projects/00000000-0000-0000-0000-0000000000ff/volumes")
    assert res.status_code == 404, res.text
