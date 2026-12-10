"""Bible 的两阶段判定、骨架投影与变更集传播。

为什么这些用例值得存在
----------------------
同一份 Bible 在生命周期里有两个阶段：骨架（Phase 1）与扩写（Phase 2）。三处
判断都必须落在**同一张字段表**上，否则会同时成立三种互相矛盾的说法：

* 审计把空的扩写字段报成 blocking（实测骨架期一次报 8~9 条），作者被卡在闸门前；
* Genesis 读了一份已扩写的 Bible，于是「改扩写不影响初始状态」这条设计当场失效；
* 圣经重生成后 Genesis 仍显示「已完成」，下游带着旧世界观的产物继续往下走。

这里钉住的就是这三处：字段路径归阶段、内容判阶段、骨架投影、变更集。
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, patch

import pytest

from app.schemas.bible_v3 import (
    BibleAggregate,
    BibleCharacter,
    BibleLocation,
    BibleRule,
    BibleWorld,
    EraInfo,
)
from app.schemas.document_envelope import (
    AuditCacheRecord,
    AuditIssue,
    DocumentVersionEnvelope,
)
from app.services import bible_audit
from app.services import document_envelope as doc_service
from app.services.bible_spec import (
    PHASE_EXPANSION,
    PHASE_SKELETON,
    change_scope,
    classify_legacy_path,
    phase_of_aggregate,
    skeleton_only,
)


# ---------------------------------------------------------------------------
# 字段路径 -> 阶段
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "path",
    [
        "characters[0].appearance",
        "characters.char_support_01.personality",
        "characters[0].speech_style",
        "world.era.name",
        "world.era_and_tech_level",
        "world.macro_environment",
        "world.civilization.development_level",
        "world.spatial_structure.regions",
        "relationships[0].emotional_foundation",
        "factions[0].structure.description",
        "locations[0].terrain_and_climate",
        "locations[0].features",
        "key_items[0].physical_appearance",
        "key_items[0].origin_lore",
        "power_systems[0].activation_and_rules",
        "mystery_registry[0].reveal_plan",
        "common_knowledge_baseline",
    ],
)
def test_expansion_paths_are_classified_as_expansion(path):
    assert classify_legacy_path(path) == PHASE_EXPANSION


@pytest.mark.parametrize(
    "path",
    [
        "world.core_premise",
        "world.name",
        "world.background",
        "world.setting",
        "world.summary",
        "world.world_rules[0].description",
        "characters[0].public_identity",
        "characters[0].baseline_goal",
        "relationships[0].relation_label",
        "factions[0].purpose",
        "locations[0].strategic_value",
        "key_items[0].inherent_properties",
        "mystery_registry[0].truth_summary",
        "unresolved_items",
    ],
)
def test_skeleton_paths_are_classified_as_skeleton(path):
    assert classify_legacy_path(path) == PHASE_SKELETON


@pytest.mark.parametrize("path", ["characters", "world", "", "不存在的字段.xyz"])
def test_vague_paths_are_not_classified(path):
    """认不出就返回 None：调用方据此保持原判，不把真冲突降级。"""
    assert classify_legacy_path(path) is None


def test_legacy_alias_is_what_makes_speech_style_classifiable():
    """`speech_style` 在 v3 里收进了 voice_profile，没有别名就会被判成认不出。"""
    assert classify_legacy_path("characters[0].speech_style") == PHASE_EXPANSION
    assert classify_legacy_path("characters[0].voice_profile") == PHASE_EXPANSION


# ---------------------------------------------------------------------------
# 内容判阶段
# ---------------------------------------------------------------------------
def _skeleton_aggregate(**overrides) -> BibleAggregate:
    payload = dict(
        id="b1",
        project_id="p1",
        version=1,
        lifecycle_status="blueprint_ready",
        # 故意写错：`save_envelope(replace=True)` 就是这么写的。阶段不能信它。
        module_status={module: "expanded" for module in
                       ("worlds", "rules", "characters", "locations")},
        worlds=[
            BibleWorld(
                world_id="world_01",
                name="旧世界",
                world_type="fictional",
                core_premise="黑雾之后只剩城邦",
                background="黑雾之前，沿海城邦靠潮汐电网维持秩序",
                setting="黑雾笼罩后的城邦，配给站与钟楼是唯一亮着灯的地方",
                summary="黑雾吞掉世界后，一座靠配给站活着的城邦。",
            )
        ],
        rules=[
            BibleRule(
                rule_id="rule_01",
                name="严寒法则",
                domain="physical",
                statement="体温低于零度即冻结",
            )
        ],
        characters=[
            BibleCharacter(
                character_id="char_01",
                name="陆沉",
                role_tier="protagonist",
                public_identity="城邦的拾荒者",
            )
        ],
        locations=[
            BibleLocation(location_id="loc_01", name="配给站", strategic_value="每天放粮")
        ],
    )
    payload.update(overrides)
    return BibleAggregate(**payload)


def test_skeleton_phase_is_decided_by_content_not_module_status():
    assert phase_of_aggregate(_skeleton_aggregate()) == PHASE_SKELETON


def test_expansion_phase_is_detected_once_details_are_filled():
    bible = _skeleton_aggregate()
    bible.characters[0].appearance = "短发，左眉有旧疤"
    bible.characters[0].personality = "嘴上算计，手上救人"
    bible.characters[0].stable_traits = ["记路极准", "怕黑"]
    bible.characters[0].initial_abilities_or_skills = ["听钟辨位"]
    bible.locations[0].terrain_and_climate = "终年积雪，风里有铁锈味"
    bible.locations[0].stable_features = ["唯一的柴油发电机"]
    bible.rules[0].conditions = ["暴露在室外"]
    bible.rules[0].effects = ["十秒内失去行动能力"]
    bible.worlds[0].era = EraInfo(name="黑雾纪元")
    assert phase_of_aggregate(bible) == PHASE_EXPANSION


def test_a_couple_of_mirror_fields_do_not_flip_a_skeleton_to_expanded():
    """骨架期会顺带写上 `summary` / `doctrine` 这类镜像字段，不该被判成已扩写。"""
    bible = _skeleton_aggregate()
    bible.worlds[0].summary = "黑雾之后只剩城邦"
    assert phase_of_aggregate(bible) == PHASE_SKELETON


# ---------------------------------------------------------------------------
# 骨架投影
# ---------------------------------------------------------------------------
def test_skeleton_only_drops_expansion_fields_and_keeps_nested_rules():
    bible = _skeleton_aggregate()
    bible.characters[0].appearance = "短发"
    bible.worlds[0].summary = "扩写期的世界总述"
    bible.worlds[0].era = EraInfo(name="黑雾纪元", description="科技倒退两百年")
    data = bible.to_legacy_dict()

    pruned = skeleton_only(data)

    assert "appearance" not in pruned["characters"][0]
    assert "era" not in pruned["world"]
    assert "civilization" not in pruned["world"]
    # 规则在旧形状里挂在 world 下面，投影后必须还在。
    assert len(pruned["world"]["world_rules"]) == 1
    assert pruned["world"]["world_rules"][0]["rule_id"] == "rule_01"
    assert "conditions" not in pruned["world"]["world_rules"][0]
    assert pruned["characters"][0]["public_identity"] == "城邦的拾荒者"


def test_skeleton_only_keeps_world_texts_distinct():
    """世界四段各写一件事，投影不能再把 summary 复制成 background/setting。"""
    bible = _skeleton_aggregate()
    bible.worlds[0].summary = "扩写期的世界总述"
    data = bible.to_legacy_dict()
    assert data["world"]["background"] == "黑雾之前，沿海城邦靠潮汐电网维持秩序"
    assert data["world"]["setting"] == "黑雾笼罩后的城邦，配给站与钟楼是唯一亮着灯的地方"
    assert data["world"]["summary"] == "扩写期的世界总述"

    pruned = skeleton_only(data)

    assert pruned["world"]["background"] == data["world"]["background"]
    assert pruned["world"]["setting"] == data["world"]["setting"]
    assert pruned["world"]["summary"] == "扩写期的世界总述"
    # 四段如果完全相同，页面和审计看到的就只是同一句话的回声。
    assert len({
        pruned["world"]["core_premise"],
        pruned["world"]["background"],
        pruned["world"]["setting"],
        pruned["world"]["summary"],
    }) == 4


def test_skeleton_only_tolerates_empty_input():
    assert skeleton_only(None) == {}
    assert skeleton_only({})["bible_version"] == "2.0"


# ---------------------------------------------------------------------------
# 变更集
# ---------------------------------------------------------------------------
def _expanded_legacy() -> dict:
    return {
        "bible_version": "2.0",
        "world": {
            "name": "旧世界",
            "world_type": "fictional",
            "core_premise": "黑雾之后只剩城邦",
            "era": {"name": "黑雾纪元"},
            "world_rules": [
                {"rule_id": "rule_01", "name": "严寒法则", "description": "体温低于零度即冻结"}
            ],
        },
        "characters": [
            {
                "character_id": "char_01",
                "name": "陆沉",
                "public_identity": "城邦的拾荒者",
                "appearance": "短发",
            },
            {
                "character_id": "char_02",
                "name": "苏晚",
                "public_identity": "医师",
                "appearance": "长发",
            },
        ],
        "relationships": [],
        "factions": [],
        "locations": [],
        "key_items": [],
        "mystery_registry": [],
        "power_systems": [],
        "common_knowledge_baseline": [],
        "unresolved_items": [],
    }


def test_editing_only_expansion_fields_scopes_to_expansion():
    before = _expanded_legacy()
    after = json.loads(json.dumps(before))
    after["characters"][0]["appearance"] = "寸头"
    assert change_scope(before, after) == {PHASE_EXPANSION}


def test_editing_a_skeleton_field_scopes_to_skeleton():
    before = _expanded_legacy()
    after = json.loads(json.dumps(before))
    after["characters"][0]["public_identity"] = "城邦的守夜人"
    assert change_scope(before, after) == {PHASE_SKELETON}


def test_editing_the_world_premise_scopes_to_skeleton():
    before = _expanded_legacy()
    after = json.loads(json.dumps(before))
    after["world"]["core_premise"] = "黑雾之后只剩孤岛"
    assert change_scope(before, after) == {PHASE_SKELETON}


def test_reordering_entities_is_not_a_change():
    """实体按业务 ID 定位：换个顺序不该被算成「全变了」。"""
    before = _expanded_legacy()
    after = json.loads(json.dumps(before))
    after["characters"].reverse()
    assert change_scope(before, after) == set()


def test_regenerating_a_skeleton_over_an_expanded_bible_scopes_both():
    before = _expanded_legacy()
    after = skeleton_only(before)
    # 旧形状里没有 background/setting/summary 时，骨架投影不会凭空补三段；
    # 差异只剩被裁掉的扩写字段。
    assert change_scope(before, after) == {PHASE_EXPANSION}


# ---------------------------------------------------------------------------
# 审计：阶段声明 + 硬性降级
# ---------------------------------------------------------------------------
def test_system_prompt_declares_the_phase():
    skeleton = bible_audit.build_bible_audit_system(PHASE_SKELETON)
    expansion = bible_audit.build_bible_audit_system(PHASE_EXPANSION)

    assert "本轮审计阶段：骨架" in skeleton
    # 骨架期扩写字段已被 `skeleton_only()` 裁掉，提示词不该再列一张
    # 「这些字段本来就该是空的」清单——模型看不到它们，列出来只会制造噪音。
    assert "已经被服务端裁剪成骨架字段" in skeleton
    assert "world.era" not in skeleton
    assert "world.era / world.era_and_tech_level" in expansion
    assert "本轮审计阶段：完整稿" in expansion
    assert skeleton.startswith(bible_audit.BIBLE_AUDIT_SYSTEM)
    assert expansion.startswith(bible_audit.BIBLE_AUDIT_SYSTEM)


def test_user_prompt_labels_the_phase_near_the_document():
    prompt = bible_audit.build_bible_audit_user_prompt(
        raw_idea="末世", kernel={}, bible={}, phase=PHASE_SKELETON
    )
    assert "本轮阶段：骨架" in prompt


def test_user_prompt_carries_confirmed_genesis():
    """Genesis 是 Bible 的下游、正文的上游：审计必须拿它做一致性对照。"""
    prompt = bible_audit.build_bible_audit_user_prompt(
        raw_idea="末世",
        kernel={},
        genesis={
            "genesis_version": "2.0",
            "world_state": {"conditions": [{"value": {"subject": "钟楼已倒塌"}}]},
        },
        bible={},
        phase=PHASE_EXPANSION,
    )
    assert "已确认的初始状态" in prompt
    assert "钟楼已倒塌" in prompt
    assert "尚未生成" not in prompt


def test_user_prompt_marks_missing_genesis():
    """骨架期 Genesis 还没推导出来，提示词要明说「忽略对照」，不能留空。"""
    prompt = bible_audit.build_bible_audit_user_prompt(
        raw_idea="末世", kernel={}, bible={}, phase=PHASE_SKELETON
    )
    assert "尚未生成" in prompt


def _issue(*paths: str) -> AuditIssue:
    return AuditIssue(field_paths=list(paths), issue="占位", suggested_fix=None)


def test_split_downgrades_issues_that_are_purely_expansion():
    kept, downgraded = bible_audit.split_expansion_blockers(
        [_issue("world.era_and_tech_level", "characters[0].appearance")], PHASE_SKELETON
    )
    assert kept == []
    assert len(downgraded) == 1


def test_split_keeps_issues_that_touch_a_skeleton_field():
    kept, downgraded = bible_audit.split_expansion_blockers(
        [_issue("characters[0].appearance", "characters[0].public_identity")],
        PHASE_SKELETON,
    )
    assert len(kept) == 1
    assert downgraded == []


def test_split_keeps_issues_it_cannot_classify():
    """认不出的路径保持 blocking：宁可多拦一次，也不放走真冲突。"""
    kept, downgraded = bible_audit.split_expansion_blockers(
        [_issue("characters")], PHASE_SKELETON
    )
    assert len(kept) == 1
    assert downgraded == []


def test_split_is_a_noop_outside_the_skeleton_phase():
    issues = [_issue("world.era_and_tech_level")]
    kept, downgraded = bible_audit.split_expansion_blockers(issues, PHASE_EXPANSION)
    assert kept == issues
    assert downgraded == []


def test_audit_issue_accepts_a_multi_field_fix_plan():
    """多字段问题（角色 A/B 外貌太像）也要能给出方案，而不是硬塞一个值。"""
    issue = AuditIssue(
        field_paths=[
            "characters.char_protagonist.appearance",
            "characters.char_support_01.appearance",
        ],
        issue="两名角色的外貌几乎完全相同。",
        suggested_fix="保留主角的圆框眼镜与手册，把配角改成短发、左眉疤与工装裤。",
    )
    assert issue.suggested_fix.startswith("保留主角")

    # 模型偶尔把数组/对象塞进这个字段：转成文本，而不是让整份审计解析失败
    coerced = AuditIssue(field_paths=["a", "b"], issue="x", suggested_fix=["改 A", "改 B"])
    assert coerced.suggested_fix == '["改 A", "改 B"]'


async def _run_audit(
    report: dict,
    phase: str,
    data: dict | None = None,
    genesis: dict | None = None,
):
    captured: dict = {}

    async def fake_completion(**kwargs):
        captured.update(kwargs)
        return type(
            "R",
            (),
            {"content": json.dumps(report), "parsed_json": None, "provider": "stub"},
        )()

    envelope = type(
        "E",
        (),
        {
            "data": data if data is not None else {"characters": []},
            "field_sources": {},
            "audit_cache": None,
            "version": 1,
            "lifecycle_status": "draft",
        },
    )()
    project_row = {"seed_idea": "脑洞", "setup_state": {}}

    with (
        patch.object(doc_service, "get_working_envelope", AsyncMock(return_value=envelope)),
        patch.object(doc_service, "run_layer1_validation", lambda *a, **k: []),
        patch.object(doc_service, "fetch_one", AsyncMock(return_value=project_row)),
        patch.object(
            doc_service,
            "get_or_create_pointer",
            AsyncMock(return_value=type("P", (), {"confirmed_version": None})()),
        ),
        patch.object(doc_service, "save_envelope", AsyncMock(return_value=envelope)),
        patch.object(doc_service, "_bible_phase", AsyncMock(return_value=phase)),
        patch.object(
            doc_service.genesis_service,
            "get_genesis",
            AsyncMock(return_value=genesis),
        ),
        patch.object(doc_service.model_gateway, "chat_completion", fake_completion),
    ):
        result = await doc_service.audit_document(AsyncMock(), "proj_x", "bible")
    return result, captured


@pytest.mark.asyncio
async def test_audit_sends_the_confirmed_genesis_to_the_model():
    """审计接口没有请求体：Genesis 只能由服务端按项目从库里取。

    以前 Bible 审计只发 Kernel + Bible，扩写期把「Genesis 里已毁的地点写成完好」
    这类跨阶段矛盾整条漏掉，作者带着错位的初始状态往下写。
    """
    report = {"passed": True, "blocking_conflicts": [], "warnings": []}
    _, captured = await _run_audit(
        report,
        PHASE_EXPANSION,
        data={"world": {"core_premise": "黑雾之后只剩城邦"}},
        genesis={
            "genesis_version": "2.0",
            "world_state": {"conditions": [{"value": {"subject": "钟楼已倒塌"}}]},
        },
    )
    user_prompt = captured["messages"][1]["content"]
    assert "已确认的初始状态" in user_prompt
    assert "钟楼已倒塌" in user_prompt


@pytest.mark.asyncio
async def test_skeleton_audit_also_sends_genesis_when_present():
    """骨架期同样带 Genesis：开局包同一次生成骨架与 Genesis，第 5 步审计时它已在库里。

    以前按阶段门控（仅 expansion 才取 Genesis），未跑扩写直接确认时提示词里写着
    「尚未生成；本次审计忽略 Genesis 对照」，模型根本没对照过初始状态。
    """
    report = {"passed": True, "blocking_conflicts": [], "warnings": []}
    _, captured = await _run_audit(
        report,
        PHASE_SKELETON,
        data={"world": {"core_premise": "黑雾之后只剩城邦"}},
        genesis={
            "genesis_version": "2.0",
            "world_state": {"conditions": [{"value": {"subject": "钟楼已倒塌"}}]},
        },
    )
    user_prompt = captured["messages"][1]["content"]
    assert "钟楼已倒塌" in user_prompt
    assert "尚未生成；本次审计忽略 Genesis" not in user_prompt


def test_bible_audit_cache_invalidates_when_genesis_changes():
    """圣经原文没动、作者重推了初始状态：旧审计结论同样过期。"""
    data = {"world": {"core_premise": "黑雾之后只剩城邦"}}
    genesis_before = {
        "genesis_version": "2.0",
        "world_state": {"conditions": [{"value": {"subject": "钟楼完好"}}]},
    }
    genesis_after = {
        "genesis_version": "2.0",
        "world_state": {"conditions": [{"value": {"subject": "钟楼已倒塌"}}]},
    }
    envelope = DocumentVersionEnvelope(
        project_id="p1",
        doc_type="bible",
        data=data,
        audit_cache=AuditCacheRecord(
            content_hash=doc_service.compute_audit_hash(
                "bible", data, genesis_before
            ),
            passed=True,
            phase=PHASE_EXPANSION,
        ),
    )

    assert doc_service.report_from_cache(envelope, genesis_before) is not None
    assert doc_service.report_from_cache(envelope, genesis_after) is None


def test_skeleton_audit_cache_tracks_genesis_when_present():
    """骨架期缓存同样含 Genesis：开局包生成骨架时已同时冻结 Genesis。

    旧口径「骨架审计在上游无 Genesis、指纹不含它」来自两段管线时代；新管线下
    骨架期 Genesis 必定存在且是审计输入，指纹必须含它——否则作者在第 4 步
    重推 Genesis 后，旧的骨架审计结论会被当成当前结论复用。无 Genesis 跑出的
    旧缓存（指纹不含 Genesis）在 Genesis 出现后判过期，不冒充当前结论。
    """
    data = {"world": {"core_premise": "黑雾之后只剩城邦"}}
    genesis_before = {
        "genesis_version": "2.0",
        "world_state": {"conditions": [{"value": {"subject": "钟楼完好"}}]},
    }
    genesis_after = {
        "genesis_version": "2.0",
        "world_state": {"conditions": [{"value": {"subject": "钟楼已倒塌"}}]},
    }
    envelope = DocumentVersionEnvelope(
        project_id="p1",
        doc_type="bible",
        data=data,
        audit_cache=AuditCacheRecord(
            content_hash=doc_service.compute_audit_hash("bible", data, genesis_before),
            passed=True,
            phase=PHASE_SKELETON,
        ),
    )

    assert doc_service.report_from_cache(envelope, genesis_before) is not None
    assert doc_service.report_from_cache(envelope, genesis_after) is None

    stale = DocumentVersionEnvelope(
        project_id="p1",
        doc_type="bible",
        data=data,
        audit_cache=AuditCacheRecord(
            content_hash=doc_service.compute_audit_hash("bible", data),
            passed=True,
            phase=PHASE_SKELETON,
        ),
    )
    assert doc_service.report_from_cache(stale, genesis_before) is None


@pytest.mark.asyncio
async def test_skeleton_audit_downgrades_the_full_scope_complaints():
    """模型在骨架期仍会把空的扩写字段报成 blocking —— 后端必须兜住。"""
    report = {
        "passed": False,
        "blocking_conflicts": [
            {
                "field_paths": [
                    "world.era_and_tech_level",
                    "characters[0].appearance",
                    "relationships[0].emotional_foundation",
                ],
                "issue": "扩写字段全部为空",
                "suggested_fix": None,
            }
        ],
        "warnings": [],
    }
    result, _ = await _run_audit(report, PHASE_SKELETON)

    assert result.passed is True
    assert result.blocking_conflicts == []
    assert len(result.warnings) == 1
    assert result.phase == PHASE_SKELETON


@pytest.mark.asyncio
async def test_skeleton_audit_only_sends_the_skeleton_fields():
    """审计输入必须与骨架生成要求一致，不能把还没生成的扩写字段塞给模型。

    以前 `audit_document` 直接把整份旧形状文档发过去：里面既有几十个空扩写
    字段，也有从 core_premise 镜像出来的 background/setting。模型于是对着一堆
    空字段编问题，作者看到的审计和页面都对不上。
    """
    data = {
        "bible_version": "2.0",
        "world": {
            "name": "旧世界",
            "world_type": "fictional",
            "core_premise": "黑雾之后只剩城邦",
            "background": "黑雾之前，沿海城邦靠潮汐电网维持秩序",
            "setting": "黑雾笼罩后的城邦，配给站与钟楼是唯一亮着灯的地方",
            "summary": "黑雾吞掉世界后，一座靠配给站活着的城邦。",
            "era": {"name": "黑雾纪元", "description": "科技倒退两百年"},
            "environment": {"description": "资源匮乏", "key_features": ["黑雾"]},
            "world_rules": [
                {
                    "rule_id": "rule_01",
                    "name": "严寒法则",
                    "description": "体温低于零度即冻结",
                    "conditions": ["暴露在室外"],
                }
            ],
        },
        "characters": [
            {
                "character_id": "char_01",
                "name": "陆沉",
                "public_identity": "配给站的夜班值守员",
                "appearance": "短发",
                "personality": "冷静",
            }
        ],
        "locations": [],
        "relationships": [],
        "factions": [],
        "key_items": [],
        "mystery_registry": [],
        "power_systems": [],
        "common_knowledge_baseline": ["黑雾不可吸入"],
        "unresolved_items": [],
    }
    report = {"passed": True, "blocking_conflicts": [], "warnings": []}

    _, captured = await _run_audit(report, PHASE_SKELETON, data)
    prompt = captured["messages"][1]["content"]

    # 骨架字段必须在：世界四段、角色骨架、规则骨架。
    for key in ('"core_premise"', '"background"', '"setting"', '"summary"'):
        assert key in prompt
    assert '"public_identity"' in prompt
    assert '"rule_01"' in prompt
    # 扩写字段一个都不该出现：模型看不到才不会对它们报问题。
    for key in ('"appearance"', '"personality"', '"era"', '"environment"',
                '"conditions"', '"common_knowledge_baseline"'):
        assert key not in prompt, key


@pytest.mark.asyncio
async def test_audit_parses_the_fix_plan_from_the_model_report():
    """审计返回的 `suggested_fix` 必须原样落到 issue 上，供前端展示。"""
    report = {
        "passed": False,
        "blocking_conflicts": [
            {
                "field_paths": ["world.core_premise"],
                "issue": "与 Kernel 的核心前提矛盾",
                "suggested_fix": "保留 Kernel 的身份设定，把世界前提里残留的旧身份同步掉。",
            }
        ],
        "warnings": [],
    }
    result, _ = await _run_audit(report, PHASE_EXPANSION)

    assert result.blocking_conflicts[0].suggested_fix == (
        "保留 Kernel 的身份设定，把世界前提里残留的旧身份同步掉。"
    )


@pytest.mark.asyncio
async def test_skeleton_audit_still_blocks_real_skeleton_conflicts():
    report = {
        "passed": False,
        "blocking_conflicts": [
            {
                "field_paths": ["world.core_premise"],
                "issue": "与 Kernel 的核心前提矛盾",
                "suggested_fix": None,
            }
        ],
        "warnings": [],
    }
    result, _ = await _run_audit(report, PHASE_SKELETON)

    assert result.passed is False
    assert len(result.blocking_conflicts) == 1


@pytest.mark.asyncio
async def test_expansion_audit_does_not_downgrade_anything():
    report = {
        "passed": False,
        "blocking_conflicts": [
            {"field_paths": ["characters[0].appearance"], "issue": "仍是空的", "suggested_fix": None}
        ],
        "warnings": [],
    }
    result, captured = await _run_audit(report, PHASE_EXPANSION)

    assert result.passed is False
    assert result.phase == PHASE_EXPANSION
    assert "本轮审计阶段：完整稿" in captured["messages"][0]["content"]
