"""Render-job lifecycle: 看得见、停得掉、锁得回。

后台渲染跑在**进程内**的 asyncio task 上，所以 `uvicorn --reload`、崩溃、热更
都会让 worker 消失而 `render_jobs` 行停在 `running`。那一行同时被
`uq_render_jobs_active_chapter` 这个部分唯一索引认作「本章正在渲染」，于是：

* 前端拿不到任务状态（job_id 只存在内存里）；
* 前端没有终止入口（接口都不存在）；
* 任何新的渲染请求都被 409 "a render is already in progress for this chapter"
  挡回去，而实际上根本没有 LLM 在跑。

这组测试锁住三条出口：`GET /render-job`（找回状态）、心跳超时自动回收、
`POST /render-jobs/{id}/cancel`（作者主动终止）。
"""

from __future__ import annotations

import pytest

from app.db.session import fetch_one


async def _insert_job(session_factory, pid: str, cid: str, **overrides) -> str:
    """插一条渲染任务行，`age_seconds` 用来伪造心跳时间。"""
    status = overrides.get("status", "running")
    key = overrides.get("key", "render:lifecycle")
    age = overrides.get("age_seconds", 0)
    payload = overrides.get("payload", '{"beats_total": 6, "beats_done": 4}')
    async with session_factory() as session:
        row = await fetch_one(
            session,
            """
            INSERT INTO render_jobs
                (project_id, chapter_id, job_type, status, attempt,
                 idempotency_key, payload, updated_at)
            VALUES (:pid, :cid, 'render_chapter', :status, 1, :key,
                    CAST(:payload AS JSONB),
                    now() - make_interval(secs => :age))
            RETURNING id
            """,
            pid=pid,
            cid=cid,
            status=status,
            key=key,
            payload=payload,
            age=age,
        )
        await session.commit()
    return str(row["id"])


@pytest.mark.asyncio
async def test_latest_render_job_is_null_before_any_render(client, project):
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    res = await client.get(f"/api/projects/{pid}/chapters/{cid}/render-job")
    assert res.status_code == 200, res.text
    assert res.json() == {"job": None}


@pytest.mark.asyncio
async def test_stale_running_job_is_reaped_and_unlocks_the_chapter(
    client, project, session_factory
):
    """没有心跳的 running 任务必须被自动回收，否则整章永远锁死。"""
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    # 十分钟没动过：远超 RENDER_JOB_STALE_SECONDS 的 300 秒。
    job_id = await _insert_job(
        session_factory, pid, cid, key="render:ghost", age_seconds=600
    )

    res = await client.get(f"/api/projects/{pid}/chapters/{cid}/render-job")
    assert res.status_code == 200, res.text
    job = res.json()["job"]
    assert job["render_job_id"] == job_id
    # 轮询顺手自愈：作者刷新页面看到的是「失败 + 原因」，不是永远转圈。
    assert job["status"] == "failed"
    assert job["error"].startswith("worker_lost")
    assert job["beats_done"] == 4
    assert job["beats_total"] == 6
    assert job["stale_after_seconds"] > 0

    # 回收必须真的落盘：只读路由的 session 关闭时会回滚，若这里不提交，
    # 响应看起来是 failed、库里还是 running，下一次渲染继续被锁死。
    async with session_factory() as session:
        row = await fetch_one(
            session, "SELECT status, last_error FROM render_jobs WHERE id = :jid", jid=job_id
        )
    assert row["status"] == "failed"
    assert row["last_error"].startswith("worker_lost")

    # 锁已经释放，新的渲染请求不再被 409 挡住。
    started = await client.post(
        f"/api/projects/{pid}/chapters/{cid}/render",
        headers={"X-Idempotency-Key": "after-ghost"},
    )
    assert started.status_code == 200, started.text


@pytest.mark.asyncio
async def test_fresh_running_job_is_reported_live_and_still_blocks(
    client, project, session_factory
):
    """心跳还新鲜的任务不能被误杀：真实在跑的任务必须继续拦住第二次渲染。"""
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    job_id = await _insert_job(
        session_factory, pid, cid, key="render:alive", age_seconds=5
    )

    res = await client.get(f"/api/projects/{pid}/chapters/{cid}/render-job")
    job = res.json()["job"]
    assert job["render_job_id"] == job_id
    assert job["status"] == "running"
    assert job["updated_at"]

    blocked = await client.post(
        f"/api/projects/{pid}/chapters/{cid}/render",
        headers={"X-Idempotency-Key": "a-different-key"},
    )
    assert blocked.status_code == 409, blocked.text
    assert "already in progress" in blocked.json()["error"]["message"]


