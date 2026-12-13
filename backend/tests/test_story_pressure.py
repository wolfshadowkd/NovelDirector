"""三层压力体系（v4.0 P0-2）的验收测试。

对应改造方案 §5.11 的验收门槛：
- `validate_canon` / `validate_chapter_pressure` 全部 0 错误
- 同一章内 `spent` 无重复三元组
- 牌打完后必须升级（不能重复），阶梯用完必须抛 `PressureExhausted`
- Director 三案的 (actor, method, cost) 两两至少 2 项不同
"""

from __future__ import annotations

import pytest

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
    chapter_context_text,
    next_available,
    parse_chapter_pressure,
    record,
    validate_canon,
    validate_chapter_pressure,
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


class TestUnregisteredCostIds:
    """模型自造的代价 id 不能变成界面上的牌面（2026-12-12 线上实录）。

    那一次蓝图输出的是：

        "available_cost_ids": ["cost_dangji_peie_koujian",
                               "cost_qinjiu_shangshen",
                               "cost_item_kaogudao"]

    canon 的代价表是 `cost_01..05`。旧逻辑把认不出的 id 包成
    `CostEntry(cost_id=id, action=id, cost=id)`，于是导演台上三张牌全是拼音、
    还挂着「未登记」，Director 也把这个 slug 当成"付出什么"往正文里抄。
    """

    RAW = {
        "active_antagonist_id": "ant_01",
        "available_cost_ids": [
            "cost_dangji_peie_koujian",
            "cost_qinjiu_shangshen",
            "cost_item_kaogudao",
        ],
        "required_material": ["手电筒", "冷柜", "铁门"],
    }

    def test_slug_ids_are_dropped_not_shown_as_card_text(self):
        cp = parse_chapter_pressure(self.RAW, canon=_canon(), chapter_no=1)
        ids = {c.cost_id for c in cp.available_costs}
        assert not any(i.startswith("cost_dangji") for i in ids)
        assert not any(i.startswith("cost_qinjiu") for i in ids)
        assert not any(i.startswith("cost_item") for i in ids)

    def test_slug_ids_are_replaced_from_the_canon_menu(self):
        cp = parse_chapter_pressure(self.RAW, canon=_canon(), chapter_no=1)
        canon_ids = {c.cost_id for c in _canon().cost_table}
        assert len(cp.available_costs) >= 2, "丢掉 slug 后必须补到下限，否则这一章无牌可打"
        assert {c.cost_id for c in cp.available_costs} <= canon_ids
        # 补进来的是真代价，不是空壳
        assert all(c.cost and c.cost != c.cost_id for c in cp.available_costs)

    def test_degenerate_dict_entry_is_dropped(self):
        """同一个 slug 被写进三个字段，等于没写代价。"""
        cp = parse_chapter_pressure(
            {
                "active_antagonist_id": "ant_01",
                "available_costs": [
                    {"cost_id": "cost_xx", "action": "cost_xx", "cost": "cost_xx"},
                    {"cost_id": "cost_02", "action": "救人", "cost": "暴露藏身点"},
                ],
            },
            canon=_canon(),
            chapter_no=1,
        )
        assert "cost_xx" not in {c.cost_id for c in cp.available_costs}
        assert "cost_02" in {c.cost_id for c in cp.available_costs}

    def test_unregistered_id_with_readable_text_is_kept(self):
        """id 不在 canon、但 action/cost 是人话——这条是可读的，照常保留。

        丢掉它会连带丢掉本章真正想要的代价；要丢的只是"只有 id"的那种。
        """
        cp = parse_chapter_pressure(
            {
                "active_antagonist_id": "ant_01",
                "available_costs": [
                    {
                        "cost_id": "cost_custom_01",
                        "action": "替人顶罪",
                        "cost": "在管制会名册上留一笔抹不掉的污点",
                    },
                    {"cost_id": "cost_02", "action": "救人", "cost": "暴露藏身点"},
                ],
            },
            canon=_canon(),
            chapter_no=1,
        )
        kept = next(c for c in cp.available_costs if c.cost_id == "cost_custom_01")
        assert kept.cost == "在管制会名册上留一笔抹不掉的污点"


