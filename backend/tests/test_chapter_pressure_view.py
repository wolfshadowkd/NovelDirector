"""L1 压力包：生成了、存了，却在加载时被丢掉。

## 事故

`plan_snapshot["chapters"][i]["pressure"]` 里明明有完整的对抗结构（对手 / 代价 /
倒计时 / 升级阶梯），但 `_load_chapter_and_blueprint` 是**逐字段重建**
`ChapterBlueprint` 的，重建清单里没有 `pressure`。于是：

    ctx["blueprint"].pressure is None
      → _chapter_pressure_for() 返回 None
      → build_l2_block() 返回 ""            Director 拿不到【本回合的牌】
      → validate_matrix() 不跑              三案不再受"不许重复打牌"约束
      → record_pressure() 不记账            spent 永远空，代价螺旋不转
      → 界面无数据可显示                     只剩一段静态说明文字

四处静默失效，没有任何一处报错。这份测试盯的就是"重建时漏字段"这个动作。
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from app.schemas.pressure import (
    Antagonist,
    ChapterPressure,
    Clock,
    ClockState,
    CostEntry,
    EscalationStep,
    KillRule,
    PressureCanon,
    SpentMaterial,
)
from app.services import chapter_execution as ce
from app.services.chapter_execution import _pressure_pack_view


def _canon() -> PressureCanon:
    return PressureCanon(
        genre_kill_rules=[
            KillRule(
                threat="规则下发",
                how_it_kills="未完成选择者被逐条收走记忆",
                how_to_survive="在下发前做出具体选择",
                tell="指尖发麻",
            )
        ],
        antagonists=[
            Antagonist(
                antagonist_id="ant_01",
                name="规则系统（条文墙）",
                want="保持条文完整与下发秩序",
                method_pool=["正面拦截", "断退路"],
            )
        ],
        clock_pool=[
            Clock(
                clock_id="clk_01",
                name="每日规则下发倒计时",
                total_hours=24,
                visible_signal="字体从灰变白",
                on_expire="第一条规则下发",
            )
        ],
        active_clock_id="clk_01",
        cost_table=[
            CostEntry(cost_id="cost_01", action="做出具体选择", cost="收走一条具体记忆"),
            CostEntry(cost_id="cost_02", action="说出名字", cost="该记忆被永久收走"),
        ],
        escalation_ladder=[
            EscalationStep(level=1, trigger="代价耗尽", new_pressure="门判定窗口缩短", new_cost="门锁死"),
            EscalationStep(level=2, trigger="仍未推进", new_pressure="加收额外条款", new_cost="失去身份牌"),
        ],
    )


def _pressure(spent: list[SpentMaterial] | None = None) -> ChapterPressure:
    return ChapterPressure(
        chapter_no=1,
        active_antagonist_id="ant_01",
        antagonist_intent="要求林一舟在下发前做出具体选择",
        clock_state=ClockState(
            clock_id="clk_01",
            name="每日规则下发倒计时",
            remaining=1.5,
            visible_signal="字体从灰变白",
            on_expire="第一条规则下发",
        ),
        available_costs=[
            CostEntry(cost_id="cost_01", action="做出具体选择", cost="收走一条具体记忆", irreversible=True),
            CostEntry(cost_id="cost_02", action="说出名字", cost="该记忆被永久收走"),
        ],
        required_material=["条文墙", "身份牌"],
        escalation_ladder=_canon().escalation_ladder,
        spent=list(spent or []),
    )


# ---------------------------------------------------------------------------
# 1. 视图映射
# ---------------------------------------------------------------------------


def test_no_pressure_yields_no_view():
    assert _pressure_pack_view(None, None) is None


def test_view_names_the_antagonist_and_its_want():
    """界面要显示名字，不是 `ant_01`。作者看不懂内部主键，模型还会把它抄进正文。"""
    view = _pressure_pack_view(_pressure(), _canon())
    assert view is not None
    assert view.antagonist_name == "规则系统（条文墙）"
    assert view.antagonist_want == "保持条文完整与下发秩序"
    assert view.antagonist_intent.startswith("要求林一舟")


def test_view_keeps_the_id_when_the_canon_cannot_name_it():
    """认不出就退回 id，不猜一个名字出来——猜错比显示主键更糟。"""
    view = _pressure_pack_view(_pressure(), None)
    assert view is not None
    assert view.antagonist_name == "ant_01"


def test_view_carries_the_clock_with_its_full_scale():
    """`ClockState` 只有 remaining，没有总量；没有总量的进度条画不出比例。"""
    view = _pressure_pack_view(_pressure(), _canon())
    assert view is not None
    assert view.clock is not None
    assert view.clock.name == "每日规则下发倒计时"
    assert view.clock.remaining == pytest.approx(1.5)
    assert view.clock.total_hours == pytest.approx(24.0)


def test_view_marks_spent_costs_instead_of_hiding_them():
    """打过的牌要留在表里划掉：作者要能看出"还剩几张"，隐藏就看不出来了。"""
    view = _pressure_pack_view(
        _pressure([SpentMaterial(turn_no=1, actor="规则系统", method="正面拦截", cost="收走一条具体记忆")]),
        _canon(),
    )
    assert view is not None
    by_id = {c.cost_id: c for c in view.costs}
    assert by_id["cost_01"].spent is True
    assert by_id["cost_02"].spent is False
    assert len(view.costs) == 2, "打过的牌不能被过滤掉"
    assert view.spent[0].turn_no == 1


def test_view_points_at_the_next_escalation_step():
    view = _pressure_pack_view(_pressure(), _canon())
    assert view is not None
    assert view.next_escalation is not None
    assert view.next_escalation.level == 1
    assert view.next_escalation.new_pressure == "门判定窗口缩短"
    assert len(view.escalation_ladder) == 2


def test_view_reports_exhaustion_only_when_nothing_is_left():
    """牌打完 + 阶梯用尽才算耗尽。还剩一张牌就不是，界面不该报红。"""
    both_spent = [
        SpentMaterial(turn_no=1, actor="a", method="m", cost="收走一条具体记忆"),
        SpentMaterial(turn_no=2, actor="a", method="m", cost="该记忆被永久收走", escalated=True),
        SpentMaterial(turn_no=3, actor="a", method="m", cost="门锁死", escalated=True),
    ]
    cp = _pressure(both_spent)
    view = _pressure_pack_view(cp, _canon())
    assert view is not None
    assert view.exhausted is True

    one_left = _pressure(both_spent[:2])
    view2 = _pressure_pack_view(one_left, _canon())
    assert view2 is not None
    assert view2.exhausted is False, "还剩一张牌就不算耗尽"


# ---------------------------------------------------------------------------
# 2. 加载路径必须把 pressure 带回来（这条是真正的回归）
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_loading_a_chapter_keeps_the_pressure_pack(monkeypatch):
    """`_load_chapter_and_blueprint` 逐字段重建蓝图，漏传 pressure 就整套 L1 静默失效。"""
    chapter_row = {"id": "ch1", "chapter_no": 1, "title": "第一章", "project_title": "火锅"}
    plan_row = {
        "plan_snapshot": {
            "chapters": [
                {
                    "chapter_no": 1,
                    "working_title": "第一章 条文墙",
                    "chapter_goal": "读出倒计时",
                    "entry_premise": "他站在条文墙前",
                    "active_conflict_and_pressure": "规则即将下发",
                    "target_word_count": 2800,
                    "estimated_turns": 3,
                    "waypoints": [
                        {"waypoint_id": f"wp_1_{i}", "order": i, "objective": f"第{i}件事"}
                        for i in (1, 2, 3)
                    ],
                    "gravity_pull": {"advance_thread_ids": ["thread_01"]},
                    "exit_hook": {"hook_type": "cliffhanger", "hook_target": "倒计时只剩 40 分钟"},
                    "director_freedom_space": "怎么读条文",
                    "pressure": _pressure().model_dump(mode="json"),
                }
            ]
        }
    }

    calls: list[str] = []

    async def fake_fetch_one(_session, sql, **_kwargs):
        calls.append(sql)
        return chapter_row if "FROM chapters c" in sql else plan_row

    monkeypatch.setattr(ce, "fetch_one", fake_fetch_one)

    _chapter, blueprint = await ce._load_chapter_and_blueprint(AsyncMock(), "p1", "ch1")

    assert blueprint.pressure is not None, "压力包在加载时被丢掉了"
    assert blueprint.pressure["antagonist_intent"].startswith("要求林一舟")
    assert len(blueprint.pressure["available_costs"]) == 2


@pytest.mark.asyncio
async def test_a_chapter_without_pressure_still_loads(monkeypatch):
    """旧数据没有 pressure 字段，不能因此让整章打不开。"""
    chapter_row = {"id": "ch1", "chapter_no": 1, "title": "第一章", "project_title": "火锅"}
    plan_row = {
        "plan_snapshot": {
            "chapters": [
                {
                    "chapter_no": 1,
                    "waypoints": [
                        {"waypoint_id": f"wp_1_{i}", "order": i, "objective": f"第{i}件事"}
                        for i in (1, 2, 3)
                    ],
                    "gravity_pull": {"advance_thread_ids": ["t1"]},
                    "exit_hook": {"hook_type": "cliffhanger", "hook_target": "悬念"},
                }
            ]
        }
    }

    async def fake_fetch_one(_session, sql, **_kwargs):
        return chapter_row if "FROM chapters c" in sql else plan_row

    monkeypatch.setattr(ce, "fetch_one", fake_fetch_one)

    _chapter, blueprint = await ce._load_chapter_and_blueprint(AsyncMock(), "p1", "ch1")
    assert blueprint.pressure is None


def test_view_marks_a_card_spent_by_id_even_when_the_text_differs():
    """账本记的是模型那句话，牌面显示的是代价表那句话。

    只比文本会让界面自相矛盾：上面写着"已打 1"，下面两张牌却都亮着。
    实测 2026-11-26 第 1 章就是这样——作者会以为记账坏了。
    """
    view = _pressure_pack_view(
        _pressure(
            [
                SpentMaterial(
                    turn_no=1,
                    actor="规则系统（条文墙）",
                    method="正面拦截",
                    cost="选择越具体收走的记忆越少（模型措辞）",
                    cost_id="cost_01",
                )
            ]
        ),
        _canon(),
    )
    assert view is not None
    by_id = {c.cost_id: c for c in view.costs}
    assert by_id["cost_01"].spent is True
    assert by_id["cost_02"].spent is False
