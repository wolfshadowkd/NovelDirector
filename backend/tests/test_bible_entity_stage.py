"""Bible 实体生命周期（stage）与压力续航（aftermath_hook）的回归。

这一组钉住三件容易静默失效的事：

1. **stage 分层**：`inactive` 的后备实体（用户创意里声明的后期人物/势力）只
   登记名字就够，不该被完整性闸门追着要档案；`active` 仍按档位要求完整档案。
2. **Genesis 不剧透**：inactive 人物不能被模型写进 t=0 的 character_states。
3. **压力不断档**：对手被打倒 / 甩掉后，压力层要能从它登记的 `aftermath_hook`
   里挑出一条接手——而不是凭空刷一个新反派。

这三条坏掉时页面都还能打开，只是正文里会出现「没出现过的人」和「打地鼠式
续杯的敌人」，所以必须有回归。
"""

from __future__ import annotations

import pytest

from app.schemas.pressure import Antagonist, PressureCanon
from app.services import bible_pipeline as pipeline
from app.services import story_pressure
from app.services.quality.bible_gate import (
    check_bible_blueprint_report,
    check_bible_report,
)


def _payload(**overrides):
    payload = {
        "worlds": [
            {
                "world_id": "world_01",
                "name": "雾港",
                "world_type": "fictional",
                "core_premise": "黑雾每夜吞掉一条街",
                "background": "十年前港口事故后黑雾上岸",
                "setting": "只剩钟楼一带还亮着灯",
                "summary": "一座靠钟声活着的城",
            }
        ],
        "characters": [
            {
                "character_id": "char_mc",
                "name": "林澈",
                "role_tier": "protagonist",
                "gender": "男",
                "age": "27",
                "public_identity": "钟楼守夜人",
                "core_contrast": "沉默寡言却爱管闲事",
                "baseline_goal": "查清父亲失踪",
                "narrative_value": "唯一听得懂钟声的人",
            },
            {
                "character_id": "char_butler",
                "name": "老周",
                "role_tier": "antagonist",
                "gender": "男",
                "age": "45",
                "public_identity": "钟楼看守",
                "core_contrast": "嘴上认命，背地里算计",
                "baseline_goal": "把钟楼卖掉换钱",
                "narrative_value": "直接卡住主角的权限",
            },
        ],
        "locations": [
            {
                "location_id": "loc_tower",
                "name": "钟楼",
                "location_type": "据点",
                "strategic_value": "全城唯一还有电的地方",
                "connected_location_ids": ["loc_pier"],
            },
            {
                "location_id": "loc_pier",
                "name": "沉船坞",
                "location_type": "港口",
                "strategic_value": "备用电源所在",
                "connected_location_ids": ["loc_tower"],
            },
        ],
        "factions": [
            {
                "faction_id": "fac_tide",
                "name": "潮汐议会",
                "faction_type": "教会",
                "purpose": "按配额收割黑雾",
                "narrative_value": "钟声停三天就会派人下来查账",
                "stage": "inactive",
            }
        ],
    }
    payload.update(overrides)
    return payload


# ---------------------------------------------------------------------------
# 1. 骨架自检按 stage 分层
# ---------------------------------------------------------------------------
def test_opening_pack_accepts_inactive_stub_without_full_profile():
    """inactive 的后备人物只写了名字，不该被追着要性别年龄。"""
    payload = _payload()
    payload["characters"].append(
        {
            "character_id": "char_boss",
            "name": "笑面先生",
            "role_tier": "antagonist",
            "stage": "inactive",
        }
    )
    assert pipeline._skeleton_problems(payload, [], minimal=True) == []


def test_opening_pack_requires_a_second_person_on_stage():
    """单人开局没有对话对象：主角之外至少还要 1 人在场。"""
    payload = _payload(characters=[_payload()["characters"][0]])
    problems = pipeline._skeleton_problems(payload, [], minimal=True)
    assert any("至少 1 名在场者" in p for p in problems)


def test_opening_pack_requires_a_second_connected_location():
    """只有 1 个地点时，主角连「下一步去哪」都没有。"""
    payload = _payload(locations=[_payload()["locations"][0]])
    problems = pipeline._skeleton_problems(payload, [], minimal=True)
    assert any("下一个去处" in p for p in problems)


def test_opening_pack_requires_locations_to_be_connected():
    payload = _payload()
    for loc in payload["locations"]:
        loc["connected_location_ids"] = []
    problems = pipeline._skeleton_problems(payload, [], minimal=True)
    assert any("没有连通" in p for p in problems)


def test_opening_pack_requires_a_shadow_upper_hook():
    """当前阻力必须属于某个更大的东西，否则它倒下后没有压力来源。"""
    payload = _payload(factions=[], not_applicable_modules=[])
    problems = pipeline._skeleton_problems(payload, [], minimal=True)
    assert any("影子上的位接口" in p for p in problems)


