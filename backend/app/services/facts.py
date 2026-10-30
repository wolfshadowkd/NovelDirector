"""Fact-level text matching for the second-layer reconcile (FR-REN-05).

`BeatRenderSpec.facts_to_present` entries are objects
(`{entity_type, field, from_value, to_value, presentation}`), not strings.
Everything that has to answer "is this planned fact still on the page?"
must go through this module, otherwise the check silently matches nothing.

The matcher is deliberately deterministic and conservative:
- a fact contributes needles only when `to_value` carries readable text
  (a goal string, a timeline summary, an item name...);
- a needle survives when it appears verbatim, or when at least 60% of its
  character bigrams appear in the segment (tolerates punctuation and
  light re-wording, rejects deletion).
"""

from __future__ import annotations

import re
from typing import Any

_TEXT_KEYS = ("summary", "content", "name", "title", "item_name", "label", "text", "fact")
_PUNCT = re.compile(r"[\s\u3000，。！？、；：“”‘’（）《》…—·,.!?;:\"'()\[\]<>/\\|~`@#$%^&*+=_-]+")


def normalize(text_value: str) -> str:
    return _PUNCT.sub("", text_value or "")


def fact_needles(fact: dict[str, Any]) -> list[str]:
    """Readable needles a surviving fact must keep in the prose."""
    if not isinstance(fact, dict):
        return []
    to_value = fact.get("to_value")
    candidates: list[str] = []
    if isinstance(to_value, str):
        candidates.append(to_value)
    elif isinstance(to_value, dict):
        candidates.extend(
            str(to_value[key]) for key in _TEXT_KEYS if isinstance(to_value.get(key), str)
        )
    elif isinstance(to_value, (list, tuple)):
        candidates.extend(str(item) for item in to_value if isinstance(item, str))

    seen: set[str] = set()
    needles: list[str] = []
    for candidate in candidates:
        cleaned = candidate.strip()
        if len(normalize(cleaned)) < 2 or cleaned in seen:
            continue
        seen.add(cleaned)
        needles.append(cleaned)
    return needles


def _bigrams(text_value: str) -> list[str]:
    return [text_value[i : i + 2] for i in range(len(text_value) - 1)]


def covers(segment: str, needle: str, *, threshold: float = 0.6) -> bool:
    """True when `needle` is still represented in `segment`."""
    haystack = normalize(segment)
    target = normalize(needle)
    if not target or not haystack:
        return False
    if target in haystack:
        return True
    grams = _bigrams(target)
    if not grams:
        return target in haystack
    hits = sum(1 for gram in grams if gram in haystack)
    return hits / len(grams) >= threshold


def check_facts(segment: str, facts: list[Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split facts into (violations, unverifiable) for one prose segment.

    `unverifiable` are facts whose value carries no readable text (numeric
    progress, booleans): they cannot be confirmed by string matching, so they
    are reported instead of silently passing as "checked".
    """
    violations: list[dict[str, Any]] = []
    unverifiable: list[dict[str, Any]] = []
    for fact in facts:
        if not isinstance(fact, dict):
            continue
        needles = fact_needles(fact)
        if not needles:
            unverifiable.append(
                {
                    "entity_type": fact.get("entity_type"),
                    "field": fact.get("field"),
                    "to_value": fact.get("to_value"),
                }
            )
            continue
        if not any(covers(segment, needle) for needle in needles):
            violations.append(
                {
                    "entity_type": fact.get("entity_type"),
                    "field": fact.get("field"),
                    "to_value": fact.get("to_value"),
                    "needle": needles[0],
                    "reason": "missing",
                }
            )
    return violations, unverifiable
