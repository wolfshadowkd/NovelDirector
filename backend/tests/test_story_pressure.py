"""三层压力体系（v4.0 P0-2）的验收测试。

对应改造方案 §5.11 的验收门槛：
- `validate_canon` / `validate_chapter_pressure` 全部 0 错误
- 同一章内 `spent` 无重复三元组
- 牌打完后必须升级（不能重复），阶梯用完必须抛 `PressureExhausted`
- Director 三案的 (actor, method, cost) 两两至少 2 项不同
"""

from __future__ import annotations

import pytest

from app.schemas.execution_v3 import CostPaidV3, DivergenceV3, OppositionV3
from app.schemas.pressure import (
    Antagonist,
    Clock,
    CostEntry,
    EscalationStep,
    KillRule,
    PressureCanon,
    PressureExhausted,
)
from app.services.story_pressure import (
    advance_clock,
    build_l2_block,
    next_available,
    parse_chapter_pressure,
    record,
    validate_canon,
    validate_chapter_pressure,
    validate_matrix,
)


def _canon() -> PressureCanon:
    return PressureCanon(
        genre_kill_rules=[
            KillRule(
                rule_id="kr_01",
                threat="感染者",
                how_it_kills="循声围拢，三分钟内封死出口",
                how_to_survive="熄灯贴墙，屏住呼吸",
                tell="铁皮先响三下",
            ),
            KillRule(
                rule_id="kr_02",
                threat="断电",
                how_it_kills="电子锁全部失效，门关不上",
                how_to_survive="手动插销",
                tell="走廊灯每十分钟暗一格",
            ),
        ],
        antagonists=[
            Antagonist(
                antagonist_id="ant_01",
                name="刀疤",
                want="抢走备用电源",
                method_pool=["正面拦截", "断退路"],
                resource="七个人两条枪",
                weakness="怕火",
            ),
            Antagonist(
                antagonist_id="ant_02",
                name="拾荒队",
                want="抢占避难所入口",
                method_pool=["提前设伏", "制造假象"],
                resource="外围情报网",
                weakness="内部不团结",
            ),
        ],
        clock_pool=[
            Clock(
                clock_id="clk_01",
                name="断电倒计时",
                total_hours=6,
                visible_signal="走廊灯每十分钟暗一格",
                on_expire="备用电源烧毁，所有电子锁失效",
            ),
            Clock(
                clock_id="clk_02",
                name="氧气倒计时",
                total_hours=10,
                visible_signal="呼吸声变粗",
                on_expire="全员窒息",
            ),
        ],
        active_clock_id="clk_01",
        cost_table=[
            CostEntry(cost_id="cost_01", action="使用机制", cost="忘记顾言的名字", irreversible=True),
            CostEntry(cost_id="cost_02", action="救人", cost="暴露藏身点"),
            CostEntry(cost_id="cost_03", action="撒谎", cost="失去苏晴信任"),
        ],
        location_refs=["loc_01", "loc_02", "loc_03"],
        escalation_ladder=[
            EscalationStep(level=1, trigger="代价耗尽", new_pressure="断电提前两小时", new_cost="放弃物资"),
            EscalationStep(level=2, trigger="未推进", new_pressure="第二对手到场", new_cost="暴露藏身点"),
        ],
    )


def _chapter(costs: list[str] | None = None):
    return parse_chapter_pressure(
        {
            "active_antagonist_id": "ant_01",
            "antagonist_intent": "抢走备用电源",
            "available_costs": costs or ["cost_01", "cost_02"],
            "required_material": ["手电筒", "冷柜", "铁门"],
        },
        canon=_canon(),
        chapter_no=1,
    )


def test_canon_and_chapter_pass_validation():
    canon = _canon()
    assert validate_canon(canon, known_locations={"loc_01", "loc_02", "loc_03"}) == []
    assert validate_chapter_pressure(_chapter(), canon) == []