def test_bible_gate_skips_inactive_entities():
    """确认闸门也只审 active：inactive 后备实体缺字段不算阻断。"""
    bible = {
        "characters": [
            {"character_id": "char_boss", "name": "笑面先生", "stage": "inactive"}
        ],
        "locations": [
            {
                "location_id": "loc_tower",
                "name": "钟楼",
                "strategic_value": "开局现场",
            }
        ],
    }
    for report in (check_bible_blueprint_report(bible), check_bible_report(bible)):
        assert not any("笑面先生" in p for p in report.blocking)


# ---------------------------------------------------------------------------
# 2. Genesis 不得使用 inactive 人物
# ---------------------------------------------------------------------------
def test_genesis_rejects_ghost_ids_from_inactive_characters():
    """inactive 是还没登台的人：写进 t=0 状态等于开局就剧透。"""
    from app.services.genesis import normalize_genesis_llm_output

    bible = {
        "characters": [
            {"character_id": "char_mc", "name": "林澈", "role_tier": "protagonist"},
            {
                "character_id": "char_boss",
                "name": "笑面先生",
                "role_tier": "antagonist",
                "stage": "inactive",
            },
        ]
    }
    out = normalize_genesis_llm_output(
        {
            "world_conditions": ["黑雾压城", "钟声将断"],
            "starting_location": {"location_id": "loc_tower", "name": "钟楼"},
            "character_states": [
                {
                    "character_id": "char_boss",
                    "name": "笑面先生",
                    "existence": "active_on_stage",
                }
            ],
            "active_pressures": ["黑雾逼近"],
        },
        bible,
    )
    assert [c.character_id for c in out.character_states] == ["char_mc"]


# ---------------------------------------------------------------------------
# 3. 压力续航：aftermath_hook
# ---------------------------------------------------------------------------
def _canon() -> PressureCanon:
    return PressureCanon.model_validate(
        {
            "genre_kill_rules": [],
            "antagonists": [
                {
                    "antagonist_id": "ant_smiler",
                    "name": "笑面先生",
                    "want": "收走钟楼的电",
                    "method_pool": ["夜里拆线", "收买看守"],
                    "resource": "鬼宅一层的住户",
                    "weakness": "怕钟声",
                    "aftermath_hook": "笑面先生倒下后，二层审计员收到缺勤报告，下楼清场",
                    "patron_id": "fac_tide",
                },
                {
                    "antagonist_id": "ant_auditor",
                    "name": "二层审计员",
                    "want": "封楼重排配额",
                    "method_pool": ["封门", "查账"],
                    "resource": "议会的执法令",
                    "weakness": "不懂本地规则",
                    "aftermath_hook": "审计员退走后，议会亲自派人接管长明街",
                },
            ],
        }
    )


def test_defeated_antagonist_activates_its_aftermath_hook():
    picked = story_pressure.defeat_event(_canon(), defeated_ids={"ant_smiler"})
    assert picked == (
        "ant_smiler",
        "笑面先生倒下后，二层审计员收到缺勤报告，下楼清场",
    )


def test_no_defeat_means_no_aftermath():
    assert story_pressure.defeat_event(_canon(), defeated_ids=set()) is None


def test_antagonist_without_hook_is_not_activated():
    canon = PressureCanon.model_validate(
        {
            "antagonists": [
                {"antagonist_id": "ant_01", "name": "路人甲", "want": "x"},
            ]
        }
    )
    assert story_pressure.defeat_event(canon, defeated_ids={"ant_01"}) is None


def test_canon_requires_at_least_one_aftermath_hook():
    """全是没余波的对手：第一关打完，世界只能硬刷下一个敌人。"""
    canon = PressureCanon.model_validate(
        {
            "antagonists": [
                {"antagonist_id": "ant_01", "name": "刀疤", "want": "x",
                 "method_pool": ["拦", "堵"], "resource": "两人两枪", "weakness": "怕火"},
                {"antagonist_id": "ant_02", "name": "拾荒队", "want": "y",
                 "method_pool": ["伏", "骗"], "resource": "情报网", "weakness": "内讧"},
            ]
        }
    )
    problems = story_pressure.validate_canon(canon)
    assert any("aftermath_hook" in p for p in problems)


def test_canon_prompt_feeds_inactive_backup_entities():
    """开局只有 1~2 个在场阻力，canon 要求 ≥2 名对手：缺口从 inactive 库补。"""
    prompt = story_pressure._build_prompt(
        kernel={},
        bible={
            "locations": [{"location_id": "loc_tower", "name": "钟楼"}],
            "characters": [
                {"character_id": "char_mc", "name": "林澈", "role_tier": "protagonist"},
                {
                    "character_id": "char_boss",
                    "name": "笑面先生",
                    "role_tier": "antagonist",
                    "stage": "inactive",
                },
            ],
            "factions": [
                {
                    "faction_id": "fac_tide",
                    "name": "潮汐议会",
                    "purpose": "按配额收割黑雾",
                    "stage": "inactive",
                }
            ],
        },
        contract=None,
        genre_primary="悬疑",
    )
    assert "笑面先生" in prompt
    assert "潮汐议会" in prompt
    # active 主角不该被当成"备用对手"塞进这一段
    assert "尚未登台的备用人物" in prompt
