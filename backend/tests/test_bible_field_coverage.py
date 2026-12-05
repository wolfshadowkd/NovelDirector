"""「字段能不能到页面上」这条链路的回归测试。

背景（2026-12-03）：作者问「页面展示的信息是不是不全，`sentence_pattern` 在页面上
看不到」。查下来不是前端少写一行，而是三层都在丢字段：

1. `to_legacy_dict()` 投影时没带出去的字段，前端根本收不到（`environment` /
   `narrative_anchor` / `open_decisions.impact`）；
2. `_patches_from_legacy()` 只认 `background` / `name`，界面上能改的
   `world_type` / `era` / `civilization` 保存后静默丢失；规则挂在
   `world.world_rules` 下，而它只读顶层 `rules`，于是**规则永远写不回去**；
3. `from_legacy_document()` 整份重建时把 `PowerTier.requirements` 清空、
   把 `environment` 拍平成一句 `macro_environment`。

任何一层漏了，作者看到的都是「改了没用」。所以这里逐层钉住。
"""

from __future__ import annotations

import pytest

from app.schemas.bible_v3 import (
    BibleAggregate,
    BibleCharacter,
    BibleFaction,
    BibleItem,
    BibleLocation,
    BibleMystery,
    BiblePowerSystem,
    BibleRelationship,
    BibleRule,
    BibleWorld,
    CharacterBackground,
    CivilizationInfo,
    EnvironmentInfo,
    EraInfo,
    OpenDecision,
    PowerTierV3,
    SpatialStructure,
    StructureInfo,
    VoiceProfileV3,
)
from app.services import bible_store
from app.services.document_envelope import get_field_by_path, set_field_by_path


