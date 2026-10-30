"""FR-ONB-08 章节篇幅档位：目标字数、Beat 数量与字数硬校验。

这三件事必须读同一份 `length.beat_plan()`，否则 Planner 出 3 拍、Narrator 按
500 字/拍写、校审按 1800-4000 判，三个数字互相打架（v1.3.2 review P0-2/P0-3）。
"""

import pytest
from sqlalchemy import text

from app.services import fake_llm, length, onboarding
from app.services.common import count_words


def test_beat_plan_maps_presets_onto_platform_range():
    # 番茄 2000/2250/2500 恰好是 min / mid / max
    assert length.beat_plan(2000, 2500, "compact")["target_words"] == 2000
    assert length.beat_plan(2000, 2500, "standard")["target_words"] == 2250
    assert length.beat_plan(2000, 2500, "rich")["target_words"] == 2500
    # 起点 2000/2500/3000 同样对齐
    assert length.beat_plan(2000, 3000, "standard")["target_words"] == 2500
    # 档位永远不越出平台区间，Beat 数与每拍字数都落在设计约束内
    for preset in length.PRESETS:
        plan = length.beat_plan(2000, 3000, preset)
        assert plan["range_min"] <= plan["target_words"] <= plan["range_max"]
        assert 4 <= plan["beat_count"] <= 12
        assert 200 <= plan["beat_words"] <= 400
    # 未知档位退回 standard，而不是抛错
    assert length.normalize_preset("gigantic") == "standard"


def test_plan_template_honours_beat_count():
    for beat_count in (4, 6, 9, 12):
        # 骨架本身首拍 setup、收尾 cliffhanger
        skeleton = onboarding._beat_skeleton(beat_count)
        assert skeleton[0]["beat_type"] == "setup"
        assert skeleton[-1]["beat_type"] == "cliffhanger"
        for chapter in onboarding._plan_chapters(beat_count, hints=False):
            beats = chapter["scenes"][0]["beats"]
            assert len(beats) == beat_count
            # 关键节点可以改写首拍（第 2 章从外部盘查开场），但收尾必须是钩子
            assert beats[-1]["beat_type"] == "cliffhanger"
            assert [b["seq"] for b in beats] == list(range(1, beat_count + 1))


@pytest.mark.asyncio
async def test_review_rejects_chapter_below_platform_range(client, project):
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    render = await client.post(f"/api/projects/{pid}/chapters/{cid}/render")
    assert render.status_code == 200, render.text
    content = render.json()["chapter_version"]["content"]

    # 砍掉纯填充段落（不含任何 Delta 事实），正文掉到番茄下限 2000 字以下
    fillers = set(fake_llm._FILLERS)
    trimmed = "\n\n".join(
        part for part in content.split("\n\n") if part.strip() not in fillers
    )
    assert count_words(trimmed) < 2000

    polish = await client.post(
        f"/api/projects/{pid}/chapters/{cid}/polish", json={"content": trimmed}
    )
    assert polish.status_code == 200, polish.text

    review = await client.post(f"/api/projects/{pid}/chapters/{cid}/review")
    assert review.status_code == 200, review.text
    report = review.json()["report"]
    check = report["hard_checks"]["chapter_length"]
    assert check["hard"] is True
    assert (check["range_min"], check["range_max"]) == (2000, 2500)
    assert check["in_range"] is False
    assert report["passed"] is False


@pytest.mark.asyncio
async def test_chapter_length_preset_can_change_until_finalized(
    client, project, session_factory
):
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    resp = await client.patch(
        f"/api/projects/{pid}/chapters/{cid}", json={"length_preset": "rich"}
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["chapter"]["length_preset"] == "rich"
    assert body["length_plan"]["target_words"] == 2500
    assert body["length_plan"]["beat_count"] == 7
    # 还没渲染过，没有需要重渲染的旧版本
    assert body["current_word_count"] is None
    assert body["needs_rerender"] is False

    render = await client.post(f"/api/projects/{pid}/chapters/{cid}/render")
    assert render.status_code == 200, render.text
    assert render.json()["chapter_version"]["word_count"] >= 2000

    # 定稿之后档位锁定，改档等于改验收标准
    async with session_factory() as session:
        await session.execute(
            text("UPDATE chapters SET status = 'finalized' WHERE id = :cid"), {"cid": cid}
        )
        await session.commit()
    blocked = await client.patch(
        f"/api/projects/{pid}/chapters/{cid}", json={"length_preset": "compact"}
    )
    assert blocked.status_code == 409
