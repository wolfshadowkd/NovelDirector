"""Director 的「叙事引力」注入（v4.1 step 0 / 交互式重写 v4.2）。

背景：Director 之前只拿到 threads / foreshadows / clock，拿不到「这一章在整条弧里
要往哪走」，于是三案容易在局部好看、整体漂移。

v4.2 起幕不再带章号（`estimated_chapter_range` 已删除）：幕是「满足退出条件才算
走完」，只能按 `current` 标记来找，不再按第几章反查。这一组测试钉住四件事：

1. 能按 `current` / 显式 id 认出当前幕，章号不再参与选择；
2. arc_goal / central_tension / entry_leverage / exit_conditions 真的进了 prompt；
3. 没有 arc 数据时 prompt 里不会多出一个空标题；
4. prompt 里**不再出现**「第 1–3 章」这类章号——那是把预设剧情钉死的入口。
"""

from __future__ import annotations

import pytest

from app.services.director_v3 import (
    build_arc_gravity_block,
    build_director_user_prompt,
    resolve_active_arc,
)

ARC_01 = {
    "arc_id": "arc_01",
    "arc_name": "逃亡与回溯初现",
    "order_hint": 1,
    "current": True,
    "arc_goal": "林澈打通逃生窗口，并让追捕方第一次记下他的名字",
    "central_tension": "想活下去 vs 每次回溯都要失去一段记忆",
    "entry_leverage": [
        "钟表店的后门没锁，但门框上贴着一张写着「营业至七点」的旧告示",
        "追兵只知道林澈的面孔，不知道他此刻穿的是店员的衣服",
    ],
    "exit_conditions": [
        "林澈成功脱离本次追捕，且外部势力对他的注意力实质上升一档",
    ],
    "target_threads": ["thread_escape"],
    "target_character_arc_stages": ["stage_01"],
    "tone_and_relief_beat": "高压追逃中留一处黑色幽默的旧同事对话",
    "exit_state_shift": "林澈从被追杀的猎物变成主动布局的猎手",
    "soft_span": {"min_chapters": 2, "max_chapters": 5},
}

ARC_02 = {
    "arc_id": "arc_02",
    "arc_name": "第一次反击",
    "order_hint": 2,
    "current": False,
    "arc_goal": "林澈用回溯反设陷阱，扳倒第一个中层执行者",
    "central_tension": "复仇冲动 vs 记忆残损带来的判断失真",
    "entry_leverage": [],
    "exit_conditions": ["林澈拿到那名执行者的调度账本"],
    "tone_and_relief_beat": "",
    "exit_state_shift": "林澈掌握对手的组织结构图",
}

ARCH = {"story_arcs": [ARC_01, ARC_02]}

CHAPTER = {
    "chapter_no": 2,
    "working_title": "第七分钟",
    "chapter_goal": "在追捕中第一次触发回溯",
    "entry_premise": "手表刚刚亮起",
    "active_conflict_and_pressure": "追兵封楼",
    "estimated_turns": 3,
    "waypoints": [
        {"waypoint_id": "wp_1", "order": 1, "objective": "甩掉楼道里的追兵"},
        {"waypoint_id": "wp_2", "order": 2, "objective": "在钟表店触发回溯"},
    ],
    "gravity_pull": {"advance_thread_ids": ["t1"]},
    "director_freedom_space": "允许自由设计脱身手段",
    "exit_hook": {"hook_type": "cliffhanger", "hook_target": "回溯后手表少了一格"},
}

RUNTIME = {
    "world_snapshot": {
        "active_location_id": "loc_old_town",
        "active_location_env": "雨夜旧城",
        "character_states": {"c1": {"name": "林澈", "physical_condition": "受伤"}},
    },
    "narrative_tracker": {},
}


class TestResolveActiveArc:
    def test_picks_the_arc_marked_current(self):
        assert resolve_active_arc(ARCH, 2)["arc_id"] == "arc_01"

    def test_chapter_no_no_longer_selects_the_arc(self):
        """第 99 章也拿当前幕：幕不是按章号切的。"""
        assert resolve_active_arc(ARCH, 99)["arc_id"] == "arc_01"

    def test_falls_back_to_the_lowest_order_hint(self):
        arcs = [dict(ARC_02, current=False), dict(ARC_01, current=False)]
        assert resolve_active_arc({"story_arcs": arcs}, 1)["arc_id"] == "arc_01"

    def test_explicit_target_arc_id_wins(self):
        assert resolve_active_arc(ARCH, 2, target_arc_id="arc_02")["arc_id"] == "arc_02"

    def test_blueprint_carried_arc_id_is_used(self):
        bp = {**CHAPTER, "target_arc_id": "arc_02"}
        assert resolve_active_arc(ARCH, 2, bp)["arc_id"] == "arc_02"

    def test_single_arc_is_used_as_fallback(self):
        assert resolve_active_arc({"story_arcs": [ARC_01]}, 42)["arc_id"] == "arc_01"

    def test_no_architecture_is_safe(self):
        assert resolve_active_arc(None, 1) is None
        assert resolve_active_arc({}, 1) is None


