"""正文客观指标（v4.0）。

日志实测：1791 汉字里 24 个"像"（每 75 字一个）、对白仅 339 字（19%）、事件 0 个。
这些不是"感觉"，是可以算出来的。算出来的数字交给 Reviewer 当事实，它就不需要
再靠"感觉"打分——只需要定位并改写。

两个字数口径必须同时存在：

    hanzi           汉字数，读者感知的"多少字"
    platform_words  含标点的字符数，平台计费/统计口径（番茄、起点都按这个算）

日志里 Reviewer 说"2193 字"、用户看到 1791 汉字，两边都没错——只是没人说清用的是哪把尺子。
"""

from __future__ import annotations

import re
from typing import Any

from app.services.common import count_hanzi, count_words

__all__ = [
    "hanzi",
    "platform_words",
    "simile_density",
    "dialogue_ratio",
    "metrics",
    "thresholds_for",
    "check_metrics",
]

#: 排除"似乎/相似/似的"等非比喻用法。仍有 10~15% 虚高（"像他这样的人"），
#: 所以阈值留余量，别用精确到小数点的判定做硬闸门。
_SIMILE = re.compile(r"(?:像|仿佛|宛如|如同|恍若|好似)(?!似)")
_DIALOGUE = re.compile(r"[“\"]([^”\"]{1,300})[”\"]")

#: 章型 → 阈值。动作章不该被要求 35% 对白，否则模型会在打斗里硬塞对话。
_THRESHOLDS: dict[str, dict[str, float]] = {
    "action": {"simile_per_500": 2.5, "dialogue_ratio": 0.10, "min_events": 3},
    "dialogue": {"simile_per_500": 2.5, "dialogue_ratio": 0.35, "min_events": 2},
    "mixed": {"simile_per_500": 2.5, "dialogue_ratio": 0.22, "min_events": 3},
}


def hanzi(text: str | None) -> int:
    # 单一来源：common.count_hanzi。两个模块各写一个正则，迟早会算出两个数。
    return count_hanzi(text)


def platform_words(text: str | None) -> int:
    """平台口径：去掉空白后的字符数（含标点）。"""
    return count_words(text)


def simile_density(text: str | None, per: int = 500) -> float:
    n = hanzi(text) or 1
    return len(_SIMILE.findall(text or "")) / n * per


def dialogue_ratio(text: str | None) -> float:
    n = hanzi(text) or 1
    return sum(hanzi(m) for m in _DIALOGUE.findall(text or "")) / n


def metrics(text: str | None) -> dict[str, Any]:
    return {
        "hanzi": hanzi(text),
        "platform_words": platform_words(text),
        "simile_per_500": round(simile_density(text), 2),
        "dialogue_ratio": round(dialogue_ratio(text), 3),
    }


def thresholds_for(chapter_type: str | None) -> dict[str, float]:
    return _THRESHOLDS.get((chapter_type or "mixed").lower(), _THRESHOLDS["mixed"])


def check_metrics(
    text: str | None,
    *,
    chapter_type: str | None = "mixed",
    event_count: int | None = None,
) -> list[str]:
    """返回超阈值清单；空列表表示客观指标全部达标。"""
    t = thresholds_for(chapter_type)
    m = metrics(text)
    errs: list[str] = []
    if m["simile_per_500"] > t["simile_per_500"]:
        errs.append(
            f"比喻密度 {m['simile_per_500']}/500 字，超出上限 {t['simile_per_500']}（修辞在替代事件）"
        )
    if m["dialogue_ratio"] < t["dialogue_ratio"]:
        errs.append(
            f"对白占比 {m['dialogue_ratio']:.0%}，低于 {chapter_type} 章下限 {t['dialogue_ratio']:.0%}"
        )
    if event_count is not None and event_count < t["min_events"]:
        errs.append(f"事件数 {event_count}，低于下限 {int(t['min_events'])}")
    return errs
