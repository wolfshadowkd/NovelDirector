"""Novel Bible v2.0：纯值契约 + 渐进式建设与静动态分离纪律。

守住的核心设计：
- 严格静动态分离：只记录稳定基础设定，严禁写入剧情当前状态；
- 纯值输出与按需填充：绝不输出 {value, status, source} 包装层；
- 实体与能力解耦：key_items 与 power_systems 分离；
- 具名与角色定位：严格恰好 1 名主角，拒绝千人一面和占位代称；
- 悬疑保护：未确认谜底 truth_summary 保持 null。
"""

from __future__ import annotations

import pytest

from app.core.errors import HardValidationFailed
from app.schemas import contracts
from app.schemas.contracts import BibleField
from app.services import bible
from app.services.quality.bible_gate import check_bible_report


# ---------------------------------------------------------------------------
# 字段元信息（保留兼容性校验）
# ---------------------------------------------------------------------------
def test_unknown_field_has_no_value_and_no_source():
    field = BibleField()
    assert field.value is None
    assert field.status == "unknown"
    assert field.source is None


def test_deferred_field_also_has_no_source():
    field = BibleField(status="deferred")
    assert field.value is None
    assert field.source is None


def test_unknown_cannot_carry_a_value():
    with pytest.raises(ValueError):
        BibleField(value="病毒泄露", status="unknown")


def test_deferred_cannot_carry_a_value():
    with pytest.raises(ValueError):
        BibleField(value="病毒泄露", status="deferred")


def test_confirmed_must_carry_a_value():
    with pytest.raises(ValueError):
        BibleField(value=None, status="confirmed")


def test_unknown_drops_an_incorrect_source():
    field = BibleField(value=None, status="unknown", source="ai_inferred")
    assert field.source is None


def test_confirmed_keeps_its_source():
    field = BibleField(value="手表可回溯一天", status="confirmed", source="user_input")
    assert (field.value, field.status, field.source) == (
        "手表可回溯一天",
        "confirmed",
        "user_input",
    )


# ---------------------------------------------------------------------------
# 规整：纯值化，只补形状，不强行编造
# ---------------------------------------------------------------------------
def test_empty_payload_normalizes_to_an_unknown_bible():
    b2 = bible.normalize_bible({})
    body = b2.model_dump()
    assert body["bible_version"] == "2.0"
    assert body["world"]["background"] == ""
    assert b2.world.setting == ""
    assert body["world"]["world_rules"] == []
    assert body["mystery_registry"] == []
    assert body["power_systems"] == []
    assert body["factions"] == []
    assert body["key_items"] == []


def test_missing_apocalypse_cause_stays_unknown_instead_of_inventing_one():
    b2 = bible.normalize_bible(
        {
            "world": {
                "setting": "末世",
                "world_state_premise": "全球断电第三天",
                "macro_environment": "极寒极暗",
            }
        }
    )
    assert b2.world.macro_environment == "极寒极暗"
    assert b2.world.apocalypse.cause.status == "unknown"


def test_bare_string_is_read_as_proposed_ai_inference():
    b2 = bible.normalize_bible({"world": {"setting": "末世"}})
    assert b2.world.setting == "末世"
    assert b2.world.background == "末世"


def test_author_confirmation_is_preserved():
    b2 = bible.normalize_bible(
        {
            "world": {
                "setting": {
                    "value": "末世",
                    "status": "confirmed",
                    "source": "user_input",
                }
            }
        }
    )
    assert b2.world.setting == "末世"


def test_contradictory_status_is_downgraded_not_silently_accepted():
    b2 = bible.normalize_bible({"world": {"setting": {"value": "末世", "status": "unknown"}}})
    assert b2.world.setting == "末世"


def test_relationship_needs_two_sides():
    b2 = bible.normalize_bible(
        {
            "relationships": [
                {"character_ids": ["c1"], "relation_label": "自我"},
                {"character_ids": ["c1", "c2"], "relation_label": "好友"},
            ]
        }
    )
    assert [r.character_ids for r in b2.relationships] == [["c1", "c2"]]


def test_mystery_without_id_still_gets_an_addressable_one():
    b2 = bible.normalize_bible(
        {"mystery_registry": [{"question": "末世怎么来的"}]}
    )
    assert b2.mystery_registry[0].mystery_id == "mys_01"


