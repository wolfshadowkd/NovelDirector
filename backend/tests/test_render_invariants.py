"""Regression tests for the P0 findings in the render pipeline.

These cover the paths that could silently corrupt prose or take the API down:
adopting a take on a finalized chapter, empty model output, malformed reviewer
JSON, and render idempotency when the client sends no key.
"""

from __future__ import annotations

import pytest
from sqlalchemy import text

from app.db.session import fetch_all, fetch_one


async def _render(client, pid: str, cid: str):
    res = await client.post(f"/api/projects/{pid}/chapters/{cid}/render")
    assert res.status_code == 200, res.text
    return res.json()


async def _finalize(client, pid: str, cid: str):
    review = await client.post(f"/api/projects/{pid}/chapters/{cid}/review")
    assert review.status_code == 200, review.text
    fin = await client.post(f"/api/projects/{pid}/chapters/{cid}/finalize")
    assert fin.status_code == 200, fin.text
    return fin.json()


@pytest.mark.asyncio
async def test_adopt_take_on_finalized_chapter_is_rejected(client, project, session_factory):
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    rendered = await _render(client, pid, cid)
    original_content = rendered["chapter_version"]["content"]
    assert original_content

    plan = (await client.get(f"/api/projects/{pid}/plan")).json()
    beat = plan["beats"][0]
    takes = (
        await client.get(f"/api/projects/{pid}/chapters/{cid}/beats/{beat['id']}/takes")
    ).json()
    assert takes, "render should have created at least one take"
    run_id = takes[0]["run_id"]

    await _finalize(client, pid, cid)

    adopt = await client.put(
        f"/api/projects/{pid}/chapters/{cid}/beats/{beat['id']}/takes/{run_id}/adopt"
    )
    assert adopt.status_code == 409, adopt.text

    async with session_factory() as session:
        version = await fetch_one(
            session,
            "SELECT content, is_current FROM chapter_versions "
            "WHERE project_id = :pid AND chapter_id = :cid AND is_current",
            pid=pid,
            cid=cid,
        )
        chapter = await fetch_one(
            session,
            "SELECT status FROM chapters WHERE project_id = :pid AND id = :cid",
            pid=pid,
            cid=cid,
        )
    assert version["content"] == original_content
    assert chapter["status"] == "finalized"


@pytest.mark.asyncio
async def test_adopt_take_forks_instead_of_rewriting_history(client, project, session_factory):
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    await _render(client, pid, cid)
    plan = (await client.get(f"/api/projects/{pid}/plan")).json()
    beat = plan["beats"][0]
    takes = (
        await client.get(f"/api/projects/{pid}/chapters/{cid}/beats/{beat['id']}/takes")
    ).json()
    run_id = takes[0]["run_id"]

    async with session_factory() as session:
        before = await fetch_all(
            session,
            "SELECT id, version, is_current, content FROM chapter_versions "
            "WHERE project_id = :pid AND chapter_id = :cid ORDER BY version",
            pid=pid,
            cid=cid,
        )

    adopt = await client.put(
        f"/api/projects/{pid}/chapters/{cid}/beats/{beat['id']}/takes/{run_id}/adopt"
    )
    assert adopt.status_code == 200, adopt.text
    body = adopt.json()
    assert body["status"] == "adopted"

    async with session_factory() as session:
        after = await fetch_all(
            session,
            "SELECT id, version, is_current, content FROM chapter_versions "
            "WHERE project_id = :pid AND chapter_id = :cid ORDER BY version",
            pid=pid,
            cid=cid,
        )

    # Append-only: the old version still exists, unmoved, and is no longer current.
    assert len(after) == len(before) + 1
    old = next(row for row in after if row["id"] == before[0]["id"])
    assert old["content"] == before[0]["content"]
    assert old["is_current"] is False
    assert body["chapter_version"] == int(old["version"]) + 1

    # The adopted take is the current take for that Beat (same run id, not a copy).
    takes_after = (
        await client.get(f"/api/projects/{pid}/chapters/{cid}/beats/{beat['id']}/takes")
    ).json()
    adopted = next(row for row in takes_after if row["run_id"] == run_id)
    assert adopted["is_current"] is True


async def _commit_delta(client, pid: str, cid: str):
    """Drive one Director turn so BeatRenderSpecs exist (rerender needs them)."""
    session = (
        await client.post(f"/api/projects/{pid}/chapters/{cid}/sessions")
    ).json()
    options = (
        await client.post(f"/api/projects/{pid}/sessions/{session['id']}/options")
    ).json()["options"]
    selected = await client.post(
        f"/api/projects/{pid}/sessions/{session['id']}/select",
        json={"option_id": options[0]["id"]},
    )
    assert selected.status_code == 200, selected.text


