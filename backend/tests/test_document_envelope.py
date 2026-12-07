from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.errors import Forbidden
from app.main import app
from app.schemas.document_envelope import (
    AiReviseRequest,
    ApplyRevisionRequest,
    AuditCacheRecord,
    AuditIssue,
    ConfirmDocRequest,
    DocumentVersionEnvelope,
    FieldPatchRequest,
)
from app.services import document_envelope as doc_service


@pytest.fixture
async def sample_project(project):
    return str(project["project"]["id"])


def test_report_from_cache_restores_a_current_audit():
    """刷新页面靠这份缓存恢复审计提示区，不必再跑一次 LLM 审计。"""
    data = {"story_premise": "原前提"}
    envelope = DocumentVersionEnvelope(
        project_id="p1",
        doc_type="kernel",
        data=data,
        audit_cache=AuditCacheRecord(
            content_hash=doc_service.compute_content_hash(data),
            passed=False,
            blocking_conflicts=[
                AuditIssue(
                    field_paths=["story_premise"],
                    issue="前提与主角身份矛盾",
                    suggested_fix="保留主角身份，把前提里残留的旧身份同步掉。",
                )
            ],
            warnings=[],
            phase="skeleton",
        ),
    )

    report = doc_service.report_from_cache(envelope)

    assert report is not None
    assert report.cached is True
    assert report.phase == "skeleton"
    assert report.blocking_conflicts[0].suggested_fix.startswith("保留主角身份")


def test_report_from_cache_drops_a_stale_audit():
    """内容改过之后，旧结论不能冒充当前审计。"""
    data = {"story_premise": "原前提"}
    envelope = DocumentVersionEnvelope(
        project_id="p1",
        doc_type="kernel",
        data=data,
        audit_cache=AuditCacheRecord(
            content_hash=doc_service.compute_content_hash({"story_premise": "更早的前提"}),
            passed=True,
        ),
    )

    assert doc_service.report_from_cache(envelope) is None


def test_report_from_cache_ignores_a_confirmed_document():
    """已确认的版本不再展示审计警告：确认就是对这份结论的回答。

    历史数据里可能还留着确认时的旧缓存，所以读侧也按版本状态兜一层，不能只靠
    `confirm_document` 写库时清空。
    """
    data = {"story_premise": "前提"}
    envelope = DocumentVersionEnvelope(
        project_id="p1",
        doc_type="kernel",
        lifecycle_status="confirmed",
        data=data,
        audit_cache=AuditCacheRecord(
            content_hash=doc_service.compute_content_hash(data),
            passed=False,
            warnings=[
                AuditIssue(
                    field_paths=["story_premise"],
                    issue="建议微调",
                    suggested_fix="把前提写得更具体。",
                )
            ],
        ),
    )

    assert doc_service.report_from_cache(envelope) is None


def test_path_navigation():
    data = {
        "story_premise": "原前提",
        "characters": [
            {
                "character_id": "char_protagonist",
                "name": "林寻",
                "speech_style": "沉稳自嘲",
            },
            {
                "character_id": "char_support_01",
                "name": "陈默",
                "speech_style": "乐观话痨",
            },
        ],
    }

    # 测试读取
    assert doc_service.get_field_by_path(data, "story_premise") == "原前提"
    assert doc_service.get_field_by_path(data, "characters.char_protagonist.name") == "林寻"
    assert doc_service.get_field_by_path(data, "characters.char_support_01.speech_style") == "乐观话痨"
    assert doc_service.get_field_by_path(data, "non_existent.path") is None

    # 测试写入
    updated, ok = doc_service.set_field_by_path(
        data, "characters.char_protagonist.speech_style", "极度冷静"
    )
    assert ok
    assert updated["characters"][0]["speech_style"] == "极度冷静"

    updated, ok = doc_service.set_field_by_path(data, "story_premise", "新前提")
    assert ok
    assert updated["story_premise"] == "新前提"


