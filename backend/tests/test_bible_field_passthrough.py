"""Bible 字段搬运回归（v4.0.1）。

2026-11-24 的实际故障：模型明明按提示词写了三题 `reveal_plan`（日志里三层齐全），
落库后全是 `[]`，于是第 6 步 Genesis 被自己的 Bible 闸门挡住，作者拿着"已完成"
的设定集无处下手。

根因不是模型，也不是闸门，是 `normalize_bible` 里那段**逐字段手工搬运**：
`MysteryEntry(...)` 少传了两个参数，`extra="ignore"` 之外的字段就这么静默消失了。
这和 §18-B6 是同一类 bug 的复发——加了模型字段，忘了加搬运。

所以这里不只测 `reveal_plan`，还钉了一条结构性断言：**模型上有的字段，
搬运后必须还在**。下次再往 MysteryEntry 加字段而忘了搬，这条会先红。
"""

from __future__ import annotations

import pytest

from app.schemas.contracts import MysteryEntry
from app.services.bible import normalize_bible

#: 日志里模型真实输出的形状（含"第 N 章"这种非整数写法）
RAW_MYSTERY = {
    "mystery_id": "mys_01",
    "title": "末世真相",
    "question": "末世是人为制造的吗？",
    "truth_summary": "锚点者用时间锚定技术把时间钉住，代价是好友的死亡必须发生。",
    "reveal_stage": "climax",
    "decision_deadline_chapter": "第 40 章",
    "reveal_plan": [
        "layer_01 表象：末世是自然灾害",
        "layer_02 机制：锚点者把时间钉住",
        "layer_03 代价：主角必须放弃回溯",
    ],
    "must_hide_until_reveal": ["末世是人为制造的", "锚点者的存在"],
}


def test_normalize_bible_keeps_reveal_plan():
    """本次故障的直系回归：三层揭示不许在搬运时消失。"""
    bible = normalize_bible({"mystery_registry": [RAW_MYSTERY]})
    mystery = bible.mystery_registry[0]
    assert len(mystery.reveal_plan) == 3
    assert mystery.reveal_plan[0].startswith("layer_01")


def test_normalize_bible_keeps_decision_deadline_from_prose():
    """"第 40 章"要能落成 40；落不成也不能让整份 Bible 解析失败。"""
    bible = normalize_bible({"mystery_registry": [RAW_MYSTERY]})
    assert bible.mystery_registry[0].decision_deadline_chapter == 40


def test_normalize_bible_accepts_single_string_reveal_plan():
    """模型把三层写成一段时，按行切开也比整段丢掉好。"""
    raw = {**RAW_MYSTERY, "reveal_plan": "表象：天灾\n机制：人祸\n代价：主角放弃回溯"}
    bible = normalize_bible({"mystery_registry": [raw]})
    assert bible.mystery_registry[0].reveal_plan == [
        "表象：天灾",
        "机制：人祸",
        "代价：主角放弃回溯",
    ]


def test_normalize_bible_carries_every_mystery_field():
    """结构性防线：MysteryEntry 上的每个字段，normalize_bible 都得搬。

    加字段时如果只改了 schema 没改搬运，这条会立刻失败——比等到某天
    Genesis 被闸门挡住再回头查日志便宜得多。
    """
    raw = {
        "mystery_id": "mys_99",
        "title": "标题",
        "question": "问题？",
        "truth_summary": "真相",
        # 每个字段都取一个和默认值不同的值，否则"没搬"和"搬了但恰好等于默认"
        # 分不开（reveal_stage 默认就是 mid）。
        "reveal_stage": "climax",
        "decision_deadline_chapter": 12,
        "reveal_plan": ["一层", "二层"],
        "must_hide_until_reveal": ["隐藏项"],
    }
    entry = normalize_bible({"mystery_registry": [raw]}).mystery_registry[0]
    default = MysteryEntry(mystery_id="x")
    missing = [
        name
        for name in MysteryEntry.model_fields
        if getattr(entry, name, None) == getattr(default, name, None)
        and raw.get(name) not in (None, "", [])
        and name not in ("mystery_id",)
    ]
    assert not missing, f"这些字段在搬运时被丢了：{missing}"


@pytest.mark.parametrize(
    "payload,expect_advisory",
    [
        ({"reveal_plan": []}, "reveal_plan"),
        ({"reveal_plan": ["只有一层"]}, "reveal_plan"),
        ({"reveal_plan": ["一层", "二层"], "decision_deadline_chapter": None}, ""),
    ],
)
def test_gate_treats_reveal_plan_as_advisory(payload, expect_advisory):
    """reveal_plan 缺层是提示，不是拦路——它不参与 Genesis 实例化。"""
    from app.services.quality.bible_gate import check_bible_report

    mystery = {
        "mystery_id": "mys_01",
        "reveal_stage": "mid",
        "truth_summary": "真相",
        "must_hide_until_reveal": ["不许说"],
        **payload,
    }
    report = check_bible_report({"mystery_registry": [mystery]})
    assert not any("reveal_plan" in b for b in report.blocking)
    if expect_advisory:
        assert any(expect_advisory in a for a in report.advisory)
    else:
        assert not any("reveal_plan" in a for a in report.advisory)


def test_late_mystery_without_deadline_is_advisory_only():
    """晚期谜题没写答案又没定期限：要提醒，但别拿它拦 Genesis。"""
    from app.services.quality.bible_gate import check_bible_report

    report = check_bible_report(
        {
            "mystery_registry": [
                {
                    "mystery_id": "mys_02",
                    "reveal_stage": "late",
                    "truth_summary": None,
                    "must_hide_until_reveal": ["x"],
                }
            ]
        }
    )
    assert not any("decision_deadline_chapter" in b for b in report.blocking)
    assert any("decision_deadline_chapter" in a for a in report.advisory)


def test_early_mystery_without_truth_still_blocks():
    """该拦的还得拦：前中期谜题没答案，正文只能现编。"""
    from app.services.quality.bible_gate import check_bible_report

    report = check_bible_report(
        {
            "mystery_registry": [
                {
                    "mystery_id": "mys_03",
                    "reveal_stage": "early",
                    "truth_summary": None,
                    "must_hide_until_reveal": ["x"],
                }
            ]
        }
    )
    assert any("truth_summary" in b for b in report.blocking)
