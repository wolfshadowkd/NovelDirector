"""NarrativeOS v3.2 P0：契约四档强度、运行时 T=0 基线、G4-A、G6 原子定稿。

这里守的是四条**一旦在数据层错了就要迁移历史**的不变量：

1. Canon 只追加（更正事件保留原事件，章节改文不产生事件）；
2. 运行时是投影（基线 + 事件 + 归约器版本 -> 校验和，快照永不手改）；
3. 定稿原子（正文版本、事件、定稿记录、版本向量同一事务）；
4. 模型产物默认待确认（未确认的条款不参与任何闸门）。
"""

from __future__ import annotations

import pytest
from sqlalchemy import text

from app.core.errors import HardValidationFailed
from app.db.session import fetch_all, fetch_one
from app.schemas.contracts import DeltaDraft, DeltaItemIn
from app.services import contract as contract_service
from app.services import runtime as runtime_service
from app.services.common import checksum
from app.services.state.service import commit_delta

USER = "00000000-0000-0000-0000-000000000001"


async def _project_row(session, project_id):
    return await fetch_one(session, "SELECT * FROM projects WHERE id = :pid", pid=project_id)


def _emotion_draft(project, character_id: str, summary: str, to_value: str = "警惕") -> DeltaDraft:
    return DeltaDraft(
        source="user_custom",
        chapter_id=project["chapter_id"],
        scene_id=project["scene_id"],
        summary=summary,
        items=[
            DeltaItemIn(
                seq=1,
                entity_type="character",
                entity_id=character_id,
                field="emotion",
                to_value=to_value,
            )
        ],
    )


# ---------------------------------------------------------------------------
# 1. 四档强度：只有 confirmed 的 hard/structural 参与闸门
# ---------------------------------------------------------------------------
def test_validate_clauses_splits_four_tiers():
    result = contract_service.validate_clauses(
        [
            {"id": "h1", "layer": "hard", "content": "角色不得使用未获得的知识", "judge": "code:entity.character_knows"},
            {"id": "s1", "layer": "structural", "content": "每三章一次收益", "judge": "code:structural.hook_planned"},
            {"id": "q1", "layer": "soft", "content": "情绪要有落点"},
            {"id": "p1", "layer": "preference", "content": "语言冷硬"},
        ]
    )
    assert result["errors"] == []
    assert tuple(c["layer"] for c in result["clauses"]) == contract_service.LAYERS


def test_model_clauses_default_to_proposed():
    result = contract_service.validate_clauses(
        [
            {
                "id": "m1",
                "layer": "hard",
                "content": "模型新编的一条规则",
                "judge": "code:entity.character_knows",
                "source": "model",
            }
        ]
    )
    assert result["errors"] == []
    assert result["clauses"][0]["status"] == contract_service.STATUS_PROPOSED


def test_illegal_tier_and_inverted_range_are_rejected():
    result = contract_service.validate_clauses(
        [
            {"id": "x", "layer": "maybe", "content": "含糊"},
            {"id": "y", "layer": "hard", "content": "区间倒置", "effective": {"from_chapter": 9, "to_chapter": 3}},
            {"id": "z", "layer": "soft", "content": ""},
        ]
    )
    assert len(result["errors"]) == 3


def test_unknown_rule_key_is_warning_not_error():
    result = contract_service.validate_clauses(
        [{"id": "k", "layer": "hard", "content": "绑定未知判定器", "judge": "nope.nope"}]
    )
    assert result["errors"] == []
    assert any("nope.nope" in warning for warning in result["warnings"])


def test_clauses_for_chapter_respects_effective_range():
    clauses = contract_service.validate_clauses(
        [
            {"id": "a", "layer": "hard", "content": "全程", "judge": "code:entity.character_knows"},
            {"id": "b", "layer": "soft", "content": "3 至 5 章", "effective": {"from_chapter": 3, "to_chapter": 5}},
        ]
    )["clauses"]
    contract = {"clauses": clauses}
    assert [c["id"] for c in contract_service.clauses_for_chapter(contract, 1)] == ["a"]
    assert [c["id"] for c in contract_service.clauses_for_chapter(contract, 4)] == ["a", "b"]
    assert [c["id"] for c in contract_service.clauses_for_chapter(contract, 6)] == ["a"]


