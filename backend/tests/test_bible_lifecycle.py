"""Bible 阶段（`lifecycle_status`）不能被草稿写入打回去。

2026-12-03 的实际故障：骨架生成完成后 `lifecycle_status=blueprint_ready`，
作者在界面上改一个字段（`patch_field` → `save_envelope`，带的是 `draft`），
`bibles.lifecycle_status` 被覆盖成 `draft`。Genesis 闸门据此判定「这不是骨架」，
于是拿 `hard_rules` / `must_hide_until_reveal` / `physical_appearance` 这些
**扩写期字段**去拦第 4 步——而 Genesis 根本不消费它们。

阶段只该由两处改写：管线的 `_settle_lifecycle` 和 `confirm_bible`。
"""

from __future__ import annotations

import pytest
from sqlalchemy import text

from app.db.session import fetch_one
from app.services import bible_store

_SKELETON = {
    "world": {"background": "被黑雾笼罩的城市"},
    "locations": [
        {"location_id": "loc_1", "name": "钟楼", "strategic_value": "主角据点"},
        {"location_id": "loc_2", "name": "黑雾区", "strategic_value": "威胁来源"},
        {"location_id": "loc_3", "name": "旧港区", "strategic_value": "补给目标"},
    ],
    "characters": [
        {"character_id": "char_mc", "name": "林澈", "role_tier": "protagonist"},
    ],
}


async def _lifecycle(session, project_id: str, version: int) -> str:
    row = await fetch_one(
        session,
        "SELECT lifecycle_status FROM bibles WHERE project_id = :pid AND version = :ver",
        pid=project_id,
        ver=version,
    )
    return str((row or {}).get("lifecycle_status") or "")


@pytest.mark.asyncio
async def test_draft_write_does_not_downgrade_blueprint_ready(project, session_factory):
    project_id = project["project"]["id"]
    async with session_factory() as session:
        aggregate = await bible_store.write_legacy_document(
            session, project_id, dict(_SKELETON), source="test"
        )
        await session.execute(
            text("UPDATE bibles SET lifecycle_status = 'blueprint_ready' WHERE id = :bid"),
            {"bid": aggregate.id},
        )
        await session.commit()

        envelope = await bible_store.envelope_version(session, project_id, aggregate.version)
        assert envelope is not None
        envelope.lifecycle_status = "draft"
        envelope.data = {
            **envelope.data,
            "characters": [
                {
                    "character_id": "char_mc",
                    "name": "林澈",
                    "role_tier": "protagonist",
                    "public_identity": "修表匠",
                }
            ],
        }
        await bible_store.save_envelope(session, envelope)
        await session.commit()

        assert await _lifecycle(session, project_id, aggregate.version) == "blueprint_ready"


@pytest.mark.asyncio
async def test_write_legacy_document_module_status_follows_content(project, session_factory):
    """整体写入的模块状态跟着内容走：最小骨架记 blueprint，不谎报 expanded。

    复现路径：第 5 步确认走 `write_legacy_document` 另开一版，以前九个模块一律
    expanded——没跑过扩写的骨架也显示「已扩写」，补全入口就此消失。
    """
    project_id = project["project"]["id"]
    async with session_factory() as session:
        skeleton = await bible_store.write_legacy_document(
            session, project_id, dict(_SKELETON), source="test"
        )
        await session.commit()
        assert skeleton.module_status["characters"] == "blueprint"

        expanded = await bible_store.write_legacy_document(
            session, project_id, dict(_EXPANDED), source="test"
        )
        await session.commit()
        assert expanded.module_status["characters"] == "expanded"
        assert expanded.module_status["power_systems"] == "expanded"


@pytest.mark.asyncio
async def test_explicit_confirm_still_wins(project, session_factory):
    """反方向也要成立：`confirm_bible` 明确写 confirmed 时不许被上面的保护挡住。"""
    project_id = project["project"]["id"]
    async with session_factory() as session:
        await bible_store.write_legacy_document(
            session, project_id, dict(_SKELETON), source="test"
        )
        await session.commit()
        confirmed = await bible_store.confirm_bible(session, project_id)
        await session.commit()
        assert await _lifecycle(session, project_id, int(confirmed["version"])) == "confirmed"


# ===========================================================================
# 工作指针必须跟着新版本走
#
# 2026-12-03 的实际故障：扩写跑完了（`bibles` 里有一版 expanded，字段齐全），
# 但 `project_doc_pointers.working_version` 还停在旧的骨架版本上。前端
# `refreshBibleEnvelope()` 读的是指针指向的版本，于是刚扩写好的数据被旧骨架
# 覆盖回页面——「扩写完成但页面没更新」。确认动作同样会确认到旧版。
#
# 管线直接写 `bibles` 建版本、不碰指针表，所以建版本时必须对齐。
# ===========================================================================

