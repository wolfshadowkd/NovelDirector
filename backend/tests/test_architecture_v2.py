"""Architecture v2：权威归属、Bible 版本化、校验闸门、伏笔状态机与派生索引。

这一组测试只钉「方案里最容易在实现时走偏」的地方：

1. 模型不能把严重度升级成 blocking（`monotonic_severity`）；
2. Bible 每次写入都是新版本，确认才推进 `projects.bible_version`；
3. 确定性校验（状态版本过期 / 章节已定稿 / 重复序号）必须产出 blocking，
   并且 blocking 只来自代码；
4. 伏笔没有证据不能推进，非法转移直接拒绝；
5. 叙事信号是派生看板，永不阻断；
6. Unknown 是派生索引：同一来源不重复，源消失后自动 resolved。
"""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace
from typing import ClassVar

import pytest
from sqlalchemy import text

from app.core.errors import Conflict, NotFound
from app.db.session import SessionLocal, fetch_all, fetch_one
from app.services import bible_pipeline, bible_store
from app.services.arch_v2 import (
    authority,
    documents,
    foreshadow_manager,
    narrative,
    unknown,
    validation,
)


def _bible_document(**overrides) -> dict:
    document = {
        "world": {"era": "现代", "location": "雾港"},
        "world_rules": [{"rule": "死者不能复生"}],
        "ability_systems": [],
        "characters": [
            {"name": "林澈", "role": "protagonist", "core_desire": "查清父亲失踪"},
            {"name": "苏晚", "role": "antagonist", "core_desire": "守住钟楼秘密"},
        ],
        "relationships": [],
        "mystery_registry": [],
        "knowledge_boundaries": {"character_knowledge": [], "reader_knowledge": []},
        "unresolved_items": [
            {"field": "钟楼为何停在十一点五十九分", "importance": "high", "reason": "主线谜底"}
        ],
    }
    document.update(overrides)
    return document


async def _project_row(session_factory, project_id: str) -> dict:
    async with session_factory() as session:
        row = (
            await session.execute(
                text("SELECT * FROM projects WHERE id = :pid"), {"pid": project_id}
            )
        ).mappings().one()
        return dict(row)


# ---------------------------------------------------------------------------
# 权威与严重度
# ---------------------------------------------------------------------------


def test_severity_is_monotonic_downwards_only():
    assert authority.monotonic_severity("blocking") == "warning"
    assert authority.monotonic_severity("warning") == "warning"
    assert authority.monotonic_severity("advisory") == "advisory"
    assert authority.monotonic_severity("nonsense") == "advisory"
    assert authority.monotonic_severity("blocking", ceiling="advisory") == "advisory"


def test_conflict_matrix_separates_belief_from_fact():
    belief = authority.resolve_conflict("character_belief_vs_truth")
    assert belief["blocking"] is False
    assert belief["action"] == "not_an_error"

    canon = authority.resolve_conflict("canon_vs_bible_hard")
    assert canon["blocking"] is True
    assert canon["authoritative"] == "author"

    planning = authority.resolve_conflict("canon_vs_planning")
    assert planning["blocking"] is False
    assert planning["action"] == "planning_stale"


# ---------------------------------------------------------------------------
# Bible 版本化
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_bible_writes_new_version_and_confirms(project, session_factory):
    project_id = project["project"]["id"]
    async with session_factory() as session:
        # 建项目时已经落了一版确认态基线（演示项目），所以这里从「当前版本 +1」起算。
        baseline = await documents.current_bible(session, project_id, confirmed_only=True)
        assert baseline is not None, "建项目必须落一版已确认的 Bible 基线"
        base_version = baseline["version"]

        first = await documents.write_bible_document(
            session, project_id, _bible_document(), change_reason="v0"
        )
        second = await documents.write_bible_document(
            session, project_id, _bible_document(world={"era": "近未来"}), change_reason="v1"
        )
        assert first["version"] == base_version + 1
        assert second["version"] == base_version + 2

        confirmed = await documents.confirm_bible_document(session, project_id)
        assert confirmed["version"] == base_version + 2
        assert confirmed["status"] == "confirmed"

        current = await documents.current_bible(session, project_id, confirmed_only=True)
        assert current["version"] == base_version + 2
        # v3 投影里 `era` 是 `{name, description}`：老形状的一句人话落进 name。
        assert current["document"]["world"]["era"]["name"] == "近未来"

    row = await _project_row(session_factory, project_id)
    assert row["bible_version"] == base_version + 2


@pytest.mark.asyncio
async def test_bible_confirmation_clears_cached_audit(project, session_factory):
    """确认即接受审计结论：已确认的 Bible 不再挂着审计警告缓存。"""
    project_id = project["project"]["id"]
    async with session_factory() as session:
        written = await documents.write_bible_document(
            session, project_id, _bible_document(), change_reason="audit cache"
        )
        cache = {
            "content_hash": "stale",
            "passed": False,
            "blocking_conflicts": [],
            "warnings": [{"field_paths": ["world"], "issue": "示例警告"}],
            "phase": "skeleton",
        }
        await session.execute(
            text("UPDATE bibles SET audit_cache = CAST(:cache AS jsonb) WHERE id = :bid"),
            {"cache": json.dumps(cache), "bid": written["id"]},
        )
        await session.commit()

        await documents.confirm_bible_document(session, project_id)
        row = await fetch_one(
            session,
            "SELECT audit_cache FROM bibles WHERE id = :bid",
            bid=written["id"],
        )
        assert row["audit_cache"] is None


@pytest.mark.asyncio
async def test_bible_confirm_rejects_missing_document(project, session_factory):
    """没有 Bible 行时确认必须 NotFound，而不是悄悄确认一个空版本。

    新建项目会带一版演示基线，所以这里先把它清掉，模拟「老项目还没有 Bible」。
    """
    project_id = project["project"]["id"]
    async with session_factory() as session:
        await session.execute(
            text("DELETE FROM bibles WHERE project_id = :pid"), {"pid": project_id}
        )
        await session.commit()
        with pytest.raises(NotFound):
            await documents.confirm_bible_document(session, project_id)