@pytest.mark.asyncio
async def test_cancel_releases_the_chapter_lock(client, project, session_factory):
    """作者主动终止：立刻释放锁，不必等 5 分钟心跳超时。"""
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    job_id = await _insert_job(
        session_factory, pid, cid, key="render:cancel-me", age_seconds=5
    )

    res = await client.post(
        f"/api/projects/{pid}/chapters/{cid}/render-jobs/{job_id}/cancel"
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["status"] == "cancelled"
    assert body["error"] == "cancelled_by_author"

    # 状态面板能读回终止态。
    latest = (
        await client.get(f"/api/projects/{pid}/chapters/{cid}/render-job")
    ).json()["job"]
    assert latest["status"] == "cancelled"

    # 锁已释放：同一章可以立刻重新开始渲染。
    started = await client.post(
        f"/api/projects/{pid}/chapters/{cid}/render",
        headers={"X-Idempotency-Key": "after-cancel"},
    )
    assert started.status_code == 200, started.text

    async with session_factory() as session:
        row = await fetch_one(
            session,
            "SELECT status FROM render_jobs WHERE project_id = :pid AND chapter_id = :cid "
            "AND beat_id IS NULL AND status IN ('queued', 'running')",
            pid=pid,
            cid=cid,
        )
    assert row is None


@pytest.mark.asyncio
async def test_cancel_a_finished_job_is_conflict(client, project, session_factory):
    """已经成功的任务没有「终止」可言，不能把成功改写成终止。"""
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    job_id = await _insert_job(
        session_factory,
        pid,
        cid,
        status="succeeded",
        key="render:done",
        payload='{"beats_total": 6, "beats_done": 6, "word_count": 3200}',
    )

    res = await client.post(
        f"/api/projects/{pid}/chapters/{cid}/render-jobs/{job_id}/cancel"
    )
    assert res.status_code == 409, res.text

    async with session_factory() as session:
        row = await fetch_one(
            session, "SELECT status FROM render_jobs WHERE id = :jid", jid=job_id
        )
    assert row["status"] == "succeeded"


@pytest.mark.asyncio
async def test_cancel_unknown_job_is_404(client, project):
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    res = await client.post(
        f"/api/projects/{pid}/chapters/{cid}/render-jobs/"
        "00000000-0000-0000-0000-0000000000ff/cancel"
    )
    assert res.status_code == 404, res.text


@pytest.mark.asyncio
async def test_render_job_view_exposes_heartbeat_fields(client, project, session_factory):
    """面板要显示「上次心跳多久前」，所以 `updated_at` 与阈值必须一起下发。"""
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    job_id = await _insert_job(session_factory, pid, cid, key="render:fields")
    body = (
        await client.get(f"/api/projects/{pid}/chapters/{cid}/render-jobs/{job_id}")
    ).json()

    for field in (
        "render_job_id",
        "status",
        "beats_done",
        "beats_total",
        "progress",
        "created_at",
        "updated_at",
        "stale_after_seconds",
    ):
        assert field in body, body
    assert body["progress"] == pytest.approx(4 / 6)
    # 未完成的 job 没有版本，前端据此不切正文。
    assert body["chapter_version_id"] is None


@pytest.mark.asyncio
async def test_rolled_back_job_row_still_reports_its_error(client, project, session_factory):
    """`payload.error` 优先于 `last_error`：生成期失败要给作者看具体原因。"""
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    job_id = await _insert_job(
        session_factory,
        pid,
        cid,
        status="failed",
        key="render:bad",
        payload='{"beats_total": 6, "beats_done": 2, "error": "generation_failed"}',
    )

    body = (
        await client.get(f"/api/projects/{pid}/chapters/{cid}/render-jobs/{job_id}")
    ).json()
    assert body["status"] == "failed"
    assert body["error"] == "generation_failed"
    assert body["beats_done"] == 2