def test_canon_rejects_single_antagonist_and_one_clock():
    canon = _canon()
    canon.antagonists = canon.antagonists[:1]
    canon.clock_pool = canon.clock_pool[:1]
    errs = validate_canon(canon)
    assert any("第 2 章会无牌可打" in e for e in errs)
    assert any("倒计时少于 2 个" in e for e in errs)


def test_canon_rejects_vague_antagonist_fields():
    canon = _canon()
    canon.antagonists[0].want = "未知的东西"
    assert any("want 空泛" in e for e in validate_canon(canon))


def test_short_chinese_names_are_not_vague():
    """`刀疤` 两个字是好名字。方案原文的 len<4 在中文语境下会把所有人名判死。"""
    canon = _canon()
    assert canon.antagonists[0].name == "刀疤"
    assert validate_canon(canon) == []


def test_spent_is_deduped_and_forces_escalation():
    canon = _canon()
    cp = _chapter(["cost_01", "cost_02"])

    record(cp, turn_no=1, actor="刀疤", method="正面拦截", cost="忘记顾言的名字")
    record(cp, turn_no=1, actor="刀疤", method="正面拦截", cost="忘记顾言的名字")
    assert len(cp.spent) == 1, "同一张牌打两次不算两次消耗"

    # 只剩 1 条可用代价 → 必须升级，而不是重复
    free, step = next_available(cp)
    assert step is not None
    assert step.level == 1
    assert [c.cost for c in free] == ["放弃物资"]

    record(cp, turn_no=2, actor="刀疤", method="断退路", cost="放弃物资", escalated=True)
    free, step = next_available(cp)
    assert step is not None and step.level == 2

    record(cp, turn_no=3, actor="刀疤", method="断退路", cost="暴露藏身点", escalated=True)
    with pytest.raises(PressureExhausted):
        next_available(cp)


def test_clock_expiry_switches_to_next_clock_and_reports_event():
    canon = _canon()
    cp = _chapter()
    cp, event = advance_clock(cp, canon, 3)
    assert event is None
    assert cp.clock_state.remaining == pytest.approx(3)

    cp, event = advance_clock(cp, canon, 3.5)
    assert event and "备用电源烧毁" in event
    assert cp.expired_clocks == ["clk_01"]
    assert cp.clock_state.clock_id == "clk_02"


def test_parse_chapter_pressure_keeps_spent_on_regenerate():
    canon = _canon()
    cp = _chapter()
    record(cp, turn_no=1, actor="刀疤", method="正面拦截", cost="忘记顾言的名字")

    refreshed = parse_chapter_pressure(
        {
            "active_antagonist_id": "ant_01",
            "available_costs": ["cost_03", "cost_02"],
            "required_material": ["手电筒", "冷柜", "铁门"],
        },
        canon=canon,
        chapter_no=1,
        previous=cp,
    )
    assert len(refreshed.spent) == 1, "重出压力包必须沿用已消耗记录，否则又从第一张牌开始打"


