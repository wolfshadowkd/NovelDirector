from __future__ import annotations

import pytest


def _by_type(batch: dict, option_type: str) -> dict:
    """按类型取选项：接口按总分排序（PRD 7.3），不能再按下标猜。"""
    for option in batch["options"]:
        if option["type"] == option_type:
            return option
    raise AssertionError(f"option type {option_type!r} not in {[o['type'] for o in batch['options']]}")


@pytest.mark.asyncio
async def test_director_option_flow_and_render_review_finalize(client, project):
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    response = await client.post(f"/api/projects/{pid}/chapters/{cid}/sessions")
    assert response.status_code == 201, response.text
    session = response.json()
    assert session["base_state_version"] == 0

    response = await client.post(
        f"/api/projects/{pid}/sessions/{session['id']}/options",
        headers={"X-Idempotency-Key": "opt-1"},
    )
    assert response.status_code == 200, response.text
    batch = response.json()
    # PRD 15.6：每轮 3 个选项卡 + 1 个自定义输入框（等权）。
    assert len(batch["options"]) == 3
    assert {o["type"] for o in batch["options"]} == {
        "advance_main",
        "character_growth",
        "conflict_escalation",
    }
    # 返回体自带它依据的版本，前端不再靠猜（评审 P0-3）。
    assert batch["state_version"] == 0
    assert batch["round_no"] == 1
    assert all(o["passed_filter"] for o in batch["options"])

    # 六维评分 + 总分落库（PRD 7.3），排序按总分降序。
    scores = batch["options"][0]["scores"]
    for dim in (
        "narrative_progress",
        "emotion",
        "character_arc",
        "foreshadow_balance",
        "pacing",
        "novelty",
        "risk",
        "total",
    ):
        assert dim in scores, scores
    totals = [o["scores"]["total"] for o in batch["options"]]
    assert totals == sorted(totals, reverse=True)

    # Replaying the same idempotency key returns the same option rows.
    replay = await client.post(
        f"/api/projects/{pid}/sessions/{session['id']}/options",
        headers={"X-Idempotency-Key": "opt-1"},
    )
    assert [o["id"] for o in replay.json()["options"]] == [o["id"] for o in batch["options"]]

    advance = _by_type(batch, "advance_main")
    preview = await client.post(f"/api/projects/{pid}/options/{advance['id']}/preview")
    assert preview.status_code == 200
    assert "试演" in preview.json()["text"]
    # 同一选项再点一次直接命中缓存（评审 §2.1：同一选项被预演三次共 84 秒）。
    again = await client.post(f"/api/projects/{pid}/options/{advance['id']}/preview")
    assert again.json()["cached"] is True

    response = await client.post(
        f"/api/projects/{pid}/sessions/{session['id']}/select",
        json={"option_id": advance["id"]},
    )
    assert response.status_code == 200, response.text
    committed = response.json()
    assert committed["state_version"] == 1
    assert committed["spec_ids"]

    response = await client.get(f"/api/projects/{pid}/state")
    state = response.json()
    assert state["state_version"] == 1
    # advance_main 模板给主角加一条目标栈条目（文档 §6.10 的 character_goal）。
    goals = [g for g in state["character_goals"] if g["status"] == "active"]
    assert any("停摆的钟" in g["content"] for g in goals), goals

    response = await client.get(f"/api/projects/{pid}/state/reconcile")
    assert response.json()["diffs"] == []

    # Before session concludes / goal reached, render must be blocked (409)
    blocked_render = await client.post(f"/api/projects/{pid}/chapters/{cid}/render")
    assert blocked_render.status_code == 409
    assert "进行中" in blocked_render.text

    # Conclude session to unlock render gate
    conclude = await client.post(f"/api/projects/{pid}/sessions/{session['id']}/conclude")
    assert conclude.status_code == 200

    response = await client.post(
        f"/api/projects/{pid}/chapters/{cid}/render",
        headers={"X-Idempotency-Key": "render-1"},
    )
    assert response.status_code == 200, response.text
    rendered = response.json()
    assert rendered["chapter_version"]["word_count"] > 1500
    version_id = rendered["chapter_version"]["id"]

    replay_render = await client.post(
        f"/api/projects/{pid}/chapters/{cid}/render",
        headers={"X-Idempotency-Key": "render-1"},
    )
    assert replay_render.status_code == 200
    assert replay_render.json()["replay"] is True
    assert replay_render.json()["chapter_version"]["id"] == version_id

    response = await client.get(f"/api/projects/{pid}/chapters/{cid}/versions")
    versions = response.json()
    assert len(versions) == 1
    assert versions[0]["is_current"] is True

    # Re-rendering creates a new current version and keeps the old one.
    response = await client.post(
        f"/api/projects/{pid}/chapters/{cid}/render",
        headers={"X-Idempotency-Key": "render-2"},
    )
    assert response.status_code == 200
    new_version_id = response.json()["chapter_version"]["id"]
    assert new_version_id != version_id
    versions = (
        await client.get(f"/api/projects/{pid}/chapters/{cid}/versions")
    ).json()
    assert len(versions) == 2
    assert [v["is_current"] for v in versions] == [True, False]

    response = await client.post(f"/api/projects/{pid}/chapters/{cid}/review")
    assert response.status_code == 200, response.text
    review = response.json()
    assert review["report"]["passed"] is True
    assert review["report"]["hard_passed"] is True
    assert float(review["report"]["total_score"]) >= 70

    response = await client.post(f"/api/projects/{pid}/chapters/{cid}/finalize")
    assert response.status_code == 200, response.text
    final = response.json()
    assert final["status"] == "finalized"
    assert final["snapshot_id"]

    second = await client.post(f"/api/projects/{pid}/chapters/{cid}/finalize")
    assert second.status_code == 409

    chapter = await client.get(f"/api/projects/{pid}/chapters/{cid}")
    assert chapter.json()["status"] == "finalized"