# ---------------------------------------------------------------------------
# 1. 投影：v3 正本字段要能到前端
# ---------------------------------------------------------------------------
def _full_aggregate() -> BibleAggregate:
    return BibleAggregate(
        worlds=[
            BibleWorld(
                world_id="world_01",
                name="末世·回溯之前",
                world_type="fictional",
                core_premise="时间循环驱动的末世",
                summary="一段总述",
                era=EraInfo(name="循环末世", description="末世爆发后的存续阶段"),
                environment=EnvironmentInfo(
                    description="资源匮乏、秩序崩塌",
                    key_features=["时间循环", "势力割据"],
                ),
                civilization=CivilizationInfo(
                    development_level="末世初期",
                    social_structure="势力分立",
                    institutions=["观测体系"],
                ),
                spatial_structure=SpatialStructure(
                    description="被势力划分的空间",
                    regions=["势力分布区"],
                ),
            )
        ],
        rules=[
            BibleRule(
                rule_id="rule_01",
                name="手表回溯规则",
                statement="按下按钮即可回到过去",
                limitations=["电量有限", "次数有限"],
                conditions=["电量充足"],
                effects=["时间线被覆盖"],
                exceptions=["观测体系内无效"],
                related_rule_ids=["rule_02"],
            )
        ],
        power_systems=[
            BiblePowerSystem(
                system_id="sys_01",
                name="手表回溯",
                core_mechanic="按下按钮回到过去",
                benefits_or_uses=["提前预判危险"],
                limitations_and_costs=["消耗电量"],
                power_source="手表电量",
                progression_description="回溯次数越多，记忆缝隙越深",
                tier_system=[
                    PowerTierV3(
                        tier_level=1,
                        tier_name="初级回溯",
                        requirements=["电量充足"],
                        capabilities=["回到过去某一时刻"],
                        cost_or_limits="消耗电量",
                    )
                ],
                hard_rules=["无法无限回溯"],
                related_rule_ids=["rule_01"],
            )
        ],
        characters=[
            BibleCharacter(
                character_id="char_protagonist",
                name="陈屿",
                role_tier="protagonist",
                narrative_anchor="core",
                voice_profile=VoiceProfileV3(
                    speech_style="克制",
                    sentence_pattern="短句为主",
                    vocabulary="日常口语",
                    emotional_expression="用动作代替抒情",
                    dialogue_habits=["先沉默再开口"],
                    catchphrase="再来一次",
                    voice_distinction="比苏晚少用比喻",
                ),
                background=CharacterBackground(
                    origin="废墟里长大", key_history=["好友替他挡下致命一击"]
                ),
            )
        ],
        relationships=[
            BibleRelationship(
                relationship_id="rel_01",
                party_a_id="char_protagonist",
                party_b_id="char_antagonist",
                relation_label="宿敌",
            )
        ],
        factions=[
            BibleFaction(
                faction_id="fac_01",
                name="观测体系",
                faction_type="组织",
                purpose="维持循环",
                narrative_value="最终对手",
                doctrine="只观测不干预",
                social_status="幕后统治",
                structure=StructureInfo(
                    description="单线汇报",
                    positions=["观测者"],
                    internal_conflicts=["是否干预"],
                ),
                base_location_id="loc_01",
            )
        ],
        locations=[
            BibleLocation(
                location_id="loc_01",
                name="观测塔",
                location_type="据点",
                strategic_value="俯瞰全域",
                stable_features=["无窗"],
                connected_location_ids=["loc_02"],
                related_rule_ids=["rule_01"],
            )
        ],
        items=[
            BibleItem(
                item_id="item_01",
                name="回溯手表",
                item_type="key_artifact",
                inherent_properties="按下按钮回溯",
                narrative_value="核心机制载体",
                origin="好友的遗物",
                usage_conditions=["电量充足"],
                related_rule_ids=["rule_01"],
            )
        ],
        mysteries=[
            BibleMystery(
                mystery_id="mys_01",
                title="末世的真相",
                question="末世究竟是什么？",
                reveal_stage="late",
                decision_deadline_chapter=40,
                reveal_plan=["表象", "机制", "代价"],
                must_hide_until_reveal=["设计者的身份"],
            )
        ],
        common_knowledge_baseline=["末世已经持续三年"],
        open_decisions=[
            OpenDecision(
                decision_id="dec_01",
                question="设计者是谁",
                reason="决定观测体系的本质",
                impact="卡住第一卷的结局",
                importance="high",
                related_entity_ids=["fac_01"],
            )
        ],
    )


def test_projection_carries_every_world_field():
    world = _full_aggregate().to_legacy_dict()["world"]

    assert world["world_id"] == "world_01"
    assert world["name"] == "末世·回溯之前"
    assert world["world_type"] == "fictional"
    assert world["core_premise"] == "时间循环驱动的末世"
    assert world["summary"] == "一段总述"
    assert world["era"] == {"name": "循环末世", "description": "末世爆发后的存续阶段"}
    # `environment` 必须整块出去：只拍平成一句 macro_environment，
    # `key_features` 就再也回不到界面上了。
    assert world["environment"] == {
        "description": "资源匮乏、秩序崩塌",
        "key_features": ["时间循环", "势力割据"],
    }
    assert world["civilization"]["institutions"] == ["观测体系"]
    assert world["spatial_structure"]["regions"] == ["势力分布区"]


def test_projection_carries_voice_profile_and_anchor():
    character = _full_aggregate().to_legacy_dict()["characters"][0]

    assert character["narrative_anchor"] == "core"
    voice = character["voice_profile"]
    assert voice["sentence_pattern"] == "短句为主"
    assert voice["vocabulary"] == "日常口语"
    assert voice["emotional_expression"] == "用动作代替抒情"
    assert voice["dialogue_habits"] == ["先沉默再开口"]
    assert voice["catchphrase"] == "再来一次"
    assert voice["voice_distinction"] == "比苏晚少用比喻"
    assert character["background"]["key_history"] == ["好友替他挡下致命一击"]


