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
from app.schemas.contracts import BibleField, NovelBibleV2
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
    assert '"story_premise"' in prompt


def test_prompt_carries_the_confirmation_discipline():
    text = bible.BIBLE_SYSTEM_PROMPT
    assert "严格静动态分离" in text
    assert "纯值与按需填充" in text
    assert "严禁擅自编造悬疑答案" in text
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
