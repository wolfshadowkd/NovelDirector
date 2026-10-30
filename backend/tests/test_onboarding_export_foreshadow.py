from __future__ import annotations

import pytest
from httpx import AsyncClient

from app.core.model_config import model_config_manager


@pytest.fixture(autouse=True)
def force_fake_mode():
    model_config_manager.update_config({"provider": "fake"})


@pytest.mark.asyncio
async def test_onboarding_pipeline_full(client: AsyncClient):
    # 1. Benchmarks list
    r_bench = await client.get("/api/onboarding/benchmarks")
    assert r_bench.status_code == 200
    benchmarks = r_bench.json()
    assert len(benchmarks) >= 5
    assert any(b["title"] == "诡秘之主" for b in benchmarks)
    assert any(b["platform_id"] == "fanqie" for b in benchmarks)

    # 2. Idea analysis
    r_analyze = await client.post(
        "/api/onboarding/analyze",
        json={
            "idea": "主角穿越到赛博修仙世界，觉醒万物解析之眼，靠机修破烂逆风翻盘",
            "genre_primary": "scifi",
            "platform_id": "fanqie",
        },
    )
    assert r_analyze.status_code == 200
    analysis = r_analyze.json()
    assert len(analysis["titles"]) >= 1
    assert "golden_finger" in analysis
    assert "protagonist" in analysis

    # 3. Market fit
    r_fit = await client.post(
        "/api/onboarding/market-fit",
        json={
            "idea_summary": "赛博修仙机修工逆袭",
            "genre_primary": "scifi",
            "platform_id": "fanqie",
        },
    )
    assert r_fit.status_code == 200
    fit = r_fit.json()
    assert fit["benchmark_title"]
    assert len(fit["toxic_warnings"]) >= 1

    # 4. Generate world bible
    r_bible = await client.post(
        "/api/onboarding/generate-bible",
        json={
            "title": analysis["titles"][0],
            "seed_idea": "赛博修仙机修工逆袭",
            "genre_primary": "scifi",
            "platform_id": "fanqie",
            "golden_finger": analysis["golden_finger"],
            "protagonist_name": analysis["protagonist"]["name"],
        },
    )
    assert r_bible.status_code == 200
    bible = r_bible.json()
    assert "power_system" in bible
    assert len(bible["characters"]) >= 2

    # 5. Generate plan
    r_plan = await client.post(
        "/api/onboarding/generate-plan",
        json={
            "title": analysis["titles"][0],
            "genre_primary": "scifi",
            "platform_id": "fanqie",
            "world_bible": bible,
            "characters": bible["characters"],
        },
    )
    assert r_plan.status_code == 200
    plan = r_plan.json()
    assert len(plan["chapters"]) == 3
    assert plan["chapters"][0]["chapter_no"] == 1

    # 6. Complete onboarding instantiation
    r_complete = await client.post(
        "/api/onboarding/complete",
        json={
            "title": analysis["titles"][0],
            "seed_idea": "赛博修仙机修工逆袭",
            "genre_primary": "scifi",
            "platform_id": "fanqie",
            "tone": analysis["tone"],
            "world_bible": bible,
            "characters": bible["characters"],
            "factions": bible["factions"],
            "plan": plan,
        },
    )
    assert r_complete.status_code == 200
    comp = r_complete.json()
    project_id = comp["project_id"]
    first_ch_id = comp["first_chapter_id"]
    assert project_id
    assert first_ch_id

    # 7. Verify project and plan loaded
    r_proj = await client.get(f"/api/projects/{project_id}")
    assert r_proj.status_code == 200
    assert r_proj.json()["project"]["title"] == analysis["titles"][0]

    r_plan_db = await client.get(f"/api/projects/{project_id}/plan")
    assert r_plan_db.status_code == 200
    assert len(r_plan_db.json()["chapters"]) == 3
    assert len(r_plan_db.json()["beats"]) >= 3

    # 8. Foreshadow board
    r_board = await client.get(f"/api/projects/{project_id}/foreshadows/board")
    assert r_board.status_code == 200
    board = r_board.json()
    assert board["project_id"] == project_id
    assert board["metrics"]["total_foreshadows"] >= 1
    assert len(board["foreshadows"]) >= 1

    # 9. Novel export preview and download
    r_prev = await client.get(f"/api/projects/{project_id}/export/preview")
    assert r_prev.status_code == 200
    prev = r_prev.json()
    assert prev["title"] == analysis["titles"][0]
    assert prev["chapter_count"] == 3

    r_dl_txt = await client.get(f"/api/projects/{project_id}/export/download?format=txt")
    assert r_dl_txt.status_code == 200
    assert "text/plain" in r_dl_txt.headers["content-type"]
    assert analysis["titles"][0] in r_dl_txt.text

    r_dl_md = await client.get(f"/api/projects/{project_id}/export/download?format=markdown")
    assert r_dl_md.status_code == 200
    assert "text/markdown" in r_dl_md.headers["content-type"]
    assert f"# 《{analysis['titles'][0]}》" in r_dl_md.text


