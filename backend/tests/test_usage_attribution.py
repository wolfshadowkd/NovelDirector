"""成本归因：每一拍的调用能追到 usage 行，失败的调用也要留下痕迹。

改这一块的原因是两条真实缺口：`beat_render_runs.usage_record_id` 一直是 NULL
（网关从不回填 id），以及模型报错且未开降级时整次调用在 `usage_records` 里
完全不存在——成本报表既算不出单拍成本，也看不到失败率。
"""

from __future__ import annotations

import httpx
import pytest

from app.core.model_config import model_config_manager
from app.db.session import fetch_all, fetch_one
from app.services import model_gateway


@pytest.mark.asyncio
async def test_every_beat_run_links_to_its_own_usage_row(
    client, project, session_factory
):
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    rendered = await client.post(f"/api/projects/{pid}/chapters/{cid}/render")
    assert rendered.status_code == 200, rendered.text

    async with session_factory() as session:
        runs = await fetch_all(
            session,
            """
            SELECT r.beat_id, r.usage_record_id, u.node, u.render_job_id,
                   u.input_tokens, u.output_tokens
            FROM beat_render_runs r
            JOIN usage_records u ON u.id = r.usage_record_id
            WHERE r.project_id = :pid AND r.chapter_id = :cid AND r.is_current
            """,
            pid=pid,
            cid=cid,
        )
        beats = await fetch_one(
            session,
            "SELECT count(*) AS n FROM beats WHERE project_id = :pid AND chapter_id = :cid",
            pid=pid,
            cid=cid,
        )

    # One run per Beat, each pointing at the exact usage row of that call.
    assert len(runs) == int(beats["n"])
    assert len({row["usage_record_id"] for row in runs}) == len(runs)
    assert {row["node"] for row in runs} == {"narrator"}
    assert all(row["render_job_id"] for row in runs)


@pytest.mark.asyncio
async def test_failed_model_call_is_metered_with_zero_output(
    project, session_factory
):
    """No fallback configured: the call fails, but the attempt must be visible."""
    pid = project["project"]["id"]
    before = model_config_manager.get_config()

    model_config_manager.update_config(
        {
            "provider": "local",
            # Nothing listens on port 1: connection refused, fast and offline.
            "base_url": "http://127.0.0.1:1/v1",
            "api_key": "test",
            "model": "unreachable-test-model",
            "timeout": 2.0,
            "fallback_to_fake": False,
        }
    )

    try:
        async with session_factory() as session:
            with pytest.raises(httpx.ConnectError):
                await model_gateway.model_gateway.invoke(
                    node="narrator",
                    messages=[{"role": "user", "content": "写一段测试正文"}],
                    project_id=pid,
                    user_id="00000000-0000-0000-0000-000000000001",
                    session=session,
                    prompt_template="beat_render",
                    prompt_version="v1",
                )

            row = await fetch_one(
                session,
                """
                SELECT node, model, provider, output_tokens, input_tokens, schema_ok,
                       render_job_id, request_id
                FROM usage_records
                WHERE project_id = :pid
                ORDER BY id DESC LIMIT 1
                """,
                pid=pid,
            )
    finally:
        model_config_manager.update_config(before.model_dump())

    assert row is not None, "a failed call must still write a usage row"
    assert row["node"] == "narrator"
    assert row["model"] == "unreachable-test-model"
    assert row["output_tokens"] == 0
    assert row["input_tokens"] > 0
    assert row["schema_ok"] is False
    assert row["request_id"], "the failure row must be traceable in the LLM log"
