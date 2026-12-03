"""角色档位归一化：写库前必须收敛到 `character_role` 枚举。

## 这次为什么补这个测试

2026-11-25 核对线上代码时发现：`_characters_from_bible` 的白名单里含
`mentor` / `foil`，而数据库枚举只有

    protagonist / deuteragonist / antagonist / supporting / minor

于是「旧版 Bible 里有个 mentor」这一种很普通的情况，会把整次建书打成 500：
`invalid input value for enum character_role: "mentor"`。前面已经生成的圣经、
架构、黄金三章细纲全部作废，作者只看到「服务内部错误」。

反方向的问题同样致命：为了不出错就一律降级成 `supporting`，主角会一起被抹平，
`projects.protagonist_id` 变成 NULL，关系网和金手指初始知识整段跳过。

所以这个测试守两件事：
1. **绝不产出枚举外的值**（不炸库）
2. **主角 / 次主角 / 对手这三档不被误降级**（不丢语义）
"""

from __future__ import annotations

import pytest

from app.services.character_roles import CHARACTER_ROLE_ENUM, normalize_character_role


class TestNeverProducesValuesOutsideTheEnum:
    """枚举外的值一进 INSERT 就是 500，这是唯一的硬约束。"""

    @pytest.mark.parametrize(
        "raw",
        [
            # NovelBibleV2 的 RoleTier
            "protagonist",
            "primary_support",
            "key_partner",
            "antagonist",
            "recurring_guest",
            "supporting",
            "minor",
            "other",
            # 旧版 Bible 的自由发挥
            "mentor",
            "foil",
            "mc",
            "lead",
            "villain",
            "rival",
            "partner",
            "extra",
            "background",
            "side",
            # 中文 / 大小写 / 连字符 / 空格
            "主角",
            "次主角",
            "反派",
            "配角",
            "龙套",
            "PROTAGONIST",
            "Key-Partner",
            "primary support",
            # 空值 / 脏值
            "",
            None,
            "   ",
            "完全看不懂的档位",
            123,
        ],
    )
    def test_output_is_always_a_valid_enum_value(self, raw):
        assert normalize_character_role(raw) in CHARACTER_ROLE_ENUM

    def test_unknown_character_id_also_stays_in_enum(self):
        assert normalize_character_role("weird", character_id="char_x") in CHARACTER_ROLE_ENUM


class TestSemanticTiersArePreserved:
    """降级可以，但主角不能降成配角——那会让 protagonist_id 变成 NULL。"""

    def test_protagonist_variants(self):
        for raw in ("protagonist", "mc", "lead", "main", "主角", "PROTAGONIST"):
            assert normalize_character_role(raw) == "protagonist"

    def test_key_partner_becomes_deuteragonist(self):
        # `key_partner` 是 V2 词汇，DB 里最接近的是 deuteragonist
        for raw in ("key_partner", "primary_support", "partner", "deuteragonist"):
            assert normalize_character_role(raw) == "deuteragonist"

    def test_antagonist_variants(self):
        for raw in ("antagonist", "villain", "rival", "反派"):
            assert normalize_character_role(raw) == "antagonist"

    def test_recurring_guest_becomes_minor_not_supporting(self):
        # 「反复出场的路人」属于 minor，归到 supporting 会让他进配角池
        assert normalize_character_role("recurring_guest") == "minor"

    def test_mentor_and_foil_degrade_to_supporting(self):
        # 枚举里没有这两个原型——它们是人物功能，不是档位
        assert normalize_character_role("mentor") == "supporting"
        assert normalize_character_role("foil") == "supporting"

    def test_other_degrades_to_supporting_not_minor(self):
        """`other` 是「没想清楚算什么」的兜底档位。

        归到 minor 会让它在配角池里彻底消失，比留在 supporting 更偏离作者本意。
        """
        assert normalize_character_role("other") == "supporting"

    def test_minor_stays_minor(self):
        assert normalize_character_role("minor") == "minor"
        assert normalize_character_role("路人") == "minor"