@pytest.mark.asyncio
async def test_initial_envelope_and_field_sources(session_factory, sample_project):
    async with session_factory() as session:
        kernel_data = {
            "story_premise": "AI生成的粗略前提",
            "protagonist_core": {
                "role": "普通幸存者",
                "primary_goal": "活下去并寻找真相",
            },
            "creative_boundaries": {
                "must_preserve": ["怀表可回溯", "好友陈默开局牺牲"],
                "must_avoid": ["不得写死具体结局"],
            },
        }
        env = await doc_service.initialize_document_envelope(
            session, sample_project, "kernel", kernel_data
        )
        await session.commit()

        assert env.version == 1
        assert env.lifecycle_status == "draft"
        # 整份文档都是模型写的，就不该有任何字段被标成「用户原文」。
        # 以前的实现把 must_preserve / must_avoid 无条件标成 user_input，
        # 于是 AI 自己推演出的禁忌在界面上显示为「用户原文」，还会挡住 AI 修复。
        assert env.field_sources == {}
        # 作者事实的保护改由字段语义承担：must_preserve 按定义属于作者。
        assert doc_service.is_protected_field(
            "creative_boundaries.must_preserve", env.field_sources
        )
        assert not doc_service.is_protected_field(
            "creative_boundaries.must_avoid", env.field_sources
        )
        assert not doc_service.is_protected_field("story_premise", env.field_sources)


@pytest.mark.asyncio
async def test_patch_field_and_version_forking(session_factory, sample_project):
    async with session_factory() as session:
        kernel_data = {
            "story_premise": "初始前提",
            "protagonist_core": {"primary_goal": "主线目标"},
        }
        await doc_service.initialize_document_envelope(
            session, sample_project, "kernel", kernel_data
        )
        # 先确认 v1
        await doc_service.confirm_document(
            session, sample_project, "kernel", ConfirmDocRequest(expected_working_version=1, ignore_warnings=True)
        )
        await session.commit()

        # 修改字段：由于 v1 已确认，修改会自动 fork 产生 v2 (draft)
        patched, hints = await doc_service.patch_field(
            session,
            sample_project,
            "kernel",
            FieldPatchRequest(
                field_path="story_premise",
                new_value="用户手动精心调整的前提",
                expected_working_version=1,
            ),
        )
        await session.commit()

        assert patched.version == 2
        assert patched.lifecycle_status == "draft"
        assert patched.data["story_premise"] == "用户手动精心调整的前提"
        assert patched.field_sources["story_premise"] == "user_edited"

        # 检查原 v1 依然完整保留在库中作为快照
        v1 = await doc_service.get_envelope_version(session, sample_project, "kernel", 1)
        assert v1 is not None
        assert v1.version == 1
        assert v1.lifecycle_status == "confirmed"
        assert v1.data["story_premise"] == "初始前提"

        # 测试放弃草稿
        discarded = await doc_service.discard_draft(session, sample_project, "kernel")
        await session.commit()
        assert discarded.version == 1
        assert discarded.lifecycle_status == "confirmed"

        # 再次获取工作指针，已经回退至 1
        ptr = await doc_service.get_or_create_pointer(session, sample_project, "kernel")
        assert ptr.working_version == 1
        assert ptr.confirmed_version == 1


@pytest.mark.asyncio
async def test_confirming_a_document_clears_its_audit_cache(session_factory, sample_project):
    """确认即接受审计结论：已确认的版本不该继续挂着一份「当前有效」的警告。

    页面刷新靠 `report_from_cache` 恢复审计提示区。如果确认后缓存还在，作者
    会在一份已经生效的版本上看到「建议微调」的黄条，误以为确认没生效。
    """
    async with session_factory() as session:
        await doc_service.initialize_document_envelope(
            session,
            sample_project,
            "kernel",
            {"story_premise": "初始前提", "protagonist_core": {"primary_goal": "主线目标"}},
        )
        await session.commit()

        confirmed = await doc_service.confirm_document(
            session,
            sample_project,
            "kernel",
            ConfirmDocRequest(expected_working_version=1, ignore_warnings=True),
        )
        await session.commit()

        assert confirmed.audit_cache is None
        fresh = await doc_service.get_working_envelope(session, sample_project, "kernel")
        assert fresh.audit_cache is None
        assert doc_service.report_from_cache(fresh) is None


@pytest.mark.asyncio
async def test_ai_revise_forbids_user_input(session_factory, sample_project):
    """must_preserve 不允许 AI 重推——靠字段语义，不靠来源标记。

    来源标记只记「谁写的」；这条字段的契约定义就是「作者要保住的事实」，
    所以哪怕模型生成的这份文档里一个 user_input 标记都没有，也照样拦。
    """
    async with session_factory() as session:
        kernel_data = {
            "story_premise": "前提",
            "creative_boundaries": {
                "must_preserve": ["不可违背的事实"],
            },
        }
        await doc_service.initialize_document_envelope(
            session, sample_project, "kernel", kernel_data
        )
        await session.commit()

        # 试图调用 AI 修订 user_input 字段 -> 抛出 403 Forbidden
        with pytest.raises(Forbidden):
            await doc_service.ai_revise_field(
                session,
                sample_project,
                "kernel",
                AiReviseRequest(
                    field_path="creative_boundaries.must_preserve",
                    user_instruction="把事实改写一下",
                    expected_working_version=1,
                ),
            )


