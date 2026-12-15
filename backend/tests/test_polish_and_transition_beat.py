import pytest
from sqlalchemy import text

from app.db.session import fetch_all, fetch_one
from app.services.common import count_words


@pytest.mark.asyncio
async def test_chapter_polish_flow_and_immutability(client, project, session_factory):
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    # 1. Direct Polish before render fails because no current version exists
    fail_polish = await client.post(
        f"/api/projects/{pid}/chapters/{cid}/polish",
        json={"content": "修改后的正文段落"},
    )
    assert fail_polish.status_code == 404

    # 2. Render initial chapter version (v1)
    render_res = await client.post(f"/api/projects/{pid}/chapters/{cid}/render")
    assert render_res.status_code == 200
    v1_body = render_res.json()["chapter_version"]
    assert v1_body["version"] == 1
    assert v1_body["is_current"] is True

    # 3. Direct Polish by author (creating v2, keeping v1 in history)
    polished_text = v1_body["content"] + "\n\n【作者手工润色】月色更浓，雾气中隐约传来钟声。"
    polish_res = await client.post(
        f"/api/projects/{pid}/chapters/{cid}/polish",
        json={"content": polished_text, "reason": "polish_typos_and_atmosphere"},
    )
    assert polish_res.status_code == 200, polish_res.text
    res_data = polish_res.json()
    v2 = res_data["chapter_version"]
    assert v2["version"] == 2
    assert v2["is_current"] is True
    assert v2["source"] == "polish"
    assert v2["word_count"] == count_words(polished_text)
    # 事实校验必须真的跑过并给出结论（`>= 0` 这种断言在空数组上永远成立，
    # 等于没校验 —— v1.3.2 review P0-1）。本用例没有提交过 Delta，所以这里
    # 只校验返回结构；有事实的拒绝路径见 test_polish_rejects_dropped_fact。
    facts_check = res_data["facts_check"]
    assert facts_check["passed"] is True
    assert facts_check["scope"] == "document"
    assert isinstance(facts_check["total_facts"], int)
    assert facts_check["missing_facts"] == []

    # Verify v1 is now not current in database
    async with session_factory() as session:
        v1_db = await fetch_one(
            session,
            "SELECT version, is_current FROM chapter_versions WHERE id = :id",
            id=v1_body["id"],
        )
        assert v1_db["is_current"] is False

    # 4. Finalize chapter
    await client.post(f"/api/projects/{pid}/chapters/{cid}/review")
    fin = await client.post(f"/api/projects/{pid}/chapters/{cid}/finalize")
    assert fin.status_code == 200

    # 5. Direct polish after finalize is strictly rejected (immutability rule)
    post_fin_polish = await client.post(
        f"/api/projects/{pid}/chapters/{cid}/polish",
        json={"content": "尝试在定稿后偷改正文"},
    )
    assert post_fin_polish.status_code == 409


