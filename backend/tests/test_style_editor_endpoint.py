"""统一编辑器的 `POST /execution/edit`：出建议稿，不落库。

这一组钉的是「建议」和「正文」是两件事：

1. 接口返回 `edit_proposal`，但**不**新建 `chapter_versions`——保存是作者的按钮；
2. 审计干净 / 模型给不出可用改稿时，`blocked_reason` 说人话，正文不动；
3. 建议稿破坏完整性（删掉一拍）时直接丢弃，不给作者一份点了保存会被对账拦回的稿子。
"""

from __future__ import annotations

import pytest

from app.services import chapter_execution, style_editor
from app.schemas.style_quality import (
    StyleAuditReport,
    StyleEditResult,
    StyleIssue,
    StyleLocation,
)


def _issue() -> StyleIssue:
    return StyleIssue(
        issue_id="S1",
        issue_type="rhetorical_overuse",
        severity="major",
        location=StyleLocation(start_quote="雾气沉沉"),
        diagnosis="比喻堆叠",
        recommended_action="删除重复比喻",
    )


@pytest.fixture
async def rendered_chapter(client, project, session_factory):
    pid = project["project"]["id"]
    cid = project["chapter_id"]
    res = await client.post(f"/api/projects/{pid}/chapters/{cid}/render")
    assert res.status_code == 200, res.text
    # 渲染接口只落 `chapter_versions`；执行上下文是导演台那条链路建的，这里
    # 直接初始化一次，等价于作者打开导演台。
    async with session_factory() as session:
        await chapter_execution.get_or_create_execution_context(session, pid, cid)
    return pid, cid, res.json()["chapter_version"]


@pytest.mark.asyncio
async def test_edit_returns_a_proposal_without_persisting(
    client, project, session_factory, rendered_chapter, monkeypatch
):
    from sqlalchemy import text

    pid, cid, version = rendered_chapter
    original = version["content"]

    async def fake_audit(session, *, chapter_text, **_kwargs):
        return StyleAuditReport(status="issues_found", issues=[_issue()])

    async def fake_editor(session, *, chapter_text, **_kwargs):
        return StyleEditResult(status="revised", revised_text=original + "\n\n雾气散了一层。")

    monkeypatch.setattr(style_editor, "run_style_auditor", fake_audit)
    monkeypatch.setattr(style_editor, "run_style_editor", fake_editor)

    res = await client.post(f"/api/projects/{pid}/chapters/{cid}/execution/edit")
    assert res.status_code == 200, res.text
    proposal = res.json()["edit_proposal"]
    assert proposal["audit"]["status"] == "issues_found"
    assert proposal["edit"]["revised_text"].endswith("雾气散了一层。")
    assert proposal["blocked_reason"] == ""

    async with session_factory() as session:
        count = (
            await session.execute(
                text("SELECT count(*) AS c FROM chapter_versions WHERE chapter_id = :cid"),
                {"cid": cid},
            )
        ).mappings().one()["c"]
    # 建议稿不是正文：库里的版本数不变。
    assert count == 1


@pytest.mark.asyncio
async def test_clean_audit_reports_a_reason_and_changes_nothing(
    client, rendered_chapter, monkeypatch
):
    pid, cid, _version = rendered_chapter

    async def fake_audit(session, *, chapter_text, **_kwargs):
        return StyleAuditReport(status="clean", issues=[])

    monkeypatch.setattr(style_editor, "run_style_auditor", fake_audit)

    res = await client.post(f"/api/projects/{pid}/chapters/{cid}/execution/edit")
    assert res.status_code == 200, res.text
    proposal = res.json()["edit_proposal"]
    assert proposal["edit"] is None
    assert "没有发现" in proposal["blocked_reason"]


@pytest.mark.asyncio
async def test_editor_that_drops_a_beat_is_discarded(
    client, rendered_chapter, monkeypatch
):
    pid, cid, _version = rendered_chapter

    async def fake_audit(session, *, chapter_text, **_kwargs):
        return StyleAuditReport(status="issues_found", issues=[_issue()])

    async def fake_editor(session, *, chapter_text, **_kwargs):
        # 一个字都不留：程序侧的 beat 覆盖核对必须把这份建议判掉。
        return StyleEditResult(status="revised", revised_text="雾气。")

    # beat 核对依赖上下文里的 beats；没有 beats 时它只能信模型自检，
    # 所以这里显式塞一条，模拟"正文是有拍子的"。
    ctx = chapter_execution._EXECUTION_STATE_CACHE[f"{pid}:{cid}"]
    ctx["scene_summaries"] = [
        {"beats": [{"beat_no": 1, "action": "陆鸣推开钟楼的门，钟摆停在十一点五十九分"}]}
    ]
    monkeypatch.setattr(style_editor, "run_style_auditor", fake_audit)
    monkeypatch.setattr(style_editor, "run_style_editor", fake_editor)

    res = await client.post(f"/api/projects/{pid}/chapters/{cid}/execution/edit")
    assert res.status_code == 200, res.text
    proposal = res.json()["edit_proposal"]
    assert "完整性" in proposal["blocked_reason"]
