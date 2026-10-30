"""FR-DIR-13 作者意图控制面 / FR-DIR-14 偏航软提示。"""

import pytest

from app.db.session import fetch_all


async def _characters(client, project_id: str) -> dict[str, dict]:
    state = (await client.get(f"/api/projects/{project_id}/state")).json()
    return {row["name"]: row for row in state["characters"]}


async def _event_types(session_factory, project_id: str) -> set[str]:
    async with session_factory() as session:
        rows = await fetch_all(
            session,
            "SELECT event_type FROM analytics_events WHERE project_id = :pid",
            pid=project_id,
        )
    return {row["event_type"] for row in rows}


@pytest.mark.asyncio
async def test_author_intent_roundtrip(client, project):
    pid = project["project"]["id"]

    initial = await client.get(f"/api/projects/{pid}/intent")
    assert initial.status_code == 200, initial.text
    assert initial.json()["author_intent"] == ""
    assert initial.json()["current_focus"] == ""

    saved = await client.patch(
        f"/api/projects/{pid}/intent",
        json={
            "author_intent": "全书写成慢热悬疑，不靠打脸爽点推进",
            "current_focus": "第 1 章只推进钟楼线，别开新支线",
        },
    )
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["author_intent"] == "全书写成慢热悬疑，不靠打脸爽点推进"
    assert body["current_focus"] == "第 1 章只推进钟楼线，别开新支线"

    # 保存即生效：不升版、不动 state_version
    state = (await client.get(f"/api/projects/{pid}/state")).json()
    assert state["state_version"] == 0

    # 只传一个字段时，另一个字段保持原值
    only_focus = await client.patch(
        f"/api/projects/{pid}/intent", json={"current_focus": "改回钟楼线"}
    )
    assert only_focus.json()["author_intent"] == body["author_intent"]
    assert only_focus.json()["current_focus"] == "改回钟楼线"

    again = await client.get(f"/api/projects/{pid}/intent")
    assert again.json()["current_focus"] == "改回钟楼线"


@pytest.mark.asyncio
async def test_off_plan_delta_returns_ignorable_drift_hint(
    client, project, session_factory
):
    pid = project["project"]["id"]
    cid = project["chapter_id"]
    characters = await _characters(client, pid)
    chen = characters["陈默"]  # 非视点角色，且改动与本章规划无关

    response = await client.post(
        f"/api/projects/{pid}/deltas",
        json={
            "draft": {
                "source": "user_custom",
                "chapter_id": cid,
                "summary": "陈默忽然改道出海，去查一桩与本章毫无关系的走私案",
                "items": [
                    {
                        "seq": 1,
                        "entity_type": "character",
                        "entity_id": chen["id"],
                        "field": "current_goal",
                        "to_value": "去东海岸查一桩与钟楼毫无关系的走私案",
                        "reason": "临时起意改道出海",
                    }
                ],
            }
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    hint = body["drift_hint"]
    assert hint is not None, "计划外改动必须给出软提示"
    assert hint["ignorable"] is True
    assert hint["off_plan_count"] == 1
    assert hint["item_count"] == 1
    point = hint["points"][0]
    assert point["entity_label"] == "陈默"
    assert point["field"] == "current_goal"
    # 提示必须附规划原文，作者才能自己判断要不要继续
    assert hint["plan_reference"]["must_happen"]
    assert hint["plan_reference"]["beat_summaries"]

    # 提示不拦截：状态照常推进
    assert body["state_version"] == 1

    assert "drift_hint_shown" in await _event_types(session_factory, pid)

    ignored = await client.post(
        f"/api/projects/{pid}/chapters/{cid}/drift/ignore",
        json={"state_version": body["state_version"], "note": "这章就是要插一条支线"},
    )
    assert ignored.status_code == 200, ignored.text
    assert ignored.json()["ignored"] is True
    assert "drift_hint_ignored" in await _event_types(session_factory, pid)


@pytest.mark.asyncio
async def test_pov_character_change_is_not_flagged_as_drift(client, project):
    """视点角色就是这场戏的主角，改他不算偏航——否则每轮都会弹提示。"""
    pid = project["project"]["id"]
    cid = project["chapter_id"]
    characters = await _characters(client, pid)
    protagonist = characters["林昭"]

    response = await client.post(
        f"/api/projects/{pid}/deltas",
        json={
            "draft": {
                "source": "user_custom",
                "chapter_id": cid,
                "summary": "林昭临时改走侧巷，绕开正门的守夜人",
                "items": [
                    {
                        "seq": 1,
                        "entity_type": "character",
                        "entity_id": protagonist["id"],
                        "field": "current_goal",
                        "to_value": "绕开正门从侧巷摸进钟楼",
                        "reason": "避免正面冲突",
                    }
                ],
            }
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["drift_hint"] is None