class TestArcGravityBlock:
    def test_block_carries_the_situation_anchors(self):
        block = build_arc_gravity_block(ARC_01)
        assert ARC_01["arc_name"] in block
        assert ARC_01["arc_goal"] in block
        assert ARC_01["central_tension"] in block
        assert ARC_01["exit_conditions"][0] in block

    def test_block_has_no_chapter_numbers(self):
        block = build_arc_gravity_block(ARC_01)
        assert "章节区间" not in block
        assert "第 1 卷" not in block
        assert "1-3" not in block

    def test_no_drift_constraint_lives_in_the_system_prompt(self):
        """"不得另起无关主线"是**每条路的共同前提**，所以放在系统提示词里。

        以前写在引力块里，只在给了架构的章节才生效；没给架构的书就完全没有
        这条约束，模型可以随手开新线。
        """
        from app.services.director_v3 import DIRECTOR_SYSTEM_PROMPT

        assert "不得引入与核心张力无关的新主线" in DIRECTOR_SYSTEM_PROMPT
        # 块里仍然要保留"不得提前兑现"这条——它跟具体兄弟幕绑定
        block = build_arc_gravity_block(ARC_01, sibling_arcs=[ARC_02])
        assert "不得提前兑现" in block

    def test_block_states_the_goal_is_not_a_plot(self):
        """块给的是方向，不是情节安排——这句要留在块里，否则模型会照着幕名写戏。"""
        block = build_arc_gravity_block(ARC_01)
        assert "方向，不是情节安排" in block

    def test_siblings_are_listed_as_do_not_preempt(self):
        block = build_arc_gravity_block(ARC_01, sibling_arcs=[ARC_02])
        assert ARC_02["arc_name"] in block

    def test_empty_arc_renders_nothing(self):
        assert build_arc_gravity_block(None) == ""
        assert build_arc_gravity_block({}) == ""


class TestPromptInjection:
    def _prompt(self, architecture, **kw):
        return build_director_user_prompt(
            chapter_no=2,
            chapter_title="第七分钟",
            current_turn=1,
            estimated_turns=3,
            chapter_blueprint=CHAPTER,
            runtime_state=RUNTIME,
            contract={"timeline_guards": [], "secrecy_guards": [], "style_and_tone_guard": {}},
            architecture=architecture,
            **kw,
        )

    def test_prompt_contains_arc_gravity(self):
        prompt = self._prompt(ARCH)
        assert "## 叙事引力" in prompt
        assert ARC_01["arc_goal"] in prompt
        assert ARC_01["central_tension"] in prompt

    def test_gravity_comes_before_turn_coordinates(self):
        """放在最前面是有意的：模型对开头和结尾的注意力最高。"""
        prompt = self._prompt(ARCH)
        assert prompt.index("## 叙事引力") < prompt.index("## 回合调度坐标")

    def test_no_arc_data_means_no_empty_section(self):
        prompt = self._prompt(None)
        assert "## 叙事引力" not in prompt
        assert prompt.startswith("## 回合调度坐标")

    def test_wrong_arc_for_this_chapter_is_not_injected(self):
        """指定 arc_02 时不该再看到 arc_01 的目标——那正是「提前剧透当前幕」的入口。"""
        prompt = self._prompt(ARCH, target_arc_id="arc_02")
        assert ARC_02["arc_goal"] in prompt
        assert ARC_01["arc_goal"] not in prompt

    def test_rhythm_block_is_injected_before_coordinates(self):
        prompt = self._prompt(
            ARCH, rhythm_block="## 节奏温控（当前连载状态）\n- 换轨\n"
        )
        assert "## 节奏温控" in prompt
        assert prompt.index("## 节奏温控") < prompt.index("## 回合调度坐标")

    def test_empty_rhythm_block_adds_nothing(self):
        prompt = self._prompt(ARCH, rhythm_block="")
        assert "## 节奏温控" not in prompt


@pytest.mark.parametrize("raw", ["1-3", "第4~10章", "1—5"])
def test_chapter_range_parsing_is_gone(raw):
    """幕不再按章号切：按章号反查的函数已经删掉了。"""
    import app.services.director_v3 as director

    assert not hasattr(director, "_chapter_range_bounds")
