"""Bible 实体调度：inactive 后备设定怎么被请上舞台。

这一组钉住的是「后备库不是死数据」这条设计：骨架期登记的 inactive 人物 /
势力，必须有一条接通的路——而不是每章现编一个新人。

三道闸依次是：候选只能来自库里（模型不许造 ID）、上场前档案必须齐、
有硬冲突就不许上场。
"""

from __future__ import annotations

import pytest

from app.services import bible_dispatch

_DOCUMENT = {
    "bible_version": "2.0",
    "world": {"world_id": "world_01", "name": "雾港", "background": "黑雾"},
    "characters": [
        {
            "character_id": "char_mc",
            "name": "林澈",
            "role_tier": "protagonist",
            "public_identity": "钟楼守夜人",
        },
        {
            "character_id": "char_boss",
            "name": "笑面先生",
            "role_tier": "antagonist",
            "stage": "inactive",
        },
        {
            "character_id": "char_full",
            "name": "周砚",
            "role_tier": "key_partner",
            "stage": "inactive",
            "public_identity": "二层管理员",
            "gender": "男",
            "age": "40",
            "core_contrast": "极度守规矩，却偷偷改账",
            "baseline_goal": "把配额补平",
            "narrative_value": "目标与主角直接冲突的下一位上门者",
        },
    ],
    "locations": [
        {
            "location_id": "loc_pier",
            "name": "沉船坞",
            "strategic_value": "备用电源",
            "stage": "inactive",
        }
    ],
    "factions": [
        {
            "faction_id": "fac_tide",
            "name": "潮汐议会",
            "purpose": "按配额收割黑雾",
            "stage": "inactive",
        }
    ],
}


def test_inactive_entities_only_returns_backlog():
    chars = bible_dispatch.inactive_entities(_DOCUMENT, "characters")
    assert [c["character_id"] for c in chars] == ["char_boss", "char_full"]


def test_pick_candidates_drops_unknown_and_active_ids():
    """模型只能点名库里的 inactive 实体，不许顺手造一个新人。"""
    picked = bible_dispatch.pick_candidates(
        _DOCUMENT,
        module="characters",
        wanted_ids=["char_full", "char_mc", "char_invented"],
    )
    assert [c["character_id"] for c in picked] == ["char_full"]


def test_dispatch_requires_profile_before_going_on_stage():
    """ antagonist 缺档案：可以登记，但不能上场——否则正文只能现编身份。"""
    problems = bible_dispatch.dispatch_problems(
        {"character_id": "char_boss", "name": "笑面先生", "role_tier": "antagonist"},
        "characters",
    )
    assert problems and "gender" in problems[0]


def test_dispatch_allows_minor_character_with_minimal_profile():
    problems = bible_dispatch.dispatch_problems(
        {
            "character_id": "char_walker",
            "name": "摆摊老头",
            "role_tier": "supporting",
            "public_identity": "街口卖热汤的",
        },
        "characters",
    )
    assert problems == []


def test_dispatch_requires_module_specific_fields():
    assert bible_dispatch.dispatch_problems(
        {"location_id": "loc_x", "name": "暗巷"}, "locations"
    )
    assert bible_dispatch.dispatch_problems(
        {"faction_id": "fac_x", "name": "议会"}, "factions"
    )
    assert bible_dispatch.dispatch_problems(
        {"item_id": "item_x", "name": "钥匙"}, "items"
    )


def test_stage_patch_targets_the_right_id_field():
    assert bible_dispatch.stage_patch("characters", "char_full") == {
        "character_id": "char_full",
        "stage": "active",
    }
    assert bible_dispatch.stage_patch("locations", "loc_pier", stage="inactive") == {
        "location_id": "loc_pier",
        "stage": "inactive",
    }


