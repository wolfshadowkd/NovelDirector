from __future__ import annotations

import pytest


@pytest.mark.asyncio
async def test_health_and_taxonomy(client):
    health = await client.get("/health")
    assert health.status_code == 200
    assert health.json()["database"] == "ok"
    assert health.json()["pgvector"]

    models_res = await client.get("/v1/models")
    assert models_res.status_code == 200
    models_data = models_res.json()
    assert models_data["object"] == "list"
    assert isinstance(models_data["data"], list)
    assert len(models_data["data"]) > 0

    genres = await client.get("/api/genres")
    assert genres.status_code == 200
    assert any(g["code"] == "suspense" for g in genres.json())

    platforms = await client.get("/api/platforms")
    assert platforms.status_code == 200
    assert any(p["id"] == "fanqie" for p in platforms.json())


@pytest.mark.asyncio
async def test_project_crud_and_ownership(client, project):
    pid = project["project"]["id"]
    listing = await client.get("/api/projects")
    assert listing.status_code == 200
    assert len(listing.json()) == 1

    detail = await client.get(f"/api/projects/{pid}")
    assert detail.status_code == 200
    assert detail.json()["counts"]["chapters"] == 1

    bible = await client.get(f"/api/projects/{pid}/bible")
    assert bible.status_code == 200
    assert len(bible.json()["characters"]) == 4

    plan = await client.get(f"/api/projects/{pid}/plan")
    assert plan.status_code == 200
    assert len(plan.json()["scenes"]) == 1
    # Beat count follows the chapter's length preset (FR-ONB-08):
    # 番茄 standard = 2250 字 → 6 拍，不再是写死的 4 拍。
    assert len(plan.json()["beats"]) == 6

    api_commit = await client.post(
        f"/api/projects/{pid}/deltas",
        headers={"X-Idempotency-Key": "api-commit-1"},
        json={
            "expected_state_version": 0,
            "draft": {
                "source": "user_custom",
                "chapter_id": project["chapter_id"],
                "scene_id": project["scene_id"],
                "summary": "通过 REST 提交一条状态变化",
                "items": [
                    {
                        "seq": 1,
                        "entity_type": "character",
                        "entity_id": project["character_ids"]["林昭"],
                        "field": "emotion",
                        "to_value": "警觉",
                    }
                ],
            },
        },
    )
    assert api_commit.status_code == 200, api_commit.text
    assert api_commit.json()["state_version"] == 1

    duplicate = await client.post(
        f"/api/projects/{pid}/deltas",
        headers={"X-Idempotency-Key": "api-commit-1"},
        json={
            "expected_state_version": 0,
            "draft": {
                "source": "user_custom",
                "chapter_id": project["chapter_id"],
                "scene_id": project["scene_id"],
                "summary": "通过 REST 提交一条状态变化",
                "items": [
                    {
                        "seq": 1,
                        "entity_type": "character",
                        "entity_id": project["character_ids"]["林昭"],
                        "field": "emotion",
                        "to_value": "警觉",
                    }
                ],
            },
        },
    )
    assert duplicate.status_code == 200
    assert duplicate.json()["idempotent_replay"] is True

    stale = await client.post(
        f"/api/projects/{pid}/deltas",
        json={
            "expected_state_version": 0,
            "draft": {
                "source": "user_custom",
                "chapter_id": project["chapter_id"],
                "summary": "过期版本",
                "items": [
                    {
                        "seq": 1,
                        "entity_type": "character",
                        "entity_id": project["character_ids"]["林昭"],
                        "field": "emotion",
                        "to_value": "疲惫",
                    }
                ],
            },
        },
    )
    assert stale.status_code == 409
    assert stale.json()["error"]["code"] == "VERSION_CONFLICT"

    archived = await client.delete(f"/api/projects/{pid}")
    assert archived.status_code == 204
    missing = await client.get(f"/api/projects/{pid}")
    assert missing.status_code == 404


@pytest.mark.asyncio
async def test_unknown_user_is_unauthorized(client):
    response = await client.get(
        "/api/projects", headers={"X-User-Id": "00000000-0000-0000-0000-000000000099"}
    )
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_rollback_api(client, project):
    pid = project["project"]["id"]
    response = await client.post(
        f"/api/projects/{pid}/deltas",
        json={
            "draft": {
                "source": "user_custom",
                "chapter_id": project["chapter_id"],
                "summary": "推进一次",
                "items": [
                    {
                        "seq": 1,
                        "entity_type": "thread",
                        "entity_id": project["thread_ids"]["第十三声钟"],
                        "field": "progress",
                        "to_value": 0.3,
                    }
                ],
            }
        },
    )
    assert response.status_code == 200

    preview = await client.post(
        f"/api/projects/{pid}/rollback/preview", json={"target_version": 0}
    )
    assert preview.status_code == 200
    assert preview.json()["deltas_to_supersede"] == 1

    rollback = await client.post(
        f"/api/projects/{pid}/rollback",
        json={"target_version": 0, "note": "api rollback"},
    )
    assert rollback.status_code == 200, rollback.text
    assert rollback.json()["new_branch_no"] == 2

    reconcile = await client.get(f"/api/projects/{pid}/state/reconcile")
    assert reconcile.json()["diffs"] == []

    invalid = await client.post(
        f"/api/projects/{pid}/rollback/preview", json={"target_version": 0}
    )
    assert invalid.status_code == 422


@pytest.mark.asyncio
async def test_finalize_atomic_handles_missing_or_empty_session_gracefully(client, project):
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    # 针对未开通 working_session 的普通章节调用定稿：应幂等放行返回 200，绝不报 404
    res = await client.post(
        f"/api/projects/{pid}/chapters/{cid}/finalize-atomic",
        json={},
    )
    assert res.status_code == 200
    assert res.json()["finalized"] is True
    assert res.json()["committed_deltas"] == []

    # 针对不存在的章节 ID 调用定稿：才正确返回 404
    fake_cid = "00000000-0000-0000-0000-000000000000"
    not_found_res = await client.post(
        f"/api/projects/{pid}/chapters/{fake_cid}/finalize-atomic",
        json={},
    )
    assert not_found_res.status_code == 404