# ---------------------------------------------------------------------------
# 确定性校验
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_validation_blocks_stale_state_version(project, session_factory):
    project_id = project["project"]["id"]
    async with session_factory() as session:
        result = await validation.validate_delta_draft(
            session,
            project_id,
            draft_id=None,
            chapter_id=project["chapter_id"],
            expected_state_version=999,
            items=[],
            chapter_text=None,
        )
    assert result["overall_status"] == "blocked"
    assert "state_version_conflict" in result["blocking_issue_ids"]
    assert result["commit_eligible"] is False


@pytest.mark.asyncio
async def test_validation_blocks_duplicate_seq(project, session_factory):
    project_id = project["project"]["id"]
    async with session_factory() as session:
        state_version = (
            await session.execute(
                text("SELECT state_version FROM projects WHERE id = :pid"),
                {"pid": project_id},
            )
        ).scalar_one()
        result = await validation.validate_delta_draft(
            session,
            project_id,
            draft_id=None,
            chapter_id=project["chapter_id"],
            expected_state_version=int(state_version),
            items=[
                {"seq": 1, "state_domain": "world", "state_path": "weather"},
                {"seq": 1, "state_domain": "world", "state_path": "weather"},
            ],
        )
    assert "dup_seq_1" in result["blocking_issue_ids"]


# ---------------------------------------------------------------------------
# 伏笔状态机
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_foreshadow_requires_evidence_and_valid_transition(project, session_factory):
    project_id = project["project"]["id"]
    chapter_id = project["chapter_id"]
    async with session_factory() as session:
        planned = await foreshadow_manager.plan_foreshadow(
            session, project_id, content="钟楼指针倒转", importance=5
        )
        assert planned["state"] == "planned"

        with pytest.raises(Conflict):
            await foreshadow_manager.advance(
                session,
                project_id,
                foreshadow_id=planned["id"],
                event_type="setup",
                description="没有证据",
            )

        planted = await foreshadow_manager.advance(
            session,
            project_id,
            foreshadow_id=planned["id"],
            event_type="setup",
            chapter_id=chapter_id,
            evidence_ref="chapter:1",
        )
        assert planted["state"] == "planted"

        with pytest.raises(Conflict):
            await foreshadow_manager.advance(
                session,
                project_id,
                foreshadow_id=planned["id"],
                event_type="setup",
                chapter_id=chapter_id,
                evidence_ref="chapter:1",
            )

        revealed = await foreshadow_manager.advance(
            session,
            project_id,
            foreshadow_id=planned["id"],
            event_type="reveal",
            chapter_id=chapter_id,
            evidence_ref="chapter:1",
        )
        assert revealed["state"] == "revealed"

        events = await foreshadow_manager.evidence(session, project_id, planned["id"])
        assert [event["event_type"] for event in events] == ["setup", "reveal"]


# ---------------------------------------------------------------------------
# 叙事信号
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_narrative_snapshot_is_never_blocking(project, session_factory):
    project_id = project["project"]["id"]
    async with session_factory() as session:
        await narrative.recompute(session, project_id)
        snapshot = await narrative.snapshot(session, project_id)
    assert snapshot["blocking"] is False
    assert snapshot["state_version"] >= 0


# ---------------------------------------------------------------------------
# Unknown Registry
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_unknown_refresh_is_idempotent_and_resolves(project, session_factory):
    project_id = project["project"]["id"]
    async with session_factory() as session:
        await documents.write_bible_document(session, project_id, _bible_document())
        await documents.confirm_bible_document(session, project_id)

        first = await unknown.refresh(session, project_id)
        assert first["open"] >= 1
        items = await unknown.list_items(session, project_id)
        assert len(items) == 1
        assert items[0]["decision_priority"] == "high"

        second = await unknown.refresh(session, project_id)
        assert second["open"] == first["open"]
        again = await unknown.list_items(session, project_id)
        assert len(again) == 1, "同一来源不应重复派生"

        # 源文档不再包含这条未知 → 派生条目关闭，源文档本身不被修改。
        await documents.write_bible_document(
            session, project_id, _bible_document(unresolved_items=[])
        )
        await documents.confirm_bible_document(session, project_id)
        await unknown.refresh(session, project_id)
        assert await unknown.list_items(session, project_id) == []


# ---------------------------------------------------------------------------
# API 冒烟
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_architecture_api_smoke(client, project):
    project_id = project["project"]["id"]
    base = f"/api/projects/{project_id}/architecture"

    authority_response = await client.get(f"{base}/authority")
    assert authority_response.status_code == 200, authority_response.text
    assert "authority" in authority_response.json()

    state_response = await client.get(f"{base}/onboarding")
    assert state_response.status_code == 200, state_response.text
    assert state_response.json()["next_step"] == "kernel"

    bible_response = await client.get(f"{base}/bible")
    assert bible_response.status_code == 200
    # 新建项目自带一版演示基线（source=mvp_bootstrap），所以 current 不是空。
    current_bible = bible_response.json()["current"]
    assert current_bible is not None
    assert current_bible["source"] == "mvp_bootstrap"

    unknown_response = await client.get(f"{base}/unknown")
    assert unknown_response.status_code == 200
    assert unknown_response.json()["items"] == []

    narrative_response = await client.get(f"{base}/narrative")
    assert narrative_response.status_code == 200
    assert narrative_response.json()["blocking"] is False

    foreshadow_response = await client.get(f"{base}/foreshadows")
    assert foreshadow_response.status_code == 200


@pytest.mark.asyncio
async def test_architecture_generate_in_flight_lock(client, project):
    from app.api.routes_projects import _IN_FLIGHT_PROJECT_TASKS
    project_id = project["project"]["id"]
    task_key = f"architecture:{project_id}"
    _IN_FLIGHT_PROJECT_TASKS.add(task_key)
    try:
        res = await client.post(f"/api/projects/{project_id}/architecture/generate", json={})
        assert res.status_code == 422
        assert "正在设计生成中" in res.text
    finally:
        _IN_FLIGHT_PROJECT_TASKS.discard(task_key)


