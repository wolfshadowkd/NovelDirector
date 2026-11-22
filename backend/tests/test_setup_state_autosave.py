"""建书向导的自动保存契约：只发变化的键，不许覆盖别人的写入。

这一组测试守的是「关窗不丢」的底层保证。前端每一次输入、每一次生成都只
PATCH 自己改过的字段，所以后端必须做**键级合并**——如果它还像以前那样整
个 `drafts` 覆盖，一次慢请求就能把刚生成的大纲抹掉，而且没有任何报错。
"""

from __future__ import annotations

import pytest


async def _new_draft(client, **extra) -> str:
    payload = {"seed_idea": "一个能听见时间裂缝的调音师。", "genre_primary": "suspense"}
    payload.update(extra)
    response = await client.post("/api/onboarding/drafts", json=payload)
    assert response.status_code == 201, response.text
    return response.json()["id"]


@pytest.mark.asyncio
async def test_patch_merges_keys_instead_of_replacing_the_object(client):
    pid = await _new_draft(client, drafts={"idea": "旧创意", "title": "旧书名"})

    saved = await client.put(
        f"/api/projects/{pid}/setup",
        json={"drafts": {"title": "回溯救友"}, "title": "回溯救友"},
    )
    assert saved.status_code == 200, saved.text

    project = (await client.get(f"/api/projects/{pid}")).json()["project"]
    drafts = project["setup_state"]["drafts"]
    assert drafts["title"] == "回溯救友"
    # 只发了 title，idea 必须原样留着。
    assert drafts["idea"] == "旧创意"
    # 书名要同步到 projects.title，否则书架卡片一直显示 seed 前 20 字。
    assert project["title"] == "回溯救友"


@pytest.mark.asyncio
async def test_two_generations_do_not_overwrite_each_other(client):
    """分析写完、对标再写完，两份产物都要在——这是「一步失败不连坐」的基础。"""
    pid = await _new_draft(client)

    await client.put(
        f"/api/projects/{pid}/setup",
        json={
            "step": 2,
            "drafts": {"analysis": {"core_concept": {"summary": "甲"}}},
        },
    )
    await client.put(
        f"/api/projects/{pid}/setup",
        json={"drafts": {"constraints": "好友必须死"}},
    )

    drafts = (await client.get(f"/api/projects/{pid}")).json()["project"]["setup_state"]["drafts"]
    assert drafts["analysis"]["core_concept"]["summary"] == "甲"
    assert drafts["constraints"] == "好友必须死"


@pytest.mark.asyncio
async def test_a_blank_title_does_not_wipe_the_stored_one(client):
    pid = await _new_draft(client, drafts={"title": "保留我"})
    before = (await client.get(f"/api/projects/{pid}")).json()["project"]["title"]

    await client.put(f"/api/projects/{pid}/setup", json={"drafts": {}, "title": "   "})

    project = (await client.get(f"/api/projects/{pid}")).json()["project"]
    # 空字符串不是「清空书名」，只是一个没填的输入框。
    assert project["title"] == before
    assert project["setup_state"]["drafts"]["title"] == "保留我"


@pytest.mark.asyncio
async def test_client_supplied_draft_id_is_idempotent(client):
    """重试 / 双击 / StrictMode 双挂载都只该得到同一本书。"""
    draft_id = "3f1c9c4e-6f0a-4a1e-9a6e-2b7c5d8e1a01"
    body = {
        "draft_id": draft_id,
        "seed_idea": "末世里给死人写信的人。",
        "genre_primary": "apocalypse",
    }

    first = await client.post("/api/onboarding/drafts", json=body)
    second = await client.post("/api/onboarding/drafts", json=body)
    assert first.status_code == 201, first.text
    assert second.status_code in (200, 201), second.text
    assert first.json()["id"] == draft_id
    assert second.json()["id"] == draft_id

    shelf = (await client.get("/api/projects")).json()
    assert [row["id"] for row in shelf].count(draft_id) == 1


@pytest.mark.asyncio
async def test_completing_keeps_the_intake_record(client):
    """建完书，立项期的判断要留下来，否则「随时查看」没有东西可查。"""
    pid = await _new_draft(
        client,
        drafts={"analysis": {"core_concept": {"summary": "裂缝调音"}}},
    )
    await client.put(
        f"/api/projects/{pid}/setup",
        json={"step": 4, "drafts": {"title": "裂缝调音师"}},
    )

    seed = "一个能听见时间裂缝的调音师。"
    bible = (
        await client.post(
            "/api/onboarding/generate-bible",
            json={
                "title": "裂缝调音师",
                "seed_idea": seed,
                "genre_primary": "suspense",
                "platform_id": "fanqie",
                "protagonist_name": "林澈",
            },
        )
    ).json()
    plan = (
        await client.post(
            "/api/onboarding/generate-plan",
            json={
                "title": "裂缝调音师",
                "genre_primary": "suspense",
                "platform_id": "fanqie",
                "world_bible": bible,
                "characters": bible["characters"],
            },
        )
    ).json()

    done = await client.post(
        "/api/onboarding/complete",
        json={
            "title": "裂缝调音师",
            "seed_idea": seed,
            "genre_primary": "suspense",
            "platform_id": "fanqie",
            "world_bible": bible,
            "characters": bible["characters"],
            "factions": bible["factions"],
            "plan": plan,
            "project_id": pid,
            "selling_points": ["能听见时间裂缝", "用调音修复因果"],
        },
    )
    assert done.status_code == 200, done.text

    project = (await client.get(f"/api/projects/{pid}")).json()["project"]
    state = project["setup_state"]
    assert done.status_code == 200, done.text

    project = (await client.get(f"/api/projects/{pid}")).json()["project"]
    state = project["setup_state"]
    assert state["intake"]["analysis"]["core_concept"]["summary"] == "裂缝调音"
    assert state["completed_at"]
    # 没有 step 了，书架不该再把这本书标成「立项中 · 第 N 步」。
    assert "step" not in state


@pytest.mark.asyncio
async def test_complete_without_a_title_uses_a_placeholder(client):
    """书名不在任何生成步骤里定：建书请求不带 title 时用占位名，不拿创意摘句冒充书名。"""
    pid = await _new_draft(
        client,
        drafts={"analysis": {"core_concept": {"summary": "裂缝调音"}}},
    )
    seed = "一个能听见时间裂缝的调音师。"
    bible = (
        await client.post(
            "/api/onboarding/generate-bible",
            json={
                "title": "裂缝调音师",
                "seed_idea": seed,
                "genre_primary": "suspense",
                "platform_id": "fanqie",
            },
        )
    ).json()
    plan = (
        await client.post(
            "/api/onboarding/generate-plan",
            json={
                "title": "裂缝调音师",
                "genre_primary": "suspense",
                "platform_id": "fanqie",
                "world_bible": bible,
                "characters": bible["characters"],
            },
        )
    ).json()

    done = await client.post(
        "/api/onboarding/complete",
        json={
            "seed_idea": seed,
            "genre_primary": "suspense",
            "platform_id": "fanqie",
            "world_bible": bible,
            "characters": bible["characters"],
            "factions": bible["factions"],
            "plan": plan,
            "project_id": pid,
        },
    )
    assert done.status_code == 200, done.text
    assert done.json()["title"] == "未命名"

