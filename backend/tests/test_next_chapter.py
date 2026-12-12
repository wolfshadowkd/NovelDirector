"""续排下一章：建书只排当前章，所以「下一章在哪」必须由上一章结算回答。

这一组不碰 DB：`ensure_next_chapter` 的每条分支都是「读库 → 判断 → 写库」，
用假的 fetch_one 驱动，钉住判断本身——尤其是「不重复建章」和「生成失败不静默」。
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from app.services import next_chapter


def _patch(monkeypatch, *, open_chapter=None, counts=(1, 1), project=None, plan=None):
    async def fake_fetch_one(_session, sql, **params):  # noqa: ARG001
        if "status = 'outlined'" in sql:
            return open_chapter
        if "COUNT(*) AS total" in sql:
            return {"total": counts[0], "done": counts[1]}
        if "SELECT p.id, p.title" in sql:
            return project
        if "plan_snapshot FROM plan_versions" in sql:
            return plan
        return None

    monkeypatch.setattr(next_chapter, "fetch_one", fake_fetch_one)


@pytest.mark.asyncio
async def test_returns_an_already_planned_chapter_without_calling_the_model(monkeypatch):
    _patch(monkeypatch, open_chapter={"id": "ch2", "chapter_no": 2})
    called = AsyncMock()
    monkeypatch.setattr("app.services.arc_blueprint.generate_arc_blueprint_v3", called)

    out = await next_chapter.ensure_next_chapter(AsyncMock(), "p1")

    assert out == {
        "created": False,
        "chapter_id": "ch2",
        "chapter_no": 2,
        "source": "planned",
    }
    called.assert_not_called()


@pytest.mark.asyncio
async def test_does_not_plan_ahead_while_a_chapter_is_in_flight(monkeypatch):
    """还有没定稿的章时，「下一章」就是当前这一章——不该再排一章。"""
    _patch(monkeypatch, counts=(3, 1))
    called = AsyncMock()
    monkeypatch.setattr("app.services.arc_blueprint.generate_arc_blueprint_v3", called)

    out = await next_chapter.ensure_next_chapter(AsyncMock(), "p1")

    assert out["source"] == "in_flight"
    assert out["created"] is False
    called.assert_not_called()


@pytest.mark.asyncio
async def test_generation_failure_is_reported_not_swallowed(monkeypatch):
    """排不出来要带上原因：静默「没有下一章」会让作者以为写完就卡死了。"""
    _patch(
        monkeypatch,
        counts=(1, 1),
        project={
            "id": "p1",
            "title": "书",
            "genre_primary": "末世",
            "platform_id": None,
            "setup_state": {},
            "narrative_architecture": {},
            "current_plan_version_id": "pv1",
            "chapter_word_target": 2500,
        },
    )

    async def boom(*_a, **_k):
        raise RuntimeError("model down")

    monkeypatch.setattr("app.services.arc_blueprint.generate_arc_blueprint_v3", boom)
    monkeypatch.setattr(
        "app.services.chapter_execution._load_or_init_runtime_state",
        AsyncMock(return_value=(None, {}, {}, None)),
    )

    out = await next_chapter.ensure_next_chapter(AsyncMock(), "p1")

    assert out["created"] is False
    assert out["source"] == "generation_failed"
    assert "model down" in out["error"]