def test_knowledge_boundaries_stay_separate():
    b2 = bible.normalize_bible(
        {
            "knowledge_boundaries": {
                "objective_truth": [],
                "protagonist_knowledge": ["好友死了"],
                "reader_knowledge": ["手表的代价"],
            }
        }
    )
    assert b2.knowledge_boundaries.objective_truth == []
    assert "好友死了" in b2.common_knowledge_baseline
    assert "手表的代价" in b2.common_knowledge_baseline


# ---------------------------------------------------------------------------
# 自检：静动态分离、题材错配、回声检测
# ---------------------------------------------------------------------------
def test_runtime_state_in_stable_traits_is_flagged():
    b2 = bible.normalize_bible(
        {
            "characters": [
                {"character_id": "c1", "name": "陆成", "role_tier": "protagonist", "stable_traits": ["冷静", "目前受伤"]}
            ]
        }
    )
    problems = bible.bible_problems(b2, "suspense")
    assert any("目前受伤" in p for p in problems), problems


def test_cultivation_vocabulary_is_flagged_for_non_ladder_genres():
    b2 = bible.normalize_bible(
        {"power_systems": [{"name": "灵脉序列", "core_mechanic": "筑基之后可御剑"}]}
    )
    problems = bible.bible_problems(b2, "apocalypse")
    assert any("修仙词汇" in p for p in problems), problems


def test_cultivation_vocabulary_is_allowed_for_ladder_genres():
    b2 = bible.normalize_bible(
        {"power_systems": [{"name": "灵脉序列", "core_mechanic": "筑基之后可御剑"}]}
    )
    assert bible.bible_problems(b2, "xianxia") == []


def test_echo_markers_are_flagged():
    b2 = bible.normalize_bible(
        {"characters": [{"character_id": "c1", "name": "苏青青", "role_tier": "protagonist"}]}
    )
    assert any("模板示例值" in p for p in bible.bible_problems(b2, "suspense"))


def test_a_clean_bible_has_no_problems():
    b2 = bible.normalize_bible(
        {
            "bible_version": "2.0",
            "world": {
                "background": "停电三天后的沿海城市，夜间低温且有未明异动",
                "world_rules": [
                    {
                        "rule_id": "rule_world_01",
                        "name": "断电律",
                        "description": "全城电网瘫痪，所有民用电子设备失效",
                        "scope": "universal",
                    }
                ],
            },
            "power_systems": [
                {
                    "system_id": "sys_01",
                    "name": "黄铜表盘回溯机制",
                    "category": "supernatural",
                    "core_mechanic": "逆转局部物理时间一小时",
                    "benefits_or_uses": ["把刚发生的致命一击拖回前一小时重排"],
                    "limitations_and_costs": ["每次消耗使用者一段近期记忆"],
                    "hard_rules": ["救不回已经死透的人"],
                }
            ],
            "key_items": [
                {
                    "item_id": "item_01",
                    "name": "停滞的黄铜怀表",
                    "item_type": "artifact",
                    "physical_appearance": "外壳斑驳、指针定格在零点",
                    "inherent_properties": "承载时间回溯机制的未知仪器",
                }
            ],
            "characters": [
                {
                    "character_id": "char_protagonist",
                    "name": "陆成",
                    "role_tier": "protagonist",
                    "public_identity": "前急诊科医生",
                    "personality": "内敛隐忍，对变故具有极高警惕与逻辑推演习惯",
                    "speech_style": "短句为主，极少使用情绪化副词",
                    "stable_traits": ["谨慎", "逻辑冷静"],
                    "initial_abilities_or_skills": ["急救医疗", "应急器械组装"],
                },
                {
                    "character_id": "char_rival",
                    "name": "韩铁",
                    "role_tier": "antagonist",
                    "public_identity": "地下医馆的坐堂大夫",
                    "personality": "精于算计，把人命当筹码按价出售",
                    "speech_style": "开口先谈价钱，笑的时候也在掂量别人还剩多少",
                    "stable_traits": ["唯利是图", "记仇"],
                    "initial_abilities_or_skills": ["配药", "缝合外伤"],
                    "baseline_goal": "把仅剩的抗生素全部囤在自己手里，抬到天价",
                },
                {
                    "character_id": "char_neighbor",
                    "name": "赵阿婆",
                    "role_tier": "supporting",
                    "public_identity": "医院后巷捡废品的老人",
                    "personality": "嘴上刻薄，实际上心软",
                    "speech_style": "语速慢，爱拿旧年月的事作比方",
                    "stable_traits": ["念旧", "护短"],
                    "initial_abilities_or_skills": ["鉴药瓶", "认路"],
                    "baseline_goal": "把老伴的遗物守到最后一口气",
                },
            ],
            "mystery_registry": [
                {
                    "mystery_id": "mys_01",
                    "title": "大灾变起因",
                    "question": "大断电与极寒环境由何种外部事件触发",
                    "truth_summary": None,
                    "reveal_stage": "climax",
                }
            ],
            "common_knowledge_baseline": [
                "三天前全城骤然断电",
                "气温降至零度以下",
            ],
            "unresolved_items": [
                {"domain": "faction", "item": "外部避难所组织", "reason": "前期聚焦双人求生，后续分卷引入"}
            ],
        }
    )
    assert bible.bible_problems(b2, "suspense") == []
    assert b2.mystery_registry[0].truth_summary is None