def test_projection_carries_open_decision_impact():
    unresolved = _full_aggregate().to_legacy_dict()["unresolved_items"][0]

    assert unresolved["decision_id"] == "dec_01"
    assert unresolved["impact"] == "卡住第一卷的结局"
    assert unresolved["related_entity_ids"] == ["fac_01"]


def test_projection_carries_every_tier_field():
    tier = _full_aggregate().to_legacy_dict()["power_systems"][0]["tier_system"][0]

    assert tier["tier_level"] == 1
    assert tier["requirements"] == ["电量充足"]
    assert tier["capabilities"] == ["回到过去某一时刻"]
    assert tier["cost_or_limits"] == "消耗电量"


# ---------------------------------------------------------------------------
# 2. 编辑写回：界面上改得动，也要存得下
# ---------------------------------------------------------------------------
def _world_patch(world: dict) -> dict:
    return bible_store._patches_from_legacy({"world": world})["worlds"][0]


def test_world_fields_beyond_background_are_written_back():
    """`world_type` / `era` / `civilization` / `spatial_structure` / `environment`
    早就在 `_LEGACY_FIELD_MAP` 里登记过，但 `_patches_from_legacy` 只挑
    `background` 和 `name`——结果是「界面上能改、刷新一次又复原」。"""
    patch = _world_patch(
        {
            "name": "末世",
            "world_type": "fictional",
            "core_premise": "时间循环",
            "era": {"name": "循环末世", "description": "存续阶段"},
            "environment": {"description": "秩序崩塌", "key_features": ["割据"]},
            "civilization": {"development_level": "末世初期"},
            "spatial_structure": {"regions": ["势力分布区"]},
            "background": "一段背景",
        }
    )

    assert patch["world_type"] == "fictional"
    assert patch["core_premise"] == "时间循环"
    assert patch["era"] == {"name": "循环末世", "description": "存续阶段"}
    assert patch["environment"] == {"description": "秩序崩塌", "key_features": ["割据"]}
    assert patch["civilization"] == {"development_level": "末世初期"}
    assert patch["spatial_structure"] == {"regions": ["势力分布区"]}


def test_core_premise_is_not_overwritten_by_background():
    """核心前提 / 背景 / 当前表象是三处独立的值，保存时不能互相顶替。"""
    patch = _world_patch(
        {
            "background": "一段很长很长的背景",
            "setting": "当前城邦的样子",
            "summary": "一句话推介",
            "core_premise": "单独写的前提",
        }
    )

    assert patch["core_premise"] == "单独写的前提"
    assert patch["background"] == "一段很长很长的背景"
    assert patch["setting"] == "当前城邦的样子"
    assert patch["summary"] == "一句话推介"


def test_summary_is_not_copied_from_background():
    """以前保存时会把 background 复制进 summary，四个字段就永远一模一样。"""
    patch = _world_patch({"background": "一段背景", "summary": "一句话推介"})

    assert patch["background"] == "一段背景"
    assert patch["summary"] == "一句话推介"
    assert patch["summary"] != patch["background"]


def test_core_premise_falls_back_to_background_for_legacy_docs():
    patch = _world_patch({"background": "老文档只有一段背景"})

    assert patch["core_premise"] == "老文档只有一段背景"


def test_rules_nested_under_world_are_written_back():
    """规则挂在 `world.world_rules` 下。只读顶层 `rules` 的话，
    `_patches_from_legacy` 对规则永远产出 0 条补丁——改规则等于没改。"""
    patches = bible_store._patches_from_legacy(
        {
            "world": {
                "world_rules": [
                    {
                        "rule_id": "rule_01",
                        "name": "回溯规则",
                        "description": "按下按钮回到过去",
                        "absolute_limits": "电量有限；次数有限",
                        "conditions": ["电量充足"],
                        "effects": ["时间线被覆盖"],
                        "exceptions": ["观测体系内无效"],
                        "related_rule_ids": ["rule_02"],
                    }
                ]
            }
        }
    )["rules"]

    assert len(patches) == 1
    patch = patches[0]
    assert patch["statement"] == "按下按钮回到过去"
    assert patch["conditions"] == ["电量充足"]
    assert patch["effects"] == ["时间线被覆盖"]
    assert patch["exceptions"] == ["观测体系内无效"]
    assert patch["related_rule_ids"] == ["rule_02"]


