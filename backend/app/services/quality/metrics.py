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
    "DEFAULT_STYLE_THRESHOLDS",
    "check_metrics",
    "dialogue_ratio",
    "hanzi",
    "metrics",
    "platform_words",
    "simile_density",
    "thresholds_for",
]

#: 排除"似乎/相似/似的"等非比喻用法。仍有 10~15% 虚高（"像他这样的人"），
#: 所以阈值留余量，别用精确到小数点的判定做硬闸门。
_SIMILE = re.compile(r"(?:像|仿佛|宛如|如同|恍若|好似)(?!似)")
_DIALOGUE = re.compile(r"[“\"]([^”\"]{1,300})[”\"]")

#: 章型 → 阈值。动作章不该被要求 35% 对白，否则模型会在打斗里硬塞对话。
#:
#: **唯一来源是 `Contract.StyleAndToneGuard.thresholds`。** 为什么不在代码里再留
#: 一份兜底阈值：这份硬编码改变过两次行为——作者在契约里把对白下限从 22% 调到 15%，
#: 这里写死的 22% 却还在拦稿。两个源，改一个等于没改。
_THRESHOLD_KEYS = ("simile_per_500", "dialogue_ratio", "min_events")

#: 章型默认模板**只给作者建契约时预填**，不参与判定。
#: 判定只认契约里那一份：契约没写 = 作者没有对这本书提这个要求。
DEFAULT_STYLE_THRESHOLDS: dict[str, dict[str, float]] = {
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


def thresholds_for(chapter_type: str | None, contract: Any = None) -> dict[str, float]:
    """这本书、这一种章型，该判多少。

    读契约里的 `StyleAndToneGuard.thresholds`；没配置就返回 {}——调用方据此
    判定为"没有风格要求"，而不是偷偷套平台默认值拦稿。

    `contract` 可以是 `StoryContractV2`、它的 `model_dump()`、也可以直接是
    guard dict：调用点有几种形态，统一在这里抹平，别让每个调用方各写一遍解析。
    """
    guard: dict[str, Any] = {}
    if isinstance(contract, dict):
        raw = contract.get("style_and_tone_guard")
        if isinstance(raw, dict):
            guard = raw
        elif isinstance(contract.get("thresholds"), dict):
            guard = contract
    elif contract is not None:
        raw = getattr(contract, "style_and_tone_guard", None)
        if hasattr(raw, "model_dump"):
            guard = raw.model_dump(mode="json")

    thresholds = guard.get("thresholds")
    if not isinstance(thresholds, dict):
        return {}
    spec = thresholds.get((chapter_type or "mixed").lower())
    if not isinstance(spec, dict):
        spec = thresholds.get("default")
    if not isinstance(spec, dict):
        return {}
    return {
        key: float(value)
        for key, value in spec.items()
        if key in _THRESHOLD_KEYS and isinstance(value, (int, float))
    }


def check_metrics(
    text: str | None,
    *,
    chapter_type: str | None = "mixed",
    event_count: int | None = None,
    contract: Any = None,
) -> list[str]:
    """返回超阈值清单；空列表表示客观指标全部达标。

    `contract` 没给 = 没有作者确认过的风格要求，**不判**。这不是放松，
    而是把"谁说这本书该多少对白"从代码挪回契约：默认模板会把一本惊悚幽默
    的书写成每章 22% 对白，而作者从没同意过这个数。
    """
    t = thresholds_for(chapter_type, contract)
    if not t:
        return []
    m = metrics(text)
    errs: list[str] = []
    if "simile_per_500" in t and m["simile_per_500"] > t["simile_per_500"]:
        errs.append(
            f"比喻密度 {m['simile_per_500']}/500 字，超出上限 {t['simile_per_500']}（修辞在替代事件）"
        )
    if "dialogue_ratio" in t and m["dialogue_ratio"] < t["dialogue_ratio"]:
        errs.append(
            f"对白占比 {m['dialogue_ratio']:.0%}，低于 {chapter_type} 章下限 {t['dialogue_ratio']:.0%}"
        )
    if event_count is not None and "min_events" in t and event_count < t["min_events"]:
        errs.append(f"事件数 {event_count}，低于下限 {int(t['min_events'])}")
    return errs