@pytest.mark.asyncio
async def test_bible_api_write_and_confirm(client, project):
    project_id = project["project"]["id"]
    base = f"/api/projects/{project_id}/architecture"
    created = await client.put(f"{base}/bible", json={"document": _bible_document()})
    assert created.status_code == 200, created.text
    # 每次 PUT 都是新版本（基线 v1 已存在），绝不原地覆盖。
    assert created.json()["version"] >= 2

    confirmed = await client.post(f"{base}/bible/confirm")
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["status"] == "confirmed"

    listed = await client.get(f"{base}/unknown")
    assert listed.json()["items"], "确认 Bible 后应派生未决项"


@pytest.mark.asyncio
async def test_delta_commit_requires_approval(client, project, session_factory):
    """草案没批准就提交必须 409，而不是悄悄落事实。"""
    from app.services.arch_v2 import delta

    project_id = project["project"]["id"]
    chapter_id = project["chapter_id"]
    async with session_factory() as session:
        draft = await delta.extract_draft(
            session,
            project_id,
            chapter_id=chapter_id,
            chapter_text="第一章正文",
            spec={"id": None, "scenes": []},
        )
    draft_id = draft["draft"]["id"]

    base = f"/api/projects/{project_id}/architecture"
    response = await client.post(f"{base}/drafts/{draft_id}/commit", json={})
    assert response.status_code in {409, 422}, response.text

    approved = await client.post(f"{base}/drafts/{draft_id}/approve")
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "approved"

    empty_commit = await client.post(f"{base}/drafts/{draft_id}/commit", json={})
    # fallback 草案没有明细：批准后提交应为 422（没有可提交的明细），
    # 而不是 500，也不能凭空造一条事实。
    assert empty_commit.status_code == 422, empty_commit.text


# ---------------------------------------------------------------------------
# 开书四步：确认门由服务端把住
# ---------------------------------------------------------------------------


def _field(value: str, status: str = "confirmed", source: str = "user_input") -> dict:
    return {"value": value, "status": status, "source": source}


def _kernel() -> dict:
    """一份能通过确认门槛的纯值内核（§6.1）。"""
    return {
        "kernel_version": "1.0",
        "lifecycle_status": "draft",
        "story_identity": {
            "title": "停摆怀表",
            "primary_genre": "末世",
            "secondary_genres": ["时间循环"],
            "narrative_tone": ["冷峻"],
            "tone_execution": "情绪越重，句子越短；用钟声切断每轮回忆。",
        },
        "story_premise": "守夜人想用停摆的怀表找回妹妹，钟楼每夜把时间拨回原点。",
        "protagonist_core": {
            "role": "钟楼守夜人",
            "temperament": "沉默、执拗，习惯把恐惧压成一句短话",
            "primary_goal": "找回妹妹",
            "core_motivation": "不肯接受妹妹已死",
            "stakes": "失败则连妹妹的名字都记不起",
        },
        "central_conflict": "守夜人 vs 维持循环的钟楼。",
        "dramatic_question": "妹妹为什么死在第一轮之前？",
        "narrative_engine": {
            "core_mechanism": "每轮循环他都差一步救下她。",
            "progression_mechanism": "他的记忆每轮少一点。",
            "escalation_mechanism": "能改写的结果越来越少。",
        },
        "commercial_positioning": {
            "platform_fit": "强钩子开篇，每章一次可验证的翻盘。",
            "target_audience": "喜欢规则解谜与亲情线的读者。",
            "selling_points": ["时间循环规则可推理", "每轮翻盘都有代价"],
            "execution_risks": ["循环机制疲劳"],
        },
        "reader_promise": {
            "core_experience": "看一个人用有限的十二小时反复试错。",
            "emotional_arc": "明知不可为仍要试的执拗，到学会告别。",
            "core_payoffs": [
                {
                    "payoff": "信息差翻盘：靠上一轮记住的细节先手拿回主动。",
                    "category": "dramatic",
                }
            ],
        },
        "ending_direction": "主角学会与妹妹的死相处。",
        "creative_boundaries": {
            "must_preserve": ["妹妹始终不知道自己在循环里"],
            "must_avoid": [],
        },
        "pending_decisions": [],
    }


def _genesis_document() -> dict:
    def item(value: str) -> dict:
        return {
            "value": value,
            "status": "confirmed",
            "source": "user_input",
            "source_refs": [],
        }
    return {
        "genesis_version": "1.0",
        "lifecycle_status": "draft",
        "metadata": {"story_id": "story_001", "opening_anchor": "", "source_versions": {}},
        "world_state": {"conditions": [item("末世已经发生。")]},
        "entity_states": [],
        "relationship_states": [],
        "inventory_states": [],
        "knowledge_states": [],
        "active_conditions": [],
        "initialization_manifest": [{"domain": "world_conditions", "status": "initialized"}],
        "unresolved_items": [],
    }


@pytest.mark.asyncio
async def test_onboarding_kernel_confirm_advances_gate(client, project):
    project_id = project["project"]["id"]
    base = f"/api/projects/{project_id}/architecture"

    response = await client.post(f"{base}/onboarding/kernel/confirm", json={"kernel": _kernel()})
    assert response.status_code == 200, response.text
    assert response.json()["step"] == "kernel"

    state = (await client.get(f"{base}/onboarding")).json()
    assert state["steps"]["kernel"]["done"] is True
    # 演示项目建库时就带了已确认的 Bible 基线，所以内核之后直接是 genesis。
    assert state["next_step"] == "genesis"


@pytest.mark.asyncio
async def test_onboarding_genesis_confirm_accepts_draft(project, session_factory):
    """作者按下确认时传的是草案：服务端必须自己跑校验再标 confirmed。"""
    from app.services.arch_v2 import onboarding

    project_id = project["project"]["id"]
    async with session_factory() as session:
        first = await onboarding.confirm_genesis(
            session, project_id, genesis=_genesis_document()
        )
    assert first["genesis"]["lifecycle_status"] == "confirmed"

    # 幂等：同一份内容再确认一次不报错，也不产生第二个版本。
    async with session_factory() as session:
        second = await onboarding.confirm_genesis(
            session, project_id, genesis=_genesis_document()
        )
    assert second["genesis"]["lifecycle_status"] == "confirmed"


