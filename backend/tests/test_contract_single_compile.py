"""契约只编译一次。

回归：作者在第 5 步（`/contract/v2/compile-baseline`）编译并确认了契约，点
「确认并建书」时 `finalize` 又跑了一遍模型。两次调用各近两分钟，而且第二次
可能编出一份与作者确认内容不同的契约——页面看的是 A，库里落的是 B。

根因是形状判断写死了旧 StoryContractV2 的版本号（`contract_version == "2.0"`），
现行八类约束文档的版本号是 `"1.0"`，于是「作者确认的那份」和「库里已落的那份」
都被判成「不是契约」，双双落空后走回编译。
"""

from __future__ import annotations

import uuid
from typing import Any, ClassVar

import pytest

from app.db.session import fetch_all, fetch_one
from tests.test_architecture_v2 import _bible_document, _genesis_document, _kernel

#: 一份最小但合法的八类约束文档（形状 = `compile_contract` 的产物）。
def _contract_document() -> dict[str, Any]:
    return {
        "contract_version": "1.0",
        "contract_type": "baseline",
        "lifecycle_status": "draft",
        "contract_purpose": "约束《雾港》的后续创作。",
        "compilation_scope": {"includes": ["kernel", "genesis", "bible"]},
        "narrative_constraints": {
            "world_and_canon": [
                {
                    "rule_id": "rule_death",
                    "category": "world_and_canon",
                    "rule": "角色的死亡状态一经确认不得回退",
                    "level": "mandatory",
                    "rationale": "死而复生会摧毁代价感。",
                    "source": "kernel",
                    "source_reference": ["kernel.story_identity.title"],
                    "override_policy": "死而复生需要作者授权",
                    "layer": "hard",
                    "severity": "warning",
                    "validation": {"method": "deterministic", "criterion": "人物状态"},
                    "status": "proposed",
                }
            ]
        },
        "style_and_tone_guard": {
            "tone_rules": ["冷峻克制，短句收束"],
            "banned_jargon_or_cliches": [],
        },
        "conflict_resolution": {},
        "unresolved_constraints": [],
        "change_policy": {},
    }


class _ContractResponse:
    parsed_json: ClassVar[dict[str, Any]] = {
        "narrative_constraints": {
            "world_and_canon": [
                {
                    "id": "rule_from_model",
                    "rule": "世界规则一旦确立不得中途改写",
                    "level": "principle",
                    "source": "bible",
                    "source_reference": ["bible.world_rules"],
                    "override_policy": "需作者授权",
                }
            ]
        },
        "style_and_tone_guard": {
            "tone_rules": ["冷峻克制，短句收束"],
            "banned_jargon_or_cliches": [],
        },
    }
    provider = "openai"


async def _prepare_project(client, session_factory) -> str:
    """立项行 + 已确认的内核/圣经/初始状态：`finalize` 的前置条件。"""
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
            # 这条用例验的是「契约编译几次」，不是扩写期字段的硬校验。
            force=True,
        )
        await onboarding.confirm_genesis(session, project_id, genesis=_genesis_document())
    return project_id


def _plan() -> dict[str, Any]:
    return {
        "volume_goal": "查清钟楼为什么停在十一点五十九分。",
        "chapters": [
            {
                "title": "第一章 停摆",
                "goal_text": "拿到第一份线索",
                "scenes": [{"goal_text": "撬开钟楼侧门"}],
            }
        ],
    }


@pytest.mark.asyncio
async def test_finalize_does_not_recompile_the_contract_the_author_confirmed(
    client, session_factory, monkeypatch
):
    """页面把第 5 步编译好的契约传进来 → `finalize` 不许再调模型。"""
    from app.services.arch_v2 import onboarding
    from app.services.model_gateway import model_gateway

    project_id = await _prepare_project(client, session_factory)

    contract_calls: list[str] = []

    async def _chat(**kwargs):
        if kwargs.get("node") == "contract":
            contract_calls.append(str(kwargs.get("prompt_template") or "contract"))
        return _ContractResponse()

    monkeypatch.setattr(model_gateway, "chat_completion", _chat)

    confirmed = _contract_document()
    async with session_factory() as session:
        result = await onboarding.finalize(
            session,
            project_id,
            user_id="00000000-0000-0000-0000-000000000001",
            payload={
                "title": "雾港",
                "seed_idea": "一个停在十一点五十九分的钟楼。",
                "plan": _plan(),
                "contract": confirmed,
            },
        )

    assert result["project_id"] == project_id
    assert contract_calls == [], f"建书又编译了一次契约：{contract_calls}"

    # 落库的必须是作者确认的那一份，逐字一致。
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
    stored_rules = document["document"]["narrative_constraints"]
    assert list(stored_rules) == ["world_and_canon"]
    assert stored_rules["world_and_canon"][0]["rule_id"] == "rule_death"
    assert stored_rules["world_and_canon"][0]["rule"] == confirmed[
        "narrative_constraints"
    ]["world_and_canon"][0]["rule"]

    # 条款仍然由这份文档投影出来（文档与条款是同一批规则的两种投影），
    # 不能因为跳过了编译就把闸门条款一起丢掉。
    assert "rule_death" in {clause["id"] for clause in clauses}


@pytest.mark.asyncio
async def test_finalize_reuses_the_contract_already_in_the_database(
    client, session_factory, monkeypatch
):
    """页面没传契约（刷新过 / 老前端）时，库里的那份要能接上，同样不重编译。"""
    from app.services import contract_document as contract_document_service
    from app.services.arch_v2 import onboarding
    from app.services.model_gateway import model_gateway

    project_id = await _prepare_project(client, session_factory)

    async with session_factory() as session:
        await contract_document_service.write_contract_document(
            session, project_id, _contract_document()
        )
        await session.commit()

    contract_calls: list[str] = []

    async def _chat(**kwargs):
        if kwargs.get("node") == "contract":
            contract_calls.append("contract")
        return _ContractResponse()

    monkeypatch.setattr(model_gateway, "chat_completion", _chat)

    async with session_factory() as session:
        result = await onboarding.finalize(
            session,
            project_id,
            user_id="00000000-0000-0000-0000-000000000001",
            payload={
                "title": "雾港",
                "seed_idea": "一个停在十一点五十九分的钟楼。",
                "plan": _plan(),
            },
        )

    assert result["project_id"] == project_id
    assert contract_calls == [], f"建书又编译了一次契约：{contract_calls}"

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
    assert "rule_death" in {
        rule["rule_id"]
        for entries in document["document"]["narrative_constraints"].values()
        for rule in entries
    }


@pytest.mark.asyncio
async def test_finalize_still_compiles_when_no_contract_exists(
    client, session_factory, monkeypatch
):
    """一份契约都没有时仍然要编译：跳过重复编译不等于允许空契约。"""
    from app.services.arch_v2 import onboarding
    from app.services.model_gateway import model_gateway

    project_id = await _prepare_project(client, session_factory)

    contract_calls: list[str] = []

    async def _chat(**kwargs):
        if kwargs.get("node") == "contract":
            contract_calls.append("contract")
        return _ContractResponse()

    monkeypatch.setattr(model_gateway, "chat_completion", _chat)

    async with session_factory() as session:
        await onboarding.finalize(
            session,
            project_id,
            user_id="00000000-0000-0000-0000-000000000001",
            payload={
                "title": "雾港",
                "seed_idea": "一个停在十一点五十九分的钟楼。",
                "plan": _plan(),
            },
        )

    assert contract_calls == ["contract"]
