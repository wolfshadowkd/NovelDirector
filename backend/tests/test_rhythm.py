"""节奏温控器：把契约里的「节奏纪律」变成可执行的计数。

这组测试钉住四件事：

1. 三个计数由图上的事件序列派生，而不是存进快照；
2. 「连续两次规则攻防 → 下一回合提醒换轨」「连续两次纯受压 → 必须给翻盘」
   这两条提醒真的会出现在提示词里；
3. 没有值得提醒的项时不贴空壳；
4. 没有任何已提交事件时，用上一批方案作参考而不是误报。
"""

from __future__ import annotations

from app.services.rhythm import (
    RhythmState,
    classify_track,
    derive_rhythm,
    is_pure_pressure,
    rhythm_block,
)


def test_rule_combat_text_is_classified_as_rule_track():
    assert classify_track("用守则第二条第 3 款扣住柜台，逼判定改判") == "rule_combat"


def test_social_text_is_classified_as_social_track():
    assert classify_track("邻居开始改口叫他「许哥」，街坊托他帮个忙") == "status_social"


def test_neutral_text_stays_none():
    assert classify_track("楼道很安静，没人说话") == "none"


def test_rule_wins_when_both_hints_present():
    """规则流作品里口碑线常是规则攻防的副产品，同时命中时按规则算。"""
    assert classify_track("拆了守则，顺带挣回一点面子") == "rule_combat"


def test_pure_pressure_needs_a_cost_and_no_relief():
    option = {
        "title": "硬抗",
        "turn_beat_outline": ["被扣住", "丢了工牌"],
        "risk_or_cost": "失去时间",
    }
    assert is_pure_pressure(option) is True


def test_relief_out_is_not_pure_pressure():
    option = {
        "title": "荒诞解构",
        "turn_beat_outline": ["将计就计，反将一军"],
        "risk_or_cost": "丢了一张票",
    }
    assert is_pure_pressure(option) is False


def test_events_drive_all_three_counters():
    events = [
        {"summary": "拆守则第一条", "track": "rule_combat", "pure_pressure": False},
        {"summary": "被扣下，丢了工牌", "track": "none", "pure_pressure": True},
        {"summary": "又被罚", "track": "none", "pure_pressure": True, "seeded_sidechar": True},
        {"summary": "楼道很安静", "track": "none", "pure_pressure": False},
    ]
    state = derive_rhythm(events)
    # 最后一次「兑现」发生在第 1 个事件；后面都是受压，不改变 last_payoff_track
    assert state.last_payoff_track == "rule_combat"
    assert state.consecutive_pressure_turns == 0
    # 第 3 个事件埋了种子，之后又过了一个事件还没埋 → 1
    assert state.events_since_sidechar_seed == 1
    assert state.events_observed == 4


def test_consecutive_pressure_accumulates_to_the_end():
    events = [
        {"summary": "被扣下，丢了工牌", "pure_pressure": True},
        {"summary": "被罚，受伤", "pure_pressure": True},
    ]
    state = derive_rhythm(events)
    assert state.consecutive_pressure_turns == 2
    assert state.needs_relief_out is True


def test_no_events_uses_option_turns_as_hint():
    state = derive_rhythm(
        [],
        turns=[{"title": "拆守则"}, {"title": "街坊改口叫他许哥"}],
    )
    assert state.last_payoff_track == "rule_combat"
    assert state.events_observed == 0


def test_block_is_empty_when_nothing_needs_attention():
    assert rhythm_block(None) == ""
    assert rhythm_block(RhythmState()) == ""
    assert rhythm_block(derive_rhythm([{"summary": "平静的一天", "track": "none"}])) == ""


def test_block_asks_for_track_switch_after_rule_combat():
    block = rhythm_block(derive_rhythm([{"summary": "拆守则第一条", "track": "rule_combat"}]))
    assert "口碑 / 身份" in block


def test_block_demands_a_relief_out_after_two_pressured_turns():
    block = rhythm_block(
        derive_rhythm(
            [
                {"summary": "被扣下，丢了工牌", "pure_pressure": True},
                {"summary": "被罚，受伤", "pure_pressure": True},
            ]
        )
    )
    assert "荒诞" in block and "翻" in block


def test_block_reminds_to_seed_a_sidechar_after_two_events():
    block = rhythm_block(
        derive_rhythm(
            [
                {"summary": "平静", "track": "none"},
                {"summary": "平静", "track": "none"},
            ]
        )
    )
    assert "被坑配角" in block
