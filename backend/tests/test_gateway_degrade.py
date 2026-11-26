"""截断重试阶梯（2026-11-24 架构任务 18 分钟事故）。

背景：`构建叙事架构` 在 16k / 24.5k 两个预算下各失败一次，第三次才成功，共 18 分钟。
实测（`Inkling-2-Mini-oQ4e-mtp`）后确定阶梯为：

    第 2 次  max_tokens ×2（封顶 32768）      只给窗口，不动思考
    第 3 次  reasoning_effort 降一档          窗口到顶，才动思考
    第 4 次  再降一档

这里钉住三件事：

1. 顺序不能反——先动窗口，再动思考档位。
2. 封顶是 32768，不能无限翻倍。
3. **不设硬闸**。`thinking_budget` 在实测中四次两次没生效，生效的两次答案全错
   （自然思考 6/6 对，闸压到一半就出现 900 而非 470）。谁把 `length` 分支改回
   设 `thinking_budget` 或 `enable_thinking=False`，这里会红。
"""

from __future__ import annotations

import pytest

from app.services.model_gateway import (
    _EFFORT_LADDER,
    _degrade_payload,
    _downgrade_effort,
)


def _base(**over):
    payload = {"model": "m", "messages": [], "max_tokens": 16384, "temperature": 0.5}
    payload.update(over)
    return payload


class TestLengthLadder:
    def test_first_truncation_doubles_the_window(self):
        out = _degrade_payload(_base(), attempt=1, reason="length")
        assert out["max_tokens"] == 32768

    def test_doubling_stops_at_the_ceiling(self):
        out = _degrade_payload(_base(max_tokens=24576), attempt=1, reason="length")
        assert out["max_tokens"] == 32768

    def test_ceiling_is_not_exceeded_even_from_a_large_start(self):
        out = _degrade_payload(_base(max_tokens=32768), attempt=1, reason="length")
        assert out["max_tokens"] == 32768

    def test_second_truncation_drops_effort_instead_of_growing_the_window(self):
        out = _degrade_payload(_base(max_tokens=32768), attempt=2, reason="length")
        assert out["max_tokens"] == 32768, "窗口已到顶，不该再变"
        assert out["reasoning_effort"] == "medium", "默认档是 high，降一档应为 medium"

    def test_small_start_keeps_growing_before_touching_thinking(self):
        """4k 起步的节点要先把窗口用尽，才轮到降档——降档是实测会掉正确率的动作。"""
        payload = _base(max_tokens=4096)
        seen = []
        for attempt in range(1, 5):
            payload = _degrade_payload(payload, attempt=attempt, reason="length")
            seen.append((payload["max_tokens"], payload.get("reasoning_effort")))
        assert seen == [
            (8192, None),
            (16384, None),
            (32768, None),
            (32768, "medium"),
        ]

    def test_third_truncation_drops_one_more_notch(self):
        out = _degrade_payload(
            _base(max_tokens=32768, reasoning_effort="medium"), attempt=3, reason="length"
        )
        assert out["reasoning_effort"] == "low"

    def test_ladder_does_not_go_below_minimal(self):
        out = _degrade_payload(
            _base(max_tokens=32768, reasoning_effort="minimal"), attempt=5, reason="length"
        )
        assert out["reasoning_effort"] == "minimal"


class TestNoHardCapOnThinking:
    """截断思考会换来错误答案，所以 `length` 分支不许碰这两个参数。"""

    def test_length_branch_never_sets_thinking_budget(self):
        for attempt in range(1, 6):
            out = _degrade_payload(_base(), attempt=attempt, reason="length")
            assert "thinking_budget" not in out, f"第 {attempt} 次重试给思考设了硬闸"

    def test_length_branch_never_disables_thinking(self):
        for attempt in range(1, 6):
            out = _degrade_payload(_base(), attempt=attempt, reason="length")
            assert out.get("enable_thinking") is not False, f"第 {attempt} 次重试关掉了思考"
            assert "chat_template_kwargs" not in out


class TestEffortLadder:
    @pytest.mark.parametrize(
        "start,expected",
        [("high", "medium"), ("medium", "low"), ("low", "minimal"), ("minimal", "minimal")],
    )
    def test_one_notch_at_a_time(self, start, expected):
        assert _downgrade_effort(start) == expected

    def test_missing_effort_is_treated_as_high(self):
        """服务端不传就是 high（实测默认档的思考量与 high 同级），所以降一档到 medium。"""
        assert _downgrade_effort(None) == "medium"

    def test_unknown_value_falls_back_to_high(self):
        """`none` 不是合法值，实测被静默当成默认档，所以这里也按 high 处理。"""
        assert _downgrade_effort("none") == "medium"

    def test_ladder_order(self):
        assert _EFFORT_LADDER == ("high", "medium", "low", "minimal")


class TestOtherFailures:
    def test_reasoning_heavy_goes_straight_to_minimal(self):
        """想了 12k token 一个字没写，这种输出本来就不能用，压到最浅。"""
        out = _degrade_payload(_base(temperature=0.5), attempt=1, reason="reasoning_heavy")
        assert out["reasoning_effort"] == "minimal"
        assert out["temperature"] == 0.6

    def test_empty_raises_temperature_without_touching_effort(self):
        out = _degrade_payload(_base(temperature=0.5), attempt=1, reason="empty")
        assert "reasoning_effort" not in out
        assert out["temperature"] == 0.65

    def test_payload_is_not_mutated_in_place(self):
        original = _base()
        _degrade_payload(original, attempt=1, reason="length")
        assert original["max_tokens"] == 16384