def test_default_clauses_are_genre_agnostic():
    clauses = contract_service.default_clauses()
    keys = {contract_service.evaluator_key(c) for c in clauses}
    assert {"knowledge.permission", "spec.coverage", "goal.must_happen_coverage"} <= keys
    assert all(c["source"] == contract_service.SOURCE_SYSTEM for c in clauses)
    blob = " ".join(c["content"] for c in clauses)
    for genre_word in ("时间循环", "末世", "仙侠", "重生", "系统面板"):
        assert genre_word not in blob


# ---------------------------------------------------------------------------
# 2. 新项目：契约 + T=0 基线
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_project_create_writes_contract_and_baseline(client, project, session_factory):
    pid = project["project"]["id"]
    async with session_factory() as session:
        row = await _project_row(session, pid)
        assert int(row["contract_version"]) == 1
        # Genesis 只有一份，baseline_version 是「有没有原点」而不是计数器
        assert int(row["baseline_version"]) == 1

        contract = await contract_service.active_contract(session, pid)
        assert contract is not None
        assert contract["source"] == contract_service.SOURCE_SYSTEM
        assert contract["status"] == contract_service.STATUS_CONFIRMED

        baseline = await runtime_service.latest_baseline(session, pid)
        assert baseline["source_refs"]["origin"] == "project_create"
        assert baseline["checksum"]
        assert baseline["reducer_version"] == runtime_service.REDUCER_VERSION
        assert baseline["world_state"]["meta"]["state_version"] == 0


# ---------------------------------------------------------------------------
# 3. 运行时是投影：事件推动状态，基线保持不动
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_runtime_projection_moves_with_canon_not_baseline(client, project, session_factory):
    pid = project["project"]["id"]
    async with session_factory() as session:
        before = await runtime_service.get_runtime(session, pid)
    character_id = before["world"]["characters"][0]["id"]

    async with session_factory() as session:
        result = await commit_delta(
            session,
            pid,
            _emotion_draft(project, character_id, "气氛收紧"),
            user_id=USER,
            idempotency_key="p0-projection-1",
        )
    assert result.idempotent_replay is False and result.state_version

    async with session_factory() as session:
        after = await runtime_service.get_runtime(session, pid)
        baseline = await runtime_service.latest_baseline(session, pid)

    assert after["meta"]["state_version"] == before["meta"]["state_version"] + 1
    assert after["meta"]["last_event_seq"] > before["meta"]["last_event_seq"]
    # 投影变了 -> 校验和变了；基线一个字都没动。
    assert after["meta"]["checksum"] != before["meta"]["checksum"]
    assert after["meta"]["baseline_checksum"] == before["meta"]["baseline_checksum"]
    assert baseline["checksum"] == before["meta"]["baseline_checksum"]
    assert after["world"]["characters"][0]["emotion"] == "警惕"


@pytest.mark.asyncio
async def test_world_and_narrative_are_separate_slices(client, project, session_factory):
    pid = project["project"]["id"]
    async with session_factory() as session:
        runtime = await runtime_service.get_runtime(session, pid)

    world, narrative = runtime["world"], runtime["narrative"]
    # 角色认知属于 World；读者已知（揭示）属于 Narrative。两者不能合成一份。
    assert "knowledge" in world
    assert "revelations" in narrative
    assert "knowledge" not in narrative