def test_absolute_limits_splits_back_into_multiple_limitations():
    """`absolute_limits` 是「；」拼起来的一句，拆不回多条就会越改越短。"""
    patch = bible_store._patches_from_legacy(
        {"rules": [{"rule_id": "rule_01", "name": "回溯", "absolute_limits": "电量有限；次数有限"}]}
    )["rules"][0]

    assert patch["limitations"] == ["电量有限", "次数有限"]


# ---------------------------------------------------------------------------
# 3. 嵌套路径：子结构还是 null 时也要能写进去
# ---------------------------------------------------------------------------
def test_set_field_by_path_materializes_null_parent():
    """`voice_profile` 在骨架期是 null。不补空对象的话，作者点开
    「句式习惯」编辑会直接判「无法定位路径」，界面上就是点了没反应。"""
    data = {"characters": [{"character_id": "char_01", "voice_profile": None}]}

    updated, ok = set_field_by_path(
        data, "characters.char_01.voice_profile.sentence_pattern", "短句为主"
    )

    assert ok is True
    assert get_field_by_path(updated, "characters.char_01.voice_profile.sentence_pattern") == "短句为主"


def test_set_field_by_path_materializes_missing_parent():
    data = {"characters": [{"character_id": "char_01"}]}

    updated, ok = set_field_by_path(data, "characters.char_01.background.origin", "废墟里长大")

    assert ok is True
    assert updated["characters"][0]["background"] == {"origin": "废墟里长大"}


def test_set_field_by_path_still_rejects_unreachable_paths():
    """补 null 不等于无限容错：列表下标越界仍然要判失败。"""
    data = {"characters": [{"character_id": "char_01"}]}

    _, ok = set_field_by_path(data, "characters[5].appearance", "x")

    assert ok is False


# ---------------------------------------------------------------------------
# 4. 整份重建：别把刚露出来的字段又压回去
# ---------------------------------------------------------------------------
def test_rebuild_keeps_environment_key_features():
    doc = _full_aggregate().to_legacy_dict()

    groups = bible_store.from_legacy_document(doc)
    world = groups["worlds"][0]

    assert world.environment.description == "资源匮乏、秩序崩塌"
    assert world.environment.key_features == ["时间循环", "势力割据"]


def test_rebuild_keeps_tier_requirements_and_capabilities():
    doc = _full_aggregate().to_legacy_dict()

    tier = bible_store.from_legacy_document(doc)["power_systems"][0].tier_system[0]

    assert tier.requirements == ["电量充足"]
    assert tier.capabilities == ["回到过去某一时刻"]


def test_rebuild_keeps_rule_limitations_as_a_list():
    doc = _full_aggregate().to_legacy_dict()

    rule = bible_store.from_legacy_document(doc)["rules"][0]

    assert rule.limitations == ["电量有限", "次数有限"]


def test_rebuild_keeps_open_decision_identity():
    doc = _full_aggregate().to_legacy_dict()

    decision = bible_store.from_legacy_document(doc)["_open_decisions"][0]

    assert decision["decision_id"] == "dec_01"
    assert decision["impact"] == "卡住第一卷的结局"
    assert decision["related_entity_ids"] == ["fac_01"]


@pytest.mark.parametrize("module", ["characters", "factions", "locations", "items", "mysteries"])
def test_rebuild_keeps_every_module_round_trippable(module: str):
    """整份重建之后，每个模块都得还能再投影一次（模型校验不炸）。"""
    doc = _full_aggregate().to_legacy_dict()

    entities = bible_store.from_legacy_document(doc)[module]

    assert entities, f"{module} 重建后为空"
    for entity in entities:
        assert entity.model_dump(mode="json")