@pytest.mark.asyncio
async def test_render_is_blocked_after_rollback_until_new_delta(client, project):
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    session = (await client.post(f"/api/projects/{pid}/chapters/{cid}/sessions")).json()
    batch = (
        await client.post(f"/api/projects/{pid}/sessions/{session['id']}/options")
    ).json()
    select = await client.post(
        f"/api/projects/{pid}/sessions/{session['id']}/select",
        json={"option_id": _by_type(batch, "advance_main")["id"]},
    )
    assert select.status_code == 200, select.text
    await client.post(f"/api/projects/{pid}/sessions/{session['id']}/conclude")
    assert (await client.post(f"/api/projects/{pid}/chapters/{cid}/render")).status_code == 200

    rollback = await client.post(
        f"/api/projects/{pid}/rollback", json={"target_version": 0, "note": "invalidate"}
    )
    assert rollback.status_code == 200, rollback.text

    blocked = await client.post(f"/api/projects/{pid}/chapters/{cid}/render")
    assert blocked.status_code == 409
    assert "invalidated" in blocked.json()["error"]["message"]

    chapter = (await client.get(f"/api/projects/{pid}/chapters/{cid}")).json()
    assert chapter["status"] == "invalidated"

    new_session = (
        await client.post(f"/api/projects/{pid}/chapters/{cid}/sessions")
    ).json()
    new_options = (
        await client.post(f"/api/projects/{pid}/sessions/{new_session['id']}/options")
    ).json()
    reselect = await client.post(
        f"/api/projects/{pid}/sessions/{new_session['id']}/select",
        json={"option_id": _by_type(new_options, "character_growth")["id"]},
    )
    assert reselect.status_code == 200, reselect.text
    await client.post(f"/api/projects/{pid}/sessions/{new_session['id']}/conclude")

    rendered = await client.post(f"/api/projects/{pid}/chapters/{cid}/render")
    assert rendered.status_code == 200, rendered.text
    body = rendered.json()
    assert body["chapter_version"]["version"] == 2
    assert body["chapter_version"]["is_current"] is True

    specs = await client.get(f"/api/projects/{pid}/state")
    assert specs.status_code == 200
    chapter = (await client.get(f"/api/projects/{pid}/chapters/{cid}")).json()
    assert chapter["status"] == "rendered"


@pytest.mark.asyncio
async def test_custom_input_and_finalize_gate(client, project):
    pid = project["project"]["id"]
    cid = project["chapter_id"]
    response = await client.post(f"/api/projects/{pid}/chapters/{cid}/sessions")
    session = response.json()

    # Review before render is rejected.
    response = await client.post(f"/api/projects/{pid}/chapters/{cid}/review")
    assert response.status_code == 409

    response = await client.post(
        f"/api/projects/{pid}/sessions/{session['id']}/custom",
        json={"text": "林昭决定先去面馆问老板昨晚有没有听见钟声。"},
        headers={"X-Idempotency-Key": "custom-1"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["commit"]["state_version"] == 1
    assert body["option"]["title"].startswith("自定义：")

    response = await client.get(f"/api/projects/{pid}/state")
    state = response.json()
    assert any(
        "面馆" in (event.get("summary") or "") for event in state["timeline"]
    )

    # Finalize without a passing review is rejected even after render.
    await client.post(f"/api/projects/{pid}/chapters/{cid}/render")
    response = await client.post(f"/api/projects/{pid}/chapters/{cid}/finalize")
    assert response.status_code == 409