@pytest.mark.asyncio
async def test_transition_beat_creation_flow(client, project, session_factory):
    from sqlalchemy import text

    pid = project["project"]["id"]
    cid = project["chapter_id"]

    # 1. Add transition beat
    res = await client.post(
        f"/api/projects/{pid}/chapters/{cid}/beats/transition",
        json={
            "summary": "晨雾弥漫，街巷一片死寂，林昭独自在石板路上踱步，回忆起昨夜的警告。",
        },
    )
    assert res.status_code == 200, res.text
    beat = res.json()
    assert beat["beat_type"] == "transition"
    transition_id = beat["id"]

    async def current_spec(db):
        return await fetch_one(
            db,
            "SELECT id, spec_version, spec FROM beat_render_specs "
            "WHERE project_id = :pid AND beat_id = :bid AND is_current",
            pid=pid,
            bid=transition_id,
        )

    # 2. Verify Spec has empty facts_to_present (no state delta contamination)
    async with session_factory() as db:
        spec = await current_spec(db)
    assert spec is not None
    spec_data = spec["spec"]
    assert spec_data["facts_to_present"] == []
    assert spec_data["focus"] == "atmosphere_transition"
    authored_spec_id = spec["id"]

    # 3. 衔接拍子按「本章 seq + 1」挂在场景末尾，正是 `_presentation_beat`
    #    「本场最后一个 Beat」的默认落点。提交一笔 Delta 后它必须既不接收
    #    事实、也不被 Spec 重建覆盖（review #11 的真实缺口）。
    characters = {
        row["name"]: row
        for row in (await client.get(f"/api/projects/{pid}/state")).json()["characters"]
    }
    commit = await client.post(
        f"/api/projects/{pid}/deltas",
        json={
            "draft": {
                "source": "user_custom",
                "chapter_id": cid,
                "scene_id": beat["scene_id"],
                "summary": "林昭在雾中摸到钟楼门口，发现门锁已经被人换过",
                "items": [
                    {
                        "seq": 1,
                        "entity_type": "character",
                        "entity_id": characters["林昭"]["id"],
                        "field": "current_goal",
                        "to_value": "先查清钟楼门锁是谁换的",
                        "reason": "雾中勘察钟楼门锁",
                    }
                ],
            }
        },
    )
    assert commit.status_code == 200, commit.text
    delta_id = commit.json()["delta_id"]

    async with session_factory() as db:
        linked = await fetch_all(
            db,
            """
            SELECT beat_id FROM beat_delta_items
            WHERE project_id = :pid
              AND delta_item_id IN (SELECT id FROM delta_items WHERE delta_id = :did)
            """,
            pid=pid,
            did=delta_id,
        )
        spec = await current_spec(db)
    assert linked, "提交的明细必须被分配到某个 Beat"
    assert all(str(row["beat_id"]) != transition_id for row in linked)
    assert spec["id"] == authored_spec_id, "衔接拍子的 Spec 不应被重建"
    assert spec["spec"]["facts_to_present"] == []
    assert spec["spec"]["focus"] == "atmosphere_transition"

    # 4. 提交管线断言：一旦有事实被挂到衔接拍子，提交必须直接失败，而不是
    #    静默地把状态变更渲染到一个「只写氛围」的拍子上。
    async with session_factory() as db:
        item = await fetch_one(
            db,
            "SELECT id FROM delta_items WHERE delta_id = :did ORDER BY seq LIMIT 1",
            did=delta_id,
        )
        await db.execute(
            text(
                """
                INSERT INTO beat_delta_items
                    (beat_id, delta_item_id, mode, is_primary, project_id, chapter_id)
                VALUES (:bid, :diid, 'mention', FALSE, :pid, :cid)
                ON CONFLICT (beat_id, delta_item_id) DO NOTHING
                """
            ),
            {"bid": transition_id, "diid": str(item["id"]), "pid": pid, "cid": cid},
        )
        await db.commit()

    blocked = await client.post(
        f"/api/projects/{pid}/deltas",
        json={
            "draft": {
                "source": "user_custom",
                "chapter_id": cid,
                "scene_id": beat["scene_id"],
                "summary": "林昭把门锁的划痕记在心里",
                "items": [
                    {
                        "seq": 1,
                        "entity_type": "character",
                        "entity_id": characters["林昭"]["id"],
                        "field": "current_goal",
                        "to_value": "把门锁划痕画下来",
                        "reason": "记下门锁划痕",
                    }
                ],
            }
        },
    )
    assert blocked.status_code == 422, blocked.text
    assert "transition beat must not carry facts" in blocked.text


