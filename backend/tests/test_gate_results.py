"""闸门结果制品：闸门本身会演进，没有制品就没有审计。

`chapter_finalizations.gate_result` 只留了 G6 那一刻的快照，G4-A 在渲染前求值完
就丢了。于是「这条正文是通过了哪个版本的规则、哪个版本的判定器」只能靠重跑一次
来回答——重跑得到的是**现在**的答案，不是**当时**的答案。

另外闸门结论从两态改成三态：判了通过 / 判了不通过 / **没判**。
第三类不能混进前两类——把「没有判定器」当成违规，作者会去修一个根本没人检查的
问题；当成通过，闸门就成了摆设。
"""

from __future__ import annotations

import pytest
from sqlalchemy import text

from app.services import contract as contract_service


@pytest.mark.asyncio
async def test_persist_records_a_referencable_artifact(client, project, session_factory):
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    async with session_factory() as session:
        gate = await contract_service.evaluate_gate(
            session, pid, cid, gate="G4-A", persist=True
        )
        await session.commit()

    assert gate["gate_result_id"]

    async with session_factory() as session:
        row = (
            await session.execute(
                text(
                    "SELECT gate, passed, rule_versions, result "
                    "FROM gate_results WHERE id = :id"
                ),
                {"id": gate["gate_result_id"]},
            )
        ).mappings().one()

    assert row["gate"] == "G4-A"
    assert row["passed"] == gate["passed"]
    # 制品必须能回答「按哪一版判定器判的」
    assert row["rule_versions"]["registry_version"] == contract_service.RULE_REGISTRY_VERSION
    assert row["rule_versions"]["contract_version"] == gate["contract_version"]
    # 结果里存的是当时的判断，不是现在的重算
    assert row["result"]["gate"] == "G4-A"


@pytest.mark.asyncio
async def test_default_does_not_persist(client, project, session_factory):
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    async with session_factory() as session:
        before = await session.scalar(
            text("SELECT count(*) FROM gate_results WHERE project_id = :pid"),
            {"pid": pid},
        )
        gate = await contract_service.evaluate_gate(session, pid, cid, gate="G4-A")
        after = await session.scalar(
            text("SELECT count(*) FROM gate_results WHERE project_id = :pid"),
            {"pid": pid},
        )

    assert "gate_result_id" not in gate
    assert after == before, "试算不该留痕，否则每次预览都写一条审计"


@pytest.mark.asyncio
async def test_unverifiable_separates_the_two_reasons(
    client, project, session_factory
):
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    clauses = [
        {
            "id": "clause-draft",
            "tier": "hard",
            "rule_key": "spec.coverage",
            "confirmation": "draft",
        },
        {
            "id": "clause-no-evaluator",
            "tier": "structural",
            "rule_key": "not.implemented",
            "confirmation": "confirmed",
        },
    ]

    async with session_factory() as session:
        gate = await contract_service.evaluate_gate(
            session, pid, cid, gate="G4-A", clauses=clauses
        )

    kinds = {entry["reason_kind"] for entry in gate["unverifiable"]}
    assert kinds == {"unconfirmed", "no_evaluator"}
    # 没判 ≠ 不通过：两类都不该进 violations
    assert gate["violations"] == []
    assert gate["passed"] is True
    # 旧字段保留，指向同一份数据
    assert gate["skipped"] == gate["unverifiable"]


@pytest.mark.asyncio
async def test_readiness_endpoint_is_read_only(client, project, session_factory):
    """`GET /render-gate` 是给前端轮询「还差什么」用的，不能写审计制品。

    这条曾经是反的：同一段判定被两个入口共用，读接口也带了 `persist=True`，
    于是每刷新一次导演台就多一条「当时的判定」。制品一旦变成轮询的副产品，
    「一次决策一份证据」就不成立了，而且 GET 变成了写操作。
    """
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    async with session_factory() as session:
        before = await session.scalar(
            text("SELECT count(*) FROM gate_results WHERE project_id = :pid"), {"pid": pid}
        )

    for _ in range(3):
        response = await client.get(f"/api/projects/{pid}/chapters/{cid}/render-gate")
        assert response.status_code == 200, response.text
        assert response.json()["g4a"]["gate"] == "G4-A"

    async with session_factory() as session:
        after = await session.scalar(
            text("SELECT count(*) FROM gate_results WHERE project_id = :pid"), {"pid": pid}
        )

    assert after == before, "轮询就绪状态不该留下闸门制品"


@pytest.mark.asyncio
async def test_gate_history_is_queryable_over_the_api(client, project, session_factory):
    pid = project["project"]["id"]
    cid = project["chapter_id"]

    async with session_factory() as session:
        await contract_service.evaluate_gate(
            session, pid, cid, gate="G4-A", persist=True
        )
        await contract_service.evaluate_gate(session, pid, cid, gate="G6", persist=True)
        await session.commit()

    response = await client.get(f"/api/projects/{pid}/gates", params={"chapter_id": cid})
    assert response.status_code == 200, response.text
    items = response.json()
    assert {item["gate"] for item in items} >= {"G4-A", "G6"}
    assert all(item["rule_versions"]["registry_version"] >= 1 for item in items)