@pytest.mark.asyncio
async def test_onboarding_opening_draft_does_not_persist(
    client, project, session_factory
):
    """第三步上半只出草案：不写库，换开局可以重来。"""
    project_id = project["project"]["id"]
    base = f"/api/projects/{project_id}/architecture"

    await client.post(f"{base}/onboarding/kernel/confirm", json={"kernel": _kernel()})
    response = await client.post(f"{base}/onboarding/opening/draft", json={})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["source"] in {"model", "fallback"}
    assert body["proposal"]["options"]
    assert body["proposal"]["variation_axis"] in {"stage", "position"}

    async with session_factory() as session:
        stored = await fetch_one(
            session,
            "SELECT opening_conditions FROM projects WHERE id = :pid",
            pid=project_id,
        )
    assert not stored["opening_conditions"]


def _t0_shot() -> dict:
    return {
        "option_id": "A",
        "when": "停电后第 3 分钟",
        "preview": "主角蹲在配电箱前，黑雾正从窗缝渗进来。",
        "pacing_gain": "第一秒就在危险里。",
        "pacing_cost": "读者还不认识主角。",
        "is_recommended": True,
    }


_REAL_GENERATE_BIBLE = bible_pipeline.generate_bible


def _pack_characters() -> list:
    from app.schemas.bible_v3 import BibleCharacter

    return [
        BibleCharacter(
            character_id="char_mc",
            name="林澈",
            role_tier="protagonist",
            gender="男",
            age="27",
            public_identity="钟楼守夜人",
            core_contrast="怕黑却守了三年夜班",
            baseline_goal="找回妹妹",
            narrative_value="整本书都围着他找妹妹展开",
        ),
        BibleCharacter(
            character_id="char_butler",
            name="老周",
            role_tier="supporting",
            gender="男",
            age="60",
            public_identity="钟楼看守",
            core_contrast="嘴硬心软",
            baseline_goal="守着钟楼",
            narrative_value="给开局提供可互动的人",
        ),
    ]


def _opening_pack_payload(identity: str = "钟楼守夜人") -> dict:
    """开局包一次调用的模型输出：`{bible, genesis}` 同在一个 JSON 里。

    故意只放 t=0 需要的那一小块骨架（一个世界、两个在场角色、一个地点），
    与真实提示词要求的「最小骨架」一致——扩写期才补规则、体系、势力和谜题。
    """
    chars = _pack_characters()
    chars[0].public_identity = identity
    return {
        "bible": {
            "worlds": [
                {
                    "world_id": "world_01",
                    "name": "雾港",
                    "world_type": "fictional",
                    "core_premise": "黑雾每夜吞掉一条街，只有钟声能让它退回去。",
                    "background": "十年前港口事故后，海上的黑雾开始上岸。",
                    "setting": "港城只剩钟楼一带还亮着灯，其余街区入夜即封。",
                    "summary": "一座靠钟声活着的城。",
                }
            ],
            "characters": [c.model_dump(mode="json") for c in chars],
            "locations": [
                {
                    "location_id": "loc_clocktower",
                    "name": "钟楼",
                    "location_type": "据点",
                    "strategic_value": "全城唯一还有电的地方",
                    "connected_location_ids": ["loc_pier"],
                },
                {
                    # 开局舞台要求「困局地 + 眼前看得见的下一处」，两处必须连通。
                    "location_id": "loc_pier",
                    "name": "沉船坞",
                    "location_type": "港口",
                    "strategic_value": "钟楼停电后唯一的备用电源，隔着一条铁桥",
                    "connected_location_ids": ["loc_clocktower"],
                },
            ],
            "items": [],
            "rules": [],
            "power_systems": [],
            "factions": [
                {
                    # 影子上的位接口：inactive，当前阻力倒下后从这里派生新压力。
                    "faction_id": "fac_fog_tide",
                    "name": "潮汐议会",
                    "faction_type": "教会",
                    "purpose": "每晚按配额收割黑雾，钟楼的钟声只是它们留下的乐子",
                    "narrative_value": "钟声一旦停三天，议会就会派人下来查账，届时真正的阻力到场",
                    "base_location_id": None,
                    "stage": "inactive",
                }
            ],
            "relationships": [],
            "mysteries": [],
            "not_applicable_modules": ["items", "relationships"],
        },
        "genesis": {
            "world_conditions": [
                "午夜之后黑雾从海面升起",
                "钟楼是唯一还亮着灯的地方",
            ],
            "starting_location": {
                "location_id": "loc_clocktower",
                "name": "钟楼",
                "environment": "锈蚀的齿轮与潮湿的铁锈味",
            },
            "character_states": [
                {
                    "character_id": "char_mc",
                    "name": "林澈",
                    "existence": "active_on_stage",
                    "physical_condition": "手背被划开一道口子",
                    "emotional_state": "紧绷",
                    "immediate_goal": "修好配电箱",
                    "current_location_id": "loc_clocktower",
                },
                {
                    "character_id": "char_butler",
                    "name": "老周",
                    "existence": "active_on_stage",
                    "current_location_id": "loc_clocktower",
                },
            ],
            "relationship_states": [],
            "inventory_states": [],
            "empty_inventory_confirmed": True,
            "knowledge_states": [],
            "active_pressures": ["黑雾正顺着窗缝往钟楼里渗"],
            "unresolved_items": [],
        },
    }


def _with_opening_pack(identity: str = "钟楼守夜人", calls: list | None = None):
    """把开局包那一次模型调用换成固定输出。

    测试库的 fake provider 给不出这么大的 JSON，所以只替换 `_ask`（模型那一半）；
    提示词拼装、最小骨架落库、身份校验、Genesis 归一化全都走真实代码。
    `calls` 传一个列表进来可以数调用次数——合并成一次请求正是这一步的重点。
    """
    from app.services.model_gateway import GatewayResponse

    payload = _opening_pack_payload(identity)

    async def _ask(**kwargs):
        if calls is not None:
            calls.append(kwargs.get("node"))
        return GatewayResponse(
            content="",
            parsed_json=payload,
            node=str(kwargs.get("node") or "opening_pack"),
            provider="fake",
            model="fake-opening-pack",
            latency_ms=0,
        )

    return _ask