@pytest.mark.asyncio
async def test_outdated_propagation_via_dag(session_factory, sample_project):
    async with session_factory() as session:
        # 初始化并确认 kernel v1
        await doc_service.initialize_document_envelope(
            session, sample_project, "kernel", {"story_premise": "k1", "protagonist_core": {"primary_goal": "g1"}}
        )
        await doc_service.confirm_document(
            session, sample_project, "kernel", ConfirmDocRequest(expected_working_version=1, ignore_warnings=True)
        )

        # 初始化并确认 bible v1，其依赖 kernel v1
        await doc_service.initialize_document_envelope(
            session, sample_project, "bible", {"setting": "b1"}, dependencies={"kernel": 1}
        )
        await doc_service.confirm_document(
            session, sample_project, "bible", ConfirmDocRequest(expected_working_version=1, ignore_warnings=True)
        )
        await session.commit()

        # 现在 kernel 升级为 v2 并确认
        await doc_service.patch_field(
            session, sample_project, "kernel", FieldPatchRequest(field_path="story_premise", new_value="k2", expected_working_version=1)
        )
        await doc_service.confirm_document(
            session, sample_project, "kernel", ConfirmDocRequest(expected_working_version=2, ignore_warnings=True)
        )
        await session.commit()

        # 检查下游 bible 的状态是否已自动标记为 outdated
        bible_env = await doc_service.get_working_envelope(session, sample_project, "bible")
        assert bible_env.lifecycle_status == "outdated"
        assert "上游 kernel 已更新至 v2" in (bible_env.outdated_reason or "")


@pytest.mark.asyncio
async def test_api_endpoints_integration(sample_project):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. 初始化写入 kernel
        res = await client.get(f"/api/projects/{sample_project}/docs/kernel")
        assert res.status_code == 200
        data = res.json()
        assert data["pointer"]["working_version"] == 1

        # 2. 测试决策提案端点 (Item 7)
        dec_res = await client.post(
            f"/api/projects/{sample_project}/decisions/propose",
            json={"decision_key": "title", "question": "请提供书名候选", "count": 3},
        )
        assert dec_res.status_code == 200
        dec_data = dec_res.json()
        assert dec_data["decision_key"] == "title"
        assert isinstance(dec_data["options"], list)


@pytest.mark.asyncio
async def test_get_envelope_returns_the_current_audit_for_page_reload(
    session_factory, sample_project
):
    """审计结果不能只活在前端内存里：刷新后 GET 文档要把缓存一并带回来。"""
    async with session_factory() as session:
        env = await doc_service.get_working_envelope(session, sample_project, "kernel")
        env.audit_cache = AuditCacheRecord(
            content_hash=doc_service.compute_content_hash(env.data),
            passed=False,
            blocking_conflicts=[
                AuditIssue(
                    field_paths=["story_premise"],
                    issue="前提与主角身份矛盾",
                    suggested_fix="保留主角身份，把前提里残留的旧身份同步掉。",
                )
            ],
            warnings=[],
        )
        await doc_service.save_envelope(session, env)
        await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.get(f"/api/projects/{sample_project}/docs/kernel")

    assert res.status_code == 200
    body = res.json()
    assert body["audit"]["cached"] is True
    assert body["audit"]["blocking_conflicts"][0]["suggested_fix"].startswith("保留主角身份")


@pytest.mark.asyncio
async def test_document_persist_logging(sample_project, session_factory, caplog):
    import logging
    caplog.set_level(logging.INFO)
    async with session_factory() as session:
        env = await doc_service.get_working_envelope(session, sample_project, "kernel")
        await doc_service.save_envelope(session, env)
    
    assert "[DOCUMENT PERSIST]" in caplog.text
    assert "doc_type=kernel" in caplog.text
    assert "status=SUCCESS" in caplog.text


