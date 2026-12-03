"""Chapter length presets (FR-ONB-08).

A preset never widens the hard range: the range always comes from
`platform_profiles.chapter_word_min/max`, the preset only picks the target
inside it (compact = min, standard = midpoint, rich = max) and derives how many
Beats the planner should emit.

  番茄 2000/2500/2500   起点 2000/2800/3000

> 番茄单章建议 2500 = 区间上限：平台按 2500 封顶算推荐位，再写长不加权，
> 所以标准档与丰厚档都落在 2500。
> 起点区间宽到 3000，中间档取 2800 而不是中点 2500：按章订阅的书，一章 2800
> 字比 2500 多约一成收入，又不至于越过 3000 的推荐上限。
> 两个数字只是 `platform_profiles` 种子里的默认目标；作者在建书第 1 步可以改，
> 改完之后 `projects.chapter_word_target` 才是这本书的权威值。

Beat counts are derived, never written into prompts as literals: the same
`beat_plan()` feeds the Planner prompt, the Narrator word guide and the length
hard check, so all three agree on one number.

**两个口径，别混用**（2026-11-28）：

- `range_min/range_max` = 平台档案里的区间（番茄 2000–2500、起点 2000–3000）。这是
  "平台怎么算全勤/推荐"，只用于展示与提示词。
- `accept_min/accept_max` = **验收区间**，由目标字数 ±10% 得来（起点目标 2800 →
  2520–3080；番茄目标 2500 → 2250–2750）。作者把单章定成 2800 时，2600 和 3000
  都是"大约 2800 字"。

旧实现拿平台区间当验收区间，于是 2707 字（只超目标 8%）被判超限、要求删稿，
而 2000 字（差目标 20%）反而过关。见 `accept_band()`。
"""

from __future__ import annotations

from typing import Any

PRESETS: tuple[str, ...] = ("compact", "standard", "rich")
DEFAULT_PRESET = "standard"
_FACTOR = {"compact": 0.0, "standard": 0.5, "rich": 1.0}
BEAT_MIN_WORDS = 200
BEAT_MAX_WORDS = 400
BEAT_NOMINAL_WORDS = 350
MIN_BEATS = 4
MAX_BEATS = 12

#: 目标字数的可接受浮动。作者填「2500 字」的意思是"大约 2500 字"，不是
#: "2000–2500 之间的任意一个数"。
LENGTH_TOLERANCE = 0.10


def normalize_preset(preset: str | None) -> str:
    return preset if preset in _FACTOR else DEFAULT_PRESET


def resolve_target(
    profile_min: int | None,
    profile_max: int | None,
    preset: str | None,
    preferred: int | None = None,
) -> int:
    """Resolve the per-chapter target.

    `preferred` 是作者建书时填的「单章字数」（`projects.chapter_word_target`）。

    它只在**标准档**生效。compact / rich 是作者在导演台显式点的，代表"这一章我
    要短/要长"，必须压过建书时的全局值；而标准档是默认值，分不清"从没动过"和
    "点回标准"，所以按建书时的值算——否则作者填的 2800 会被静默改成平台中点
    2500，而他永远不会知道是哪里改的。
    """
    low = int(profile_min or 2000)
    high = int(profile_max or 2500)
    if high < low:
        low, high = high, low
    chosen = normalize_preset(preset)
    if preferred and chosen == DEFAULT_PRESET:
        return max(low, min(high, int(preferred)))
    factor = _FACTOR[chosen]
    return round(low + (high - low) * factor)


def accept_band(target: int, profile_min: int | None = None) -> tuple[int, int]:
    """验收区间：目标 ±10%，下限不低于平台下限。

    为什么下限要夹住平台下限：平台下限是**硬**的（低于它不给推荐位、按字数结算
    的场合直接不合格），而平台上限是软建议（多写两百字不会发不出去）。所以目标
    定得靠近下限时（compact 档 2000），±10% 不能把下限放到 1800。

    为什么上限不夹平台上限：那正是本次要修的问题——目标 2500、正文 2707，按
    平台上限算要删 207 字，可按"大约 2500"算只多 8%，不该动。

    `target <= 0` 返回 `(0, 0)`，调用方据此判断"没有字数计划"。
    """
    target = int(target or 0)
    if target <= 0:
        return 0, 0
    low = int(round(target * (1 - LENGTH_TOLERANCE)))
    high = int(round(target * (1 + LENGTH_TOLERANCE)))
    floor = int(profile_min or 0)
    if floor > 0:
        low = max(low, floor)
    return low, high


def beat_plan(
    profile_min: int | None,
    profile_max: int | None,
    preset: str | None,
    preferred_target: int | None = None,
) -> dict[str, Any]:
    """Target words + derived Beat count for one chapter."""
    low = int(profile_min or 2000)
    high = int(profile_max or 2500)
    if high < low:
        low, high = high, low
    chosen = normalize_preset(preset)
    target = resolve_target(low, high, chosen, preferred_target)
    beat_count = max(MIN_BEATS, min(MAX_BEATS, round(target / BEAT_NOMINAL_WORDS)))
    beat_words = max(BEAT_MIN_WORDS, min(BEAT_MAX_WORDS, round(target / beat_count)))
    accept_min, accept_max = accept_band(target, low)
    return {
        "preset": chosen,
        "target_words": target,
        "beat_count": beat_count,
        "beat_words": beat_words,
        # 平台口径：只用于展示与提示词，不用于判定
        "range_min": low,
        "range_max": high,
        # 验收口径：C10_length / Editor 提示 / 精修护栏都看这一对
        "accept_min": accept_min,
        "accept_max": accept_max,
    }


def word_guide(plan: dict[str, Any]) -> str:
    """One line for the Narrator prompt, derived from the same plan."""
    words = int(plan["beat_words"])
    preset = plan["preset"]
    tone = {
        "compact": "叙事紧凑，删掉冗余铺陈，动作与信息优先",
        "standard": "叙事均衡，动作、对话与必要细节兼顾",
        "rich": "允许环境烘托、动作交锋与心理层次铺展，但不许注水",
    }[preset]
    return f"本Beat字数控制在{words - 40}-{words + 40}字之间（{tone}）"