@pytest.mark.asyncio
async def test_confirming_a_model_contract_makes_its_clauses_binding(
    client, project, session_factory
):
    """确认是版本级动作，闸门读的是规则级 status。

    这两个字段一旦不同步，就会出现最糟的一种失败：作者点过「确认」，契约进了
    生效链，闸门却把每条都判成「未确认 → 判不了」——看起来规则在管，实际一条
    都没检查，而且不报错。
    """
    pid = project["project"]["id"]
    cid = project["chapter_id"]
    async with session_factory() as session:
        before = await contract_service.current_contract(session, pid)
        draft = await contract_service.create_contract(
            session,
            pid,
            [
                {
                    "id": "model.hook",
                    "layer": "hard",
                    "content": "模型建议：每章必须有钩子",
                    "judge": "code:structural.hook_planned",
                    "source": "model",
                }
            ],
            source="model",
            status=contract_service.STATUS_PROPOSED,
            user_id=USER,
        )
        # 保存不升版：版本只在确认时前进，否则版本历史会变成输入历史。
        assert draft["version"] == before["version"]
        assert draft["has_draft"] is True
    assert draft["clauses"][-1]["status"] == contract_service.STATUS_PROPOSED

    async with session_factory() as session:
        confirmed = await contract_service.confirm_contract(
            session, pid, before["version"], USER
        )
    assert confirmed["status"] == "confirmed"
    assert confirmed["version"] == before["version"] + 1
    assert confirmed["clauses"][-1]["status"] == contract_service.STATUS_CONFIRMED

    async with session_factory() as session:
        gate = await contract_service.evaluate_gate(session, pid, cid)
    assert gate["contract_version"] == confirmed["version"]
    assert "hook.planned" in gate["checked_rules"]
    # 关键：这条不能再以「未确认」为理由被判成「判不了」。
    assert [
        row for row in gate["unverifiable"] if row.get("clause_id") == "model.hook"
    ] == []


@pytest.mark.asyncio
async def test_unconfirmed_clause_never_blocks_a_gate(client, project, session_factory):
    pid = project["project"]["id"]
    cid = project["chapter_id"]
    async with session_factory() as session:
        draft = await contract_service.create_contract(
            session,
            pid,
            [
                {
                    "id": "model.hook",
                    "layer": "hard",
                    "content": "模型建议：每章必须有钩子",
                    "judge": "code:structural.hook_planned",
                    "source": "model",
                }
            ],
            source="model",
            status=contract_service.STATUS_PROPOSED,
            user_id=USER,
        )
    assert draft["status"] == contract_service.STATUS_PROPOSED
    assert draft["has_draft"] is True

    async with session_factory() as session:
        gate = await contract_service.evaluate_gate(session, pid, cid)
    assert gate["passed"] is True
    assert gate["skipped"] == []
    # 草稿规则不在生效版本的快照里：平台不变量照旧生效，模型规则一条都不参与。
    assert "goal.must_happen_coverage" in gate["checked_rules"]
    assert "model.hook" not in gate["checked_rules"]


