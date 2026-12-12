"""第一章从导演台长出来：建书不预排，打开时才现场排。

两条路径必须都成立，而且都写回同一个地方（`plan_versions.plan_snapshot`）：

* 一章都没有 → `/execution/open` 现场排局面卡并建章；
* 章已存在、快照里没有它的局面卡 → 读执行上下文时补排并写回，
  而不是静默换成写死的兜底蓝图。
"""

from __future__ import annotations

import pytest
from sqlalchemy import text

from app.db.session import SessionLocal


async def _empty_the_book(project_id: str) -> None:
    """把一个演示项目清成「刚建完书」：0 章、0 规划版本。"""
    async with SessionLocal() as session:
        # Genesis 规划版本被触发器冻结成只读：测试里要清成空项目，必须走
        # append-only 的逃生阀（与 `egc`/purge 同一开关）。
        await session.execute(text("SET LOCAL noveldirector.purge = 'on'"))
        await session.execute(
            text("DELETE FROM chapters WHERE project_id = :pid"), {"pid": project_id}
        )
        await session.execute(
            text("DELETE FROM goals WHERE project_id = :pid"), {"pid": project_id}
        )
        await session.execute(
            text("DELETE FROM plan_versions WHERE project_id = :pid"), {"pid": project_id}
        )
        await session.execute(
            text("UPDATE projects SET current_plan_version_id = NULL WHERE id = :pid"),
            {"pid": project_id},
        )
        await session.commit()


async def _card_in_snapshot(project_id: str, chapter_no: int) -> dict | None:
    async with SessionLocal() as session:
        row = (
            await session.execute(
                text(
                    "SELECT plan_snapshot FROM plan_versions "
                    "WHERE project_id = :pid AND is_current = TRUE "
                    "ORDER BY version DESC LIMIT 1"
                ),
                {"pid": project_id},
            )
        ).mappings().one()
    snapshot = row["plan_snapshot"]
    if isinstance(snapshot, str):
        import json

        snapshot = json.loads(snapshot)
    return next(
        (ch for ch in (snapshot.get("chapters") or []) if ch.get("chapter_no") == chapter_no),
        None,
    )


@pytest.mark.asyncio
async def test_opening_an_empty_book_creates_chapter_one_with_a_card(client, project):
    pid = project["project"]["id"]
    await _empty_the_book(pid)

    response = await client.post(f"/api/projects/{pid}/execution/open")
    assert response.status_code == 200, response.text
    opened = response.json()

    assert opened["created"] is True, opened
    assert opened["chapter_no"] == 1
    assert opened["chapter_id"]

    chapters = (await client.get(f"/api/projects/{pid}/chapters")).json()
    assert [c["chapter_no"] for c in chapters] == [1]

    card = await _card_in_snapshot(pid, 1)
    # 局面卡该有的东西都在：靶心、落脚点、字数窗口。
    assert card["chapter_goal"]
    assert card["exit_hook"]
    assert card["target_word_count"] > 0


@pytest.mark.asyncio
async def test_a_chapter_without_a_card_gets_one_written_back(client, project):
    """老章/卷结构排出的骨架章：快照里没卡时，读上下文要现场排并写回。"""
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    async with SessionLocal() as session:
        # 新建一版「没有局面卡」的当前规划版本。Genesis 那版是冻结的，不能改。
        await session.execute(
            text("UPDATE plan_versions SET is_current = FALSE WHERE project_id = :pid"),
            {"pid": pid},
        )
        await session.execute(
            text(
                "INSERT INTO plan_versions "
                "(project_id, version, kind, plan_snapshot, note, is_current) "
                "SELECT :pid, COALESCE(MAX(version), 0) + 1, 'manual', "
                "CAST(:snap AS JSONB), 'test: no cards', TRUE "
                "FROM plan_versions WHERE project_id = :pid"
            ),
            {"snap": '{"chapters": []}', "pid": pid},
        )
        await session.execute(
            text("UPDATE projects SET current_plan_version_id = "
                 "(SELECT id FROM plan_versions WHERE project_id = :pid AND is_current) "
                 "WHERE id = :pid"),
            {"pid": pid},
        )
        await session.commit()

    ctx = await client.get(f"/api/projects/{pid}/chapters/{cid}/execution/context")
    assert ctx.status_code == 200, ctx.text

    card = await _card_in_snapshot(pid, 1)
    assert card is not None, "补排的局面卡必须写回快照，而不是只活在这次请求里"
    assert card["chapter_goal"]