def _with_characters(identity: str = "钟楼守夜人"):
    """旧流程（两次调用）的桩：给骨架补一份人物。

    只有仍然走 `generate_bible` 的老用例需要它；开局包用例一律用
    `_with_opening_pack`。
    """

    # patch 之后同一个模块里的名字会被换掉，所以要在 patch 之前拿到真函数。
    real_generate = _REAL_GENERATE_BIBLE

    async def _generate(session, pid, ctx, **kwargs):
        await real_generate(session, pid, ctx, **kwargs)
        aggregate = await bible_store.get_working_bible(session, pid)
        if aggregate is not None and not aggregate.characters:
            chars = _pack_characters()
            chars[0].public_identity = identity
            await bible_store.replace_module(
                session, aggregate.id, "characters", chars, status="blueprint"
            )
            await session.commit()
            aggregate = await bible_store.get_working_bible(session, pid)
        return aggregate, []

    return _generate


@pytest.mark.asyncio
async def test_opening_pack_builds_bible_and_genesis_together(client, project, session_factory):
    """选定一个开局镜头后，**一次**调用同时生成 Bible 骨架 + Genesis，并一起落库。"""
    import unittest.mock as mock

    from app.services import bible_pipeline as bp

    project_id = project["project"]["id"]
    base = f"/api/projects/{project_id}/architecture"
    await client.post(f"{base}/onboarding/kernel/confirm", json={"kernel": _kernel()})

    calls: list[str] = []
    with mock.patch.object(bp, "_ask", _with_opening_pack(calls=calls)):
        res = await client.post(f"{base}/onboarding/opening/pack", json={"option": _t0_shot()})
    assert res.status_code == 200, res.text
    body = res.json()
    assert calls == ["opening_pack"], f"开局包应当只调一次模型，实际：{calls}"
    assert body["chosen"]["option_id"] == "A"
    assert body["selection"]["confirmed"] is True
    assert body["bible"], "开局包没有生成 Bible 骨架"
    assert body["genesis"]["opening_option_id"] == "A"
    assert body["genesis"]["lifecycle_status"] == "confirmed"

    async with session_factory() as session:
        stored = await fetch_one(
            session,
            "SELECT opening_conditions, genesis FROM projects WHERE id = :pid",
            pid=project_id,
        )
    opening = stored["opening_conditions"]
    assert isinstance(opening, dict) and opening["chosen_option_id"] == "A"
    assert opening["protagonist"]["role"] == "钟楼守夜人"
    assert stored["genesis"]["opening_option_id"] == "A"


@pytest.mark.asyncio
async def test_opening_pack_locks_protagonist_identity_from_kernel(client, project, session_factory):
    """主角身份以 Kernel 为准：开局包里要带上是 Kernel 那个人，名字来自 Bible。"""
    from app.services import bible_pipeline

    onboarding = SimpleNamespace(bible_pipeline=bible_pipeline)

    project_id = project["project"]["id"]
    base = f"/api/projects/{project_id}/architecture"
    await client.post(f"{base}/onboarding/kernel/confirm", json={"kernel": _kernel()})

    import unittest.mock as mock

    with mock.patch.object(onboarding.bible_pipeline, "_ask", _with_opening_pack()):
        res = await client.post(f"{base}/onboarding/opening/pack", json={"option": _t0_shot()})
    assert res.status_code == 200, res.text
    core = res.json()["selection"]["protagonist"]
    assert core["role"] == "钟楼守夜人"
    assert core["primary_goal"] == "找回妹妹"
    assert core["stakes"]
    # 名字是 Bible 的产出，必须与骨架里的主角一致
    assert core["name"] == "林澈"


@pytest.mark.asyncio
async def test_opening_pack_rejects_rewritten_protagonist(client, project):
    """骨架把主角换成别人时必须驳回，而不是拿一份「换人」的圣经往下走。"""
    import unittest.mock as mock

    from app.services import bible_pipeline

    onboarding = SimpleNamespace(bible_pipeline=bible_pipeline)

    project_id = project["project"]["id"]
    base = f"/api/projects/{project_id}/architecture"
    await client.post(f"{base}/onboarding/kernel/confirm", json={"kernel": _kernel()})

    with mock.patch.object(
        onboarding.bible_pipeline, "_ask", _with_opening_pack("废土拾荒者")
    ):
        res = await client.post(f"{base}/onboarding/opening/pack", json={"option": _t0_shot()})
    assert res.status_code == 422, res.text
    assert "主角身份被改写" in res.json()["error"]["message"]


@pytest.mark.asyncio
async def test_opening_pack_requires_a_card(client, project):
    project_id = project["project"]["id"]
    base = f"/api/projects/{project_id}/architecture"
    await client.post(f"{base}/onboarding/kernel/confirm", json={"kernel": _kernel()})
    res = await client.post(f"{base}/onboarding/opening/pack", json={})
    assert res.status_code == 422, res.text