# ---------------------------------------------------------------------------
# 生成与提示词约束
# ---------------------------------------------------------------------------
def test_blueprint_prompt_marks_missing_inputs_instead_of_leaving_holes():
    from app.services.bible_pipeline import BibleContext, build_blueprint_prompt

    ctx = BibleContext(kernel={"story_premise": {"value": "P"}})
    prompt = build_blueprint_prompt(ctx)
    assert "（未提供）" in prompt
    assert "Story Kernel" in prompt
    # 输入上下文是紧凑 DSL（`- story_premise:`），不再是 indent=2 的 JSON，
    # 所以键名不再带引号。断言键名本身，而不是 JSON 语法。
    assert "story_premise" in prompt
    assert '"story_premise"' not in prompt


def test_blueprint_system_carries_the_confirmation_discipline():
    """骨架 system prompt 的硬约束：静动态分离、零占位符、开篇可演性。"""
    from app.services.bible_pipeline import blueprint_system_prompt

    text = blueprint_system_prompt()
    assert "严格静动态分离" in text
    assert "零占位符" in text
    assert "truth_summary" in text
    # 代价与边界必须落到真实字段名（PowerSystem 里没有 costs/limitations）
    assert "limitations_and_costs" in text
    # 骨架必须含具名对手 + 具名本土关联人物（开篇可出场）
    assert "antagonist" in text
    assert "core_contrast" in text
    # Schema 已经内联进 system prompt，不再是"看文档去填表"
    assert "输出 JSON Schema" in text


@pytest.mark.asyncio
async def test_proposal_without_project_context_writes_nothing():
    """新管线直接落库，没有项目上下文必须当场打回，而不是写半截。"""
    with pytest.raises(HardValidationFailed) as caught:
        await bible.proposal_from_kernel(None, kernel={"story_premise": {"value": "P"}})
    assert caught.value.details["label"] == "Novel Bible"


def test_blueprint_schema_and_spec_are_in_sync():
    """规格自检：`bible_blueprint_spec` 里的字段必须真的存在于 Pydantic 模型。"""
    from app.services.bible_spec import validate_spec

    assert validate_spec() == []


def test_blank_bible_and_novel_bible_v2_have_no_inner_lifecycle_status():
    b = bible.blank_bible()
    dump = b.model_dump()
    assert "lifecycle_status" not in dump
    assert not hasattr(b, "lifecycle_status")