@pytest.mark.asyncio
async def test_beat_rerender_and_adopt(client: AsyncClient, project: dict):
    project_id = str(project["project"]["id"])
    plan = await client.get(f"/api/projects/{project_id}/plan")
    assert plan.status_code == 200
    beats = plan.json()["beats"]
    assert len(beats) >= 1
    beat_id = beats[0]["id"]
    chapter_id = beats[0]["chapter_id"]

    # A Beat can only be re-rendered against a current BeatRenderSpec, which is
    # derived from a committed Delta: drive one Director turn first.
    director_session = (
        await client.post(f"/api/projects/{project_id}/chapters/{chapter_id}/sessions")
    ).json()
    options = (
        await client.post(
            f"/api/projects/{project_id}/sessions/{director_session['id']}/options"
        )
    ).json()["options"]
    chosen = await client.post(
        f"/api/projects/{project_id}/sessions/{director_session['id']}/select",
        json={"option_id": options[0]["id"]},
    )
    assert chosen.status_code == 200, chosen.text

    # 1. Initial rerender beat (Take 1)
    r_take1 = await client.post(
        f"/api/projects/{project_id}/chapters/{chapter_id}/beats/{beat_id}/rerender",
        json={"style_preference": "more_action", "custom_instruction": "突出剑刃破风声"},
    )
    assert r_take1.status_code == 200
    take1 = r_take1.json()
    assert take1["beat_id"] == beat_id
    assert take1["is_current"] is True
    run1_id = take1["run_id"]

    # 2. Second rerender (Take 2 with more_dialogue)
    r_take2 = await client.post(
        f"/api/projects/{project_id}/chapters/{chapter_id}/beats/{beat_id}/rerender",
        json={"style_preference": "more_dialogue"},
    )
    assert r_take2.status_code == 200
    take2 = r_take2.json()
    run2_id = take2["run_id"]
    assert run2_id != run1_id

    # 3. List takes
    r_takes = await client.get(
        f"/api/projects/{project_id}/chapters/{chapter_id}/beats/{beat_id}/takes"
    )
    assert r_takes.status_code == 200
    takes = r_takes.json()
    assert len(takes) >= 2

    # 4. Adopt Take 1 back
    r_adopt = await client.put(
        f"/api/projects/{project_id}/chapters/{chapter_id}/beats/{beat_id}/takes/{run1_id}/adopt"
    )
    assert r_adopt.status_code == 200
    assert r_adopt.json()["status"] == "adopted"

    # Verify Take 1 is current now
    r_takes_after = await client.get(
        f"/api/projects/{project_id}/chapters/{chapter_id}/beats/{beat_id}/takes"
    )
    takes_after = r_takes_after.json()
    current_take = next(t for t in takes_after if t["run_id"] == run1_id)
    assert current_take["is_current"] is True
