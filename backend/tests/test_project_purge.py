"""彻底删除已归档的小说（PRD §15.4 归档区）。

这个功能在数据库层本来是**走不通**的，不是业务代码没写：删除 `projects` 会

  * 级联删掉 `state_deltas` / `delta_items`（FK `ON DELETE CASCADE`），撞上
    append-only 触发器的 `DELETE forbidden`；
  * 把 `analytics_events` / `usage_records` 的 `project_id` 置空
    （FK `ON DELETE SET NULL`，本质是一次 UPDATE），撞上同一条 append-only 规则。

所以 migration 0011 给这几个 guard 加了 `noveldirector.purge` 逃生阀。本文件
要钉住的正是这条链路上每一环的契约：

1. 未归档的书删不掉（归档可逆、删除不可逆，中间必须有一次人为停顿）；
2. 书名必须原样回填（不可撤销的操作不该靠一个布尔值放行）；
3. 归档 + 书名正确时，子表真的清空、`projects` 行真的消失；
4. `usage_records` / `analytics_events` 保留但脱钩（schema 的既有选择）；
5. 逃生阀不泄漏——出了那个事务，append-only 立刻恢复。
"""

from __future__ import annotations

import pytest
from sqlalchemy import text

from app.db.session import fetch_all, fetch_one

DEV_USER = "00000000-0000-0000-0000-000000000001"

#: 删除后必须归零的表。`delta_items` 没有 project_id，单独用 delta_id 子查询数。
_CHILD_TABLES = (
    "chapters",
    "scenes",
    "beats",
    "chapter_versions",
    "state_deltas",
    "state_snapshots",
    "characters",
    "plan_versions",
    "goals",
    "director_sessions",
    "render_jobs",
    "world_runtime_state",
    "bibles",
)

#: `_PURGE_COUNTS` 实际统计的那几项——也就是界面上会报给作者的「代价清单」。
#: 它比 `_CHILD_TABLES` 窄：`plan_versions` / `goals` 之类的中间产物没必要
#: 摆在确认框里让作者读，但删的时候一样要删干净。
#: 映射是 `返回值里的键 -> 真实表名`。
_REPORTED = {
    "chapters": "chapters",
    "scenes": "scenes",
    "beats": "beats",
    "versions": "chapter_versions",
    "deltas": "state_deltas",
    "snapshots": "state_snapshots",
    "characters": "characters",
}


async def _archive(client, pid: str) -> None:
    response = await client.patch(f"/api/projects/{pid}", json={"status": "archived"})
    assert response.status_code == 200, response.text
    assert response.json()["archived_at"]


async def _commit_a_round(client, pid: str, cid: str, key: str) -> None:
    """先写一轮真实状态变化，让删除路径真的撞上 append-only 触发器。

    没有这一步，`state_deltas` / `delta_items` 都是空的，级联删除就绕开了
    0011 想解决的那个问题——测试会「通过」，但什么都没证明。
    """
    session = (
        await client.post(f"/api/projects/{pid}/chapters/{cid}/sessions")
    ).json()
    batch = (
        await client.post(
            f"/api/projects/{pid}/sessions/{session['id']}/options",
            headers={"X-Idempotency-Key": key},
        )
    ).json()
    assert batch["options"], batch
    chosen = await client.post(
        f"/api/projects/{pid}/sessions/{session['id']}/select",
        json={"option_id": batch["options"][0]["id"]},
    )
    assert chosen.status_code == 200, chosen.text
    assert chosen.json()["state_version"] >= 1


async def _purge(client, pid: str, title: str):
    return await client.post(
        f"/api/projects/{pid}/purge", json={"confirm_title": title}
    )


async def _rows(session, table: str, pid: str) -> int:
    row = await fetch_one(
        session, f"SELECT count(*) AS n FROM {table} WHERE project_id = :pid", pid=pid
    )
    return int(row["n"])


async def _delta_items(session, pid: str) -> int:
    """`delta_items` 没有 project_id，只能顺着 delta 往上找。"""
    row = await fetch_one(
        session,
        """
        SELECT count(*) AS n
        FROM delta_items di
        JOIN state_deltas d ON d.id = di.delta_id
        WHERE d.project_id = :pid
        """,
        pid=pid,
    )
    return int(row["n"])


async def _seed_metering(session, pid: str) -> tuple[int, int]:
    """在两张 append-only 的账本里各留一条指向这本书的记录。"""
    usage = await fetch_one(
        session,
        """
        INSERT INTO usage_records (user_id, project_id, node, model, input_tokens,
                                   output_tokens, cost_micros)
        VALUES (:uid, :pid, 'purge_test', 'fake-model', 11, 22, 33)
        RETURNING id
        """,
        uid=DEV_USER,
        pid=pid,
    )
    event = await fetch_one(
        session,
        """
        INSERT INTO analytics_events (user_id, project_id, event_type, payload)
        VALUES (:uid, :pid, 'purge_test_event', '{}'::jsonb)
        RETURNING id
        """,
        uid=DEV_USER,
        pid=pid,
    )
    await session.commit()
    return int(usage["id"]), int(event["id"])