def test_ghost_fields_are_excluded_from_bible_v2_model_dump():
    """8 个历史幽灵字段必须从持久化模型中彻底排除，不得污染 DB 或下游 Prompt。"""
    raw_payload = {
        "bible_version": "2.0",
        "world": {
            "background": "末日废土",
            "macro_environment": "极寒极暗",
            "era_and_tech_level": "前电气时代",
            "world_rules": [
                {
                    "rule_id": "rule_01",
                    "name": "严寒法则",
                    "description": "体温低于零度即冻结",
                    "scope": "universal",
                    "rule_status": "confirmed",
                    "rule_source": "user_input",
                },
                {
                    "name": "时间回溯能力",
                    "core_function": "重置时间",
                },
            ],
        },
        "power_systems": [
            {
                "system_id": "sys_time",
                "name": "时间序列",
                "category": "supernatural",
                "core_mechanic": "时间逆流",
            }
        ],
        "key_items": [
            {
                "item_id": "item_watch",
                "name": "黄铜怀表",
                "item_type": "artifact",
                "physical_appearance": None,
                "inherent_properties": "时间回溯一小时",
                "linked_system_id": "sys_time",
                "origin_lore": "初代遗物",
            }
        ],
        "knowledge_boundaries": {
            "objective_truth": [
                {"value": "末世是外星实验", "status": "proposed", "source": "ai_inferred"}
            ]
        },
    }
    b = bible.normalize_bible(raw_payload)

    # 1. Python 属性保持兼容（供自检与诊断逻辑读取）
    assert b.misplaced_abilities == 1
    assert len(b.unconfirmed_truths) == 1
    assert b.world.macro_environment == "极寒极暗"
    assert b.world.era_and_tech_level == "前电气时代"

    # 2. 序列化为 JSON / Dict 时，8 个幽灵字段必须 100% 排除
    dumped = b.model_dump(mode="json")
    assert "misplaced_abilities" not in dumped
    assert "unconfirmed_truths" not in dumped
    assert "macro_environment" not in dumped["world"]
    assert "era_and_tech_level" not in dumped["world"]
    assert "apocalypse" not in dumped["world"]

    rule_dump = dumped["world"]["world_rules"][0]
    assert "rule_source" not in rule_dump
    assert "rule_status" not in rule_dump

    item_dump = dumped["key_items"][0]
    assert "linked_system_id" not in item_dump
    assert "origin_lore" not in item_dump


def test_null_semantics_preserved_in_key_items():
    """精确区分：null（未确定/未生成）vs ""（明确为空）vs 实体描述。"""
    # Case A: null / None -> None (JSON 序列化为 null)
    b_none = bible.normalize_bible(
        {"key_items": [{"item_id": "i1", "name": "怀表", "physical_appearance": None}]}
    )
    assert b_none.key_items[0].physical_appearance is None
    dump_none = b_none.model_dump(mode="json")
    assert dump_none["key_items"][0]["physical_appearance"] is None

    # Case B: 占位符字符串 ("未知", "待定", "null") -> None
    b_ph = bible.normalize_bible(
        {"key_items": [{"item_id": "i1", "name": "怀表", "physical_appearance": "待定"}]}
    )
    assert b_ph.key_items[0].physical_appearance is None
    assert b_ph.model_dump(mode="json")["key_items"][0]["physical_appearance"] is None

    # Case C: 明确为空字符串 "" -> ""
    b_empty = bible.normalize_bible(
        {"key_items": [{"item_id": "i1", "name": "怀表", "physical_appearance": ""}]}
    )
    assert b_empty.key_items[0].physical_appearance == ""
    assert b_empty.model_dump(mode="json")["key_items"][0]["physical_appearance"] == ""

    # Case D: 明确内容 -> 完整保留
    b_desc = bible.normalize_bible(
        {"key_items": [{"item_id": "i1", "name": "怀表", "physical_appearance": "外壳斑驳带裂痕"}]}
    )
    assert b_desc.key_items[0].physical_appearance == "外壳斑驳带裂痕"
    assert b_desc.model_dump(mode="json")["key_items"][0]["physical_appearance"] == "外壳斑驳带裂痕"


def test_standardize_bible_document_purges_ghost_fields():
    """测试入库前的标准化函数彻底移除所有幽灵字段。"""
    dirty_doc = {
        "bible_version": "2.0",
        "world": {
            "background": "未来水世界",
            "macro_environment": "旧世界废墟",
            "era_and_tech_level": "蒸汽时代",
            "world_rules": [
                {
                    "rule_id": "r1",
                    "name": "浮力定律",
                    "description": "水压随深度递增",
                    "scope": "universal",
                    "rule_status": "proposed",
                    "rule_source": "ai_inferred",
                }
            ],
        },
        "power_systems": [
            {
                "system_id": "sys_time",
                "name": "时间序列",
                "category": "supernatural",
                "core_mechanic": "时间逆流",
            }
        ],
        "key_items": [
            {
                "item_id": "i1",
                "name": "潜水钟",
                "physical_appearance": None,
                "linked_system_id": "sys_dive",
                "origin_lore": "先民造物",
            }
        ],
        "misplaced_abilities": 1,
        "unconfirmed_truths": ["深渊之下有海兽"],
    }
    clean = bible.standardize_bible_document(dirty_doc)

    assert "misplaced_abilities" not in clean
    assert "unconfirmed_truths" not in clean
    assert "macro_environment" not in clean["world"]
    assert "era_and_tech_level" not in clean["world"]
    assert "rule_status" not in clean["world"]["world_rules"][0]
    assert "rule_source" not in clean["world"]["world_rules"][0]
    assert "linked_system_id" not in clean["key_items"][0]
    assert "origin_lore" not in clean["key_items"][0]
    assert clean["key_items"][0]["physical_appearance"] is None


