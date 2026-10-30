from __future__ import annotations

import httpx
import pytest

from app.core.logging import log_llm_interaction
from app.core.model_config import model_config_manager


@pytest.mark.asyncio
async def test_model_config_endpoints(client: httpx.AsyncClient):
    # 1. Get current config
    res = await client.get("/api/model-config")
    assert res.status_code == 200
    data = res.json()
    assert "provider" in data
    assert "base_url" in data
    assert "model" in data

    # 2. Update config
    update_payload = {
        "provider": "local",
        "base_url": "http://127.0.0.1:11434/v1",
        "model": "qwen2.5:7b",
        "temperature": 0.8,
        "fallback_to_fake": True,
    }
    res = await client.put("/api/model-config", json=update_payload)
    assert res.status_code == 200
    updated = res.json()
    assert updated["provider"] == "local"
    assert updated["model"] == "qwen2.5:7b"
    assert updated["temperature"] == 0.8

    # 3. Test connection (to local endpoint - returns diagnostic response cleanly)
    res = await client.post("/api/model-config/test", json={"base_url": "http://127.0.0.1:11434/v1"})
    assert res.status_code == 200
    test_res = res.json()
    assert "ok" in test_res
    assert "latency_ms" in test_res
    assert "message" in test_res

    # Reset back to fake for unit tests
    model_config_manager.update_config({"provider": "fake", "fallback_to_fake": True})


@pytest.mark.asyncio
async def test_llm_logging_system(client: httpx.AsyncClient):
    # Log a mock interaction directly
    log_llm_interaction(
        node="actor",
        provider="local",
        model="qwen2.5:7b",
        base_url="http://127.0.0.1:11434/v1",
        messages=[{"role": "user", "content": "测试Prompt输入"}],
        raw_content="测试生成的试演输出文本",
        latency_ms=125,
        input_tokens=15,
        output_tokens=30,
        status="SUCCESS",
    )

    # Query LLM logs
    res = await client.get("/api/logs/llm?limit=10")
    assert res.status_code == 200
    logs = res.json()
    assert len(logs) >= 1
    latest = logs[0]
    assert latest["node"] == "actor"
    assert latest["input"]["messages"][0]["content"] == "测试Prompt输入"
    assert latest["output"]["raw_content"] == "测试生成的试演输出文本"
    assert latest["metrics"]["latency_ms"] == 125
    assert latest["status"] == "SUCCESS"

    # Query System logs
    res = await client.get("/api/logs/system?limit=20")
    assert res.status_code == 200
    sys_logs = res.json()
    assert isinstance(sys_logs, list)


@pytest.mark.asyncio
async def test_e2e_llm_io_logging_on_workflow(client: httpx.AsyncClient, project: dict):
    """Verifies that full workflow (Director preview, render, review) logs LLM input & output."""
    pid = project["project"]["id"]

    # List chapters and start session
    res = await client.get(f"/api/projects/{pid}/chapters")
    cid = res.json()[0]["id"]
    res = await client.post(f"/api/projects/{pid}/chapters/{cid}/sessions")
    sid = res.json()["id"]

    # Generate options
    res = await client.post(f"/api/projects/{pid}/sessions/{sid}/options")
    oid = res.json()["options"][0]["id"]

    # Actor Preview (invokes model_gateway and logs input + output)
    res = await client.post(f"/api/projects/{pid}/options/{oid}/preview")
    assert res.status_code == 200
    preview_text = res.json()["text"]
    assert len(preview_text) > 0

    # Check that Actor invocation was logged
    res = await client.get(f"/api/logs/llm?node=actor&project_id={pid}")
    assert res.status_code == 200
    actor_logs = res.json()
    assert len(actor_logs) >= 1
    assert "选项标题" in actor_logs[0]["input"]["messages"][1]["content"]
    assert actor_logs[0]["output"]["raw_content"] == preview_text

    # Conclude session to unlock render gate
    await client.post(f"/api/projects/{pid}/sessions/{sid}/conclude")

    # Render chapter (invokes Narrator node)
    res = await client.post(f"/api/projects/{pid}/chapters/{cid}/render")
    assert res.status_code == 200

    # Check Narrator logs
    res = await client.get(f"/api/logs/llm?node=narrator&project_id={pid}")
    assert res.status_code == 200
    narrator_logs = res.json()
    assert len(narrator_logs) >= 1
    assert "BeatRenderSpec" in narrator_logs[0]["input"]["messages"][1]["content"]

    # Review chapter (invokes Reviewer node)
    res = await client.post(f"/api/projects/{pid}/chapters/{cid}/review")
    assert res.status_code == 200

    # Check Reviewer logs
    res = await client.get(f"/api/logs/llm?node=reviewer&project_id={pid}")
    assert res.status_code == 200
    rev_logs = res.json()
    assert len(rev_logs) >= 1
    assert "正文全文" in rev_logs[0]["input"]["messages"][1]["content"]
    assert rev_logs[0]["output"]["parsed_json"] is not None