class TestModelOutputAliases:
    """模型换键名不算缺字段（2026-11-25 线上事故的复刻）。

    那一次的原始输出是：
        {"active_antagonist_id": "ant_02_patch_logic",
         "clock_remaining_hours": 72,
         "available_cost_ids": ["cost_01"],
         "escalation": [...]}
    解析器只认 `available_costs` / `clock_state` / `escalation_ladder`，于是
    「本章可用代价 0 条」× 3 章，重试三轮，作者等了 9 分钟拿到 422。
    """

    def _raw(self) -> dict:
        return {
            "active_antagonist_id": "ant_02_patch_logic",
            "antagonist_intent": "把主角逼回站台深处",
            "clock_remaining_hours": 72,
            "available_cost_ids": ["cost_01"],
            "required_material": ["手电筒", "冷柜", "铁门"],
            "escalation": [
                {"level": 1, "trigger": "理智见底", "new_pressure": "封锁出口", "new_cost": "cost_03"}
            ],
        }

    def test_cost_ids_alias_is_read(self):
        cp = parse_chapter_pressure(self._raw(), canon=_canon(), chapter_no=1)
        assert next(c.cost_id for c in cp.available_costs) == "cost_01"
        # 模型只给 1 条，canon 补到 2 条——不然 Director 只有一张牌
        assert len(cp.available_costs) >= 2

    def test_antagonist_id_suffix_is_normalized(self):
        cp = parse_chapter_pressure(self._raw(), canon=_canon(), chapter_no=1)
        assert cp.active_antagonist_id == "ant_02"

    def test_flat_clock_hours_becomes_clock_state(self):
        cp = parse_chapter_pressure(self._raw(), canon=_canon(), chapter_no=1)
        assert cp.clock_state.remaining == 72
        # 钟的名字/信号/到期后果要从 canon 补齐，否则读者看不见它在走
        assert cp.clock_state.visible_signal.strip()
        assert cp.clock_state.on_expire.strip()

    def test_escalation_alias_is_read_and_cost_id_turned_into_prose(self):
        cp = parse_chapter_pressure(self._raw(), canon=_canon(), chapter_no=1)
        assert cp.escalation_ladder
        assert "cost_03" not in cp.escalation_ladder[0].new_cost
        assert "失去苏晴信任" in cp.escalation_ladder[0].new_cost

    def test_full_payload_passes_validation(self):
        cp = parse_chapter_pressure(self._raw(), canon=_canon(), chapter_no=1)
        assert validate_chapter_pressure(cp, _canon()) == []

    def test_top_up_never_invents_beyond_canon(self):
        """canon 只有 3 条代价时，补出来的 id 必须都在这 3 条里。"""
        cp = parse_chapter_pressure(
            {"active_antagonist_id": "ant_01", "available_cost_ids": []},
            canon=_canon(),
            chapter_no=2,
        )
        canon_ids = {c.cost_id for c in _canon().cost_table}
        assert {c.cost_id for c in cp.available_costs} <= canon_ids


class _Opt:
    def __init__(self, oid, actor, method, cost, later):
        self.option_id = oid
        self.opposition = OppositionV3(actor=actor, method=method)
        self.cost_paid = CostPaidV3(cost=cost)
        self.divergence = DivergenceV3(three_turns_later=later)


def test_matrix_rejects_isomorphic_options():
    a = _Opt("A", "刀疤", "正面拦截", "忘记顾言的名字", "备用电源被抢走")
    b = _Opt("B", "刀疤", "正面拦截", "暴露藏身点", "备用电源被抢走")
    errs = validate_matrix([a, b])
    assert any("同构选项" in e for e in errs)
    assert any("长期分叉相同" in e for e in errs)


def test_matrix_accepts_structurally_different_options():
    a = _Opt("A", "刀疤", "正面拦截", "忘记顾言的名字", "备用电源被抢走")
    b = _Opt("B", "拾荒队", "提前设伏", "暴露藏身点", "拾荒队接管入口")
    c = _Opt("C", "断电", "延迟兑现", "放弃物资", "全楼陷入黑暗")
    assert validate_matrix([a, b, c]) == []


def test_matrix_rejects_already_spent_combination():
    canon = _canon()
    cp = _chapter()
    record(cp, turn_no=1, actor="刀疤", method="正面拦截", cost="忘记顾言的名字")
    a = _Opt("A", "刀疤", "正面拦截", "忘记顾言的名字", "备用电源被抢走")
    b = _Opt("B", "拾荒队", "提前设伏", "暴露藏身点", "拾荒队接管入口")
    errs = validate_matrix([a, b], cp)
    assert any("重复使用了已打过" in e for e in errs)


def test_l2_block_carries_cards_and_spent():
    canon = _canon()
    cp = _chapter()
    block = build_l2_block(cp, canon)
    assert "谁在拦" in block
    assert "忘记顾言的名字" in block
    assert "手电筒" in block
    assert "已打过的牌" in block


def test_l2_block_is_empty_without_pressure():
    assert build_l2_block(None, None) == ""