def test_l2_block_carries_cards_and_spent():
    canon = _canon()
    cp = _chapter()
    block = build_l2_block(cp, canon)
    assert "谁在拦" in block
    assert "忘记顾言的名字" in block
    assert "已打过的牌" in block
    # 具体物不再进牌面：它是局面要素，不是"本回合必须用到的道具"
    assert "手电筒" not in block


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
    from app.services.story_pressure import record as record_spent

    cp = _chapter(costs=["cost_01", "cost_02"])
    record_spent(cp, turn_no=1, actor="刀疤", method="正面拦截", cost="X", cost_id="cost_02")

    block = build_l2_block(cp, _canon())
    assert "esc_1" in block, "升级牌必须出现在牌面上，否则模型只能用剩下那一张"
    assert "只有 2 张牌" in block
    assert "不要试图让三案各用一个不同的 id" in block
    assert "追加" in block


# ---------------------------------------------------------------------------
# 牌面按本章场地过滤（日志 d31e9d9b）
# ---------------------------------------------------------------------------
def _two_place_canon() -> PressureCanon:
    """一张属于断墙带的牌 + 一张只属于盐仓过秤房的牌。"""
    return PressureCanon(
        genre_kill_rules=[
            KillRule(
                rule_id="kr_duanqiang",
                threat="预制楼板",
                how_it_kills="先压塌道口空货箱，可走路面一寸寸收窄",
                how_to_survive="贴墙侧身，别在道心停留",
                tell="墙缝里的灰簌簌往下掉",
            ),
            KillRule(
                rule_id="kr_yancang",
                threat="盐仓过秤房铜砝码",
                how_it_kills="压住后颈，锁骨铁牌锁人，让人死不掉",
                how_to_survive="别让复秤的人叫到你的号",
                tell="登记窗的铃响一声",
            ),
        ],
        antagonists=[
            Antagonist(antagonist_id="ant_01", name="孟骝", want="搜出坐标", method_pool=["客气喊话"])
        ],
        cost_table=[
            CostEntry(cost_id="cost_01", action="硬闯", cost="肩膀裂开"),
            CostEntry(cost_id="cost_02", action="交涉", cost="欠一份人情"),
        ],
    )


CHAPTER_ONE = {
    "entry_premise": "半塌居民楼只剩断墙，秦九背着人跑进断墙带，前方窄道被落石堵了一半。",
    "active_conflict_and_pressure": "孟骝带人从断墙另一侧压过来；预制楼板随时整片塌落。",
    "chapter_goal": "他得在窄道合口前决定硬闯还是绕涵洞",
    "scene_affordances": [
        {"affordance_id": "af_exit", "kind": "exit", "label": "灰坳涵洞", "detail": "只容侧身"},
    ],
    "active_pressure": {"environmental_escalation": "预制楼板随时整片塌落，碎石越掉越快。"},
}


def test_cross_location_card_is_not_dealt():
    """第 1 章在断墙带，就不该看到盐仓过秤房的铜砝码。"""
    cp = _chapter()
    cp.active_antagonist_id = "ant_01"
    block = build_l2_block(
        cp, _two_place_canon(), chapter_text=chapter_context_text(CHAPTER_ONE)
    )

    assert "预制楼板" in block, "属于本章场地的牌必须留下"
    assert "盐仓过秤房" not in block, "别的场地的牌不许摆上桌"


def test_no_matching_card_says_so_instead_of_dealing_everything():
    """一张都不适配时明说，而不是把全书的环境牌全摆上来。"""
    cp = _chapter()
    cp.active_antagonist_id = "ant_01"
    block = build_l2_block(
        cp,
        _two_place_canon(),
        chapter_text="一间空荡的审讯室，桌上只有一盏灯。",
    )

    assert "盐仓过秤房" not in block
    assert "预制楼板" not in block
    assert "没有已登记的环境压力牌" in block


def test_without_chapter_text_the_old_behaviour_is_kept():
    """老调用点不传本章文本时保持原样——否则所有旧测试与旧章节会突然少牌。"""
    cp = _chapter()
    cp.active_antagonist_id = "ant_01"
    block = build_l2_block(cp, _two_place_canon())

    assert "预制楼板" in block and "盐仓过秤房" in block


def test_chapter_context_text_collects_in_scene_facts_only():
    """上下文只收在场事实：要素与在场压力；不收全书目标，也不收"必须出现的具体物"。"""
    text = chapter_context_text(CHAPTER_ONE)
    assert "断墙带" in text
    assert "灰坳涵洞" in text
    assert "预制楼板" in text
    assert chapter_context_text({}) == ""