@pytest.mark.asyncio
async def test_waiver_lets_structural_rule_pass_and_is_recorded(client, project, session_factory):
    pid = project["project"]["id"]
    cid = project["chapter_id"]
    async with session_factory() as session:
        # 默认项目没走推进流程，结构要求本来就不该拦；先造一个坏状态。
        await session.execute(
            text(
                "UPDATE chapters SET status = 'directing' WHERE project_id = :pid AND id = :cid"
            ),
            {"pid": pid, "cid": cid},
        )
        await session.commit()

        gate = await contract_service.evaluate_gate(session, pid, cid)
        assert gate["passed"] is False
        blocked = {v["rule_key"] for v in gate["structural_failures"]}
        # 覆盖度、钩子、结构完成度三条结构要求同时不达标。
        assert {"goal.must_happen_coverage", "hook.planned", "structural.completion"} <= blocked

    async with session_factory() as session:
        with pytest.raises(HardValidationFailed):
            await contract_service.create_waiver(
                session,
                pid,
                gate="G4-A",
                rule_key="structural.completion",
                scope={"chapter_id": cid},
                reason="   ",
                user_id=USER,
            )

    # 一条真实的 Canon 事件：定稿要求 state_version 真的往前走过。
    async with session_factory() as session:
        await session.execute(
            text("UPDATE projects SET state_version = state_version + 1 WHERE id = :pid"),
            {"pid": pid},
        )
        await session.execute(
            text(
                "INSERT INTO state_deltas (project_id, branch_no, chapter_id, source, status, "
                "changes, idempotency_key, state_version, actor_user_id, payload_hash, "
                "committed_at, event_kind) "
                "VALUES (:pid, 1, :cid, 'user_custom', 'committed', '{}'::jsonb, "
                "'p0-waiver-canon', 2, :uid, 'p0-waiver-canon-hash', now(), 'fact')"
            ),
            {"pid": pid, "cid": cid, "uid": USER},
        )
        await session.commit()

    async with session_factory() as session:
        waiver = await contract_service.create_waiver(
            session,
            pid,
            gate="G4-A",
            rule_key="structural.completion",
            scope={"chapter_id": cid},
            reason="本章故意只推进半程，作者确认",
            user_id=USER,
            expires_at=None,
        )
        assert str(waiver["approved_by"]) == USER

        for rule_key in ("goal.must_happen_coverage", "hook.planned"):
            await contract_service.create_waiver(
                session,
                pid,
                gate="G4-A",
                rule_key=rule_key,
                scope={"chapter_id": cid},
                reason=f"演示章：{rule_key} 按作者的判断放行",
                user_id=USER,
                expires_at=None,
            )

        gate = await contract_service.evaluate_gate(session, pid, cid)
    assert gate["passed"] is True, {
        "violations": [(v["rule_key"], v.get("reason")) for v in gate["violations"]],
        "waived": [w["rule_key"] for w in gate["waived"]],
        "skipped": gate["skipped"],
        "checked": gate["checked_rules"],
    }
    assert {
        w["rule_key"] for w in gate["waived"]
    } >= {"structural.completion", "goal.must_happen_coverage", "hook.planned"}

    # 走真实 HTTP 通道：渲染 -> 评审 -> 定稿（G6 的入口就在定稿这里）。
    assert (await client.post(f"/api/projects/{pid}/chapters/{cid}/render")).status_code == 200
    assert (await client.post(f"/api/projects/{pid}/chapters/{cid}/review")).status_code == 200
    response = await client.post(f"/api/projects/{pid}/chapters/{cid}/finalize")
    assert response.status_code == 200, response.text
    finalize = response.json()
    assert finalize["finalization_id"]
    # 定稿时闸门结果与豁免都进了版本向量（豁免快照另存于定稿记录）。
    assert set(finalize["version_vector"]) >= {
        "chapter_version_id",
        "state_version",
        "contract_version",
        "baseline_version",
        "baseline_checksum",
    }

    # 定稿记录里必须能查到这次豁免（三个月后才能解释这章为什么能过）。
    async with session_factory() as fresh:
        again = await runtime_service.get_runtime(fresh, pid)
    async with session_factory() as session:
        record = await fetch_one(
            session,
            "SELECT * FROM chapter_finalizations WHERE project_id = :pid AND chapter_id = :cid "
            "ORDER BY created_at DESC LIMIT 1",
            pid=pid,
            cid=cid,
        )
        outbox = await fetch_all(
            session,
            "SELECT topic FROM outbox_events WHERE project_id = :pid "
            "AND topic = 'chapter.finalized'",
            pid=pid,
        )
    assert set(record["gate_result"]) >= {"violations", "waived", "passed"}
    assert record["gate_result"]["passed"] is True
    assert set(record["waivers"]) >= set(finalize["waiver_ids"])
    assert len(finalize["waiver_ids"]) >= 3, (finalize["version_vector"]["state_version"],)
    assert record["contract_version"] == 1
    assert record["baseline_version"] == 1
    # 定稿记录的校验和必须能由「落库版本号 + 当前投影」原样重算出来：
    # 能重算，说明运行时确实是投影，而不是第二份可手写的真相。
    recomputed = checksum(
        {
            "baseline_version": int(record["baseline_version"]),
            "reducer_version": int(record["reducer_version"]),
            "narrative_reducer_version": int(record["narrative_reducer_version"]),
            "branch_no": int(record["branch_no"]),
            "last_event_seq": finalize["version_vector"]["last_event_seq"],
            "state_version": int(record["state_version"]),
            "world": again["world"],
            "narrative": again["narrative"],
        }
    )
    assert recomputed == record["runtime_checksum"]
    assert [row["topic"] for row in outbox] == ["chapter.finalized"]

    # 闸门结果必须留下可引用的制品：G4-A（渲染前）与 G6（定稿）各一条，
    # 且定稿记录指回 G6 那一条。没有制品就只能重跑一次来回答「当时按什么标准
    # 判的」，而重跑得到的是今天的答案，不是当时的。
    async with session_factory() as session:
        gate_rows = await fetch_all(
            session,
            "SELECT id, gate, passed, rule_versions FROM gate_results "
            "WHERE project_id = :pid AND chapter_id = :cid ORDER BY created_at",
            pid=pid,
            cid=cid,
        )
    assert {row["gate"] for row in gate_rows} >= {"G4-A", "G6"}
    assert all(row["passed"] for row in gate_rows)
    assert str(record["gate_result_id"]) == str(
        next(row["id"] for row in gate_rows if row["gate"] == "G6")
    )
    assert all(row["rule_versions"]["registry_version"] >= 1 for row in gate_rows)


