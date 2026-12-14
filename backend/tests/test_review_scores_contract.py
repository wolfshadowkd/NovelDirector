"""Reviewer 输出契约：模型与后端必须对同一条数据有一致的定义。

## 这次为什么补这个测试

`render.review_chapter` 的提示词只列了七个维度名（"对 hook/emotion_fit/... 评分
并给出结构化 JSON"），既没给 key 结构也没说量纲。模型于是自己猜出一套形状：

    {"chapter_review": {"scores": {"hook": {"score": 8, "verdict": ..., ...}},
                        "key_issues": [...], "overall": {...}}}

`ReviewScores` 要的是 `dimensions` + `total_score`，校验直接失败。日志里是
`reviewer returned malformed scores errors=[{'loc': ('dimensions',) ... 'Field
required'}, {'loc': ('total_score',) ... 'Field required'}]`（2026-12-13 第 1 章）。

真正的伤害不在丢一份报告：失败后代码用 `fake_llm.review_scores` 的 70~100 固定
假分顶替，并置 `model_degraded` 把闸门判死。**一个真实的 6 分制判决被一个假
70 分顶掉**，两边的量纲和形状同时错位。

这里锁四件事：

1. 日志里那份真实返回能直接解析（形状宽容）。
2. 十维分制自动换算成千分制，`total_score` 缺失时按均值补——只做聚合，不编造。
3. 不可解析时如实报「没评过」，绝不用假分数冒充。
4. 提示词本身必须包含 JSON 契约，否则模型还得靠猜。
"""

from __future__ import annotations

import json

from app.services.render import (
    REVIEW_DIMENSIONS,
    REVIEWER_JSON_CONTRACT,
    ReviewScores,
    _coerce_review_scores,
)

#: 2026-12-13 第 1 章 Reviewer 节点的真实返回（ipynb/jsonl 原文，已脱敏到结构）。
#: 保留它而不是自己编一个，是因为**这份具体形状**正是打穿校验的那一份。
REAL_MODEL_OUTPUT = {
    "chapter_review": {
        "word_count": 3552,
        "scores": {
            "hook": {"score": 8, "verdict": "达标偏优", "evidence": ["钩子由本章选择直接造成"], "deductions": []},
            "emotion_fit": {"score": 7, "verdict": "基调统一", "evidence": [], "deductions": []},
            "pacing": {"score": 6, "verdict": "前段循环冗余", "evidence": [], "deductions": []},
            "payoff_density": {"score": 6, "verdict": "增量偏薄", "evidence": [], "deductions": []},
            "ooc": {"score": 6, "verdict": "台词同质化", "evidence": [], "deductions": []},
            "water": {"score": 6, "verdict": "约一成可压缩", "evidence": [], "deductions": []},
            "pov": {"score": 7, "verdict": "基本稳定", "evidence": [], "deductions": []},
        },
        "key_issues": ["结尾在「念到第」硬截断", "teeth 英文残留"],
        "revision_priority": ["P0：重写结尾三行"],
        "overall": {"grade": "B", "summary": "结构成立，表达层拖后腿。"},
    }
}


class TestRealModelOutputIsCoerced:
    def test_the_logged_output_parses_instead_of_being_discarded(self):
        scores = _coerce_review_scores(json.loads(json.dumps(REAL_MODEL_OUTPUT)))
        assert scores is not None, "日志里那份真实评审必须能解析，不许整份丢弃"

    def test_ten_point_scale_is_converted_to_percent(self):
        scores = _coerce_review_scores(json.loads(json.dumps(REAL_MODEL_OUTPUT)))
        # 模型给的是 8/7/6/6/6/6/7，十维分制 → 80/70/60/60/60/60/70
        assert scores.dimensions.hook == 80.0
        assert scores.dimensions.pacing == 60.0
        assert scores.dimensions.pov == 70.0

    def test_missing_total_score_is_the_mean_not_a_fabricated_number(self):
        scores = _coerce_review_scores(json.loads(json.dumps(REAL_MODEL_OUTPUT)))
        # (80+70+60+60+60+60+70)/7 = 65.714… → 65.7
        assert scores.total_score == 65.7

    def test_the_real_grade_is_kept_for_the_author(self):
        scores = _coerce_review_scores(json.loads(json.dumps(REAL_MODEL_OUTPUT)))
        assert scores.hard_checks["review_grade"] == "B"
        assert scores.text_checks["key_issues"][0].startswith("结尾在")

    def test_the_coerced_score_is_not_the_fake_pipeline_range(self):
        """假分数恒在 70~100。65.7 不在这个区间，证明没走 fake 顶替那条路。"""
        scores = _coerce_review_scores(json.loads(json.dumps(REAL_MODEL_OUTPUT)))
        assert scores.total_score < 70.0


