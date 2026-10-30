"""15.8：校审第二层固定包含一条「规划钩子兑现」检查。

规划钩子在 `goals.promised_payoff` 上——`chapters` 表没有 `hook_text` 列，
旧代码读 `chapter.get("hook_text")` 永远拿到空值，等于没把规划交给校审。
"""

import pytest
from sqlalchemy import text


@pytest.mark.asyncio
async def test_planned_hook_payoff_is_checked(client, project, session_factory):
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    render = await client.post(f"/api/projects/{pid}/chapters/{cid}/render")
    assert render.status_code == 200, render.text

    first = await client.post(f"/api/projects/{pid}/chapters/{cid}/review")
    assert first.status_code == 200, first.text
    check = first.json()["report"]["text_checks"]["hook_payoff"]
    assert check["planned_hook"], "检查项必须带上规划钩子原文"
    assert check["present"] is True
    assert check["hard"] is False, "钩子兑现是软检查，不做硬拦截"

    # 把规划钩子换成正文里根本没有的内容
    async with session_factory() as session:
        await session.execute(
            text(
                "UPDATE goals SET promised_payoff = :payoff WHERE id = "
                "(SELECT goal_id FROM chapters WHERE id = :cid)"
            ),
            {"payoff": "钟楼顶层的铜牌上刻着妹妹的名字，她一直在等", "cid": cid},
        )
        await session.commit()

    second = await client.post(f"/api/projects/{pid}/chapters/{cid}/review")
    assert second.status_code == 200, second.text
    body = second.json()
    check = body["report"]["text_checks"]["hook_payoff"]
    assert check["planned_hook"].startswith("钟楼顶层的铜牌")
    assert check["present"] is False
    assert check["evidence"], "未兑现时要给出章末证据，方便定位"
    hook_issues = [issue for issue in body["issues"] if issue["dimension"] == "hook"]
    assert hook_issues, "未兑现的规划钩子必须变成一条可执行的问题单"
    assert "铜牌" in hook_issues[0]["fix_instruction"]


@pytest.mark.asyncio
async def test_review_report_exposes_three_layers(client, project):
    """三层分栏的数据源：hard_checks / text_checks(+issues) / dimensions。"""
    pid = project["project"]["id"]
    cid = project["chapter_id"]
    assert (await client.post(f"/api/projects/{pid}/chapters/{cid}/render")).status_code == 200

    body = (await client.post(f"/api/projects/{pid}/chapters/{cid}/review")).json()
    report = body["report"]
    assert report["hard_checks"]["chapter_length"]["hard"] is True
    assert "hook_payoff" in report["text_checks"]
    assert set(report["dimensions"]) >= {
        "hook",
        "emotion_fit",
        "pacing",
        "payoff_density",
        "ooc",
        "water",
        "pov",
    }
    assert isinstance(body["issues"], list)
