"""StyleAndToneGuard 缺失时不能「WARNING 后裸奔」。

真实故障（2026-12-15 14:25:55）：契约里根本没有 `style_and_tone_guard`，
`style_context._guard_of` 打一条 WARNING、`return None`，于是整章渲染
没有任何项目级文风约束——作者确认的是「这本书该怎么写」，运行时却一批未守。

修法：解析失败时先用已确认内核的 `story_identity.narrative_tone` 派一份
最小护栏；内核也没有才退回原始字段。
"""

from __future__ import annotations

from app.services.style_context import _guard_of, build_style_context

KERNEL = {
    "story_identity": {
        "title": "雾港",
        "primary_genre": "末世",
        "narrative_tone": ["冷峻", "克制"],
    }
}


def test_missing_guard_falls_back_to_kernel_tone_instead_of_nothing():
    guard, raw = _guard_of({}, KERNEL)
    assert guard is not None, "护栏缺失时不能裸奔：至少要回退到内核已确认的基调"
    assert guard.tone_rules == ["冷峻", "克制"]
    assert raw["tone_rules"] == ["冷峻", "克制"]
    assert raw["provenance"]["status"] == "fallback"


def test_guard_render_includes_fallback_when_block_rendered():
    ctx = build_style_context(
        task_type="narrator",
        contract={},
        bible={},
        kernel=KERNEL,
    )
    rendered = ctx["style_and_tone_guard"]
    assert "冷峻" in rendered


def test_empty_tone_rules_uses_kernel_tone():
    guard, _ = _guard_of({"style_and_tone_guard": {"tone_rules": []}}, KERNEL)
    assert guard is not None
    assert guard.tone_rules == ["冷峻", "克制"]


def test_no_kernel_tone_keeps_raw_guard_fields():
    """内核也没有基调：至少保留原始护栏里已有的 banned_jargon。"""
    guard, raw = _guard_of(
        {"style_and_tone_guard": {"banned_jargon_or_cliches": ["恐怖如斯"]}},
        {},
    )
    assert guard is None
    assert raw["banned_jargon_or_cliches"] == ["恐怖如斯"]


def test_valid_guard_is_used_as_is():
    guard, _ = _guard_of(
        {"style_and_tone_guard": {"tone_rules": ["短句收束"]}},
        KERNEL,
    )
    assert guard is not None
    assert guard.tone_rules == ["短句收束"]