class TestShapeVariants:
    def test_flat_percent_scores_are_taken_as_is(self):
        payload = {
            "chapter_review": {
                "scores": {k: 85 for k in REVIEW_DIMENSIONS},
                "total_score": 85,
            }
        }
        scores = _coerce_review_scores(payload)
        assert scores is not None
        assert scores.dimensions.hook == 85.0
        assert scores.total_score == 85.0

    def test_direct_review_scores_shape_still_validates(self):
        """旧形状（dimensions + total_score）不能被新的宽容逻辑弄坏。"""
        payload = {
            "dimensions": {k: 80.0 for k in REVIEW_DIMENSIONS},
            "total_score": 80.0,
        }
        scores = _coerce_review_scores(payload)
        assert scores is not None
        assert scores.total_score == 80.0

    def test_string_scores_and_slash_notation_are_parsed(self):
        payload = {"scores": {k: "8/10" for k in REVIEW_DIMENSIONS}}
        scores = _coerce_review_scores(payload)
        assert scores is not None
        assert scores.dimensions.hook == 80.0

    def test_total_score_given_as_object_is_unwrapped(self):
        payload = {
            "scores": {k: 8 for k in REVIEW_DIMENSIONS},
            "total_score": {"score": 8},
        }
        scores = _coerce_review_scores(payload)
        assert scores is not None
        assert scores.total_score == 80.0


class TestUnparseableIsReportedAsUnreviewed:
    def test_missing_dimension_returns_none(self):
        partial = {"scores": {k: 8 for k in REVIEW_DIMENSIONS[:-1]}}
        assert _coerce_review_scores(partial) is None

    def test_no_scores_key_returns_none(self):
        assert _coerce_review_scores({"key_issues": ["x"]}) is None
        assert _coerce_review_scores(None) is None
        assert _coerce_review_scores("not json") is None

    def test_non_numeric_score_returns_none(self):
        payload = {"scores": {**{k: 8 for k in REVIEW_DIMENSIONS}, "hook": "很高"}}
        assert _coerce_review_scores(payload) is None


class TestPromptCarriesTheContract:
    def test_contract_lists_every_dimension(self):
        for dim in REVIEW_DIMENSIONS:
            assert f'"{dim}"' in REVIEWER_JSON_CONTRACT

    def test_contract_declares_percent_scale_and_total_score(self):
        assert "total_score" in REVIEWER_JSON_CONTRACT
        assert "0~100" in REVIEWER_JSON_CONTRACT

    def test_contract_shape_matches_what_the_validator_accepts(self):
        """契约里写的 key 必须真的能过校验——两份定义不许再各说各话。"""
        sample: dict = {"chapter_review": {"scores": {}, "total_score": 70}}
        for dim in REVIEW_DIMENSIONS:
            assert f'"{dim}"' in REVIEWER_JSON_CONTRACT
            sample["chapter_review"]["scores"][dim] = 70
        assert _coerce_review_scores(sample) is not None
        # 契约里的维度集合必须与校验器读的维度集合完全一致
        assert set(REVIEW_DIMENSIONS) == set(ReviewScores.model_fields["dimensions"].annotation.model_fields)
