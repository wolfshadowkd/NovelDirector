"""实时状态读模型：当前分支最新一份可还原快照。

覆盖四件事：

1. 新项目只有 T=0 的 v0 快照时，直接返回它，而不是空状态；
2. 有章节定稿快照时返回最新版本，并带章号/版本/分支；
3. 分支隔离：别的分支的快照不能串进来；
4. 旧项目的 v0 没有 `snapshot_state` 时，回退到 Genesis 确定性初始化，
   且不写库（v0 是冻结资产）。
"""

from __future__ import annotations

import json

import pytest
from sqlalchemy import text

USER = "00000000-0000-0000-0000-000000000001"


@pytest.mark.asyncio
async def test_fresh_project_returns_t0_snapshot(client, project):
    pid = project["project"]["id"]

    response = await client.get(f"/api/projects/{pid}/state/current")
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["source"] == "initial"
    assert body["state_version"] == 0
    assert body["chapter_no"] == 0
    assert body["branch_no"] == 1
    assert body["state"]["chapter_no"] == 0
    assert body["state"]["state_version"] == 0
    assert "world_snapshot" in body["state"]
    assert "narrative_tracker" in body["state"]


@pytest.mark.asyncio
async def test_latest_chapter_finalize_wins(client, project, session_factory):
    pid = project["project"]["id"]
    chapter_id = project["chapter_id"]

    async with session_factory() as session:
        row = (
            await session.execute(
                text(
                    "SELECT snapshot FROM state_snapshots "
                    "WHERE project_id = :pid AND kind = 'initial'"
                ),
                {"pid": pid},
            )
        ).mappings().one()
        state = row["snapshot"]["snapshot_state"]
        state["chapter_no"] = 1
        state["state_version"] = 1
        await session.execute(
            text(
                """
                INSERT INTO state_snapshots
                    (project_id, chapter_id, state_version, branch_no, snapshot, kind)
                VALUES (:pid, :cid, 1, 1, CAST(:snap AS JSONB), 'chapter_finalize')
                """
            ),
            {
                "pid": pid,
                "cid": chapter_id,
                "snap": json.dumps({"snapshot_state": state}, ensure_ascii=False),
            },
        )
        await session.commit()

    response = await client.get(f"/api/projects/{pid}/state/current")
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["source"] == "chapter_finalize"
    assert body["state_version"] == 1
    assert body["chapter_no"] == 1
    assert body["state"]["chapter_no"] == 1


@pytest.mark.asyncio
async def test_other_branch_snapshot_is_ignored(client, project, session_factory):
    pid = project["project"]["id"]
    chapter_id = project["chapter_id"]

    async with session_factory() as session:
        row = (
            await session.execute(
                text(
                    "SELECT snapshot FROM state_snapshots "
                    "WHERE project_id = :pid AND kind = 'initial'"
                ),
                {"pid": pid},
            )
        ).mappings().one()
        state = row["snapshot"]["snapshot_state"]
        state["chapter_no"] = 9
        state["state_version"] = 9
        await session.execute(
            text(
                """
                INSERT INTO state_snapshots
                    (project_id, chapter_id, state_version, branch_no, snapshot, kind)
                VALUES (:pid, :cid, 9, 2, CAST(:snap AS JSONB), 'chapter_finalize')
                """
            ),
            {
                "pid": pid,
                "cid": chapter_id,
                "snap": json.dumps({"snapshot_state": state}, ensure_ascii=False),
            },
        )
        await session.commit()

    # 当前分支仍是 1：分支 2 的 v9 不能串进来。
    response = await client.get(f"/api/projects/{pid}/state/current")
    body = response.json()
    assert body["source"] == "initial"
    assert body["state_version"] == 0
    assert body["branch_no"] == 1

    async with session_factory() as session:
        await session.execute(
            text("UPDATE projects SET current_branch = 2 WHERE id = :pid"),
            {"pid": pid},
        )
        await session.commit()

    response = await client.get(f"/api/projects/{pid}/state/current")
    body = response.json()
    assert body["source"] == "chapter_finalize"
    assert body["state_version"] == 9
    assert body["branch_no"] == 2


@pytest.mark.asyncio
async def test_legacy_initial_without_payload_falls_back_to_genesis(
    client, project, session_factory
):
    pid = project["project"]["id"]

    async with session_factory() as session:
        # v0 是 frozen 行：临时打开 purge 开关才能改写历史（仅测试）。
        await session.execute(text("SET LOCAL noveldirector.purge = 'on'"))
        await session.execute(
            text(
                "UPDATE state_snapshots "
                "SET snapshot = snapshot - 'snapshot_state' "
                "WHERE project_id = :pid AND kind = 'initial'"
            ),
            {"pid": pid},
        )
        await session.commit()

    response = await client.get(f"/api/projects/{pid}/state/current")
    assert response.status_code == 200, response.text
    body = response.json()

    # 不写库：冻结的 v0 仍然是旧形状，读取时确定性重建。
    assert body["source"] == "genesis_fallback"
    assert body["state_version"] == 0
    assert body["chapter_no"] == 0
    assert body["state"]["chapter_no"] == 0

    async with session_factory() as session:
        row = (
            await session.execute(
                text(
                    "SELECT snapshot FROM state_snapshots "
                    "WHERE project_id = :pid AND kind = 'initial'"
                ),
                {"pid": pid},
            )
        ).mappings().one()
    assert "snapshot_state" not in row["snapshot"]
