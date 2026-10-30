"""滚动开卷：上一卷没写完不能开下一卷，写完了必须能开。"""

from __future__ import annotations

import pytest

from app.db.session import fetch_all

VOLUME = {
    "title": "第二卷：雾港回响",
    "goal": "林昭必须在钟楼再次响起前找出是谁在改写时间。",
    "chapters": [
        {
            "title": "第十四声",
            "goal_text": "林昭在钟楼顶层发现新的划痕",
            "hook_type": "reveal",
            "hook_text": "划痕的排列像一段密码",
            "scenes": [
                {
                    "location_name": "钟楼顶层",
                    "goal_text": "确认划痕的来源",
                    "conflict": "看守人阻拦",
                    "beats": [
                        {"beat_type": "hook", "summary": "林昭推开顶层木门"},
                        {"beat_type": "revelation", "summary": "数出第十四道划痕"},
                        {"beat_type": "cliffhanger", "summary": "划痕开始发光"},
                    ],
                }
            ],
        },
        {
            "title": "旧港码头",
            "goal_text": "林昭在码头找到老周留下的账本",
            "hook_type": "cliffhanger",
            "scenes": [
                {
                    "location_name": "旧港码头",
                    "goal_text": "拿到账本",
                    "beats": [{"beat_type": "action", "summary": "翻找货箱"}],
                }
            ],
        },
    ],
}


@pytest.mark.asyncio
async def test_next_volume_is_rejected_while_current_volume_is_unfinished(client, project):
    pid = project["project"]["id"]
    res = await client.post(f"/api/projects/{pid}/plan/volumes", json=VOLUME)
    assert res.status_code == 409, res.text
    details = res.json()["error"]["details"]
    assert details["chapters"] == 1
    assert details["finalized"] == 0


@pytest.mark.asyncio
async def test_force_appends_volume_with_scenes_and_beats(client, project, session_factory):
    pid = project["project"]["id"]
    before = (await client.get(f"/api/projects/{pid}/plan")).json()

    forced = {**VOLUME, "force": True}
    res = await client.post(f"/api/projects/{pid}/plan/volumes", json=forced)
    assert res.status_code == 200, res.text
    body = res.json()

    assert body["volume_ref_no"] == 2
    assert len(body["chapters"]) == 2
    # 章号接续旧卷，不重号。
    numbers = [row["chapter_no"] for row in body["chapters"]]
    assert numbers == sorted(numbers) and numbers[0] > 1
    # 只有下一章进导演台，后续章节保持 outlined。
    assert [row["status"] for row in body["chapters"]] == ["directing", "outlined"]

    after = (await client.get(f"/api/projects/{pid}/plan")).json()
    assert after["plan_version"]["version"] == before["plan_version"]["version"] + 1
    assert after["plan_version"]["is_current"] is True
    assert len(after["chapters"]) == len(before["chapters"]) + 2
    assert len(after["scenes"]) == len(before["scenes"]) + 2
    assert len(after["beats"]) == len(before["beats"]) + 4

    chapter_goals = [
        g for g in after["goals"] if g["level"] == "chapter" and g["ref_no"] in numbers
    ]
    assert {g["hook_type"] for g in chapter_goals} == {"reveal", "cliffhanger"}
    assert all(g["promised_payoff"] is not None for g in chapter_goals)

    async with session_factory() as session:
        events = await fetch_all(
            session,
            "SELECT payload FROM analytics_events WHERE project_id = :pid AND event_type = 'volume_planned'",
            pid=pid,
        )
    assert events and events[0]["payload"]["forced"] is True


@pytest.mark.asyncio
async def test_unknown_hook_type_is_rejected_with_the_catalog(client, project):
    pid = project["project"]["id"]
    payload = {**VOLUME, "force": True}
    payload["chapters"] = [
        {**VOLUME["chapters"][0], "hook_type": "telenovela"}
    ]
    res = await client.post(f"/api/projects/{pid}/plan/volumes", json=payload)
    assert res.status_code == 422, res.text
    details = res.json()["error"]["details"]
    assert "cliffhanger" in details["allowed"]


@pytest.mark.asyncio
async def test_chapter_without_scene_plan_is_rejected(client, project):
    pid = project["project"]["id"]
    payload = {**VOLUME, "force": True}
    payload["chapters"] = [{**VOLUME["chapters"][0], "scenes": []}]
    res = await client.post(f"/api/projects/{pid}/plan/volumes", json=payload)
    assert res.status_code == 422, res.text
    assert "at least one scene" in res.json()["error"]["message"]


@pytest.mark.asyncio
async def test_craft_taxonomy_is_served(client):
    res = await client.get("/api/craft/taxonomy")
    assert res.status_code == 200
    body = res.json()
    assert {row["code"] for row in body["hooks"]} >= {"cliffhanger", "reversal", "reveal"}
    assert {row["code"] for row in body["payoffs"]}
    assert {row["code"] for row in body["beats"]} >= {"hook", "action", "cliffhanger"}