@pytest.mark.asyncio
async def test_purge_refuses_a_book_that_is_still_live(client, project):
    """归档是可逆的缓冲，删除不可逆——没归档过就不该出现删除入口。"""
    pid = project["project"]["id"]

    response = await _purge(client, pid, "雾港试作")
    assert response.status_code == 409, response.text
    error = response.json()["error"]
    assert error["code"] == "CONFLICT"
    assert error["details"]["status"] == "serializing"

    # 书还在架上，什么都没动。
    shelf = (await client.get("/api/projects")).json()
    assert [b["id"] for b in shelf] == [pid]


@pytest.mark.asyncio
async def test_purge_refuses_a_planning_draft(client):
    """立项中的草稿同样不能删——它连归档都还没资格进。"""
    draft = await client.post(
        "/api/onboarding/drafts",
        json={"seed_idea": "一个能听见时间裂缝的调音师。", "genre_primary": "suspense"},
    )
    assert draft.status_code == 201, draft.text
    pid = draft.json()["id"]

    response = await _purge(client, pid, "未命名")
    assert response.status_code == 409, response.text
    assert response.json()["error"]["details"]["status"] == "planning"


@pytest.mark.asyncio
async def test_purge_requires_the_exact_title(client, project, session_factory):
    """书名回填是最后一道手刹：打错一个字就不许删。"""
    pid = project["project"]["id"]
    await _archive(client, pid)

    wrong = await _purge(client, pid, "雾港")
    assert wrong.status_code == 422, wrong.text
    error = wrong.json()["error"]
    assert error["code"] == "HARD_VALIDATION_FAILED"
    assert error["details"]["expected_title"] == "雾港试作"

    empty = await _purge(client, pid, "   ")
    assert empty.status_code in (422,), empty.text

    async with session_factory() as session:
        assert await _rows(session, "chapters", pid) == 1, "校验失败时不该删掉任何东西"


@pytest.mark.asyncio
async def test_purge_destroys_every_child_row(client, project, session_factory):
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    await _commit_a_round(client, pid, cid, "purge-round")
    await _archive(client, pid)

    async with session_factory() as session:
        before = {table: await _rows(session, table, pid) for table in _CHILD_TABLES}
        before_items = await _delta_items(session, pid)
    assert before["chapters"] == 1
    assert before["scenes"] > 0
    assert before["beats"] > 0
    assert before["characters"] > 0
    assert before["state_deltas"] >= 1, "没有 delta 的话级联删除根本不会撞上触发器"
    assert before_items >= 1

    # 自证前提：此刻 state_deltas 上的 guard 确实是拦的。所以下面那次删除能成功，
    # 只可能是因为 purge_project 在事务里开了逃生阀——而不是 guard 恰好不在。
    async with session_factory() as session:
        with pytest.raises(Exception) as excinfo:
            await session.execute(
                text("DELETE FROM state_deltas WHERE project_id = :pid"), {"pid": pid}
            )
        assert "append-only" in str(excinfo.value)
        await session.rollback()

    response = await _purge(client, pid, " 雾港试作 ")  # 首尾空白允许
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["purged"] is True
    assert body["title"] == "雾港试作"
    # 返回的代价清单必须和删除前的真实行数一致，界面才敢拿它报数。
    assert set(body["deleted"]) == set(_REPORTED)
    for key, table in _REPORTED.items():
        assert body["deleted"][key] == before[table], (key, table)
    assert body["deleted"]["chapters"] == 1

    async with session_factory() as session:
        for table in _CHILD_TABLES:
            assert await _rows(session, table, pid) == 0, f"{table} 没被清空"
        assert await _delta_items(session, pid) == 0, "delta_items 没跟着 delta 一起走"
        gone = await fetch_one(
            session, "SELECT 1 AS x FROM projects WHERE id = :pid", pid=pid
        )
        assert gone is None

    # 归档区也空了。
    assert (await client.get("/api/projects", params={"status": "archived"})).json() == []
    # 工作区彻底 404，而不是「还在但不可见」。
    assert (await client.get(f"/api/projects/{pid}")).status_code == 404


@pytest.mark.asyncio
async def test_purge_keeps_metering_rows_but_detaches_them(
    client, project, session_factory
):
    """成本账和埋点不跟着消失，但不再指向任何一本书。

    这是 schema 既有的 `ON DELETE SET NULL` 选择：删掉用户的钱账和产品指标
    不是「彻底删除一本书」的应有代价。但脱钩是必须的——否则留着 project_id
    就等于留了一条能反查到这本书的线索。
    """
    pid = project["project"]["id"]
    await _archive(client, pid)

    async with session_factory() as session:
        usage_id, event_id = await _seed_metering(session, pid)

    assert (await _purge(client, pid, "雾港试作")).status_code == 200

    async with session_factory() as session:
        usage = await fetch_one(
            session, "SELECT project_id, cost_micros FROM usage_records WHERE id = :i",
            i=usage_id,
        )
        event = await fetch_one(
            session, "SELECT project_id FROM analytics_events WHERE id = :i", i=event_id
        )
    assert usage is not None, "成本记录被删掉了"
    assert usage["project_id"] is None
    assert int(usage["cost_micros"]) == 33, "脱钩不该改动账本内容"
    assert event is not None, "埋点被删掉了"
    assert event["project_id"] is None


