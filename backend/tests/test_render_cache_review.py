"""执行缓存跨引擎串味：V3 的审稿结果不能被当成 V2 读。

## 这次为什么补这个测试

`render.py` 的审稿链路会先看 `_EXECUTION_STATE_CACHE`，命中就直接复用审稿分数，
省一次模型调用。但那个缓存是**跨引擎共享**的：

- V2 / 旧链路放进去的是 V2 审稿结果（有 `scores`、`contract_violations`、
  `actionable_fix_instructions`）
- V3 回合引擎放进去的是 `ChapterReviewOutputV3`——`scores` 可以是 `None`，
  另外两个字段**根本不存在**

原来的代码无条件按 V2 结构读，于是 `rev_v2.scores.model_dump()` 抛
`AttributeError: 'NoneType' object has no attribute 'model_dump'`，整章渲染 500。

修复原则是「宁可多一次模型调用，也不编分数」：`total_score` 直接决定这一章
能不能过闸（`passed = hard_passed and total_score >= review_pass_score`，
默认 70 分），编一个数字等于伪造放行依据。
"""

from __future__ import annotations

from types import SimpleNamespace

from app.schemas.execution_v3 import ChapterReviewOutputV3, CheckItem, ReviewerScoresV2
from app.services.render import _review_scores_from_cache


def _v2_review(**overrides):
    """旧链路的审稿结果形状。"""
    base = {
        "scores": ReviewerScoresV2(
            hook_and_cliffhanger=8,
            tone_and_emotion_fit=7,
            pacing_and_anti_water=9,
            payoff_and_tension=6,
            character_voice_and_ooc=8,
            pov_consistency=10,
        ),
        "contract_violations": [],
        "actionable_fix_instructions": [],
    }
    base.update(overrides)
    return SimpleNamespace(**base)


class TestCacheConversion:
    def test_empty_cache_returns_none(self):
        assert _review_scores_from_cache(None) is None

    def test_v2_review_is_converted(self):
        scores = _review_scores_from_cache(_v2_review())
        assert scores is not None
        # 10 分制 → 百分制：80/70/90/60/80/90/100 的均值
        assert scores.total_score == 81.4
        assert scores.hard_checks["no_contract_violations"] is True
        assert scores.dimensions.hook == 80.0
        # `water` 与 `pacing` 共用同一个 v2 维度（原实现的既有行为，这里锁住它）
        assert scores.dimensions.water == scores.dimensions.pacing

    def test_v2_contract_violation_fails_the_hard_check(self):
        scores = _review_scores_from_cache(_v2_review(contract_violations=["越界写内心"]))
        assert scores is not None
        assert scores.hard_checks["no_contract_violations"] is False


class TestV3ReviewDoesNotCrashOrFabricate:
    def test_v3_without_scores_returns_none_instead_of_raising(self):
        """这是 2026-11-25 那次 500 的直接复刻。"""
        v3 = ChapterReviewOutputV3(
            verdict="PASS",
            checks=[CheckItem(check_id="C1_hook", passed=True)],
            scores=None,
        )
        assert _review_scores_from_cache(v3) is None

    def test_v3_with_scores_still_returns_none(self):
        """V3 没有 contract_violations，不能拿「没有违规」当默认——那会白送一个 PASS。"""
        v3 = ChapterReviewOutputV3(
            verdict="PASS",
            checks=[CheckItem(check_id="C1_hook", passed=True)],
            scores=ReviewerScoresV2(
                hook_and_cliffhanger=10,
                tone_and_emotion_fit=10,
                pacing_and_anti_water=10,
                payoff_and_tension=10,
                character_voice_and_ooc=10,
                pov_consistency=10,
            ),
        )
        assert _review_scores_from_cache(v3) is None

    def test_partial_v2_shape_returns_none(self):
        """少了 actionable_fix_instructions 的半个 V2 对象也不能硬读。"""
        half = SimpleNamespace(
            scores=ReviewerScoresV2(
                hook_and_cliffhanger=8,
                tone_and_emotion_fit=8,
                pacing_and_anti_water=8,
                payoff_and_tension=8,
                character_voice_and_ooc=8,
                pov_consistency=8,
            ),
            contract_violations=[],
        )
        assert _review_scores_from_cache(half) is None