@pytest.mark.asyncio
async def test_unparseable_review_is_an_error_not_a_zero_score_report(
    client, project, session_factory, monkeypatch
):
    """审稿模型两次都给不出可解析的评分 → 报错，不写一份全 0 分的假报告。

    旧行为是伪造 `ReviewScores(dimensions 全 0, total_score=0)` 再加一条
    `model_degraded` 硬检查写进 `review_reports`：作者在历史里看到一条「审稿
    记录」，里面没有一个数字来自模型。
    """
    from types import SimpleNamespace

    from app.core.model_config import model_config_manager
    from app.services import render as render_service
    from app.services.chapter_execution import _EXECUTION_STATE_CACHE
    from app.services.model_gateway import GatewayResponse

    pid = project["project"]["id"]
    cid = project["chapter_id"]

    rendered = await client.post(f"/api/projects/{pid}/chapters/{cid}/render")
    assert rendered.status_code == 200, rendered.text

    async def garbage(**kwargs):
        return GatewayResponse(
            content="抱歉，这一章我评不了。",
            parsed_json=None,
            node="reviewer",
            provider="openai_compatible",
            model="stub",
            latency_ms=1,
        )

    _EXECUTION_STATE_CACHE.pop(f"{pid}:{cid}", None)
    monkeypatch.setattr(
        model_config_manager,
        "get_config",
        lambda: SimpleNamespace(provider="openai_compatible"),
    )
    monkeypatch.setattr(render_service.model_gateway, "invoke", garbage)

    response = await client.post(f"/api/projects/{pid}/chapters/{cid}/review")
    assert response.status_code == 422, response.text
    assert "审稿模型两次" in response.text

    async with session_factory() as session:
        rows = (
            await session.execute(
                text("SELECT count(*) FROM review_reports WHERE chapter_id = :cid"),
                {"cid": cid},
            )
        ).scalar_one()
    assert rows == 0, "模型没评过就不该留下审稿记录"



@pytest.mark.asyncio
async def test_polish_rejects_dropped_fact(client, project, session_factory):
    """FR-REN-05: deleting a planned fact must be rejected and located per Beat."""
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    session = (await client.post(f"/api/projects/{pid}/chapters/{cid}/sessions")).json()
    options = (
        await client.post(f"/api/projects/{pid}/sessions/{session['id']}/options")
    ).json()["options"]
    select = await client.post(
        f"/api/projects/{pid}/sessions/{session['id']}/select",
        json={"option_id": options[0]["id"]},
    )
    assert select.status_code == 200, select.text
    assert select.json()["spec_ids"]

    conclude = await client.post(f"/api/projects/{pid}/sessions/{session['id']}/conclude")
    assert conclude.status_code == 200, conclude.text

    render = await client.post(f"/api/projects/{pid}/chapters/{cid}/render")
    assert render.status_code == 200, render.text

    async with session_factory() as db:
        runs = await fetch_all(
            db,
            """
            SELECT r.beat_id, r.content
            FROM beat_render_runs r
            JOIN beats b ON b.id = r.beat_id
            JOIN scenes sc ON sc.id = b.scene_id
            WHERE r.project_id = :pid AND r.chapter_id = :cid AND r.is_current
            ORDER BY sc.seq, b.seq
            """,
            pid=pid,
            cid=cid,
        )
        specs = await fetch_all(
            db,
            "SELECT beat_id, spec FROM beat_render_specs "
            "WHERE project_id = :pid AND chapter_id = :cid AND is_current",
            pid=pid,
            cid=cid,
        )

    facts_by_beat = {
        str(row["beat_id"]): (row["spec"] or {}).get("facts_to_present") or []
        for row in specs
    }
    assert any(facts_by_beat.values()), "fixture must produce at least one planned fact"
    target_index = next(
        index for index, run in enumerate(runs) if facts_by_beat.get(str(run["beat_id"]))
    )
    target_beat = str(runs[target_index]["beat_id"])

    segments = [run["content"] for run in runs]
    segments[target_index] = "……"
    dropped = "\n\n".join(segments)

    res = await client.post(
        f"/api/projects/{pid}/chapters/{cid}/polish",
        json={"content": dropped, "reason": "delete_a_paragraph"},
    )
    assert res.status_code == 422, res.text
    details = res.json()["error"]["details"]
    assert details["scope"] == "document"
    assert details["violations"][0]["beat_id"] == target_beat
    assert details["violations"][0]["reason"] == "missing"

    # Rejected edit must not create a version.
    versions = (await client.get(f"/api/projects/{pid}/chapters/{cid}/versions")).json()
    assert len(versions) == 1
