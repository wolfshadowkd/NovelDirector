import pytest
from app.schemas.contracts import NovelBibleV2
from app.schemas.bible_sync import (
    BibleDeltaPatch,
    NewCharacterItem,
    NewFactionItem,
    NewKeyItem,
    NewLocationItem,
    NewMysteryItem,
    PowerSystemRefinementItem,
)
from app.services.bible_sync import apply_bible_patch


@pytest.fixture
def base_bible():
    return NovelBibleV2(
        world={"background_rules": "末世背景", "world_rules": []},
        power_systems=[
            {
                "system_id": "ps_loop",
                "name": "时间回溯",
                "core_rules": "触发生命危险时回溯",
                "hard_rules": ["只能回溯到本人昏迷前最后一个清醒时刻"],
                "limitations_and_costs": ["每次回溯有未知代价"],
            }
        ],
        factions=[],
        locations=[
            {"location_id": "loc_base", "name": "地下庇护所", "location_type": "base", "strategic_value": "背风、有柴油发电机、入口只有一条能守"}
        ],
        key_items=[],
        characters=[
            {
                "character_id": "c_protagonist",
                "name": "陆沉",
                "role_tier": "protagonist",
                "identity": "幸存者",
                "personality": "坚毅冷静",
                "speech_style": "冷静果断",
                "stable_traits": ["谨慎"],
                "baseline_goal": "生存破局",
            }
        ],
        relationships=[],
        mystery_registry=[],
        common_knowledge_baseline=["黑雾不可吸入"],
        unresolved_items=[
            {"domain": "faction", "field": "factions", "reason": "待定"},
            {"domain": "power", "field": "costs", "reason": "代价细节未明确"},
        ],
    )


def test_apply_bible_patch(base_bible):
    patch = BibleDeltaPatch(
        new_characters=[
            NewCharacterItem(
                character_id="c_officer",
                name="林巡查官",
                role_tier="antagonist",
                identity="避难所宪兵队长",
                personality="冷酷铁腕",
                speech_style="字字如令，压迫感强",
                stable_traits=["铁血", "多疑"],
                baseline_goal="清除避难所一切不稳定分子",
            )
        ],
        new_factions=[
            NewFactionItem(
                faction_id="f_garrison",
                name="铁壁卫队",
                faction_type="军警势力",
                doctrine="维持戒严秩序",
            )
        ],
        new_locations=[
            NewLocationItem(
                location_id="loc_checkpoint",
                name="内城三号闸门",
                location_type="checkpoint",
                strategic_value="出内城唯一的活人通道，林巡查官在这里设卡",
            )
        ],
        new_key_items=[
            NewKeyItem(
                item_id="item_pass",
                name="特别通行证",
                item_type="clue_item",
                description="印有特别通行条码的金属片",
            )
        ],
        power_system_refinements=[
            PowerSystemRefinementItem(
                system_id="ps_loop",
                newly_clarified_rules="回溯后旧时间线的物理痕迹全部消除",
                newly_clarified_limitations=["精神疲劳随次数累积，第5次将致昏迷"],
            )
        ],
        new_mysteries=[
            NewMysteryItem(
                mystery_id="m_checkpoint",
                question="三号闸门深夜私下运送的货物是什么？",
                reveal_stage="mid",
                must_hide_until_reveal=["货物是未变异的纯净样本"],
            )
        ],
        resolved_unresolved_fields=["factions", "costs"],
    )

    updated_bible, new_guards = apply_bible_patch(base_bible, patch)

    # 验证新角色
    char_names = [c.name for c in updated_bible.characters]
    assert "林巡查官" in char_names
    # 验证新势力
    assert len(updated_bible.factions) == 1
    assert updated_bible.factions[0].name == "铁壁卫队"
    # 验证新地点
    assert any(l.location_id == "loc_checkpoint" for l in updated_bible.locations)
    # 验证新道具
    assert any(i.item_id == "item_pass" for i in updated_bible.key_items)
    # 验证能力体系精炼
    loop_sys = next(ps for ps in updated_bible.power_systems if ps.system_id == "ps_loop")
    assert any("回溯后旧时间线的物理痕迹全部消除" in r for r in loop_sys.hard_rules)
    assert any("精神疲劳" in lim for lim in loop_sys.limitations_and_costs)
    # 验证未决字段被清理
    unresolved_fields = [u.field for u in updated_bible.unresolved_items]
    assert "factions" not in unresolved_fields
    assert "costs" not in unresolved_fields
    # 验证为新角色生成防 OOC 护栏
    assert len(new_guards) == 1
    assert new_guards[0].character_name == "林巡查官"
    assert any("冷酷铁腕" in r for r in new_guards[0].must_reflect)