@pytest.mark.asyncio
async def test_empty_model_output_is_an_error_not_placeholder_prose(
    client, project, session_factory, monkeypatch
):
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    await _commit_delta(client, pid, cid)
    cards = (
        await client.get(f"/api/projects/{pid}/chapters/{cid}/script-cards")
    ).json()
    beat = next(
        beat
        for scene in cards["scenes"]
        for beat in scene["beats"]
        if beat.get("spec_id")
    )

    from app.services.model_gateway import GatewayResponse
    from app.services.model_gateway import model_gateway as gateway

    async def empty_invoke(*args, **kwargs):
        return GatewayResponse(
            content="   ",
            parsed_json=None,
            node="narrator",
            provider="fake",
            model="empty-test",
            latency_ms=1,
        )

    monkeypatch.setattr(gateway, "invoke", empty_invoke)

    res = await client.post(
        f"/api/projects/{pid}/chapters/{cid}/beats/{beat['beat_id']}/rerender",
        json={"style_preference": "more_action"},
    )
    assert res.status_code == 422, res.text

    async with session_factory() as session:
        versions = await fetch_all(
            session,
            "SELECT content FROM chapter_versions WHERE project_id = :pid "
            "AND chapter_id = :cid",
            pid=pid,
            cid=cid,
        )
    assert versions == []
    assert all("风暴在暗中汇聚" not in row["content"] for row in versions)


@pytest.mark.asyncio
async def test_malformed_reviewer_json_degrades_instead_of_500(
    client, project, monkeypatch
):
    pid = project["project"]["id"]
    cid = project["chapter_id"]
    await _render(client, pid, cid)

    from app.services.model_gateway import GatewayResponse
    from app.services.model_gateway import model_gateway as gateway

    async def malformed_invoke(*args, **kwargs):
        return GatewayResponse(
            content='{"dimensions": {"hook": "oops"}}',
            parsed_json={"dimensions": {"hook": "oops"}},
            node="reviewer",
            provider="fake",
            model="malformed-test",
            latency_ms=1,
        )

    monkeypatch.setattr(gateway, "invoke", malformed_invoke)

    res = await client.post(f"/api/projects/{pid}/chapters/{cid}/review")
    assert res.status_code == 200, res.text
    report = res.json()["report"]
    assert report["total_score"] is not None
    assert report["hard_checks"]["state_version_matches"] is True
    assert report["hard_checks"]["chapter_length"]["in_range"] is True


@pytest.mark.asyncio
async def test_render_without_idempotency_header_is_deterministic(
    client, project, session_factory
):
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    first = await _render(client, pid, cid)
    second = await _render(client, pid, cid)

    assert second["replay"] is True
    assert second["chapter_version"]["id"] == first["chapter_version"]["id"]

    async with session_factory() as session:
        count = await fetch_one(
            session,
            "SELECT count(*) AS n FROM chapter_versions "
            "WHERE project_id = :pid AND chapter_id = :cid",
            pid=pid,
            cid=cid,
        )
        jobs = await fetch_one(
            session,
            "SELECT count(*) AS n FROM render_jobs "
            "WHERE project_id = :pid AND chapter_id = :cid AND job_type = 'render_chapter'",
            pid=pid,
            cid=cid,
        )
    assert count["n"] == 1
    assert jobs["n"] == 1


@pytest.mark.asyncio
async def test_background_render_is_pollable(client, project):
    """`?background=true` must return a job id the UI can poll to completion."""
    import asyncio

    pid = project["project"]["id"]
    cid = project["chapter_id"]

    started = await client.post(
        f"/api/projects/{pid}/chapters/{cid}/render?background=true",
        headers={"X-Idempotency-Key": "bg-render-1"},
    )
    assert started.status_code == 200, started.text
    body = started.json()
    assert body["queued"] is True
    assert body["beats_total"] >= 1
    job_id = body["render_job_id"]

    job: dict = {}
    for _ in range(200):
        job = (
            await client.get(f"/api/projects/{pid}/chapters/{cid}/render-jobs/{job_id}")
        ).json()
        if job["status"] in {"succeeded", "failed", "cancelled"}:
            break
        await asyncio.sleep(0.02)

    assert job["status"] == "succeeded", job
    assert job["chapter_version_id"]
    assert job["beats_done"] == job["beats_total"]
    assert job["progress"] == 1.0

    versions = (await client.get(f"/api/projects/{pid}/chapters/{cid}/versions")).json()
    assert any(v["id"] == job["chapter_version_id"] for v in versions)


