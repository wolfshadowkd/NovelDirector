"""版本号只给**确认过的**历史用：没确认的草稿就地覆盖，不占新版本。

为什么要这组用例：

重跑开局包原来每次都 `create_bible()`，也就是每次 +1 版。实测一个项目重跑到
第 12 版，而其中没有任何一版被确认过——版本列表里全是同一份东西的残影，作者
分不清哪版是准的，`discard_draft`（放弃草稿）也无从下手。

反过来也有两条不能踩的线：

* 已确认的版本是历史，再覆盖必须开新版本；
* 就地覆盖是破坏性的，所以**模型这次没给出骨架时不能先清空**——否则「生成
  失败」等于「你之前那份也没了」。
"""

from __future__ import annotations

import unittest.mock as mock

import pytest
from sqlalchemy import text

from app.services import bible_pipeline as bp
from app.services import bible_store
from app.db.session import fetch_one

from .test_architecture_v2 import _kernel, _opening_pack_payload, _with_opening_pack


async def _versions(session, project_id: str) -> list[dict]:
    rows = await fetch_one(
        session,
        """
        SELECT COALESCE(json_agg(json_build_object(
                   'version', version, 'status', lifecycle_status) ORDER BY version
               ), '[]'::json) AS rows
          FROM bibles WHERE project_id = CAST(:pid AS UUID)
        """,
        pid=project_id,
    )
    return list((rows or {}).get("rows") or [])


async def _run_pack(session, project_id: str, *, identity: str = "钟楼守夜人"):
    ctx = await bp.build_context(session, project_id, kernel=_kernel())
    with mock.patch.object(bp, "_ask", _with_opening_pack(identity)):
        return await bp.generate_opening_pack(session, project_id, ctx)


@pytest.mark.asyncio
async def test_rerunning_an_unconfirmed_pack_reuses_the_same_version(
    project, session_factory
):
    """重跑开局包：没确认过就还是那一版，实体行整体换掉。"""
    project_id = project["project"]["id"]

    async with session_factory() as session:
        first = await _run_pack(session, project_id, identity="钟楼守夜人")
        await session.commit()
        assert first["aggregate"] is not None
        version = first["aggregate"].version

        second = await _run_pack(session, project_id, identity="换了个守夜人")
        await session.commit()

        rows = await _versions(session, project_id)
        assert max(r["version"] for r in rows) == version, (
            f"未确认的草稿应当就地覆盖，不该长出新版本：{rows}"
        )
        assert second["aggregate"].version == version

        # 内容是真的换了，不是「同版本号 + 旧内容」。
        latest = await bible_store.get_working_bible(session, project_id)
        names = [c.public_identity for c in latest.characters if c.public_identity]
        assert "换了个守夜人" in names, names
        assert latest.characters[0].character_id == "char_mc"
        # 就地覆盖不能留下上一版的残影：实体总数与重跑后一致，不叠加。
        assert len(latest.characters) == len(second["aggregate"].characters)


@pytest.mark.asyncio
async def test_confirmed_bible_gets_a_new_version_on_regenerate(
    project, session_factory
):
    """确认过的版本是历史：再生成必须开新版本，旧版保持 confirmed。"""
    project_id = project["project"]["id"]

    async with session_factory() as session:
        first = await _run_pack(session, project_id)
        await session.commit()
        confirmed = await bible_store.confirm_bible(session, project_id)
        await session.commit()
        assert confirmed["version"] == first["aggregate"].version

        second = await _run_pack(session, project_id)
        await session.commit()

        rows = await _versions(session, project_id)
        assert second["aggregate"].version == confirmed["version"] + 1, (
            f"确认过的圣经被覆盖时必须开新版本：{rows}"
        )
        by_version = {r["version"]: r["status"] for r in rows}
        assert by_version[confirmed["version"]] == "confirmed", (
            "已确认的历史不能被就地改写"
        )
        assert by_version[second["aggregate"].version] == "blueprint_ready"


@pytest.mark.asyncio
async def test_failed_regeneration_keeps_the_previous_draft(project, session_factory):
    """模型这次没给出骨架：上一份草稿必须原样留着。"""
    project_id = project["project"]["id"]

    async with session_factory() as session:
        first = await _run_pack(session, project_id)
        await session.commit()
        version = first["aggregate"].version
        before = await bible_store.get_working_bible(session, project_id)
        before_ids = [c.character_id for c in before.characters]

        ctx = await bp.build_context(session, project_id, kernel=_kernel())
        with mock.patch.object(bp, "_ask", mock.AsyncMock(return_value=None)):
            failed = await bp.generate_opening_pack(session, project_id, ctx)
        await session.commit()

        assert failed["aggregate"] is None
        assert failed["problems"], "调用失败必须报出来，不能静默"

        rows = await _versions(session, project_id)
        assert max(r["version"] for r in rows) == version, rows
        after = await bible_store.get_working_bible(session, project_id)
        assert [c.character_id for c in after.characters] == before_ids, (
            "失败的重跑把已有草稿清空了"
        )