@pytest.mark.asyncio
async def test_onboarding_finalize_tolerates_blank_genre(client, session_factory):
    """作者选「由系统判断」时前端发的是空串：不能写进 `genres.code` 外键列。

    回归：`projects.genre_primary` 有外键，空串会把整次建书事务打成 500
    （ForeignKeyViolationError: projects_genre_primary_fkey）。
    """
    from app.services.arch_v2 import onboarding

    # 立项行（status='planning'）是建书的写入目标；开书页从第 1 步起就写它。
    draft = await client.post(
        "/api/onboarding/drafts",
        json={
            "draft_id": str(uuid.uuid4()),
            "seed_idea": "一个停在十一点五十九分的钟楼。",
            "title": "雾港",
        },
    )
    assert draft.status_code == 201, draft.text
    project_id = draft.json()["id"]
    user_id = "00000000-0000-0000-0000-000000000001"
    async with session_factory() as session:
        await onboarding.confirm_kernel(
            session, project_id, user_id=user_id, kernel=_kernel()
        )
        await onboarding.confirm_bible(
            session,
            project_id,
            user_id=user_id,
            document=_bible_document(),
            # 这两条用例验的是建书收尾（genre_primary 外键），用的是刻意精简的
            # 文档；扩写期字段的硬校验另有专门用例，这里显式跳过。
            force=True,
        )
        await onboarding.confirm_genesis(session, project_id, genesis=_genesis_document())

        result = await onboarding.finalize(
            session,
            project_id,
            user_id=user_id,
            payload={
                "title": "雾港",
                "seed_idea": "一个停在十一点五十九分的钟楼。",
                "genre_primary": "",
                "platform_id": "",
                "plan": {
                    "volume_goal": "查清钟楼为什么停在十一点五十九分。",
                    "chapters": [
                        {
                            "title": "第一章 停摆",
                            "goal_text": "拿到第一份线索",
                            "scenes": [{"goal_text": "撬开钟楼侧门"}],
                        }
                    ],
                },
            },
        )

    assert result["project_id"] == project_id
    row = await _project_row(session_factory, project_id)
    # 空串不落库：题材从内核的「末世」回落到 genres.code，平台保持 NULL。
    assert row["genre_primary"] == "apocalypse"
    assert row["platform_id"] is None
    assert row["status"] == "serializing"

    # 契约文档与闸门条款必须来自同一次编译，且建书即确认。
    async with session_factory() as session:
        document = await fetch_one(
            session,
            """
            SELECT d.document
              FROM contract_documents d
              JOIN projects p ON p.id = d.project_id
             WHERE d.project_id = :pid AND d.contract_version = p.contract_version
            """,
            pid=project_id,
        )
        clauses = await fetch_all(
            session,
            """
            SELECT c.clause_id AS id
              FROM contract_clauses c
              JOIN projects p ON p.id = c.project_id
             WHERE c.project_id = :pid AND c.contract_version = p.contract_version
            """,
            pid=project_id,
        )
    assert document is not None, "建书必须落一份非空契约"
    contract = document["document"]
    # 契约按八类约束组织：至少有一类里有规则，才算「建书落了一份非空契约」。
    assert any(contract["narrative_constraints"].values()), "建书必须落一份非空契约"
    assert contract["lifecycle_status"] == "confirmed"
    rules = [rule for entries in contract["narrative_constraints"].values() for rule in entries]
    assert all(rule["status"] == "confirmed" for rule in rules)
    assert all(rule["rule"].strip() for rule in rules)
    # 每条规则都得说清依据、等级与改法：这三样是作者复核契约的全部依据。
    assert all(rule["level"] in {"mandatory", "principle", "preference"} for rule in rules)
    assert all(rule["override_policy"].strip() for rule in rules)
    # 闸门条款 = 立项时写入的平台不变量 + 这次编译的规则：编译出来的每条
    # 都必须在（文档与条款是同一批规则的两种投影），平台不变量另行保留。
    assert {rule["rule_id"] for rule in rules} <= {clause["id"] for clause in clauses}


@pytest.mark.asyncio
async def test_onboarding_finalize_handles_dict_genesis_and_architecture(client, session_factory):
    """验证当前端传入 dict 格式的 genesis 与 architecture 时，finalize 不会抛出
    'dict' object has no attribute 'model_dump' 异常。
    """
    from app.services.arch_v2 import onboarding

    draft = await client.post(
        "/api/onboarding/drafts",
        json={
            "draft_id": str(uuid.uuid4()),
            "seed_idea": "一个停在十一点五十九分的钟楼。",
            "title": "雾港",
        },
    )
    assert draft.status_code == 201, draft.text
    project_id = draft.json()["id"]
    user_id = "00000000-0000-0000-0000-000000000001"
    async with session_factory() as session:
        await onboarding.confirm_kernel(
            session, project_id, user_id=user_id, kernel=_kernel()
        )
        await onboarding.confirm_bible(
            session,
            project_id,
            user_id=user_id,
            document=_bible_document(),
            # 这两条用例验的是建书收尾（genre_primary 外键），用的是刻意精简的
            # 文档；扩写期字段的硬校验另有专门用例，这里显式跳过。
            force=True,
        )
        await onboarding.confirm_genesis(session, project_id, genesis=_genesis_document())

        result = await onboarding.finalize(
            session,
            project_id,
            user_id=user_id,
            payload={
                "title": "雾港",
                "seed_idea": "一个停在十一点五十九分的钟楼。",
                "genre_primary": "apocalypse",
                "platform_id": "fanqie",
                "genesis": _genesis_document(),
                "plan": {
                    "volume_goal": "查清钟楼为什么停在十一点五十九分。",
                    "chapters": [
                        {
                            "title": "第一章 停摆",
                            "goal_text": "拿到第一份线索",
                            "scenes": [{"goal_text": "撬开钟楼侧门"}],
                        }
                    ],
                },
            },
        )

    assert result["project_id"] == project_id
    assert result["status"] == "ready"


@pytest.mark.asyncio
async def test_contract_compile_falls_back_when_model_returns_no_rules(
    monkeypatch, project, session_factory
):
    """模型给出 `{"rules": []}` 时不能把空契约当成编译结果。

    空契约在 `enforce_compiled` 那关会把整次建书打回（作者已经等了两轮模型
    调用），而且它拦不住任何东西。可用的确定性基线才是正确产物。
    """
    from app.services.arch_v2 import contract_constitution
    from app.services.model_gateway import model_gateway

    class _EmptyResponse:
        parsed_json: ClassVar[dict[str, object]] = {"narrative_constraints": {}}
        provider = "openai"

    async def _empty_chat(**_kwargs):
        return _EmptyResponse()

    monkeypatch.setattr(model_gateway, "chat_completion", _empty_chat)

    project_id = project["project"]["id"]
    async with session_factory() as session:
        result = await contract_constitution.compile_contract(
            session,
            project_id,
            contract_type="structural",
            persist=False,
            kernel=_kernel(),
            bible=_bible_document(),
        )

    rules = [
        rule
        for entries in result["contract"]["narrative_constraints"].values()
        for rule in entries
    ]
    assert rules, "空契约必须被确定性基线替换"
    assert any("确定性基线" in problem for problem in result["problems"])


