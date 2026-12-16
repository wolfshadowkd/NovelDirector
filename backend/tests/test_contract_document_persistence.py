"""契约文档的落库、读回与建书时的写入（Stage 4 / `contract_documents.document`）。

这一组钉的是「作者看到的」和「库里存的」是同一份东西：

1. 指纹只跟内容有关，键顺序变了不算改；
2. 写入**不升版本**——版本归 `contract_service.insert_contract`，
   两边各升一次就会出现「条款第 1 版、文档第 2 版」；
3. 项目行不存在时写入要报错，而不是静默丢掉；
4. 立项期的项目读出来是 `document=null, version=0`，不是「空契约」；
5. 建书时带 `contract` 才落库，不带就一条都不写，空契约直接 422。

第 5 条最容易被改坏：把 `contract` 从请求里漏掉，接口照样 200，
书也照样建出来，只是作者在第 4 步确认的东西没了——没有任何报错。
"""

from __future__ import annotations

import json
import uuid

import pytest
from sqlalchemy import text

from app.core.errors import HardValidationFailed, NotFound
from app.schemas.contract_document import ContractDocument
from app.services import contract_document as service

IDEA = "钟楼每夜重置时间，守夜人靠停摆的怀表找回妹妹"


@pytest.fixture
def project_id(project) -> str:
    """`POST /api/projects` 返回的是 `{project, chapter}`，不是扁平的项目行。"""
    return project["project"]["id"]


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
            "tone_execution": "情绪越重句子越短，用钟声切断回忆。",
        },
        "story_premise": "守夜人想用停摆的怀表找回妹妹，钟楼每夜把时间拨回原点。",
        "protagonist_core": {
            "role": "钟楼守夜人",
            "temperament": "沉默、执拗，把恐惧压成一句短话",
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


def _raw_rule(**overrides) -> dict:
    """一份**模型会写出来**的规则（未规整）。字段故意不全、类型故意偏。"""
    rule = {
        "id": "CR-001",
        "rule": "每次回溯不得超过一小时。",
        "level": "mandatory",
        "rationale": "循环规则一旦松动，推理链全部失效。",
        "source": "bible",
        "source_reference": ["bible.world_rules"],
        "override_policy": "只能在圣经里修订，契约随之重编译。",
        "validation_criterion": "回溯时长 ≤ 1h",
        # 模型误填的编译期字段：规整时一律不认。
        "layer": "soft",
        "severity": "warning",
        "category": "world_and_canon",
    }
    rule.update(overrides)
    return rule


def _raw_document(rules: list[dict] | None = None, **overrides) -> dict:
    document = {
        "contract_version": "1.0",
        "lifecycle_status": "draft",
        "contract_purpose": "守住循环规则与创作边界。",
        "compilation_scope": {"kernel": True, "genesis": True, "bible": True},
        "narrative_constraints": {
            "world_and_canon": [_raw_rule()] if rules is None else rules,
        },
        "style_and_tone_guard": {
            "tone_rules": ["冷峻克制，短句收束"],
            "banned_jargon_or_cliches": [],
        },
        "unresolved_constraints": [],
        "change_policy": {},
    }
    document.update(overrides)
    return document


# ---------------------------------------------------------------------------
# 指纹
# ---------------------------------------------------------------------------


def test_hash_ignores_key_order():
    """键顺序不是内容：重新序列化一次不该看起来像改了契约。"""
    first = {
        "contract_version": "1.0",
        "narrative_constraints": {},
        "contract_type": "baseline",
    }
    second = {
        "contract_type": "baseline",
        "narrative_constraints": {},
        "contract_version": "1.0",
    }
    assert service.document_hash(first) == service.document_hash(second)


def test_hash_changes_when_a_rule_changes():
    base = _raw_document()
    changed = _raw_document(rules=[_raw_rule(rule="每次回溯不得超过两小时。")])
    assert service.document_hash(base) != service.document_hash(changed)


def test_hash_of_a_validated_model_matches_its_payload():
    """`ContractDocument` 和它的 dict 必须算出同一个指纹。

    否则「确认记录里的 hash」和「库里那一份的 hash」永远对不上，
    事后没法回答「这份快照对应哪一版正文」。
    """
    payload = service.validate_document(_raw_document())[0].model_dump(mode="json")
    model = ContractDocument.model_validate(payload)
    assert service.document_hash(model) == service.document_hash(payload)


# ---------------------------------------------------------------------------
# 规整与硬关
# ---------------------------------------------------------------------------


def test_inferred_rule_cannot_be_mandatory():
    """AI 推断的规则不能靠一句 mandatory 变成硬红线：规整时降为 principle。"""
    document, problems = service.validate_document(
        _raw_document(
            rules=[_raw_rule(source="inferred", source_reference=[], level="mandatory")]
        )
    )
    rule = document.narrative_constraints["world_and_canon"][0]
    assert rule.level == "principle"
    assert rule.layer == "structural"
    assert any("已从 mandatory 降为 principle" in p["issue"] for p in problems)


def test_model_cannot_declare_its_own_severity():
    """`layer` / `severity` / `validation` 由编译器绑定，模型自填的一律不认。

    一条判不了的规则挂着 blocking，会让文档、条款、闸门三方各说一套。
    """
    document, _ = service.validate_document(_raw_document())
    rule = document.narrative_constraints["world_and_canon"][0]
    assert rule.severity == "warning"
    assert rule.layer == "hard"
    assert rule.validation.method == "semantic"


def test_enforce_compiled_refuses_an_empty_document():
    document, _ = service.validate_document(_raw_document(rules=[]))
    with pytest.raises(HardValidationFailed) as excinfo:
        service.enforce_compiled(document)
    assert "一条规则都没有" in str(excinfo.value)


def test_enforce_compiled_accepts_a_document_with_rules():
    document, _ = service.validate_document(_raw_document())
    service.enforce_compiled(document)  # 不抛就是通过


# ---------------------------------------------------------------------------
# 落库与读回
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_write_without_a_project_row_is_an_error(client, session_factory):
    """项目不存在时不能静默成功。

    静默成功的话，作者确认过的契约就凭空消失了，而且下次读是「没契约」，
    看起来像从没编译过——比报错难查得多。

    v3 之后契约文档按 `(project_id, contract_version)` 落 `contract_documents`，
    不再挂在圣经行上：立项草稿（有项目行、还没圣经）写契约是合法中间态，
    真正该报错的是项目根本不存在。
    """
    missing_project = str(uuid.uuid4())

    async with session_factory() as session:
        with pytest.raises(NotFound):
            await service.write_contract_document(session, missing_project, _raw_document())


@pytest.mark.asyncio
async def test_write_then_read_roundtrips(client, session_factory, project_id):
    async with session_factory() as session:
        before = (
            await session.execute(
                text("SELECT contract_version FROM projects WHERE id = :pid"),
                {"pid": project_id},
            )
        ).mappings().one()["contract_version"]

        written = await service.write_contract_document(session, project_id, _raw_document())
        await session.commit()

        after = (
            await session.execute(
                text("SELECT contract_version FROM projects WHERE id = :pid"),
                {"pid": project_id},
            )
        ).mappings().one()["contract_version"]

    assert written["hash"] == service.document_hash(written["document"])

    async with session_factory() as session:
        view = await service.get_contract_document(session, project_id)

    assert view.document is not None
    assert view.rule_count == 1
    assert (
        view.document.narrative_constraints["world_and_canon"][0].rule
        == "每次回溯不得超过一小时。"
    )
    # 写入本身**不升版本**：版本归 `contract_service.insert_contract`。
    # 两边各升一次就会出现「条款第 1 版、文档第 2 版」这种对不上的记录。
    assert after == before
    # `confirmed` 只由版本号推导，不由「库里有没有文档」推导：
    # 文档先落、确认记录后写，这个中间态必须读成「未确认」。
    assert view.confirmed is (view.version > 0)


@pytest.mark.asyncio
async def test_reading_a_planning_project_returns_an_empty_view(client, session_factory):
    """立项期：契约还在草稿里，库里本来就没有——不是「空契约」。"""
    draft = await client.post(
        "/api/onboarding/drafts",
        json={"seed_idea": IDEA, "step": 4, "drafts": {}},
    )
    assert draft.status_code == 201, draft.text
    draft_id = draft.json()["id"]

    async with session_factory() as session:
        view = await service.get_contract_document(session, draft_id)

    assert view.document is None
    assert view.version == 0
    assert view.confirmed is False
    assert view.rule_count == 0


@pytest.mark.asyncio
async def test_route_returns_the_confirmed_document(client, session_factory, project_id):
    async with session_factory() as session:
        await service.write_contract_document(session, project_id, _raw_document())
        await session.commit()

    response = await client.get(f"/api/projects/{project_id}/contract/document")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["rule_count"] == 1
    assert (
        body["document"]["narrative_constraints"]["world_and_canon"][0]["rule_id"]
        == "CR-001"
    )


# ---------------------------------------------------------------------------
# 建书时的写入（complete_onboarding 8d）
# ---------------------------------------------------------------------------


async def _onboarding_payload(client, draft_id: str) -> dict:
    bible = (
        await client.post(
            "/api/onboarding/generate-bible",
            json={
                "title": "停摆怀表",
                "seed_idea": IDEA,
                "genre_primary": "suspense",
                "platform_id": "fanqie",
                "protagonist_name": "陈默",
                "kernel": _kernel(),
            },
        )
    ).json()
    plan = (
        await client.post(
            "/api/onboarding/generate-plan",
            json={
                "title": "停摆怀表",
                "genre_primary": "suspense",
                "platform_id": "fanqie",
                "world_bible": bible,
                "characters": bible["characters"],
            },
        )
    ).json()
    return {
        "title": "停摆怀表",
        "seed_idea": IDEA,
        "genre_primary": "suspense",
        "platform_id": "fanqie",
        "world_bible": bible,
        "characters": bible["characters"],
        "factions": bible.get("factions") or [],
        "plan": plan,
        "project_id": draft_id,
        "kernel": _kernel(),
        "selling_points": ["停摆的怀表每夜回拨一次", "守夜人记得所有人，唯独忘了妹妹"],
    }


async def _draft(client) -> str:
    res = await client.post(
        "/api/onboarding/drafts",
        json={"seed_idea": IDEA, "step": 1, "drafts": {}},
    )
    assert res.status_code == 201, res.text
    return res.json()["id"]


@pytest.mark.asyncio
async def test_complete_persists_the_contract_the_author_confirmed(client, session_factory):
    draft_id = await _draft(client)
    payload = await _onboarding_payload(client, draft_id)
    payload["contract"] = _raw_document()

    response = await client.post("/api/onboarding/complete", json=payload)
    assert response.status_code == 200, response.text

    async with session_factory() as session:
        row = (
            await session.execute(
                text(
                    "SELECT document AS contract FROM contract_documents "
                    "ORDER BY contract_version DESC LIMIT 1"
                ),
                {"pid": response.json()["project_id"]},
            )
        ).mappings().one()
    assert row["contract"] is not None
    assert row["contract"]["lifecycle_status"] == "confirmed"
    rules = row["contract"]["narrative_constraints"]["world_and_canon"]
    assert len(rules) == 1
    assert rules[0]["rule_id"] == "CR-001"
    assert rules[0]["status"] == "confirmed"


@pytest.mark.asyncio
async def test_complete_without_contract_writes_no_document_row(client, session_factory):
    """没带 `contract` 就是「这本书没契约」：一条契约文档都不写。

    不能替作者补一份空的：空文档和没文档在读的一方看来一样，
    却会让作者以为第 4 步做过了。v3 把契约文档从圣经行里挪进
    `contract_documents` 之后，「没有契约」就是**没有行**。
    """
    draft_id = await _draft(client)
    payload = await _onboarding_payload(client, draft_id)

    response = await client.post("/api/onboarding/complete", json=payload)
    assert response.status_code == 200, response.text

    async with session_factory() as session:
        count = (
            await session.execute(
                text(
                    "SELECT count(*) AS c FROM contract_documents WHERE project_id = :pid"
                ),
                {"pid": response.json()["project_id"]},
            )
        ).mappings().one()["c"]
    assert count == 0


@pytest.mark.asyncio
async def test_structural_v2_document_is_read_back_verbatim(
    client, session_factory, project_id
):
    """结构契约 v2 必须原样读回，不能被 Baseline 模型吃掉结构护栏。

    `ContractDocument` 的字段全有默认值，v2 文档会被它“校验通过”成
    `rules=[]` 的空契约——页面于是把一份完整的结构契约显示成「库被手改过」。
    """
    v2 = {
        "contract_version": "2.0",
        "contract_stage": "structural",
        "timeline_guards": [{"id": "T1"}],
        "secrecy_guards": [{"id": "S1"}, {"id": "S2"}],
        "rule_ceilings": [],
        "must_preserve": ["主角不主动杀人"],
        "must_avoid": [],
        "open_undecided_fields": [],
        "character_voice_guards": [{"id": "V1"}],
        "style_and_tone_guard": {"pov": "第一人称"},
    }

    async with session_factory() as session:
        await service.write_raw_contract_document(session, project_id, v2)
        await session.commit()

    async with session_factory() as session:
        view = await service.get_contract_document(session, project_id)

    assert view.document["contract_stage"] == "structural"
    assert view.document["timeline_guards"] == [{"id": "T1"}]
    assert view.document["must_preserve"] == ["主角不主动杀人"]
    # 1 timeline + 2 secrecy + 1 character_voice
    assert view.rule_count == 4

    response = await client.get(f"/api/projects/{project_id}/contract/document")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["document"]["contract_stage"] == "structural"
    assert body["document"]["timeline_guards"] == [{"id": "T1"}]
    assert body["rule_count"] == 4


@pytest.mark.asyncio
async def test_complete_refuses_an_empty_contract_and_writes_nothing(client, session_factory):
    """空契约必须 422，且**什么都不留下**。

    整个建书在一个事务里：拒了就该连书带圣经一起回滚，
    否则会留下一本「建好了但没有契约」的 planning 书。
    """
    draft_id = await _draft(client)
    payload = await _onboarding_payload(client, draft_id)
    payload["contract"] = _raw_document(rules=[])

    response = await client.post("/api/onboarding/complete", json=payload)
    assert response.status_code == 422, response.text
    # M1 §11 信封：{"error": {code, message, details}}
    assert response.json()["error"]["code"] == "HARD_VALIDATION_FAILED"

    async with session_factory() as session:
        bibles = (
            await session.execute(
                text(
                    "SELECT count(*) AS c FROM contract_documents "
                    "WHERE project_id = :pid"
                ),
                {"pid": draft_id},
            )
        ).mappings().one()
        project = (
            await session.execute(
                text("SELECT status FROM projects WHERE id = :pid"),
                {"pid": draft_id},
            )
        ).mappings().one()
    assert int(bibles["c"]) == 0, "回滚后不该留下圣经行"
    assert project["status"] == "planning", "回滚后草稿仍是立项中"


def test_enforce_compiled_refuses_a_contract_without_style_guard():
    """没有文风护栏的契约不能被确认：作者确认的是这本书的宪法，不能缺斤短两。"""
    document, _ = service.validate_document(_raw_document(style_and_tone_guard=None))
    assert document.style_and_tone_guard is None
    with pytest.raises(HardValidationFailed) as excinfo:
        service.enforce_compiled(document)
    assert "文风护栏" in str(excinfo.value)
    assert (excinfo.value.details or {}).get("missing") == "style_and_tone_guard.tone_rules"


def test_enforce_compiled_accepts_a_document_with_guard():
    document, _ = service.validate_document(_raw_document())
    assert document.style_and_tone_guard is not None
    service.enforce_compiled(document)


@pytest.mark.asyncio
async def test_contract_confirm_step_refuses_a_contract_without_style_guard(
    client, project
):
    """确认步骤（`/architecture/contract/confirm-step`）也要拦：护栏为空不许确认。"""
    pid = project["project"]["id"]
    response = await client.post(
        f"/api/projects/{pid}/architecture/contract/confirm-step",
        json={"contract": _raw_document(style_and_tone_guard=None)},
    )
    assert response.status_code == 422, response.text
    assert "文风护栏" in response.text


# ---------------------------------------------------------------------------
# 旧契约补齐文风护栏（POST /contract/document/repair-guard）
# ---------------------------------------------------------------------------


async def _set_kernel(session_factory, project_id: str, kernel: dict) -> None:
    async with session_factory() as session:
        await session.execute(
            text("UPDATE projects SET kernel = CAST(:k AS jsonb) WHERE id = :pid"),
            {"k": json.dumps(kernel, ensure_ascii=False), "pid": project_id},
        )
        await session.commit()


def _raw_document_without_guard() -> dict:
    doc = _raw_document()
    doc.pop("style_and_tone_guard", None)
    return doc


@pytest.mark.asyncio
async def test_repair_guard_derives_from_kernel_without_touching_rules(
    client, session_factory, project_id
):
    """旧契约缺护栏 → 只补 style_and_tone_guard，来源写清是内核基调派生。"""
    await _set_kernel(session_factory, project_id, _kernel())
    async with session_factory() as session:
        await service.write_contract_document(
            session, project_id, _raw_document_without_guard()
        )
        await session.commit()

    response = await client.post(
        f"/api/projects/{project_id}/contract/document/repair-guard"
    )
    assert response.status_code == 200, response.text
    body = response.json()
    guard = body["document"]["style_and_tone_guard"]
    assert guard["tone_rules"] == ["冷峻"]
    assert guard["provenance"]["source"] == "kernel.story_identity.narrative_tone"
    assert guard["provenance"]["status"] == "derived"
    # 已确认的规则一条没动
    rules = body["document"]["narrative_constraints"]["world_and_canon"]
    assert len(rules) == 1
    assert rules[0]["rule_id"] == "CR-001"
    assert rules[0]["rule"] == "每次回溯不得超过一小时。"
    assert body["rule_count"] == 1


@pytest.mark.asyncio
async def test_repair_guard_is_idempotent_and_keeps_a_richer_guard(
    client, session_factory, project_id
):
    """已有护栏（模型编译的）不能被派生的最小护栏覆盖。"""
    await _set_kernel(session_factory, project_id, _kernel())
    async with session_factory() as session:
        await service.write_contract_document(session, project_id, _raw_document())
        await session.commit()

    response = await client.post(
        f"/api/projects/{project_id}/contract/document/repair-guard"
    )
    assert response.status_code == 200, response.text
    guard = response.json()["document"]["style_and_tone_guard"]
    assert guard["tone_rules"] == ["冷峻克制，短句收束"]


@pytest.mark.asyncio
async def test_repair_guard_refuses_when_kernel_has_no_tone(
    client, session_factory, project_id
):
    """内核没有叙事基调时拒绝派生：不能拿一句空泛默认话冒充护栏。"""
    kernel = _kernel()
    kernel["story_identity"]["narrative_tone"] = []
    await _set_kernel(session_factory, project_id, kernel)
    async with session_factory() as session:
        await service.write_contract_document(
            session, project_id, _raw_document_without_guard()
        )
        await session.commit()

    response = await client.post(
        f"/api/projects/{project_id}/contract/document/repair-guard"
    )
    assert response.status_code == 422, response.text
    assert "叙事基调" in response.text

    async with session_factory() as session:
        view = await service.get_contract_document(session, project_id)
    assert view.document.style_and_tone_guard is None


@pytest.mark.asyncio
async def test_repair_guard_refuses_when_there_is_no_contract_document(
    client, project_id
):
    response = await client.post(
        f"/api/projects/{project_id}/contract/document/repair-guard"
    )
    assert response.status_code == 422, response.text
    assert "契约文档" in response.text


@pytest.mark.asyncio
async def test_repair_guard_leaves_legacy_v2_contract_untouched(
    client, session_factory, project_id
):
    v2 = {
        "contract_version": "2.0",
        "contract_stage": "structural",
        "timeline_guards": [{"id": "T1"}],
        "style_and_tone_guard": {"pov": "第一人称"},
    }
    async with session_factory() as session:
        await service.write_raw_contract_document(session, project_id, v2)
        await session.commit()

    response = await client.post(
        f"/api/projects/{project_id}/contract/document/repair-guard"
    )
    assert response.status_code == 422, response.text
    assert "结构契约" in response.text