@pytest.mark.asyncio
async def test_apply_revision_timezone_and_flow(session_factory, sample_project, monkeypatch):
    import json
    async with session_factory() as session:
        kernel_data = {
            "story_premise": "原前提",
            "protagonist_core": {"role": "医生", "primary_goal": "治病"},
        }
        await doc_service.initialize_document_envelope(
            session, sample_project, "kernel", kernel_data
        )
        await session.commit()

        # Mock model_gateway to return a valid revision
        from app.services.model_gateway import GatewayResponse
        async def fake_chat_completion(*args, **kwargs):
            return GatewayResponse(
                node="field_revision",
                provider="mock",
                model="test-model",
                latency_ms=10,
                content=json.dumps({
                    "proposed_value": "修订后的新前提",
                    "revision_note": "增强了悬疑感",
                    "cascade_suggestions": []
                }),
                prompt_tokens=100,
                completion_tokens=50,
                total_tokens=150,
            )
        monkeypatch.setattr("app.services.document_envelope.model_gateway.chat_completion", fake_chat_completion)

        preview = await doc_service.ai_revise_field(
            session,
            sample_project,
            "kernel",
            AiReviseRequest(
                field_path="story_premise",
                user_instruction="改成悬疑风格",
                expected_working_version=1,
            )
        )
        await session.commit()

        assert preview.preview_id is not None
        assert preview.proposed_value == "修订后的新前提"

        # Apply revision
        applied = await doc_service.apply_revision(
            session,
            sample_project,
            "kernel",
            ApplyRevisionRequest(
                preview_id=preview.preview_id,
                expected_working_version=1,
            )
        )
        await session.commit()

        assert applied.data["story_premise"] == "修订后的新前提"
        assert applied.field_sources["story_premise"] == "user_edited"



def test_relationship_between_a_character_and_a_faction_is_not_a_hard_conflict():
    """「许安是规则司的人」是合法关系：势力 ID 不能让 Layer 1 判成硬冲突。

    真实故障：Bible 里 `relationships.rel_09.party_b_id = "fac_01"`，而 `fac_01`
    是规则司的 `faction_id`。校验只看角色档案，于是报「角色ID 不存在」，
    修复节点被告知去改这个字段——只能改成某个角色 ID（凭空造一段关系）
    或整条删掉（丢掉角色与组织的关系），两种都是把对的改错。
    """
    data = {
        "characters": [
            {"character_id": "char_xu_an", "name": "许安"},
            {"character_id": "char_old_zhou", "name": "老周"},
        ],
        "factions": [{"faction_id": "fac_01", "name": "规则司"}],
        "relationships": [
            {
                "relationship_id": "rel_09",
                "party_a_id": "char_xu_an",
                "party_b_id": "fac_01",
                "relation_label": "隶属",
            },
            {
                "relationship_id": "rel_10",
                "party_a_id": "fac_01",
                "party_b_id": "char_old_zhou",
                "relation_label": "敌对",
            },
            {
                "relationship_id": "rel_11",
                "character_ids": ["char_xu_an", "char_old_zhou"],
                "relation_label": "师徒",
            },
        ],
    }
    assert doc_service.run_layer1_validation("bible", data) == []


def test_relationship_to_an_undeclared_entity_is_still_flagged():
    """放宽到势力，不等于放宽到「谁都能写」：真不存在的 ID 仍然要报。"""
    data = {
        "characters": [{"character_id": "char_xu_an", "name": "许安"}],
        "factions": [{"faction_id": "fac_01", "name": "规则司"}],
        "relationships": [
            {
                "relationship_id": "rel_01",
                "party_a_id": "char_xu_an",
                "party_b_id": "fac_99",
                "relation_label": "隶属",
            }
        ],
    }
    issues = doc_service.run_layer1_validation("bible", data)
    assert len(issues) == 1
    assert "fac_99" in issues[0].issue
    assert issues[0].field_paths == ["relationships.rel_01"]


def test_director_relationships_resolve_faction_parties_by_name():
    """导演台的关系双人组要是人物：势力一方换成它的名字。

    不换的话，含势力的静态关系（「许安隶属规则司」）会被当成两个 `char_*`
    摆到导演面前，导演照着写 `relationship_updates.character_ids` 时会填内存主键，
    渲染器把 `fac_01` 当成专有名词抄进正文。
    """
    from app.services.relationship_views import resolve_relationship_parties

    bible = {
        "characters": [
            {"character_id": "char_xu_an", "name": "许安"},
            {"character_id": "char_old_zhou", "name": "老周"},
        ],
        "factions": [{"faction_id": "fac_01", "name": "规则司"}],
    }
    rels = [
        {"character_ids": ["char_xu_an", "fac_01"], "relation_type": "member"},
        {"character_ids": ["char_xu_an", "char_old_zhou"], "relation_type": "mentor"},
    ]
    out = resolve_relationship_parties(rels, bible)
    # 人际关系原样保留，作者与导演看到的仍是两个角色。
    assert out[1] == rels[1]
    # 人物 + 势力：`character_ids` 只留真正的人，势力换成它的中文名放进 `party`。
    assert out[0]["character_ids"] == ["char_xu_an"]
    assert out[0]["party"] == "许安 — 规则司（member）"