@pytest.mark.asyncio
async def test_purge_escape_hatch_does_not_leak_past_its_transaction(
    client, project, session_factory
):
    """逃生阀是 transaction-local 的，出了那次删除就必须立刻失效。

    这是整个方案最危险的一处：如果 `set_config` 用了 session 级作用域，
    此后同一连接上的任何 DELETE 都能绕过 append-only——审计链等于没了。
    """
    pid = project["project"]["id"]
    await _archive(client, pid)

    async with session_factory() as session:
        _, event_id = await _seed_metering(session, pid)

    assert (await _purge(client, pid, "雾港试作")).status_code == 200

    async with session_factory() as session:
        flag = await fetch_one(
            session, "SELECT current_setting('noveldirector.purge', true) AS v"
        )
        assert not flag["v"], f"逃生阀泄漏到新事务了：{flag['v']!r}"

        # 真正删一条 append-only 记录，确认 guard 已经回到默认的拒绝状态。
        with pytest.raises(Exception) as excinfo:
            await session.execute(
                text("DELETE FROM analytics_events WHERE id = :i"), {"i": event_id}
            )
        assert "append-only" in str(excinfo.value)
        await session.rollback()


@pytest.mark.asyncio
async def test_purge_of_an_unknown_project_is_404(client):
    response = await _purge(
        client, "11111111-1111-1111-1111-111111111111", "不存在的书"
    )
    assert response.status_code == 404, response.text
    assert response.json()["error"]["code"] == "NOT_FOUND"


@pytest.mark.asyncio
async def test_purge_leaves_sibling_books_untouched(client, project, session_factory):
    """删一本书不能波及另一本——逃生阀是按事务开的，不是按库开的。"""
    first = project["project"]["id"]
    second = (
        await client.post(
            "/api/projects",
            json={
                "title": "赛博机修工",
                "seed_idea": "宗门与财阀共治的赛博修仙世界。",
                "genre_primary": "scifi",
                "platform_id": "fanqie",
            },
        )
    ).json()["project"]["id"]

    await _archive(client, first)
    assert (await _purge(client, first, "雾港试作")).status_code == 200

    async with session_factory() as session:
        assert await _rows(session, "chapters", second) == 1
        assert await _rows(session, "beats", second) > 0

    shelf = (await client.get("/api/projects")).json()
    assert [b["id"] for b in shelf] == [second]


@pytest.mark.asyncio
async def test_purge_writes_no_analytics_trace(client, project, session_factory):
    """叫「彻底删除」就不该在事件流里留下这本书的 id。"""
    pid = project["project"]["id"]
    await _archive(client, pid)
    assert (await _purge(client, pid, "雾港试作")).status_code == 200

    async with session_factory() as session:
        rows = await fetch_all(
            session,
            "SELECT event_type FROM analytics_events WHERE project_id = :pid",
            pid=pid,
        )
    assert rows == []


@pytest.mark.asyncio
async def test_purge_all_archived_requires_exact_confirm_text(client, project):
    pid = project["project"]["id"]
    await _archive(client, pid)

    # 错误确认文本应被拒绝
    resp = await client.post(
        "/api/projects/archived/purge-all", json={"confirm_text": "删除"}
    )
    assert resp.status_code == 422
    assert "确认删除全部书籍" in resp.text

    # 包含前后空格也能正常校验
    resp2 = await client.post(
        "/api/projects/archived/purge-all", json={"confirm_text": " 确认删除全部书籍 "}
    )
    assert resp2.status_code == 200
    data = resp2.json()
    assert data["purged_count"] == 1
    assert data["titles"] == ["雾港试作"]


@pytest.mark.asyncio
async def test_purge_all_archived_only_deletes_archived(client, project, session_factory):
    first = project["project"]["id"]
    second = (
        await client.post(
            "/api/projects",
            json={
                "title": "赛博机修工",
                "seed_idea": "宗门与财阀共治的赛博修仙世界。",
                "genre_primary": "scifi",
                "platform_id": "fanqie",
            },
        )
    ).json()["project"]["id"]

    # 只有 first 归档，second 未归档
    await _archive(client, first)

    resp = await client.post(
        "/api/projects/archived/purge-all", json={"confirm_text": "确认删除全部书籍"}
    )
    assert resp.status_code == 200
    assert resp.json()["purged_count"] == 1
    assert resp.json()["titles"] == ["雾港试作"]

    shelf = (await client.get("/api/projects")).json()
    assert len(shelf) == 1
    assert shelf[0]["id"] == second