@pytest.mark.asyncio
async def test_in_place_reset_clears_audit_cache_and_field_sources(
    project, session_factory
):
    """就地覆盖要把上一版的审计缓存与字段来源一起清掉，否则新骨架带着旧结论。"""
    project_id = project["project"]["id"]

    async with session_factory() as session:
        first = await _run_pack(session, project_id)
        await session.commit()
        bible_id = first["aggregate"].id
        await bible_store.set_field_sources(
            session, bible_id, {"characters.char_mc.name": "user_edited"}
        )
        await session.execute(
            text(
                "UPDATE bibles SET audit_cache = '{\"issues\": []}'::jsonb, "
                "snapshot_json = '{\"stale\": true}'::jsonb WHERE id = :bid"
            ),
            {"bid": bible_id},
        )
        await session.commit()

        await _run_pack(session, project_id)
        await session.commit()

        row = await fetch_one(
            session,
            "SELECT audit_cache, snapshot_json, field_sources FROM bibles WHERE id = :bid",
            bid=bible_id,
        )
        assert row["audit_cache"] is None
        assert row["snapshot_json"] is None
        assert dict(row["field_sources"] or {}) == {}


@pytest.mark.asyncio
async def test_expanding_a_confirmed_bible_copies_a_draft_first(
    project, session_factory
):
    """确认后还能扩写：自动复制一版草稿，确认版原样不动。

    流程改道之后，第 3 步结束时圣经就被确认了（3B 看过即认可），而第 5 步的
    扩写入口仍然留着。旧代码在这里只抛一句「扩写请先复制一版草稿」，界面上却
    没有这个动作——作者要么整份重生成（丢掉已确认内容），要么卡死。
    """
    from .test_opening_pack_single_call import _wave1_payload

    project_id = project["project"]["id"]

    async def _ask(**kwargs):
        from app.services.model_gateway import GatewayResponse

        return GatewayResponse(
            content="",
            parsed_json=_wave1_payload(),
            node=str(kwargs.get("node") or "bible_expand_wave1"),
            provider="fake",
            model="fake-wave1",
            latency_ms=0,
        )

    async with session_factory() as session:
        first = await _run_pack(session, project_id)
        await session.commit()
        confirmed = await bible_store.confirm_bible(session, project_id)
        await session.commit()
        confirmed_version = confirmed["version"]

        ctx = await bp.build_context(session, project_id, kernel=_kernel())
        with mock.patch.object(bp, "_ask", _ask):
            aggregate, _result = await bp.expand_bible(
                session, project_id, ctx, waves=("wave1",)
            )
        await session.commit()

        # 扩写落在新草稿上，不是确认版。
        assert aggregate.version == confirmed_version + 1, (
            f"已确认的版本不能被就地扩写：{aggregate.version} vs {confirmed_version}"
        )
        assert aggregate.rules, "扩写结果没落到草稿上"

        rows = await _versions(session, project_id)
        by_version = {r["version"]: r["status"] for r in rows}
        assert by_version[confirmed_version] == "confirmed", "确认版被改动了"

        # 确认版内容没被扩写污染。
        frozen = await bible_store.get_bible(session, project_id, confirmed_version)
        assert frozen.rules == [], "扩写写进了已确认的版本"


@pytest.mark.asyncio
async def test_copy_to_draft_keeps_module_status_and_field_sources(
    project, session_factory
):
    """复制草稿不能把「骨架」记成「已扩写」，也不能丢掉字段来源。"""
    project_id = project["project"]["id"]

    async with session_factory() as session:
        first = await _run_pack(session, project_id)
        await session.commit()
        source = first["aggregate"]
        await bible_store.set_field_sources(
            session, source.id, {"characters.char_mc.name": "user_edited"}
        )
        await session.commit()
        before = dict(source.module_status)

        draft = await bible_store.copy_to_draft(session, project_id)
        await session.commit()

        assert draft.version == source.version + 1
        assert draft.lifecycle_status != "confirmed"
        # 骨架模块复制过来仍是 blueprint：记成 expanded 会让界面以为扩写跑完了。
        assert dict(draft.module_status) == before, (
            f"模块状态没跟着内容走：{draft.module_status} vs {before}"
        )
        assert dict(draft.field_sources or {}) == {
            "characters.char_mc.name": "user_edited"
        }, "字段来源丢了：扩写会覆盖作者改过的字段"
        assert [c.character_id for c in draft.characters] == [
            c.character_id for c in source.characters
        ]


@pytest.mark.asyncio
async def test_generate_bible_does_not_rewrite_a_version_genesis_references(
    project, session_factory
):
    """只换圣经、不重写 Genesis 的路径：被 Genesis 记着的那一版不能就地改。

    版本号是那份初始状态的「内容身份」。就地换内容，`_genesis_step` 比数字只会
    得出「没变」，作者会带着一份对不上的开局往下走。
    """
    project_id = project["project"]["id"]

    async with session_factory() as session:
        first = await _run_pack(session, project_id)
        await session.commit()
        version = first["aggregate"].version

        # 模拟「Genesis 已确认并记下它依据的是这一版」。
        await session.execute(
            text(
                "UPDATE projects SET genesis = CAST(:doc AS jsonb) WHERE id = :pid"
            ),
            {
                "pid": project_id,
                "doc": '{"lifecycle_status": "confirmed", "upstream": {"bible_version": %d}}'
                % version,
            },
        )
        await session.commit()

        ctx = await bp.build_context(session, project_id, kernel=_kernel())

        async def _blueprint(*_args, **_kwargs):
            return _opening_pack_payload()["bible"]

        with mock.patch.object(bp, "_ask_blueprint", _blueprint):
            aggregate, _problems = await bp.generate_bible(
                session, project_id, ctx, blueprint_only=True
            )
        await session.commit()

        rows = await _versions(session, project_id)
        assert aggregate.version == version + 1, (
            f"被 Genesis 记着的版本不能就地改写，必须开新版本：{rows}"
        )