_EXPANDED = {
    **_SKELETON,
    "characters": [
        {
            "character_id": "char_mc",
            "name": "林澈",
            "role_tier": "protagonist",
            "appearance": "二十六岁，左手腕有一道旧疤",
            "personality": "沉默、算得很远",
        }
    ],
    "power_systems": [
        {
            "system_id": "ps_1",
            "name": "回拨",
            "core_mechanic": "把钟楼的分针往回拨一格",
            "limitations_and_costs": "每次回拨失去一段记忆",
            "hard_rules": ["一格等于一分钟", "不能带人一起回拨"],
        }
    ],
}


async def _working_version(session, project_id: str) -> int | None:
    from app.services.document_envelope import get_or_create_pointer

    pointer = await get_or_create_pointer(session, project_id, "bible")
    return pointer.working_version


@pytest.mark.asyncio
async def test_new_bible_version_advances_working_pointer(project, session_factory):
    """建了新版本，指针就该指过去——否则前端读回的是旧骨架。"""
    project_id = project["project"]["id"]
    async with session_factory() as session:
        first = await bible_store.write_legacy_document(
            session, project_id, dict(_SKELETON), source="test"
        )
        await session.commit()
        assert await _working_version(session, project_id) == first.version

        second = await bible_store.create_bible(session, project_id, status="draft")
        await session.commit()
        assert second.version > first.version
        assert await _working_version(session, project_id) == second.version


@pytest.mark.asyncio
async def test_sync_pointer_creates_missing_pointer_row(project, session_factory):
    """指针行不存在时也要能建出来。

    原来是纯 UPDATE：没有行就改零行，接着 `get_or_create_pointer` 插一行
    `working_version=1`——同步完还是指回第一版。
    """
    project_id = project["project"]["id"]
    async with session_factory() as session:
        aggregate = await bible_store.write_legacy_document(
            session, project_id, dict(_SKELETON), source="test"
        )
        await session.commit()
        await session.execute(
            text("DELETE FROM project_doc_pointers WHERE project_id = :pid AND doc_type = 'bible'"),
            {"pid": project_id},
        )
        await session.commit()

        await bible_store.sync_pointer(session, project_id)
        await session.commit()

        assert await _working_version(session, project_id) == aggregate.version


@pytest.mark.asyncio
async def test_envelope_endpoint_returns_latest_expanded_version(
    client, project, session_factory
):
    """GET /docs/bible 必须返回最新那一版，而不是指针遗留的旧骨架。

    这条就是「扩写完成但页面没更新」的复现：先写骨架、再把指针按回骨架版本、
    然后写入一版扩写，最后读接口——读到扩写才算对。
    """
    project_id = project["project"]["id"]
    async with session_factory() as session:
        skeleton = await bible_store.write_legacy_document(
            session, project_id, dict(_SKELETON), source="test"
        )
        await session.commit()
        skeleton_version = skeleton.version

        expanded = await bible_store.write_legacy_document(
            session, project_id, dict(_EXPANDED), source="test"
        )
        # 管线扩写完成时 `_settle_lifecycle` 会把阶段定成 expanded；这里照做，
        # 否则断言的是「阶段没被定过」而不是「阶段跟着文档回去了」。
        await session.execute(
            text("UPDATE bibles SET lifecycle_status = 'expanded' WHERE id = :bid"),
            {"bid": expanded.id},
        )
        await session.commit()
        # 模拟故障现场：指针被按回旧的骨架版本
        await session.execute(
            text(
                "UPDATE project_doc_pointers SET working_version = :v "
                "WHERE project_id = :pid AND doc_type = 'bible'"
            ),
            {"v": skeleton_version, "pid": project_id},
        )
        await session.commit()
        assert expanded.version > skeleton_version

    response = await client.get(f"/api/projects/{project_id}/docs/bible")
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["pointer"]["working_version"] == expanded.version
    data = body["envelope"]["data"]
    assert data["characters"][0]["appearance"], "读回的仍是骨架：扩写字段是空的"
    assert data["power_systems"][0]["hard_rules"]
    # 阶段要随文档一起回去：信封状态只有 draft/confirmed，光看它会把
    # 「已扩写」判成「还需扩写」。
    assert data["lifecycle_status"] == "expanded"