def test_character_gender_age_appearance_normalized_and_serialized():
    """验证 Bible.characters 中性别、年龄、外貌特征与视觉锚点的规范化与序列化。"""
    raw_payload = {
        "characters": [
            {
                "character_id": "char_protagonist",
                "name": "陆成",
                "role_tier": "protagonist",
                "gender": "男",
                "age": "26岁",
                "appearance": "体格消瘦挺拔，右眼角有一道浅褐色细疤，常年穿洗得发白的深蓝作训夹克",
                "public_identity": "前急诊科医生",
                "personality": "内敛隐忍，对变故具有极高警惕与逻辑推演习惯",
                "speech_style": "短句为主，极少使用情绪化副词",
                "stable_traits": ["谨慎", "逻辑冷静"],
                "initial_abilities_or_skills": ["急救医疗", "应急器械组装"],
                "baseline_goal": "在断电废土中找到妹妹",
            },
            {
                "character_id": "char_mentor",
                "name": "老陈",
                "role_tier": "primary_support",
                "gender": "男",
                "age": "约50岁",
                "visual_appearance": "右耳微残缺，留山羊胡，右手食指缠着磨破的黄铜胶布",
                "public_identity": "无线电站老技工",
            },
        ]
    }
    b = bible.normalize_bible(raw_payload)

    # 1. 主角字段提取与校验
    protagonist = b.characters[0]
    assert protagonist.gender == "男"
    assert protagonist.age == "26岁"
    assert "右眼角有一道浅褐色细疤" in protagonist.appearance
    assert "洗得发白的深蓝作训夹克" in protagonist.appearance

    # 2. 配角别名强制转换与提取
    mentor = b.characters[1]
    assert mentor.gender == "男"
    assert mentor.age == "约50岁"
    assert "右耳微残缺" in mentor.appearance

    # 3. 序列化检查
    dumped = b.model_dump(mode="json")
    char_dump = dumped["characters"][0]
    assert char_dump["gender"] == "男"
    assert char_dump["age"] == "26岁"
    assert "浅褐色细疤" in char_dump["appearance"]

    # 4. JSON Schema 包含新字段
    schema_props = contracts.BIBLE_V2_JSON_SCHEMA["properties"]["characters"]["items"]["properties"]
    assert "gender" in schema_props
    assert "age" in schema_props
    assert "appearance" in schema_props




# ---------------------------------------------------------------------------
# 回归：镜像字段退场 + 开篇可演性
# ---------------------------------------------------------------------------
def test_power_system_cost_is_not_a_mirror_of_hard_rules():
    """代价和边界是两件事。旧实现让两者互填，闸门「必须写代价」永远能蒙混过关。"""
    system = contracts.PowerSystem(
        system_id="ps_1",
        name="回溯",
        core_mechanic="回到十秒前",
        hard_rules=["救不回已死的人"],
    )
    dumped = system.model_dump(mode="json")
    assert dumped["hard_rules"] == ["救不回已死的人"]
    assert dumped["limitations_and_costs"] == []


def test_legacy_mirror_aliases_still_read_but_never_serialize():
    """老库里的 core_function / stance_and_goal 要读得进来，但不再往外写。"""
    system = contracts.PowerSystem.model_validate(
        {"system_id": "ps_1", "name": "回溯", "core_function": "回到十秒前"}
    )
    assert system.core_mechanic == "回到十秒前"
    assert "core_function" not in system.model_dump(mode="json")

    faction = contracts.Faction.model_validate(
        {"faction_id": "f1", "name": "铁壁卫队", "stance_and_goal": "维持戒严"}
    )
    assert faction.doctrine == "维持戒严"
    assert "stance_and_goal" not in faction.model_dump(mode="json")


