"""Bookshelf (PRD v1.3 §15.4) and resumable onboarding (§15.3).

These tests pin the behaviours the shelf promises: status badges come from a
real state machine, archive is reversible and never a delete, filters/sort are
server-side, and "继续写作" can locate the current chapter and restore the
unfinished Director session.
"""

from __future__ import annotations

import httpx
import pytest


async def _create(client: httpx.AsyncClient, **overrides) -> dict:
    payload = {
        "title": "雾港试作",
        "seed_idea": "一个停在十一点五十九分的钟楼。",
        "genre_primary": "suspense",
        "platform_id": "fanqie",
    }
    payload.update(overrides)
    response = await client.post("/api/projects", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


async def _shelf(client: httpx.AsyncClient, **params) -> list[dict]:
    response = await client.get("/api/projects", params=params)
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.asyncio
async def test_shelf_returns_card_fields(client: httpx.AsyncClient, project: dict):
    rows = await _shelf(client)
    assert len(rows) == 1
    book = rows[0]

    # Everything §15.4 wants on a card, derived server-side.
    assert book["status"] == "serializing"
    assert book["status_label"] == "连载中"
    assert book["genre_name"] == "悬疑"
    assert book["platform_name"] == "番茄小说"
    assert book["current_chapter_no"] == 1
    assert book["current_chapter_title"] == "停摆的钟"
    assert book["chapter_count"] == 1
    assert book["one_liner"]
    assert book["state_version"] == 0
    assert book["current_branch"] == 1
    assert book["word_count"] == 0  # nothing rendered yet
    assert book["overdue_foreshadows"] == 0
    assert book["setup_step"] == 0


@pytest.mark.asyncio
async def test_shelf_filters_search_and_sort(client: httpx.AsyncClient):
    await _create(client, title="雾港试作", genre_primary="suspense")
    await _create(
        client,
        title="赛博机修工",
        seed_idea="宗门与财阀共治的赛博修仙世界。",
        genre_primary="scifi",
    )

    assert len(await _shelf(client)) == 2

    by_title = await _shelf(client, q="赛博")
    assert [b["title"] for b in by_title] == ["赛博机修工"]

    by_genre = await _shelf(client, genre="suspense")
    assert [b["title"] for b in by_genre] == ["雾港试作"]

    assert len(await _shelf(client, q="不存在的书名")) == 0

    by_created = await _shelf(client, sort="created")
    assert [b["title"] for b in by_created] == ["赛博机修工", "雾港试作"]

    bad_sort = await client.get("/api/projects", params={"sort": "p.title; drop table"})
    assert bad_sort.status_code == 422


@pytest.mark.asyncio
async def test_rename_touches_only_the_title(client: httpx.AsyncClient, project: dict):
    pid = project["project"]["id"]

    response = await client.patch(f"/api/projects/{pid}", json={"title": "雾港：第十三声钟"})
    assert response.status_code == 200, response.text
    book = response.json()
    assert book["title"] == "雾港：第十三声钟"
    # Nothing else moved.
    assert book["state_version"] == 0
    assert book["status"] == "serializing"
    assert book["chapter_count"] == 1

    empty = await client.patch(f"/api/projects/{pid}", json={"title": "   "})
    assert empty.status_code == 422


@pytest.mark.asyncio
async def test_status_machine_pause_resume_finish(client: httpx.AsyncClient, project: dict):
    pid = project["project"]["id"]

    paused = await client.patch(f"/api/projects/{pid}", json={"status": "paused"})
    assert paused.status_code == 200, paused.text
    assert paused.json()["status_label"] == "已暂停"

    resumed = await client.patch(f"/api/projects/{pid}", json={"status": "serializing"})
    assert resumed.status_code == 200
    assert resumed.json()["status"] == "serializing"

    finished = await client.patch(f"/api/projects/{pid}", json={"status": "finished"})
    assert finished.status_code == 200
    assert finished.json()["status_label"] == "已完结"


@pytest.mark.asyncio
async def test_illegal_transition_is_rejected(client: httpx.AsyncClient):
    draft = await client.post(
        "/api/onboarding/drafts",
        json={"seed_idea": "一个能听见时间裂缝的调音师。", "genre_primary": "suspense"},
    )
    assert draft.status_code == 201, draft.text
    pid = draft.json()["id"]

    response = await client.patch(f"/api/projects/{pid}", json={"status": "paused"})
    assert response.status_code == 409
    body = response.json()["error"]
    assert body["code"] == "CONFLICT"
    assert body["details"] == {"from": "planning", "to": "paused"}


@pytest.mark.asyncio
async def test_archive_is_reversible_and_not_a_delete(client: httpx.AsyncClient, project: dict):
    pid = project["project"]["id"]

    archived = await client.patch(f"/api/projects/{pid}", json={"status": "archived"})
    assert archived.status_code == 200, archived.text
    assert archived.json()["archived_at"]

    # Gone from the default shelf, present in the archived partition.
    assert await _shelf(client) == []
    archived_rows = await _shelf(client, status="archived")
    assert [b["id"] for b in archived_rows] == [pid]

    # The workspace refuses archived books (no writes behind the author's back).
    blocked = await client.get(f"/api/projects/{pid}")
    assert blocked.status_code == 404

    restored = await client.post(f"/api/projects/{pid}/restore")
    assert restored.status_code == 200, restored.text
    assert restored.json()["status"] == "serializing"
    assert restored.json()["archived_at"] is None
    assert len(await _shelf(client)) == 1


@pytest.mark.asyncio
async def test_draft_setup_state_roundtrip(client: httpx.AsyncClient):
    created = await client.post(
        "/api/onboarding/drafts",
        json={
            "seed_idea": "一个能听见时间裂缝的调音师。",
            "title": "裂缝调音师",
            "genre_primary": "suspense",
            "platform_id": "fanqie",
            "step": 1,
        },
    )
    assert created.status_code == 201, created.text
    pid = created.json()["id"]
    assert created.json()["status"] == "planning"

    saved = await client.put(
        f"/api/projects/{pid}/setup",
        json={"step": 2, "drafts": {"idea": "一个能听见时间裂缝的调音师。", "note": "写了一半"}},
    )
    assert saved.status_code == 200, saved.text
    state = saved.json()["setup_state"]
    assert state["step"] == 2
    assert state["drafts"]["note"] == "写了一半"
    assert state["total_steps"] == 4

    # The shelf shows 「立项中 · 第 2 步」 and "继续写作" points back into the wizard.
    book = (await _shelf(client))[0]
    assert book["status"] == "planning"
    assert book["setup_step"] == 2

    resume = await client.get(f"/api/projects/{pid}/resume")
    assert resume.status_code == 200
    target = resume.json()
    assert target["kind"] == "wizard"
    assert target["setup_step"] == 2
    assert target["chapter_id"] is None


@pytest.mark.asyncio
async def test_setup_state_only_editable_while_planning(client: httpx.AsyncClient, project: dict):
    pid = project["project"]["id"]
    response = await client.put(f"/api/projects/{pid}/setup", json={"step": 3})
    assert response.status_code == 409
    assert response.json()["error"]["details"]["status"] == "serializing"


@pytest.mark.asyncio
async def test_complete_reuses_the_draft_row(client: httpx.AsyncClient):
    """Finishing the wizard must not leave an orphan 「立项中」 book behind."""
    seed = "赛博修仙机修工逆袭"
    draft = await client.post(
        "/api/onboarding/drafts",
        json={"seed_idea": seed, "genre_primary": "scifi", "platform_id": "fanqie"},
    )
    assert draft.status_code == 201
    pid = draft.json()["id"]

    analysis = (
        await client.post(
            "/api/onboarding/analyze",
            json={"idea": seed, "genre_primary": "scifi", "platform_id": "fanqie"},
        )
    ).json()
    bible = (
        await client.post(
            "/api/onboarding/generate-bible",
            json={
                "title": analysis["titles"][0],
                "seed_idea": seed,
                "genre_primary": "scifi",
                "platform_id": "fanqie",
                "golden_finger": analysis["golden_finger"],
                "protagonist_name": analysis["protagonist"]["name"],
            },
        )
    ).json()
    plan = (
        await client.post(
            "/api/onboarding/generate-plan",
            json={
                "title": analysis["titles"][0],
                "genre_primary": "scifi",
                "platform_id": "fanqie",
                "world_bible": bible,
                "characters": bible["characters"],
            },
        )
    ).json()

    done = await client.post(
        "/api/onboarding/complete",
        json={
            "title": analysis["titles"][0],
            "seed_idea": seed,
            "genre_primary": "scifi",
            "platform_id": "fanqie",
            "tone": analysis["tone"],
            "world_bible": bible,
            "characters": bible["characters"],
            "factions": bible["factions"],
            "plan": plan,
            "project_id": pid,
            "selling_points": analysis["selling_points"],
        },
    )
    assert done.status_code == 200, done.text
    assert done.json()["project_id"] == pid

    rows = await _shelf(client)
    assert len(rows) == 1, "draft row must be reused, not duplicated"
    book = rows[0]
    assert book["status"] == "serializing"
    assert book["setup_step"] == 0
    assert book["one_liner"]


@pytest.mark.asyncio
async def test_resume_points_at_current_chapter_and_session(
    client: httpx.AsyncClient, project: dict
):
    pid = project["project"]["id"]
    chapter_id = project["chapter_id"]

    # No session yet: resume still knows where to land.
    target = (await client.get(f"/api/projects/{pid}/resume")).json()
    assert target["kind"] == "workspace"
    assert target["chapter_id"] == chapter_id
    assert target["session_id"] is None

    session = await client.post(f"/api/projects/{pid}/chapters/{chapter_id}/sessions")
    assert session.status_code == 201, session.text
    session_id = session.json()["id"]

    target = (await client.get(f"/api/projects/{pid}/resume")).json()
    assert target["session_id"] == session_id


@pytest.mark.asyncio
async def test_active_session_restores_options(client: httpx.AsyncClient, project: dict):
    """§15.5: leaving the desk and coming back restores the same option batch."""
    pid = project["project"]["id"]
    chapter_id = project["chapter_id"]

    session = (await client.post(f"/api/projects/{pid}/chapters/{chapter_id}/sessions")).json()
    batch = (
        await client.post(f"/api/projects/{pid}/sessions/{session['id']}/options")
    ).json()
    # PRD 15.6：每轮 3 个选项卡 + 1 个自定义输入框。
    assert len(batch["options"]) == 3
    assert batch["state_version"] == session["base_state_version"]
    assert batch["round_no"] == 1

    restored = (
        await client.get(f"/api/projects/{pid}/chapters/{chapter_id}/session")
    ).json()
    assert restored["session"]["id"] == session["id"]
    assert len(restored["options"]) == 3
    assert restored["options_state_version"] == session["base_state_version"]
    assert restored["turn_no"] == 1
    assert restored["round_no"] == 1


@pytest.mark.asyncio
async def test_chapter_without_session_answers_empty(client: httpx.AsyncClient, project: dict):
    pid = project["project"]["id"]
    chapter_id = project["chapter_id"]

    response = await client.get(f"/api/projects/{pid}/chapters/{chapter_id}/session")
    assert response.status_code == 200
    body = response.json()
    assert body["session"] is None
    assert body["options"] == []
    assert body["options_state_version"] is None
