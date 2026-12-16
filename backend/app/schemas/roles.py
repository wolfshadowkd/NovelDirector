"""角色档位（`role_tier`）的唯一来源。

## 为什么单独一个模块

上游曾经有**四套词汇**描述同一个概念：

| 来源 | 取值 |
|---|---|
| `bible_v3` / `contracts` | protagonist / primary_support / key_partner / antagonist / recurring_guest / supporting |
| `bible_sync` / `runtime_state` | protagonist / key_partner / antagonist / supporting |
| 旧版 Bible 的 `role.value` | 模型自由发挥（mentor / foil / mc / 反派…） |
| 数据库 `character_role` | protagonist / deuteragonist / antagonist / supporting / minor |

同一个角色在不同链路里叫法不同，最后只能靠
`character_roles.normalize_character_role()` 在写库边界上再猜一次。把定义收在
这里，其它模块一律 import，不再各自抄一份 `Literal`——抄一份就漂一份。

## 档位与「档案完整度」

不是每个角色都值得一份完整人物档案。一个只出场两次的摊主，写清年龄/外貌/
性格反差/内在诉求，既浪费生成预算，也会逼模型为了填满字段而编造。
但「性别」与「叙事功能（为何必须存在）」是骨架级事实，不是细节：性别决定代词
与读者第一印象，叙事功能决定这个人该不该出现在名单里。缺了它们，一个次要
角色就只剩名字，正文只能临场猜性别、或变成凭空消失的报幕员。所以档位分两层：

    CORE_ROLE_TIERS   主角 / 次主角 / 核心搭档 / 对手 —— 需要完整档案
    MINOR_ROLE_TIERS  配角 / 反复出场的路人 / 次要 / 其他 —— 名字 + 身份 + 性别 + 叙事功能

判定一律用 `is_core_role()`，不要在业务代码里再写一遍 `in (...)`。
"""

from __future__ import annotations

from typing import Literal

__all__ = [
    "CORE_PROFILE_FIELDS",
    "CORE_ROLE_TIERS",
    "MINIMAL_PROFILE_FIELDS",
    "MINOR_ROLE_TIERS",
    "ROLE_TIER_VALUES",
    "RoleTier",
    "is_core_role",
]

#: 合法档位。顺序即重要性从高到低，前端下拉可直接照此渲染。
RoleTier = Literal[
    "protagonist",
    "primary_support",
    "key_partner",
    "antagonist",
    "recurring_guest",
    "supporting",
    "minor",
    "other",
]

#: 由 `RoleTier` 派生，避免枚举和清单两处维护。
ROLE_TIER_VALUES: tuple[str, ...] = tuple(RoleTier.__args__)

#: 需要完整档案的档位。这几个角色贯穿全书，档案不稳就会跨章「变性改名」。
CORE_ROLE_TIERS: frozenset[str] = frozenset(
    {"protagonist", "primary_support", "key_partner", "antagonist"}
)

#: 次要档位：允许只写最小档案（名字 + 身份 + 性别 + 叙事功能），
#: 年龄、外貌、性格反差、诉求留空是**正常答案**，不是缺漏。
MINOR_ROLE_TIERS: frozenset[str] = frozenset(ROLE_TIER_VALUES) - CORE_ROLE_TIERS

#: 核心档位在骨架阶段就要写全的档案字段。
CORE_PROFILE_FIELDS: tuple[str, ...] = (
    "gender",
    "age",
    "public_identity",
    "core_contrast",
    "baseline_goal",
    "narrative_value",
)

#: 次要档位至少要有的字段：名字 + 一句话身份 + 性别 + 叙事功能。
#:
#: 为什么不是只有名字 + 身份：性别缺失时 Narrator 只能默认「他」或临场猜，
#: 跨章容易变性；`narrative_value` 缺失时这个角色就没有存在理由——开篇在场的
#: 具名人物总得承担点什么（施压 / 递信息 / 生活质感 / 线索），写不出功能的人
#: 不该进骨架。外貌、性格、目标仍留给扩写与正文按需即兴。
MINIMAL_PROFILE_FIELDS: tuple[str, ...] = (
    "name",
    "public_identity",
    "gender",
    "narrative_value",
)


def is_core_role(tier: object) -> bool:
    """这个档位是否需要完整档案。认不出来的档位按次要处理——宁可少要，不要编造。"""
    return str(tier or "").strip().lower() in CORE_ROLE_TIERS
