"""导演台新读接口：闸门、脚本卡、过滤抽屉、Beat spec 微调。

对应评审 D3 / D5：前端不再靠猜。闸门要给出**可执行的缺项清单**，脚本卡要给出
场景 → Beat → 事实的真实结构，被过滤的选项要有入口可查原因。
"""

from __future__ import annotations

import pytest
from sqlalchemy import text


async def _open_session(client, project) -> dict:
    response = await client.post(
        f"/api/projects/{project['project']['id']}/chapters/"
        f"{project['chapter_id']}/sessions"
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _commit_one_round(client, project, session_id: str) -> dict:
    options = (
        await client.post(
            f"/api/projects/{project['project']['id']}/sessions/{session_id}/options",
            headers={"X-Idempotency-Key": f"desk-opt-{session_id}"},
        )
    ).json()["options"]
    assert options
    selected = await client.post(
        f"/api/projects/{project['project']['id']}/sessions/{session_id}/select",
        json={"option_id": options[0]["id"]},
        headers={"X-Idempotency-Key": f"desk-select-{session_id}"},
    )
    assert selected.status_code == 200, selected.text
    return selected.json()


@pytest.mark.asyncio
async def test_render_gate_reports_actionable_missing_items(client, project):
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    gate = await client.get(f"/api/projects/{pid}/chapters/{cid}/render-gate")
    assert gate.status_code == 200, gate.text
    body = gate.json()
    # 还没进推进流程：不该被「完成度为 0」硬拦（demo / 直接成章的路径要留着）。
    assert body["ready"] is True
    assert body["missing"] == []
    assert body["active_session_id"] is None
    assert body["manual_conclude"] is None

    # 开会话后：闸门必须点名「有进行中的会话」，而不是等点渲染才 409。
    ds = await _open_session(client, project)
    gate = (await client.get(f"/api/projects/{pid}/chapters/{cid}/render-gate")).json()
    assert gate["ready"] is False
    assert "session_active" in gate["missing"]
    assert gate["active_session_id"] == ds["id"]

    blocked = await client.post(f"/api/projects/{pid}/chapters/{cid}/render")
    assert blocked.status_code == 409, blocked.text


@pytest.mark.asyncio
async def test_render_gate_keeps_real_completion_after_manual_conclude(client, project):
    pid = project["project"]["id"]
    cid = project["chapter_id"]
    ds = await _open_session(client, project)

    concluded = await client.post(f"/api/projects/{pid}/sessions/{ds['id']}/conclude")
    assert concluded.status_code == 200, concluded.text
    payload = concluded.json()
    # 显式收束**不得**篡改完成度（评审 D3 的核心）。
    assert float(payload["structural_completion"]) < 0.9
    assert payload["manual_conclude"]["reason"] == "author_concluded_session"

    gate = (await client.get(f"/api/projects/{pid}/chapters/{cid}/render-gate")).json()
    assert gate["ready"] is True
    assert gate["active_session_id"] is None
    assert gate["manual_conclude"] is not None
    assert gate["completion"] < 0.9


@pytest.mark.asyncio
async def test_script_cards_expose_scene_beat_and_fact_structure(client, project):
    pid = project["project"]["id"]
    cid = project["chapter_id"]
    ds = await _open_session(client, project)
    await _commit_one_round(client, project, ds["id"])

    response = await client.get(f"/api/projects/{pid}/chapters/{cid}/script-cards")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["chapter_id"] == cid
    assert body["scenes"], "提交一轮后应该有场景脚本卡"

    beats = [beat for scene in body["scenes"] for beat in scene["beats"]]
    assert beats, "场景下必须有拍子"
    for beat in beats:
        for key in (
            "beat_id",
            "seq",
            "beat_type",
            "spec_id",
            "facts",
            "presentation_order",
            "must_not_include",
        ):
            assert key in beat, (key, beat)
        for fact in beat["facts"]:
            # 事实必须带 delta_item_id：前端用它做呈现顺序的重排键。
            assert fact["delta_item_id"]
            assert "entity_type" in fact and "field" in fact
        if beat["spec_id"]:
            # presentation_order 是事实 id 的排列，不是文案。
            assert set(beat["presentation_order"]) <= {
                fact["delta_item_id"] for fact in beat["facts"]
            }


@pytest.mark.asyncio
async def test_patch_beat_spec_only_reorders_own_facts(client, project, session_factory):
    pid = project["project"]["id"]
    cid = project["chapter_id"]
    ds = await _open_session(client, project)
    await _commit_one_round(client, project, ds["id"])

    cards = (await client.get(f"/api/projects/{pid}/chapters/{cid}/script-cards")).json()
    beat = next(
        beat
        for scene in cards["scenes"]
        for beat in scene["beats"]
        if beat["spec_id"] and len(beat["facts"]) >= 2
    )
    fact_ids = [fact["delta_item_id"] for fact in beat["facts"]]

    # 不许借「重排」之名新增事实。
    rejected = await client.patch(
        f"/api/projects/{pid}/chapters/{cid}/beats/{beat['beat_id']}/spec",
        json={"presentation_order": fact_ids + ["00000000-0000-0000-0000-0000000000ff"]},
    )
    assert rejected.status_code == 422, rejected.text
    assert rejected.json()["error"]["details"]["unknown_delta_item_ids"]

    # 也不许漏掉本拍的事实。
    partial = await client.patch(
        f"/api/projects/{pid}/chapters/{cid}/beats/{beat['beat_id']}/spec",
        json={"presentation_order": fact_ids[:1]},
    )
    assert partial.status_code == 422, partial.text

    reversed_ids = list(reversed(fact_ids))
    patched = await client.patch(
        f"/api/projects/{pid}/chapters/{cid}/beats/{beat['beat_id']}/spec",
        json={
            "presentation_order": reversed_ids,
            "must_not_include": [f"禁写项{i}" for i in range(30)],
        },
    )
    assert patched.status_code == 200, patched.text
    body = patched.json()
    assert body["spec"]["presentation_order"] == reversed_ids
    # must_not_include 上限 20，避免把整章变成黑名单。
    assert len(body["spec"]["must_not_include"]) == 20
    assert body["spec_version"] >= 2

    async with session_factory() as session:
        current = (
            await session.execute(
                text(
                    "SELECT count(*) AS n FROM beat_render_specs "
                    "WHERE beat_id = :bid AND is_current"
                ),
                {"bid": beat["beat_id"]},
            )
        ).mappings().one()
    assert int(current["n"]) == 1, "改 spec 只能有一个 current 版本"


@pytest.mark.asyncio
async def test_filtered_options_are_queryable_but_not_delivered(client, project, session_factory):
    pid = project["project"]["id"]
    ds = await _open_session(client, project)
    options = (
        await client.post(
            f"/api/projects/{pid}/sessions/{ds['id']}/options",
            headers={"X-Idempotency-Key": "filtered-opt"},
        )
    ).json()
    assert all(option["passed_filter"] for option in options["options"])

    # 人为造一条未通过的选项：模拟被硬过滤掉、没有下发的那些。
    async with session_factory() as session:
        await session.execute(
            text(
                "UPDATE choice_options SET passed_filter = FALSE, "
                "filter_reason = CAST(:reason AS JSONB) "
                "WHERE project_id = :pid AND id = :oid"
            ),
            {
                "reason": '[{"rule": "character_alive", "message": "角色已死亡"}]',
                "pid": pid,
                "oid": options["options"][0]["id"],
            },
        )
        await session.commit()

    filtered = await client.get(f"/api/projects/{pid}/sessions/{ds['id']}/filtered")
    assert filtered.status_code == 200, filtered.text
    rows = filtered.json()
    assert len(rows) == 1
    assert rows[0]["id"] == options["options"][0]["id"]
    assert rows[0]["passed_filter"] is False
    assert rows[0]["filter_reason"]


@pytest.mark.asyncio
async def test_recompute_keeps_manual_conclude(client, project, session_factory):
    """回归：重算结构完成度不得擦掉手动收束。

    `_recompute_goals` 会用 `_chapter_structural_completion` 的结果整体覆盖
    `completion_detail`，而 `manual_conclude` 只存在于旧 detail 里——不显式继承
    就会被抹掉，闸门重新锁上（2026-10-31 实测踩到）。
    """
    from sqlalchemy import text

    from app.services.state.service import _recompute_goals

    pid = project["project"]["id"]
    cid = project["chapter_id"]
    ds = await _open_session(client, project)
    await client.post(f"/api/projects/{pid}/sessions/{ds['id']}/conclude")

    async with session_factory() as session:
        chapter = (
            await session.execute(
                text("SELECT id, goal_id FROM chapters WHERE id = :cid"), {"cid": cid}
            )
        ).mappings().one()
        await _recompute_goals(session, pid, dict(chapter))
        await session.commit()

    gate = (await client.get(f"/api/projects/{pid}/chapters/{cid}/render-gate")).json()
    assert gate["manual_conclude"] is not None
    assert gate["ready"] is True


@pytest.mark.asyncio
async def test_chapter_working_state_and_finalize_atomic_api(client, project):
    """测试工作态沙盒与定稿提交 API 接口。"""
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    # 1. 开启前获取工作态概览
    ws_initial = (
        await client.get(f"/api/projects/{pid}/chapters/{cid}/working-state")
    ).json()
    assert ws_initial["chapter_id"] == cid
    assert ws_initial["deltas_count"] == 0

    # 2. 开会话并推进一步选项
    ds = await _open_session(client, project)
    await _commit_one_round(client, project, ds["id"])

    # 3. 再次获取工作态概览：应有 1 条工作态暂存变更，session 状态为 in_progress
    ws_after_turn = (
        await client.get(f"/api/projects/{pid}/chapters/{cid}/working-state")
    ).json()
    assert ws_after_turn["deltas_count"] >= 1
    assert ws_after_turn["session"]["status"] == "in_progress"

    # 4. 定稿并提交正典
    finalize_res = await client.post(
        f"/api/projects/{pid}/chapters/{cid}/finalize-atomic",
        json={"note": "完成第1章全部推演定稿"},
    )
    assert finalize_res.status_code == 200, finalize_res.text
    finalize_data = finalize_res.json()
    assert finalize_data["finalized"] is True
    assert finalize_data["chapter_id"] == cid

    # 5. 校验定稿后的工作态概览：session.status 变为 finalized
    ws_finalized = (
        await client.get(f"/api/projects/{pid}/chapters/{cid}/working-state")
    ).json()
    assert ws_finalized["session"]["status"] == "finalized"

    # 6. 再次调用定稿接口：应幂等返回成功
    idempotent_res = await client.post(
        f"/api/projects/{pid}/chapters/{cid}/finalize-atomic",
        json={},
    )
    assert idempotent_res.status_code == 200
    assert idempotent_res.json()["finalized"] is True


@pytest.mark.asyncio
async def test_manual_conclude_closes_orphaned_sessions_and_unlocks_render(
    client, project, session_factory
):
    """测试手动收束时能自动关闭历史残留的孤儿会话，使得渲染闸门顺利放行并解锁渲染。"""
    from sqlalchemy import text

    pid = project["project"]["id"]
    cid = project["chapter_id"]

    # 模拟先创建了一个旧会话，且未正常关闭（孤儿 active 会话）
    async with session_factory() as session:
        await session.execute(
            text(
                """
                INSERT INTO director_sessions (id, project_id, chapter_id, base_state_version, status, started_at)
                VALUES (gen_random_uuid(), :pid, :cid, 0, 'active', now() - interval '1 hour')
                """
            ),
            {"pid": pid, "cid": cid},
        )
        await session.commit()

    # 打开当前正常会话
    ds = await _open_session(client, project)

    # 手动收束
    conclude_res = await client.post(f"/api/projects/{pid}/sessions/{ds['id']}/conclude")
    assert conclude_res.status_code == 200

    # 验证渲染闸门：孤儿会话已被清理，ready 为 True，missing 中绝不包含 session_active
    gate = (await client.get(f"/api/projects/{pid}/chapters/{cid}/render-gate")).json()
    assert "session_active" not in gate["missing"]
    assert gate["ready"] is True
