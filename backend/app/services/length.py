"""Chapter length presets (FR-ONB-08).

A preset never widens the hard range: the range always comes from
`platform_profiles.chapter_word_min/max`, the preset only picks the target
inside it (compact = min, standard = midpoint, rich = max) and derives how many
Beats the planner should emit.

  番茄 2000/2250/2500   起点 2000/2500/3000

Beat counts are derived, never written into prompts as literals: the same
`beat_plan()` feeds the Planner prompt, the Narrator word guide and the length
hard check, so all three agree on one number.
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
    return {
        "preset": chosen,
        "target_words": target,
        "beat_count": beat_count,
        "beat_words": beat_words,
        "range_min": low,
        "range_max": high,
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