def test_fallback_contract_derives_identity_from_the_kernel():
    """没有模型时，基线只把内核已确认的身份与边界翻成规则。"""
    from app.services.arch_v2 import contract_constitution

    document = contract_constitution._fallback_document(
        contract_type="structural",
        kernel={
            "story_identity": {
                "title": "停摆怀表",
                "primary_genre": "末世",
                "narrative_tone": ["冷峻"],
            },
            "creative_boundaries": {"must_preserve": ["时间循环"], "must_avoid": ["机械降神"]},
        },
        planning=None,
    )
    rules = [rule for entries in document["narrative_constraints"].values() for rule in entries]
    assert {rule["category"] for rule in rules} == {"identity", "creative_authority", "content_and_quality"}
    merged = " ".join(rule["rule"] for rule in rules)
    assert "末世" in merged and "时间循环" in merged and "机械降神" in merged
    # 基线不写剧情规划：章节义务不属于契约。
    assert all(rule["source"] != "genesis" for rule in rules)


def test_compiled_contract_is_projected_to_document_shape():
    """编译产物必须能原样被 `ContractDocument` 收下，且只留作者该看的字段。

    落库后就是一份「已确认但每条都没有正文」的契约，或者把判定器字段也
    给了前端 —— 两种都等于作者复核了一个空壳。
    """
    from app.services import contract_document as document_service
    from app.services.arch_v2 import contract_constitution

    compiled, _ = contract_constitution.normalize_contract(
        contract_constitution._fallback_document(
            contract_type="structural",
            kernel=_kernel(),
            planning=None,
        ),
        contract_type="structural",
        kernel=_kernel(),
    )
    document = contract_constitution.as_contract_document(compiled)

    rules = [rule for entries in document["narrative_constraints"].values() for rule in entries]
    assert rules, "基线必须产出规则"
    for rule in rules:
        assert rule["rule"].strip(), "文档的正文在 rule 里"
        assert rule["level"] in {"mandatory", "principle", "preference"}
        assert rule["override_policy"].strip()
        assert "judge" not in rule
        assert "enforceable" not in rule

    model, problems = document_service.validate_document(document)
    assert problems == []
    assert [rule.rule for rule in model.all_rules()] == [rule["rule"] for rule in rules]
    assert model.change_policy.confirmed_rule_change


def test_contract_document_strength_matches_what_the_gate_can_do():
    """预览的强度/判定方式必须等于闸门的能力，也等于落库后的结果。

    模型爱写 `mandatory + blocking`（听起来很硬，其实没人能判）。
    文档若照抄，会出现三种说法：
    - 卡片上「强制」配「不阻断」；
    - 落库经文档规整器时被改成 warning；
    - 闸门实际只把它记成 unverifiable。
    """
    from app.services import contract_document as document_service
    from app.services.arch_v2 import contract_constitution

    compiled, _ = contract_constitution.normalize_contract(
        {
            "narrative_constraints": {
                "character": [
                    {
                        "rule": "角色的立场转变必须有前置事件",
                        "level": "mandatory",
                        "source": "kernel",
                        "source_reference": ["kernel.story_premise"],
                        "override_policy": "需作者授权",
                        "severity": "blocking",
                    },
                    {
                        "rule": "角色死亡状态不得回退",
                        "level": "mandatory",
                        "source": "kernel",
                        "source_reference": ["kernel.story_premise"],
                        "override_policy": "需作者授权",
                    },
                ]
            }
        },
        contract_type="structural",
        kernel=_kernel(),
    )
    document = contract_constitution.as_contract_document(compiled)
    rules = {
        rule["rule"]: rule for rule in document["narrative_constraints"]["character"]
    }

    # 判不了的那条不能自称阻断。
    unchecked = rules["角色的立场转变必须有前置事件"]
    assert unchecked["severity"] == "warning"
    assert unchecked["validation"]["method"] == "semantic"
    # 绑上判定器的（「死亡」→ character_alive）才是真阻断。
    checked = rules["角色死亡状态不得回退"]
    assert checked["severity"] == "blocking"
    assert checked["validation"]["method"] == "deterministic"

    # 文档规整器不该再改动这些值：预览、落库、闸门三方一致。
    # 唯一会重复出现的提示是「强制规则没有判定器」，那是事实，不是回归。
    persisted, problems = document_service.validate_document(document)
    assert [p["issue"] for p in problems] == [
        "「角色的立场转变必须有前置事件」是强制规则但没有确定性判定器，"
        "闸门只能标记 unverifiable"
    ]
    assert {r.rule: r.severity for r in persisted.all_rules()} == {
        "角色的立场转变必须有前置事件": "warning",
        "角色死亡状态不得回退": "blocking",
    }