# ---------------------------------------------------------------------------
# 4. G6 的乐观并发：依赖变了就拒绝，不拿旧状态提交新剧情
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_knowledge_permission_flags_a_beat_that_uses_a_secret(
    client, project, session_factory
):
    pid = project["project"]["id"]
    cid = project["chapter_id"]
    async with session_factory() as session:
        # 沈夜知道「陈默知道如何让钟声停止」；主角不知道，却在这一拍里复述了它。
        protagonist = await fetch_one(
            session,
            "SELECT id FROM characters WHERE project_id = :pid AND role = 'protagonist'",
            pid=pid,
        )
        other = await fetch_one(
            session,
            "SELECT id FROM characters WHERE project_id = :pid "
            "AND role <> 'protagonist' AND id <> :p LIMIT 1",
            pid=pid,
            p=protagonist["id"],
        )
        assert other is not None
        await session.execute(
            text(
                "INSERT INTO character_knowledge "
                "(project_id, character_id, fact, fact_key, known_at_chapter, "
                " retention, source) "
                "VALUES (:pid, :cid, '陈默知道如何让钟声停止', 'bell_can_stop', 1, "
                "'persistent_across_loops', 'test')"
            ),
            {"pid": pid, "cid": other["id"]},
        )
        await session.execute(
            text(
                "UPDATE beats SET delta_summary = '陈默知道如何让钟声停止' "
                "WHERE project_id = :pid AND chapter_id = :cid"
            ),
            {"pid": pid, "cid": cid},
        )
        # beats.scene_id 指向本章的场景；场景的 POV 改成本章主角。
        await session.execute(
            text(
                "UPDATE scenes SET pov_character = :p "
                "WHERE project_id = :pid AND chapter_id = :cid"
            ),
            {"pid": pid, "cid": cid, "p": protagonist["id"]},
        )
        await session.commit()

        gate = await contract_service.evaluate_gate(session, pid, cid)

    assert gate["passed"] is False, {
        "checked": gate["checked_rules"],
        "violations": gate["violations"],
    }
    violations = [
        v for v in gate["hard_failures"] if v["rule_key"] == "knowledge.permission"
    ]
    assert violations, gate
    assert violations[0]["fact_key"] == "bell_can_stop"
    assert violations[0]["character_id"] == str(protagonist["id"])


# ---------------------------------------------------------------------------
# 5. G6 的乐观并发：依赖变了就拒绝，不拿旧状态提交新剧情
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_finalize_rejects_a_stale_version_vector(client, project, session_factory):
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    assert (await client.post(f"/api/projects/{pid}/chapters/{cid}/render")).status_code == 200
    assert (await client.post(f"/api/projects/{pid}/chapters/{cid}/review")).status_code == 200

    async with session_factory() as session:
        vector = await runtime_service.version_vector(session, pid, cid)

    stale = dict(vector)
    stale["state_version"] = int(vector["state_version"]) + 1
    response = await client.post(
        f"/api/projects/{pid}/chapters/{cid}/finalize",
        json={"expected_version_vector": stale},
    )
    assert response.status_code == 409, response.text
    assert "state_version" in response.text

    # 用真实的版本向量就能过：拒绝的原因是「版本变了」，不是「永远不过」。
    ok = await client.post(
        f"/api/projects/{pid}/chapters/{cid}/finalize",
        json={"expected_version_vector": vector},
    )
    assert ok.status_code == 200, ok.text