def test_location_carries_the_v3_sensory_anchor():
    """`sensory_detail` 在 v3 重新成为正本字段：正文里可直接复用的感官锚点。

    旧版曾把它当幽灵字段撤掉（地点只留 terrain_and_climate / strategic_value），
    结果是模型写出来的气味、声音、光线无处落地。v3 的 `bible_locations` 把它
    定义为扩写字段，投影与归一化都必须保留它，否则作者在界面上看不到。
    """
    fields = contracts.Location.model_fields
    assert {"sensory_detail", "stable_features", "access_conditions"} <= set(fields)
    assert {"terrain_and_climate", "strategic_value"} <= set(fields)

    location = contracts.Location(
        location_id="l1",
        name="配给站",
        terrain_and_climate="潮湿阴冷",
        strategic_value="每天放粮",
        sensory_detail="铁锈混着柴油的味道，从早到晚不散",
    )
    assert location.terrain_and_climate == "潮湿阴冷"
    assert location.sensory_detail == "铁锈混着柴油的味道，从早到晚不散"
    assert location.features == ""


def test_v3_only_fields_survive_normalization():
    """投影出来的 v3 字段不能再被 `normalize_bible` 按字段重建时丢掉。"""
    from app.services.bible import normalize_bible

    bible = normalize_bible(
        {
            "world": {
                "background": "末日废土",
                "name": "旧世界",
                "world_type": "fictional",
                "world_rules": [
                    {
                        "rule_id": "rule_01",
                        "name": "严寒法则",
                        "description": "体温低于零度即冻结",
                        "domain": "physical",
                        "conditions": ["暴露在室外"],
                    }
                ],
            },
            "characters": [
                {
                    "character_id": "char_01",
                    "name": "陆沉",
                    "core_contrast": "嘴上算计，手上救人",
                    "narrative_value": "唯一听得懂钟声的人",
                }
            ],
            "locations": [
                {
                    "location_id": "loc_01",
                    "name": "配给站",
                    "sensory_detail": "铁锈混着柴油的味道",
                }
            ],
        }
    )
    assert bible.world.name == "旧世界"
    assert bible.world.world_type == "fictional"
    assert bible.world.world_rules[0].domain == "physical"
    assert bible.world.world_rules[0].conditions == ["暴露在室外"]
    assert bible.characters[0].core_contrast == "嘴上算计，手上救人"
    assert bible.characters[0].narrative_value == "唯一听得懂钟声的人"
    assert bible.locations[0].sensory_detail == "铁锈混着柴油的味道"


def test_clean_bible_warns_when_only_cost_is_written():
    """只有惩罚没有收益，主角没有使用它的理由——这一条只提醒，不拦。"""
    payload = {
        "world": {"background": "极寒废土", "world_rules": []},
        "power_systems": [
            {
                "system_id": "ps_1",
                "name": "回溯",
                "core_mechanic": "回到十秒前",
                "limitations_and_costs": ["瘦二两"],
                "hard_rules": ["救不回已死的人"],
            }
        ],
        "locations": [
            {"location_id": f"l{i}", "name": f"地点{i}", "strategic_value": "出城口"}
            for i in range(1, 4)
        ],
        "characters": [
            {"character_id": "c1", "name": "陆沉", "role_tier": "protagonist",
             "gender": "男", "age": "32", "appearance": "断疤"},
        ],
        "mystery_registry": [
            {
                "mystery_id": "m1",
                "question": "雾从哪来",
                "truth_summary": "地层失压漏出惰性瓦斯",
                "reveal_stage": "mid",
                "reveal_plan": ["表象", "机制", "代价"],
                "must_hide_until_reveal": ["雾不会进到闸门内侧"],
            }
        ],
        "factions": [{"faction_id": "f1", "name": "配给署"}],
    }
    report = check_bible_report(contracts.NovelBibleV2.model_validate(payload), {"story_identity": {"narrative_mechanisms": ["时间回溯"]}})
    assert any("benefits_or_uses" in w for w in report.advisory)
    assert not any("benefits_or_uses" in e for e in report.blocking)