class TestRoleTierVocabularyIsSingleSourced:
    """`role_tier` 的合法取值只允许有一份定义（`app.schemas.roles`）。"""

    def test_canonical_tiers_are_all_normalizable(self):
        from app.schemas.roles import ROLE_TIER_VALUES

        for tier in ROLE_TIER_VALUES:
            assert normalize_character_role(tier) in CHARACTER_ROLE_ENUM, tier

    def test_core_and_minor_split_covers_every_tier(self):
        from app.schemas.roles import CORE_ROLE_TIERS, MINOR_ROLE_TIERS, ROLE_TIER_VALUES

        assert CORE_ROLE_TIERS | MINOR_ROLE_TIERS == set(ROLE_TIER_VALUES)
        assert not (CORE_ROLE_TIERS & MINOR_ROLE_TIERS)

    def test_requested_tiers_are_present(self):
        from app.schemas.roles import ROLE_TIER_VALUES

        for tier in ("supporting", "minor", "other"):
            assert tier in ROLE_TIER_VALUES

    def test_contracts_enum_matches_canonical(self):
        from app.schemas.contracts import ROLE_TIER_VALUES as contract_values
        from app.schemas.roles import ROLE_TIER_VALUES as canonical

        assert list(canonical) == list(contract_values)


class TestLegacyWrapperAndCharacterIdFallback:
    def test_unwraps_legacy_value_wrapper(self):
        # 旧版 Bible 字段包装：{"value": "protagonist", "source": "..."}
        assert normalize_character_role({"value": "protagonist"}) == "protagonist"
        assert normalize_character_role({"value": "mentor"}) == "supporting"
        assert normalize_character_role({"value": None}) == "supporting"

    def test_protagonist_id_promotes_when_role_is_generic(self):
        assert normalize_character_role("", character_id="char_mc") == "protagonist"
        assert normalize_character_role("supporting", character_id="char_protagonist") == "protagonist"

    def test_explicit_role_beats_character_id(self):
        """id 只是兜底：一个明确写成 antagonist 的角色不能被 id 强行升成主角。"""
        assert normalize_character_role("antagonist", character_id="char_mc") == "antagonist"


class TestBibleToCharactersMapping:
    """`_characters_from_bible` 是建书时真正喂给 `characters` 表的那条路径。"""

    def _map(self, document):
        from app.services.arch_v2.onboarding import _characters_from_bible

        return _characters_from_bible(document)

    def test_every_mapped_role_is_insertable(self):
        document = {
            "characters": [
                {"character_id": "c1", "name": "甲", "role_tier": "protagonist"},
                {"character_id": "c2", "name": "乙", "role_tier": "key_partner"},
                {"character_id": "c3", "name": "丙", "role_tier": "primary_support"},
                {"character_id": "c4", "name": "丁", "role_tier": "recurring_guest"},
                {"character_id": "c5", "name": "戊", "role_tier": "antagonist"},
                {"name": "己", "role": {"value": "mentor"}},
                {"name": "庚", "role": {"value": "foil"}},
                {"name": "辛"},  # 完全没有 role
            ]
        }
        rows = self._map(document)
        assert len(rows) == 8
        for row in rows:
            assert row["role"] in CHARACTER_ROLE_ENUM, row

    def test_protagonist_survives_the_mapping(self):
        rows = self._map(
            {"characters": [{"character_id": "char_mc", "name": "林澈", "role_tier": "protagonist"}]}
        )
        assert rows[0]["role"] == "protagonist"

    def test_dedupes_by_name(self):
        rows = self._map(
            {
                "characters": [
                    {"name": "林澈", "role_tier": "protagonist"},
                    {"name": "林澈", "role_tier": "supporting"},
                ]
            }
        )
        assert len(rows) == 1

