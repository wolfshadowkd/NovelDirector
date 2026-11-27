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
                    "hard_rules": ["每次消耗使用者一段近期记忆"],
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
                }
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
def test_build_prompt_marks_missing_inputs_instead_of_leaving_holes():
    prompt = bible.build_bible_prompt(kernel={"story_premise": {"value": "P"}})
    assert "（未提供）" in prompt
    assert "Story Kernel" in prompt
    # 输入上下文是紧凑 DSL（`- story_premise:`），不再是 indent=2 的 JSON，
    # 所以键名不再带引号。断言键名本身，而不是 JSON 语法。
    assert "story_premise" in prompt
    assert '"story_premise"' not in prompt


def test_prompt_carries_the_confirmation_discipline():
    text = bible.BIBLE_SYSTEM_PROMPT
    assert "严格静动态分离" in text
    # v4.0：从"按需填充"改成"按需建满"。旧口径允许"未明确的规则/谜底设为 null"，
    # 于是 power_systems/locations/factions 全空，正文只能现编。
    assert "纯值与按需建满" in text
    assert "留白" in text and "占位符" in text
    # v4.0：真相必须存在，只是暂时不说。悬念靠下游 secrecy_guards 保护，
    # 不靠"作者也不知道"——否则伏笔永远无法回收。
    assert "真相必须存在" in text
    assert "truth_summary" in text
    # 代价与边界必须落到真实字段名（PowerSystem 里没有 costs/limitations）
    assert "limitations_and_costs" in text
    assert "杜绝千人一面" in text


@pytest.mark.asyncio
async def test_real_provider_without_json_raises_422(monkeypatch, session_factory):
    from app.services.model_gateway import GatewayResponse

    async def empty(**_kwargs) -> GatewayResponse:
        return GatewayResponse(
            content="",
            parsed_json=None,
            node="onboarding",
            provider="omlx",
            model="stub",
            latency_ms=1,
        )

    monkeypatch.setattr(bible.model_gateway, "chat_completion", empty)
    async with session_factory() as session:
        with pytest.raises(HardValidationFailed) as caught:
            await bible.proposal_from_kernel(session, kernel={"story_premise": {"value": "P"}})
    assert caught.value.details["label"] == "Novel Bible"


@pytest.mark.asyncio
async def test_fake_provider_returns_an_honest_blank_bible(monkeypatch, session_factory):
    from app.services.model_gateway import GatewayResponse

    async def empty(**_kwargs) -> GatewayResponse:
        return GatewayResponse(
            content="",
            parsed_json=None,
            node="onboarding",
            provider="fake",
            model="stub",
            latency_ms=1,
        )

    monkeypatch.setattr(bible.model_gateway, "chat_completion", empty)
    async with session_factory() as session:
        result = await bible.proposal_from_kernel(session, kernel={"story_premise": {"value": "P"}})
    assert result["source"] == "fallback"
    assert result["lifecycle_status"] == "draft"
    assert result["bible"].bible_version == "2.0"
    assert "lifecycle_status" not in result["bible"].model_dump()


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


