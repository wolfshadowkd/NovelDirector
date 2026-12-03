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
from app.schemas.document_envelope import AuditIssue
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


def test_skeleton_only_does_not_leak_world_summary_through_background():
    """`background` 是 `summary or core_premise` 的镜像，投影必须重算成核心前提。"""
    bible = _skeleton_aggregate()
    bible.worlds[0].summary = "扩写期才有的世界总述"
    data = bible.to_legacy_dict()
    assert data["world"]["background"] == "扩写期才有的世界总述"

    pruned = skeleton_only(data)

    assert pruned["world"]["background"] == "黑雾之后只剩城邦"
    assert pruned["world"]["setting"] == "黑雾之后只剩城邦"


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
    assert change_scope(before, after) == {PHASE_SKELETON, PHASE_EXPANSION}


# ---------------------------------------------------------------------------
# 审计：阶段声明 + 硬性降级
# ---------------------------------------------------------------------------
def test_system_prompt_declares_the_phase():
    skeleton = bible_audit.build_bible_audit_system(PHASE_SKELETON)
    expansion = bible_audit.build_bible_audit_system(PHASE_EXPANSION)

    assert "本轮审计阶段：骨架" in skeleton
    assert "本来就该是空的" in skeleton
    assert "本轮审计阶段：完整稿" in expansion
    assert skeleton.startswith(bible_audit.BIBLE_AUDIT_SYSTEM)
    assert expansion.startswith(bible_audit.BIBLE_AUDIT_SYSTEM)


def test_user_prompt_labels_the_phase_near_the_document():
    prompt = bible_audit.build_bible_audit_user_prompt(
        raw_idea="末世", kernel={}, bible={}, phase=PHASE_SKELETON
    )
    assert "本轮阶段：骨架" in prompt


def _issue(*paths: str) -> AuditIssue:
    return AuditIssue(field_paths=list(paths), issue="占位", suggested_value=None)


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


async def _run_audit(report: dict, phase: str):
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
            "data": {"characters": []},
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
        patch.object(doc_service.model_gateway, "chat_completion", fake_completion),
    ):
        result = await doc_service.audit_document(AsyncMock(), "proj_x", "bible")
    return result, captured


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
                "suggested_value": None,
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
async def test_skeleton_audit_still_blocks_real_skeleton_conflicts():
    report = {
        "passed": False,
        "blocking_conflicts": [
            {
                "field_paths": ["world.core_premise"],
                "issue": "与 Kernel 的核心前提矛盾",
                "suggested_value": None,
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
            {"field_paths": ["characters[0].appearance"], "issue": "仍是空的", "suggested_value": None}
        ],
        "warnings": [],
    }
    result, captured = await _run_audit(report, PHASE_EXPANSION)

    assert result.passed is False
    assert result.phase == PHASE_EXPANSION
    assert "本轮审计阶段：完整稿" in captured["messages"][0]["content"]
