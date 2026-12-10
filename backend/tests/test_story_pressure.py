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
                aftermath_hook="刀疤一死，拾荒队收到风声，当晚就来收编他的地盘",
                patron_id="ant_02",
            ),
            Antagonist(
                antagonist_id="ant_02",
                name="拾荒队",
                want="抢占避难所入口",
                method_pool=["提前设伏", "制造假象"],
                resource="外围情报网",
                weakness="内部不团结",
                aftermath_hook="拾荒队被挡回去后，会往城里放出消息，引来更大的队伍",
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

    # 只剩 1 条可用代价 → 追加一张升级牌，而不是把它换掉。
    # 换掉的后果是牌池从 1 张变 1 张：三个方案只能全填同一个 id，必然判同构。
    free, step = next_available(cp)
    assert step is not None
    assert step.level == 1
    assert [c.cost for c in free] == ["暴露藏身点", "放弃物资"]
    assert free[-1].cost_id == "esc_1"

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


def test_matrix_does_not_punish_a_cost_collision_the_pool_makes_unavoidable():
    """牌只有 2 张时，三案必然有两案用同一张牌——这不是同构。

    回归（2026-12-08 01:21）：`build_l2_block` 明说「不要试图让三案各用一个
    不同的 id，改用锚点或状态增量区分」，`validate_matrix` 却仍把 cost 算进
    「相同」，于是 actor/method 都不同的 A/C 照样被判同构、回灌重试。
    指令与校验互相矛盾，第一次生成必然白等两分半。
    """
    cp = _chapter(["cost_01", "cost_02"])
    a = _Opt("A", "刀疤", "正面拦截", "忘记顾言的名字", "备用电源被抢走")
    b = _Opt("B", "拾荒队", "提前设伏", "暴露藏身点", "拾荒队接管入口")
    c = _Opt("C", "断电", "延迟兑现", "忘记顾言的名字", "全楼陷入黑暗")
    # A/C 共用 cost_01 的代价文本，但拦的人与拦法都不同。
    assert validate_matrix([a, b, c], cp) == []


def test_matrix_still_rejects_identical_actor_and_method_when_the_pool_is_short():
    """牌不够只能放过「代价撞车」，不能放过「拦法一样」。"""
    cp = _chapter(["cost_01", "cost_02"])
    a = _Opt("A", "刀疤", "正面拦截", "忘记顾言的名字", "备用电源被抢走")
    b = _Opt("B", "刀疤", "正面拦截", "暴露藏身点", "拾荒队接管入口")
    c = _Opt("C", "断电", "延迟兑现", "放弃物资", "全楼陷入黑暗")
    errs = validate_matrix([a, b, c], cp)
    assert any("同构选项" in e for e in errs)
    assert any("只有 2 张代价牌" in e for e in errs)


def test_matrix_counts_the_cost_dimension_again_when_cards_are_plentiful():
    """牌够三案各用一张时，代价撞车仍然是问题——这条不能被上一条放宽掉。"""
    cp = _chapter(["cost_01", "cost_02", "cost_03"])
    a = _Opt("A", "刀疤", "正面拦截", "忘记顾言的名字", "备用电源被抢走")
    b = _Opt("B", "刀疤", "提前设伏", "忘记顾言的名字", "拾荒队接管入口")
    c = _Opt("C", "断电", "延迟兑现", "放弃物资", "全楼陷入黑暗")
    errs = validate_matrix([a, b, c], cp)
    assert any("actor/method/cost 里有 2 项相同" in e for e in errs)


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


def test_l2_block_tells_the_model_where_the_cost_id_goes():
    """只列「- cost_01：忘记顾言的名字」时，模型会把描述抄进 cost、把 cost_id 留空。

    引擎按 id 判"是不是付了不同的代价"，于是三案在它眼里都是 reversible，判同构、
    回灌、再同构——2026-11-26 的两次打回就是这么来的。牌面必须把 id 的用法说到
    没有解释空间。
    """
    block = build_l2_block(_chapter(), _canon())
    assert "cost_paid.cost_id" in block
    assert "cost_01" in block
    assert "不同的 id" in block


def test_l2_block_skips_the_cost_id_note_when_no_card_is_left():
    """牌打完了就不该再叮嘱填 id——那时提示词里根本没有 id 可填。"""
    from app.schemas.pressure import SpentMaterial

    cp = _chapter(costs=["cost_01", "cost_02"])
    cp.escalation_ladder = []
    cp.spent = [
        SpentMaterial(turn_no=1, actor="刀疤", method="正面拦截", cost=c.cost)
        for c in cp.available_costs
    ]

    block = build_l2_block(cp, _canon())
    assert "本回合无剩余代价" in block
    assert "cost_paid.cost_id" not in block


# ---------------------------------------------------------------------------
# 消耗账必须能按 id 对上：只比文本等于没判重
# ---------------------------------------------------------------------------


def test_is_spent_matches_by_cost_id_even_when_the_text_differs():
    """Director 写进 `cost_paid.cost` 的是它自己那句话，和代价表文案对不上。

    2026-11-26 的线上账本：`spent` 记了一笔「选择越具体收走的记忆越少」，
    代价表里存的是「选择越具体，收走的记忆越少」——只比文本，两个字符串
    永远不相等，于是同一张牌每回合都能再打一遍，"不许重复"形同虚设。
    """
    from app.schemas.pressure import SpentMaterial

    cp = _chapter(costs=["cost_01", "cost_02"])
    cp.spent = [
        SpentMaterial(
            turn_no=1,
            actor="刀疤",
            method="正面拦截",
            cost="选择越具体收走的记忆越少（模型自己写的措辞）",
            cost_id="cost_01",
        )
    ]
    card = cp.available_costs[0]
    assert card.cost != cp.spent[0].cost, "文本本来就不该相等"
    assert cp.is_spent("刀疤", "正面拦截", card.cost, card.cost_id) is True


def test_is_spent_treats_star_as_a_wildcard():
    """`is_spent(actor, "*", cost)` 的本意是"谁打的都算"。

    旧实现拿 `"*"` 当字面量比，`s.method == "*"` 恒为假——这一层过滤从来没
    生效过，全靠后面按 cost 文本兜住。
    """
    from app.schemas.pressure import SpentMaterial

    cp = _chapter(costs=["cost_01", "cost_02"])
    cp.spent = [
        SpentMaterial(turn_no=1, actor="刀疤", method="断退路", cost="忘记顾言的名字", cost_id="cost_01")
    ]
    assert cp.is_spent("刀疤", "*", "忘记顾言的名字", "cost_01") is True
    assert cp.is_spent("刀疤", "正面拦截", "忘记顾言的名字", "cost_01") is False


def test_next_available_drops_a_card_spent_by_id():
    """打过的牌必须从"还能打"里消失，否则矩阵会一直给同一张。"""
    from app.services.story_pressure import next_available, record

    # 三张牌：打掉一张还剩两张，才够组成矩阵（不足两张会走升级阶梯）
    cp = _chapter(costs=["cost_01", "cost_02", "cost_03"])
    first = cp.available_costs[0]
    record(cp, turn_no=1, actor="刀疤", method="正面拦截", cost="模型自己写的措辞", cost_id=first.cost_id)

    free, _step = next_available(cp)
    assert all(c.cost_id != first.cost_id for c in free), "打过的牌还在池子里"
    assert [c.cost_id for c in free] == ["cost_02", "cost_03"]


def test_record_does_not_double_count_the_same_card():
    from app.services.story_pressure import record

    cp = _chapter(costs=["cost_01", "cost_02"])
    record(cp, turn_no=1, actor="刀疤", method="正面拦截", cost="A", cost_id="cost_01")
    # 同一个 (actor, method) 下同一张牌再打一次，不算两次消耗
    record(cp, turn_no=2, actor="刀疤", method="正面拦截", cost="B", cost_id="cost_01")
    assert len(cp.spent) == 1


def test_l2_block_says_the_deck_is_short_instead_of_demanding_three_ids():
    """只剩一张常规牌 + 一张升级牌时，牌面不能要求"三案各用一个不同 id"。"""
    from app.schemas.pressure import SpentMaterial
    from app.services.story_pressure import record as record_spent

    cp = _chapter(costs=["cost_01", "cost_02"])
    record_spent(cp, turn_no=1, actor="刀疤", method="正面拦截", cost="X", cost_id="cost_02")

    block = build_l2_block(cp, _canon())
    assert "esc_1" in block, "升级牌必须出现在牌面上，否则模型只能用剩下那一张"
    assert "只有 2 张牌" in block
    assert "不要试图让三案各用一个不同的 id" in block
    assert "追加" in block
