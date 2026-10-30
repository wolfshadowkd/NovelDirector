from __future__ import annotations

import httpx
import pytest


@pytest.mark.asyncio
async def test_multi_turn_progression_until_goal_reached_unlocks_render(
    client: httpx.AsyncClient, project: dict
):
    """Verifies PRD v1.3 §5.2 & 整改对照件:

    1. Multi-turn cycle: Chapter requires multiple turns of progression before goal is reached.
    2. Render Gate: While session is active or chapter is 'directing', render is blocked (409).
    3. Session remains 'active' and round_no increments after each committed round.
    4. Upon full coverage of must_happen, chapter automatically achieves goal_reached and unlocks render.

    `round_no` 是**推进轮**，不是「生成过几次选项」（评审 §2.4：旧语义把
    1 次提交算成 3 轮）。
    """
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    # 1. Start director session
    res = await client.post(f"/api/projects/{pid}/chapters/{cid}/sessions")
    assert res.status_code == 201
    session = res.json()
    assert session["status"] == "active"
    sid = session["id"]

    # ------------------ TURN 1 ------------------
    opts_res = await client.post(f"/api/projects/{pid}/sessions/{sid}/options")
    assert opts_res.status_code == 200
    batch = opts_res.json()
    assert len(batch["options"]) == 3
    assert batch["round_no"] == 1

    # Commit Turn 1 covering promise 1 ("林昭抵达钟楼")
    custom_res = await client.post(
        f"/api/projects/{pid}/sessions/{sid}/custom",
        json={"text": "林昭抵达钟楼大门，观察四周情况"},
    )
    assert custom_res.status_code == 200, custom_res.text
    turn1_commit = custom_res.json()["commit"]
    assert turn1_commit["state_version"] == 1
    assert turn1_commit["chapter_goal_reached"] is False

    # Chapter must be in 'directing' status and session must remain 'active'
    sess_check = (await client.get(f"/api/projects/{pid}/chapters/{cid}/session")).json()
    assert sess_check["session"]["status"] == "active"
    # 第 1 轮已提交 → 现在处在第 2 轮，且需要重新生成选项
    assert sess_check["round_no"] == 2
    assert sess_check["needs_options"] is True
    assert sess_check["options"] == []
    # 恢复时乐观锁基准必须对齐当前版本，否则一进页面就误报 stale
    assert sess_check["options_state_version"] == 1

    # RENDER GATE: Attempting to render while session is active MUST be blocked
    blocked_render_1 = await client.post(f"/api/projects/{pid}/chapters/{cid}/render")
    assert blocked_render_1.status_code == 409
    assert "推进会话仍在进行中" in blocked_render_1.text

    # ------------------ TURN 2 ------------------
    # Generate Turn 2 options based on updated state (v1)
    opts_res_2 = await client.post(f"/api/projects/{pid}/sessions/{sid}/options")
    assert opts_res_2.status_code == 200
    batch_2 = opts_res_2.json()
    assert batch_2["round_no"] == 2
    assert batch_2["state_version"] == 1

    # Commit Turn 2 covering promise 2 ("与老周交涉")
    custom_res_2 = await client.post(
        f"/api/projects/{pid}/sessions/{sid}/custom",
        json={"text": "林昭上前与老周交涉，探询钟楼钥匙的下落"},
        headers={"X-Idempotency-Key": "turn-2-custom"},
    )
    assert custom_res_2.status_code == 200, custom_res_2.text
    turn2_commit = custom_res_2.json()["commit"]
    assert turn2_commit["state_version"] == 2
    assert turn2_commit["chapter_goal_reached"] is False

    # Still in active directing
    sess_check_2 = (await client.get(f"/api/projects/{pid}/chapters/{cid}/session")).json()
    assert sess_check_2["session"]["status"] == "active"
    assert sess_check_2["round_no"] == 3

    # RENDER GATE: Still blocked in Turn 2
    blocked_render_2 = await client.post(f"/api/projects/{pid}/chapters/{cid}/render")
    assert blocked_render_2.status_code == 409

    # ------------------ TURN 3 ------------------
    # Commit Turn 3 covering promise 3 ("发现墙上的划痕")
    custom_res_3 = await client.post(
        f"/api/projects/{pid}/sessions/{sid}/custom",
        json={"text": "林昭在钟楼石壁背阴处仔细检查，果然发现墙上的划痕共有十三道"},
        headers={"X-Idempotency-Key": "turn-3-custom"},
    )
    assert custom_res_3.status_code == 200
    turn3_commit = custom_res_3.json()["commit"]
    assert turn3_commit["state_version"] == 3
    assert turn3_commit["chapter_goal_reached"] is True

    # Session automatically closed upon goal reached!
    sess_check_3 = (await client.get(f"/api/projects/{pid}/chapters/{cid}/session")).json()
    assert sess_check_3["session"] is None  # no active session remaining

    # Chapter status is now 'goal_reached'
    chapter = (await client.get(f"/api/projects/{pid}/chapters/{cid}")).json()
    assert chapter["status"] == "goal_reached"
    assert chapter["goal_reached_at"] is not None

    # RENDER GATE UNLOCKED: Now rendering must succeed!
    render_res = await client.post(f"/api/projects/{pid}/chapters/{cid}/render")
    assert render_res.status_code == 200
    assert render_res.json()["chapter_version"]["word_count"] > 0


@pytest.mark.asyncio
async def test_manual_session_conclude_unlocks_render_gate(
    client: httpx.AsyncClient, project: dict
):
    """手动收束可以解锁渲染，但**不许伪造完成度**（评审 P0-5）。

    旧实现把 `structural_completion` 直接写成 1.0、`progress` 写成 100，
    于是「开章 → 零提交 → 收束 → 渲染」全通，指标本身也被写脏。现在只留一条
    显式越权痕迹 `completion_detail.manual_conclude`，真实完成度保持原值。
    """
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    res = await client.post(f"/api/projects/{pid}/chapters/{cid}/sessions")
    sid = res.json()["id"]

    # In active session, render is blocked
    assert (await client.post(f"/api/projects/{pid}/chapters/{cid}/render")).status_code == 409

    # Author clicks manual conclude
    conclude_res = await client.post(f"/api/projects/{pid}/sessions/{sid}/conclude")
    assert conclude_res.status_code == 200
    body = conclude_res.json()
    assert body["chapter_status"] == "goal_reached"
    # 完成度没有被篡改
    assert body["structural_completion"] == 0.0

    chapter = (await client.get(f"/api/projects/{pid}/chapters/{cid}")).json()
    assert float(chapter["structural_completion"] or 0) == 0.0
    assert chapter["completion_detail"]["manual_conclude"]["reason"] == (
        "author_concluded_session"
    )

    # 越权痕迹让闸门放行，但闸门本身仍报告真实缺口
    gate = (await client.get(f"/api/projects/{pid}/chapters/{cid}/render-gate")).json()
    assert gate["ready"] is True
    assert gate["completion"] == 0.0
    assert gate["manual_conclude"] is not None

    # Now render succeeds
    render_res = await client.post(f"/api/projects/{pid}/chapters/{cid}/render")
    assert render_res.status_code == 200