@pytest.mark.asyncio
async def test_contract_compile_endpoint_returns_document_shape(
    client, project, monkeypatch
):
    """`POST /contract/compile` 的返回体必须是**文档形状**。

    回归黑屏：接口曾把编译期的规则直接返回（`rule_description` + 结构化
    `scope`），前端按文档形状渲染，`{rule.scope || "全书"}` 拿到对象就抛
    “Objects are not valid as a React child”，整页卸载。
    """
    from app.services.model_gateway import model_gateway

    class _Response:
        parsed_json: ClassVar[dict[str, object]] = {
            "narrative_constraints": {
                "world_and_canon": [
                    {
                        "id": "rule_state",
                        "rule": "角色的死亡状态一经确认不得回退",
                        "level": "mandatory",
                        "source": "kernel",
                        "source_reference": ["kernel.story_premise"],
                        "override_policy": "死而复生需要作者授权",
                        "validation_criterion": "人物状态",
                    }
                ]
            }
        }
        provider = "openai"

    async def _chat(**_kwargs):
        return _Response()

    monkeypatch.setattr(model_gateway, "chat_completion", _chat)

    project_id = project["project"]["id"]
    response = await client.post(
        f"/api/projects/{project_id}/architecture/contract/compile",
        json={"contract_type": "structural", "persist": False},
    )
    assert response.status_code == 200, response.text
    body = response.json()

    contract = body["contract"]
    # 文档按八类分组，模型给的 category 不参与分组：分类由编译方决定。
    assert list(contract["narrative_constraints"]) == ["world_and_canon"]
    rule = contract["narrative_constraints"]["world_and_canon"][0]
    assert rule["rule"] == "角色的死亡状态一经确认不得回退"
    assert rule["level"] == "mandatory"
    # 规则正文是一句纯文本，不是对象——放置对象正是黑屏的直接原因。
    assert isinstance(rule["rule"], str)
    # 「死亡」命中人物存活判定器：机器可判，所以是 deterministic。
    assert rule["validation"]["method"] == "deterministic"
    assert "judge" not in rule and "enforceable" not in rule
    assert contract["change_policy"]["confirmed_rule_change"]

    # 同一批规则的闸门投影仍然带判定器字段，二者来自同一次编译。
    assert body["clauses"][0]["id"] == "rule_state"
    assert "judge" in body["clauses"][0]


@pytest.mark.asyncio
async def test_contract_compile_rejects_tool_call_artifact_as_rules(
    client, project, monkeypatch
):
    """模型退化成工具调用痕迹时不能当成契约规则。

    本地模型在长提示下会返回 `[{"name": "compile_structural_contract",
    "input": {...}, "output": "JSON"}]`。这是它自言自语地「调用」编译工具，
    不是规则。曾把顶层数组无条件当规则列表收下，页面于是多出一条叫
    `compile_structural_contractIncident` 的「约束」，正文与来源都在编造。
    """
    from app.services.model_gateway import model_gateway

    class _Response:
        parsed_json: ClassVar[list[dict[str, object]]] = [
            {
                "name": "compile_structural_contract",
                "input": {"kernel": "...", "bible": "...", "planning": "{}"},
                "output": "JSON",
            },
            {"name": "other_tool", "input": {}, "output": "JSON"},
        ]
        provider = "openai"

    async def _chat(**_kwargs):
        return _Response()

    monkeypatch.setattr(model_gateway, "chat_completion", _chat)

    project_id = project["project"]["id"]
    response = await client.post(
        f"/api/projects/{project_id}/architecture/contract/compile",
        json={"contract_type": "structural", "persist": False},
    )
    assert response.status_code == 200, response.text
    body = response.json()

    # 不能把工具调用读成规则：一条都不该来自那段痕迹。
    rules = [
        rule
        for entries in body["contract"]["narrative_constraints"].values()
        for rule in entries
    ]
    rule_ids = {rule["rule_id"] for rule in rules}
    assert "rule_1" not in rule_ids
    assert all("compile_structural_contract" not in rule["rule"] for rule in rules)
    assert all("name" not in rule for rule in rules)

    # 回落时来源必须是 fallback，且要在 problems 里说明。
    assert body["source"] == "fallback"
    assert any("工具调用" in problem or "基线" in problem for problem in body["problems"])


# ---------------------------------------------------------------------------
# 确认 Bible：扩写期字段必须 fail-closed
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_confirm_bible_blocks_until_expansion_fields_are_filled(client, session_factory):
    """扩写期字段（硬边界 / 揭示保护 / 道具外观 / 人物外貌）确认时必须硬拦。

    骨架闸门刻意跳过它们（那时还没生成），Genesis 也只跑骨架闸门。如果确认
    完整圣经时再跳过，就没有任何一处 fail-closed 校验：扩写漏了照样确认，
    正文于是能力无限膨胀、谜底第一段就写出来。
    """
    from app.core.errors import HardValidationFailed
    from app.services.arch_v2 import onboarding

    draft = await client.post(
        "/api/onboarding/drafts",
        json={
            "draft_id": str(uuid.uuid4()),
            "seed_idea": "一个停在十一点五十九分的钟楼。",
            "title": "雾港",
        },
    )
    assert draft.status_code == 201, draft.text
    project_id = draft.json()["id"]
    user_id = "00000000-0000-0000-0000-000000000001"

    async with session_factory() as session:
        await onboarding.confirm_kernel(
            session, project_id, user_id=user_id, kernel=_kernel()
        )
        with pytest.raises(HardValidationFailed) as exc:
            await onboarding.confirm_bible(
                session, project_id, user_id=user_id, document=_bible_document()
            )
        details = exc.value.details or {}
        assert details.get("gate") == "bible_closure"
        assert details.get("problems")

        # 作者明确要带着缺口走：force 才放行。
        result = await onboarding.confirm_bible(
            session,
            project_id,
            user_id=user_id,
            document=_bible_document(),
            force=True,
        )
        assert result["step"] == "bible"


@pytest.mark.asyncio
async def test_opening_pack_returns_both_bible_and_genesis(client, project):
    """开局包必须同时交出骨架与初始状态：只给骨架时第 4 步会显示成「没生成」。"""
    import unittest.mock as mock

    from app.services import bible_pipeline as bp

    project_id = project["project"]["id"]
    base = f"/api/projects/{project_id}/architecture"
    await client.post(f"{base}/onboarding/kernel/confirm", json={"kernel": _kernel()})

    with mock.patch.object(bp, "_ask", _with_opening_pack()):
        res = await client.post(f"{base}/onboarding/opening/pack", json={"option": _t0_shot()})
    body = res.json()

    assert body["bible"], "开局包缺 Bible 骨架"
    genesis = body["genesis"]
    assert genesis and genesis.get("state"), "开局包缺 Genesis：只剩骨架，作者到第 4 步会以为没生成"
    state = genesis["state"]
    assert state.get("starting_location"), "Genesis 没有开局地点"
    assert state.get("character_states"), "Genesis 没有人物初始状态"
    assert state.get("world_conditions"), "Genesis 没有世界条件"
