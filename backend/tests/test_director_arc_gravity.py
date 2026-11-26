"""Director 的「叙事引力」注入（v4.1 step 0）。

背景：Director 之前只拿到 threads / foreshadows / clock，拿不到「这一章在整条弧里
要往哪走」，于是三案容易在局部好看、整体漂移。这一组测试钉住三件事：

1. 能按章节区间认出当前所属的 story_arc；
2. arc_goal / central_tension / exit_state_shift 真的进了 prompt；
3. 没有 arc 数据时 prompt 里不会多出一个空标题。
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
    "volume_no": 1,
    "arc_name": "逃亡与回溯初现",
    "estimated_chapter_range": "1-3",
    "arc_goal": "林澈在追捕中激活锚点手表并付出第一笔代价",
    "central_tension": "想活下去 vs 每次回溯都要失去一段记忆",
    "target_character_arc_stages": ["stage_01"],
    "tone_and_relief_beat": "高压追逃中留一处黑色幽默的旧同事对话",
    "exit_state_shift": "林澈从被追杀的猎物变成主动布局的猎手",
}

ARC_02 = {
    "arc_id": "arc_02",
    "volume_no": 1,
    "arc_name": "第一次反击",
    "estimated_chapter_range": "第4~10章",
    "arc_goal": "林澈用回溯反设陷阱，扳倒第一个中层执行者",
    "central_tension": "复仇冲动 vs 记忆残损带来的判断失真",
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
    def test_matches_by_chapter_range(self):
        assert resolve_active_arc(ARCH, 2)["arc_id"] == "arc_01"

    def test_matches_chinese_range_notation(self):
        assert resolve_active_arc(ARCH, 7)["arc_id"] == "arc_02"

    def test_outside_every_range_returns_none(self):
        assert resolve_active_arc(ARCH, 99) is None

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
    def test_block_carries_the_three_anchors(self):
        block = build_arc_gravity_block(ARC_01)
        assert "arc_01" in block
        assert ARC_01["arc_goal"] in block
        assert ARC_01["central_tension"] in block
        assert ARC_01["exit_state_shift"] in block
        assert "第 1 卷" in block

    def test_block_states_the_no_drift_constraint(self):
        block = build_arc_gravity_block(ARC_01)
        assert "不得另起与「核心张力」无关的新主线" in block
        assert "不得提前兑现" in block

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
        """第 2 章不该看到 arc_02 的目标——那正是「提前剧透单元收束」的入口。"""
        prompt = self._prompt(ARCH, target_arc_id="arc_02")
        assert ARC_02["arc_goal"] in prompt
        assert ARC_01["arc_goal"] not in prompt


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("1-3", (1, 3)),
        ("第4~10章", (4, 10)),
        ("1—5", (1, 5)),
        ("1 至 3 章", (1, 3)),
        ("暂定", None),
    ],
)
def test_chapter_range_parsing(raw, expected):
    from app.services.director_v3 import _chapter_range_bounds

    assert _chapter_range_bounds(raw) == expected
