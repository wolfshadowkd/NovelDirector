"""Bible 实体 ID 前缀归一化。

回归的是实测过的事故：同一本书重跑开局包，主角从 `char_xuwen` 变成
`ch_xuwen`，而已经确认的叙事架构还指着旧 ID——没有任何地方报错，只是
架构里的角色引用静默悬空。
"""

from __future__ import annotations

from app.services.bible_ids import (
    canonical_id,
    canonicalize_pack,
    canonicalize_wave,
)


def test_canonical_id_keeps_conventional_prefix() -> None:
    assert canonical_id("characters", "char_xuwen") == "char_xuwen"
    assert canonical_id("locations", "loc_shop") == "loc_shop"
    assert canonical_id("items", "item_red_pen") == "item_red_pen"


def test_canonical_id_expands_abbreviations() -> None:
    # 实测漂移：模型把 char_ 缩成 ch_。
    assert canonical_id("characters", "ch_xuwen") == "char_xuwen"
    assert canonical_id("characters", "character_xuwen") == "char_xuwen"
    assert canonical_id("locations", "lo_shop") == "loc_shop"
    assert canonical_id("power_systems", "system_breath") == "sys_breath"


def test_canonical_id_adds_missing_prefix() -> None:
    assert canonical_id("characters", "xuwen") == "char_xuwen"
    # 分隔符统一，别让 `char-xuwen` 变成一个「看起来像 ID」的自由文本。
    assert canonical_id("characters", "char-xuwen") == "char_xuwen"
    assert canonical_id("characters", "") == ""


def test_canonical_id_does_not_mangle_unrelated_words() -> None:
    # `ch` 只认 `ch_`，所以 chapter_3 不会被切成 char_apter_3。
    assert canonical_id("characters", "chapter_3") == "char_chapter_3"


def test_pack_remaps_genesis_references_too() -> None:
    payload = {
        "bible": {
            "characters": [
                {"character_id": "ch_xuwen", "name": "许问", "role_tier": "protagonist"},
                {"character_id": "ch_bingqi", "name": "丙七", "role_tier": "antagonist"},
            ],
            "locations": [{"location_id": "loc_shop", "name": "夜班便利店"}],
        },
        "genesis": {
            "state": {
                "character_states": [
                    {"character_id": "ch_xuwen", "current_location_id": "loc_shop"},
                ],
                "inventory_states": [
                    {"item_id": "item_red_pen", "owner_character_id": "ch_xuwen"},
                ],
                "knowledge_states": [{"character_id": "ch_bingqi"}],
            }
        },
    }

    fixes = canonicalize_pack(payload)

    assert sorted(fixes) == ["ch_bingqi → char_bingqi", "ch_xuwen → char_xuwen"]
    assert [c["character_id"] for c in payload["bible"]["characters"]] == [
        "char_xuwen",
        "char_bingqi",
    ]
    state = payload["genesis"]["state"]
    # 引用必须跟着改：只改声明不改引用，等于把幽灵 ID 换了个名字。
    assert state["character_states"][0]["character_id"] == "char_xuwen"
    assert state["inventory_states"][0]["owner_character_id"] == "char_xuwen"
    assert state["knowledge_states"][0]["character_id"] == "char_bingqi"
    # 本来就合规的 ID 不动。
    assert payload["bible"]["locations"][0]["location_id"] == "loc_shop"
    assert state["character_states"][0]["current_location_id"] == "loc_shop"


def test_pack_normalization_is_idempotent() -> None:
    payload = {
        "bible": {"characters": [{"character_id": "ch_xuwen", "name": "许问"}]},
        "genesis": {"state": {"character_states": [{"character_id": "ch_xuwen"}]}},
    }
    assert canonicalize_pack(payload) == ["ch_xuwen → char_xuwen"]
    # 第二遍必须什么都不做：否则每次生成都会在两个 ID 之间来回跳。
    assert canonicalize_pack(payload) == []
    assert payload["bible"]["characters"][0]["character_id"] == "char_xuwen"


def test_pack_remap_is_case_insensitive() -> None:
    payload = {
        "bible": {"characters": [{"character_id": "ch_xuwen", "name": "许问"}]},
        "genesis": {"state": {"character_states": [{"character_id": "Ch_XuWen"}]}},
    }
    canonicalize_pack(payload)
    assert payload["genesis"]["state"]["character_states"][0]["character_id"] == "char_xuwen"


def test_collision_keeps_original_id() -> None:
    """收敛目标已被占用时保留原值：宁可留着怪 ID，也不能把两条实体并成一条。"""
    payload = {
        "bible": {
            "characters": [
                {"character_id": "ch_a", "name": "甲"},
                {"character_id": "char_a", "name": "乙"},
            ]
        }
    }
    assert canonicalize_pack(payload) == []
    assert [c["character_id"] for c in payload["bible"]["characters"]] == ["ch_a", "char_a"]


def test_wave_normalizes_new_entities_and_their_references() -> None:
    payload = {
        "new_characters": [{"character_id": "ch_newguy", "name": "新来的"}],
        "new_relationships": [
            {
                "relationship_id": "rel_01",
                "party_a_id": "ch_newguy",
                "party_b_id": "char_xuwen",
            }
        ],
    }
    spec = {"new_characters": "characters", "new_relationships": "relationships"}

    assert canonicalize_wave(spec, payload) == ["ch_newguy → char_newguy"]
    assert payload["new_characters"][0]["character_id"] == "char_newguy"
    assert payload["new_relationships"][0]["party_a_id"] == "char_newguy"
    assert payload["new_relationships"][0]["party_b_id"] == "char_xuwen"


def test_wave_without_creation_blocks_is_noop() -> None:
    assert canonicalize_wave({}, {"bible": {}}) == []