@pytest.mark.asyncio
async def test_second_render_for_same_key_is_rejected_while_running(
    client, project, session_factory
):
    """A retry must not start a second render for the same logical request."""
    from sqlalchemy import text

    pid = project["project"]["id"]
    cid = project["chapter_id"]

    async with session_factory() as session:
        await session.execute(
            text(
                """
                INSERT INTO render_jobs
                    (project_id, chapter_id, job_type, status, attempt,
                     idempotency_key, payload)
                VALUES (:pid, :cid, 'render_chapter', 'running', 1,
                        'render:in-flight', '{"beats_total": 3, "beats_done": 1}'::jsonb)
                """
            ),
            {"pid": pid, "cid": cid},
        )
        await session.commit()

    res = await client.post(
        f"/api/projects/{pid}/chapters/{cid}/render",
        headers={"X-Idempotency-Key": "in-flight"},
    )
    assert res.status_code == 409, res.text
    assert "already in progress" in res.json()["error"]["message"]


@pytest.mark.asyncio
async def test_failed_render_retry_reuses_the_job_row(client, project, session_factory):
    """A failed attempt must not poison its idempotency key forever."""
    from sqlalchemy import text

    pid = project["project"]["id"]
    cid = project["chapter_id"]

    async with session_factory() as session:
        await session.execute(
            text(
                """
                INSERT INTO render_jobs
                    (project_id, chapter_id, job_type, status, attempt,
                     idempotency_key, payload, last_error)
                VALUES (:pid, :cid, 'render_chapter', 'failed', 1,
                        'render:retry-me', '{"beats_total": 3, "beats_done": 0, "error": "generation_failed"}'::jsonb,
                        'generation_failed')
                """
            ),
            {"pid": pid, "cid": cid},
        )
        await session.commit()

    res = await client.post(
        f"/api/projects/{pid}/chapters/{cid}/render",
        headers={"X-Idempotency-Key": "retry-me"},
    )
    assert res.status_code == 200, res.text
    assert res.json()["replay"] is False

    async with session_factory() as session:
        jobs = await fetch_all(
            session,
            "SELECT status, attempt FROM render_jobs "
            "WHERE project_id = :pid AND idempotency_key = 'render:retry-me'",
            pid=pid,
        )
    assert len(jobs) == 1
    assert jobs[0]["status"] == "succeeded"
    assert jobs[0]["attempt"] == 2


@pytest.mark.asyncio
async def test_aborted_render_never_leaves_the_job_running(
    project, session_factory, monkeypatch
):
    """A render that dies after the generation loop must not become unretryable."""
    from app.services import render as render_service

    pid = project["project"]["id"]
    cid = project["chapter_id"]

    async with session_factory() as session:
        job = await fetch_one(
            session,
            """
            INSERT INTO render_jobs
                (project_id, chapter_id, job_type, status, attempt,
                 idempotency_key, payload)
            VALUES (:pid, :cid, 'render_chapter', 'running', 1,
                    'render:stuck', '{"beats_total": 1, "beats_done": 0}'::jsonb)
            RETURNING id
            """,
            pid=pid,
            cid=cid,
        )
        await session.commit()
    job_id = str(job["id"])

    async def _boom(*args, **kwargs):
        raise RuntimeError("chapter became immutable while persisting")

    monkeypatch.setattr(render_service, "_execute_render", _boom)

    async with session_factory() as session:
        with pytest.raises(RuntimeError):
            await render_service._run_render_job(
                session, pid, cid, "00000000-0000-0000-0000-000000000001",
                {"job": {"id": job_id}},
            )

    async with session_factory() as session:
        row = await fetch_one(
            session,
            "SELECT status, payload FROM render_jobs WHERE id = :jid",
            jid=job_id,
        )
    # `running` here would make every retry answer 409 "already in progress".
    assert row["status"] == "failed"
    assert row["payload"]["error"] == "render_aborted"


@pytest.mark.asyncio
async def test_second_key_for_an_active_chapter_render_is_409_not_500(
    client, project, session_factory
):
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    async with session_factory() as session:
        await session.execute(
            text(
                """
                INSERT INTO render_jobs
                    (project_id, chapter_id, job_type, status, attempt,
                     idempotency_key, payload)
                VALUES (:pid, :cid, 'render_chapter', 'running', 1,
                        'render:someone-else', '{"beats_total": 1}'::jsonb)
                """
            ),
            {"pid": pid, "cid": cid},
        )
        await session.commit()

    res = await client.post(
        f"/api/projects/{pid}/chapters/{cid}/render",
        headers={"X-Idempotency-Key": "my-own-key"},
    )
    assert res.status_code == 409, res.text
    assert res.json()["error"]["details"]["status"] == "running"
