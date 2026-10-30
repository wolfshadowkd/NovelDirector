"""Coverage matching must not tick a promise from an unrelated mention.

The old matcher split the promise into two-character tokens and accepted any
one of them, so「林昭受伤」was "covered" by「林昭在码头卸货」. Coverage then hit
100% and the chapter jumped to `goal_reached` before the story advanced.
"""

from __future__ import annotations

from app.services.state.service import _match_must_happen


def _item(reason: str) -> dict:
    return {"reason": reason, "to_value": None, "entity_type": "character", "field": "emotion"}


def test_shared_name_alone_is_not_evidence():
    items = [_item("林昭在码头卸货，海风很大。")]
    assert _match_must_happen("林昭受伤", items) is None


def test_promise_inside_evidence_still_matches():
    items = [_item("林昭抵达钟楼，看见停摆的指针。")]
    assert _match_must_happen("林昭抵达钟楼", items) is not None


def test_partial_overlap_below_threshold_is_not_evidence():
    items = [_item("林昭在钟楼门口等了很久。")]
    assert _match_must_happen("林昭在钟楼顶层找到铜钥匙", items) is None


def test_reworded_evidence_matches_on_bigram_overlap():
    items = [_item("林昭在钟楼顶层找到了那把铜钥匙")]
    assert _match_must_happen("林昭在钟楼顶层找到铜钥匙", items) is not None


def test_empty_promise_never_matches():
    items = [_item("任何内容")]
    assert _match_must_happen("", items) is None