@pytest.mark.asyncio
async def test_schedule_promotes_a_ready_stub(client, project, session_factory):
    """档案齐全的后备人物：调度后库里的 stage 必须变成 active。"""
    from app.services import bible_store

    project_id = project["project"]["id"]
    async with session_factory() as session:
        await bible_store.write_legacy_document(session, project_id, dict(_DOCUMENT))
        await session.commit()

    from app.core.config import settings

    original = settings.bible_gate_enforce
    settings.bible_gate_enforce = False
    try:
        res = await client.post(
            f"/api/projects/{project_id}/docs/bible/dispatch",
            json={"module": "characters", "entity_id": "char_full"},
        )
    finally:
        settings.bible_gate_enforce = original
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["ok"] is True, body
    stages = {
        c["character_id"]: c["stage"] for c in body["envelope"]["data"]["characters"]
    }
    assert stages["char_full"] == "active"
    # 没被点名的仍是后备：调度只动点名的那个。
    assert stages.get("char_boss") in (None, "inactive")


@pytest.mark.asyncio
async def test_schedule_rejects_incomplete_stub(client, project, session_factory):
    """档案不全的对手不许上场，实体保持 inactive。"""
    from app.services import bible_store

    project_id = project["project"]["id"]
    async with session_factory() as session:
        await bible_store.write_legacy_document(session, project_id, dict(_DOCUMENT))
        await session.commit()

    res = await client.post(
        f"/api/projects/{project_id}/docs/bible/dispatch",
        json={"module": "characters", "entity_id": "char_boss"},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["ok"] is False
    assert body["missing"]
    stages = {
        c["character_id"]: c["stage"] for c in body["envelope"]["data"]["characters"]
    }
    assert stages["char_boss"] == "inactive"


@pytest.mark.asyncio
async def test_dispatch_listing_exposes_backlog(client, project, session_factory):
    from app.services import bible_store

    project_id = project["project"]["id"]
    async with session_factory() as session:
        await bible_store.write_legacy_document(session, project_id, dict(_DOCUMENT))
        await session.commit()

    res = await client.get(f"/api/projects/{project_id}/docs/bible/dispatch")
    assert res.status_code == 200, res.text
    modules = res.json()["modules"]
    assert {c["character_id"] for c in modules["characters"]} == {"char_boss", "char_full"}
    assert [f["faction_id"] for f in modules["factions"]] == ["fac_tide"]


# ---------------------------------------------------------------------------
# 3. 新增实体：直接写入，但过审计；只有 active 才标下游失效
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_adding_an_active_entity_marks_downstream_stale(
    client, project, session_factory
):
    """新增已登台人物会改变 t=0 的可用阵容，下游必须被标失效。"""
    from app.services import bible_store

    project_id = project["project"]["id"]
    async with session_factory() as session:
        await bible_store.write_legacy_document(session, project_id, dict(_DOCUMENT))
        await session.commit()

    from app.core.config import settings

    original = settings.bible_gate_enforce
    settings.bible_gate_enforce = False
    try:
        res = await client.post(
            f"/api/projects/{project_id}/docs/bible/entities",
            json={
                "module": "characters",
                "entities": [
                    {
                        "character_id": "char_new",
                        "name": "守夜人的徒弟",
                        "role_tier": "supporting",
                        "public_identity": "跟着林澈上夜班的孩子",
                        "stage": "active",
                    }
                ],
            },
        )
    finally:
        settings.bible_gate_enforce = original
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["ok"] is True, body
    assert body["written"] == 1
    ids = {c["character_id"] for c in body["envelope"]["data"]["characters"]}
    assert "char_new" in ids


@pytest.mark.asyncio
async def test_adding_an_inactive_entity_does_not_mark_downstream_stale(
    client, project, session_factory
):
    """登记备用设定不影响 t=0：每加一个就要求重推 Genesis 只会变成噪音。"""
    from app.services import bible_store

    project_id = project["project"]["id"]
    async with session_factory() as session:
        await bible_store.write_legacy_document(session, project_id, dict(_DOCUMENT))
        await session.commit()

    from app.core.config import settings

    original = settings.bible_gate_enforce
    settings.bible_gate_enforce = False
    try:
        res = await client.post(
            f"/api/projects/{project_id}/docs/bible/entities",
            json={
                "module": "characters",
                "entities": [
                    {
                        "character_id": "char_later",
                        "name": "迟来的审计员",
                        "role_tier": "antagonist",
                        "stage": "inactive",
                    }
                ],
            },
        )
    finally:
        settings.bible_gate_enforce = original
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["ok"] is True, body
    assert body["stale"] == []


@pytest.mark.asyncio
async def test_adding_incomplete_entity_is_rejected(client, project, session_factory):
    """缺档案的新实体不许入库，否则后续每处读它都要再判一次空。"""
    from app.services import bible_store

    project_id = project["project"]["id"]
    async with session_factory() as session:
        await bible_store.write_legacy_document(session, project_id, dict(_DOCUMENT))
        await session.commit()

    res = await client.post(
        f"/api/projects/{project_id}/docs/bible/entities",
        json={
            "module": "characters",
            "entities": [{"character_id": "char_bad", "name": "无名氏", "role_tier": "antagonist"}],
        },
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["ok"] is False
    assert body["written"] == 0
    assert body["missing"]


# ---------------------------------------------------------------------------
# 最小演出卡（v4.0）：本章上场的实体，外观 / 声线 / 感官必须当场补齐
# ---------------------------------------------------------------------------
def test_performance_problems_follows_the_two_layer_split():
    """演出核心缺了就报，深层履历留白不算缺。

    为什么非得分开：外貌与声线一旦缺席，正文里的写手会现编——第 1 章「瘦脏的
    无赖相」，第 5 章变成「斯文体面」，前后打架且无法回改。童年与内部派系却应该
    留到剧情真正触及时再定，提前写死等于替作者把后面几百章定了。
    """
    bare = {"character_id": "char_mc", "name": "林澈", "role_tier": "protagonist"}
    missing = bible_dispatch.performance_problems(bare, "characters")
    assert "appearance" in missing
    assert "voice_profile.speech_style" in missing
    # 深层履历不在这一层的要求里
    assert not any(f.startswith("background") for f in missing)

    full = {
        **bare,
        "appearance": "瘦高，左眉骨一道旧疤",
        "voice_profile": {"speech_style": "语速慢，喜欢反问", "catchphrase": "你确定？"},
        "stable_traits": ["手上总有灰"],
    }
    assert bible_dispatch.performance_problems(full, "characters") == []


def test_performance_problems_by_module():
    assert bible_dispatch.performance_problems(
        {"location_id": "loc_x", "name": "暗巷"}, "locations"
    ) == ["sensory_detail", "stable_features", "access_conditions"]
    assert bible_dispatch.performance_problems(
        {"item_id": "item_x", "name": "钥匙"}, "items"
    ) == ["physical_appearance", "abnormal_detail"]
    # 势力不"上台亮相"，没有演出卡一说
    assert bible_dispatch.performance_problems({"faction_id": "f"}, "factions") == []


def test_performance_gaps_only_lists_active_entities():
    """只报**已 active** 的实体：inactive 的后备设定缺字段是正常状态。"""
    document = {
        "characters": [
            {
                "character_id": "char_mc",
                "name": "林澈",
                "role_tier": "protagonist",
                "public_identity": "钟楼守夜人",
            },
            {
                "character_id": "char_boss",
                "name": "笑面先生",
                "role_tier": "antagonist",
                "stage": "inactive",
            },
        ]
    }
    gaps = bible_dispatch.performance_gaps(document, ("characters",))
    assert [g["entity_id"] for g in gaps] == ["char_mc"]
    assert gaps[0]["name"] == "林澈"
    assert "appearance" in gaps[0]["missing"]
