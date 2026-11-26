"""卷结构与第一卷章节骨架（Volume Plan v1）。

这一层存在的理由：架构只到「全书 + 单元弧」，蓝图只到「前 3 章」，
中间那层「全书分几卷、每卷干什么、第一卷剩下的章怎么排」以前是空的。
测试盯四件事：

1. 卷结构不能漏弧、不能重复分卷、不能引用不存在的弧；
2. 章节骨架必须从「第一个没有细纲的章」开始，不能覆盖已有细纲；
3. 模型失败/输出不合法时要降级成确定性分组，而不是 500；
4. 建书时卷行落 `goals`，且旧草稿（没有 volume_plan）还能按老行为建。
"""

from __future__ import annotations

from typing import Any, ClassVar

import pytest
from pydantic import ValidationError

from app.schemas.volume_plan import (
    ChapterStub,
    VolumePlanDocument,
    arc_ids_of,
)
from app.services import volume_plan as vp

ARCH: dict[str, Any] = {
    "story_spine": {
        "central_dramatic_question": {"content": "末世的真相是什么"},
        "core_causal_chain": [{"event": "静默"}, {"event": "回溯"}],
    },
    "story_arcs": [
        {
            "arc_id": "arc_01",
            "volume_no": 1,
            "arc_name": "逃亡与回溯初现",
            "estimated_chapter_range": "1-3",
            "arc_goal": "激活手表",
            "central_tension": "活命 vs 失忆",
            "exit_state_shift": "从猎物变猎手",
        },
        {
            "arc_id": "arc_02",
            "volume_no": 1,
            "arc_name": "第一次反击",
            "estimated_chapter_range": "4-10",
            "arc_goal": "扳倒中层",
            "central_tension": "复仇 vs 失真",
            "exit_state_shift": "拿到组织结构图",
        },
        {
            "arc_id": "arc_03",
            "volume_no": 2,
            "arc_name": "真相的代价",
            "estimated_chapter_range": "11-20",
            "arc_goal": "揭开真相",
            "central_tension": "真相 vs 身边的人",
            "exit_state_shift": "世界规则改写",
        },
    ],
}

PLANNED = [
    {"chapter_no": 1, "title": "静默", "goal": "逃出车站"},
    {"chapter_no": 2, "title": "第七分钟", "goal": "首次回溯"},
    {"chapter_no": 3, "title": "代价", "goal": "付出记忆"},
]


def _doc(**over: Any) -> VolumePlanDocument:
    base: dict[str, Any] = {
        "volumes": [
            {
                "volume_no": 1,
                "title": "静默之后",
                "goal": "在末世立足",
                "central_conflict": "活下去 vs 保住记忆",
                "arc_ids": ["arc_01", "arc_02"],
                "chapter_range": "1-10",
                "exit_state": "拿到组织结构图",
            },
            {
                "volume_no": 2,
                "title": "真相的代价",
                "goal": "揭开真相",
                "central_conflict": "真相 vs 身边的人",
                "arc_ids": ["arc_03"],
                "chapter_range": "11-20",
                "exit_state": "世界规则改写",
            },
        ],
        "volume_one_chapters": [
            {"chapter_no": 4, "title": "第一道裂缝", "goal": "第一次主动布局", "conflict": "内鬼", "arc_id": "arc_02"},
            {"chapter_no": 5, "title": "回声", "goal": "试探回溯边界", "conflict": "记忆缺失", "arc_id": "arc_02"},
        ],
        "notes": "",
    }
    base.update(over)
    return VolumePlanDocument(**base)


class TestSchema:
    def test_volume_numbers_must_be_contiguous(self):
        with pytest.raises(ValidationError) as exc:
            VolumePlanDocument(
                volumes=[
                    {"volume_no": 1, "title": "第一卷", "goal": "完成第一阶段的目标", "central_conflict": "外部压力与内部代价", "arc_ids": []},
                    {"volume_no": 3, "title": "第三卷", "goal": "完成第二阶段的目标", "central_conflict": "真相与人际关系", "arc_ids": []},
                ]
            )
        assert "连续递增" in str(exc.value)

    def test_arc_cannot_belong_to_two_volumes(self):
        with pytest.raises(ValidationError) as exc:
            VolumePlanDocument(
                volumes=[
                    {"volume_no": 1, "title": "第一卷", "goal": "完成第一阶段的目标", "central_conflict": "外部压力与内部代价", "arc_ids": ["arc_01"]},
                    {"volume_no": 2, "title": "第二卷", "goal": "完成第二阶段的目标", "central_conflict": "真相与人际关系", "arc_ids": ["arc_01"]},
                ]
            )
        assert "arc_01" in str(exc.value)

    def test_chapter_stubs_must_be_increasing(self):
        with pytest.raises(ValidationError):
            VolumePlanDocument(
                volumes=[
                    {"volume_no": 1, "title": "第一卷", "goal": "完成第一阶段的目标", "central_conflict": "外部压力与内部代价", "arc_ids": []}
                ],
                volume_one_chapters=[
                    ChapterStub(chapter_no=5, title="x", goal="y"),
                    ChapterStub(chapter_no=4, title="x", goal="y"),
                ],
            )

    def test_arc_ids_of_handles_models_and_dicts(self):
        assert arc_ids_of(ARCH) == {"arc_01", "arc_02", "arc_03"}
        assert arc_ids_of(None) == set()


class TestPrompt:
    def test_prompt_lists_arcs_and_start_chapter(self):
        system, user = vp.build_volume_plan_prompt(architecture=ARCH, planned_chapters=PLANNED)
        assert "arc_01" in user and "arc_03" in user
        # 骨架必须从第 4 章开始，提示词里要说清楚
        assert "第 4 章" in user
        # 已有细纲不能被重复规划
        assert "第七分钟" in user
        # 系统提示词必须明确禁止写具体情节
        assert "禁止写具体情节" in system

    def test_prompt_without_planned_chapters_starts_at_one(self):
        _, user = vp.build_volume_plan_prompt(architecture=ARCH)
        assert "第 1 章" in user

    def test_volume_count_hint_follows_scale(self):
        _, short = vp.build_volume_plan_prompt(
            architecture=ARCH, story_scale="short_1_5w"
        )
        _, long = vp.build_volume_plan_prompt(
            architecture=ARCH, story_scale="long_50w_plus"
        )
        assert "短篇：1 卷" in short
        assert "长篇连载：4~8 卷" in long


class TestValidation:
    def test_clean_document_passes(self):
        assert (
            vp.validate_volume_plan(
                _doc(), architecture=ARCH, first_chapter=4, story_scale="medium_15_50w"
            )
            == []
        )

    def test_unknown_arc_is_reported(self):
        doc = _doc()
        doc.volumes[0].arc_ids = ["arc_01", "arc_99"]
        errors = vp.validate_volume_plan(
            doc, architecture=ARCH, first_chapter=4, story_scale="medium_15_50w"
        )
        assert any("arc_99" in e for e in errors)

    def test_missing_arc_is_reported(self):
        doc = _doc()
        doc.volumes[1].arc_ids = []  # arc_03 没人要了
        errors = vp.validate_volume_plan(
            doc, architecture=ARCH, first_chapter=4, story_scale="medium_15_50w"
        )
        assert any("arc_03" in e and "没有分配" in e for e in errors)

    def test_skeleton_must_start_at_first_unplanned_chapter(self):
        doc = _doc()
        doc.volume_one_chapters[0].chapter_no = 3  # 第 3 章已有细纲
        errors = vp.validate_volume_plan(
            doc, architecture=ARCH, first_chapter=4, story_scale="medium_15_50w"
        )
        assert any("必须从第 4 章开始" in e for e in errors)

    def test_skeleton_cannot_overflow_volume_range(self):
        doc = _doc()
        doc.volume_one_chapters.append(
            ChapterStub(chapter_no=12, title="越界", goal="越界", arc_id="arc_02")
        )
        errors = vp.validate_volume_plan(
            doc, architecture=ARCH, first_chapter=4, story_scale="medium_15_50w"
        )
        assert any("chapter_range" in e for e in errors)

    def test_long_book_needs_at_least_three_volumes(self):
        """真实故障：50 万字被规划成 1 卷 1-250 章，卷目标写成了全书结局。"""
        errors = vp.validate_volume_plan(
            _doc(), architecture=ARCH, first_chapter=4, story_scale="long_50w_plus"
        )
        assert any("至少应分 3 卷" in e for e in errors)

    def test_short_book_has_no_volume_floor(self):
        errors = vp.validate_volume_plan(
            _doc(), architecture=ARCH, first_chapter=4, story_scale="short_1_5w"
        )
        assert not any("至少应分" in e for e in errors)


class TestPlaceholderVolumeNo:
    """架构里 volume_no 全是 1 是占位值，不能让卷规划照抄成「全书一卷」。"""

    def test_prompt_warns_when_all_volume_no_are_one(self):
        # 用户真实架构就是这样：5 个弧全被标成 volume_no=1。
        flat = {
            "story_arcs": [
                {**a, "volume_no": 1} for a in ARCH["story_arcs"]
            ]
        }
        _, user = vp.build_volume_plan_prompt(architecture=flat, planned_chapters=PLANNED)
        assert "占位默认值" in user
        # 也不该在弧清单里逐条写「第 1 卷」，那会把模型锚死在一卷
        assert "架构里标为第 1 卷" not in user

    def test_prompt_keeps_volume_tags_when_architecture_really_has_volumes(self):
        arch = {
            "story_arcs": [
                {**ARCH["story_arcs"][0]},
                {**ARCH["story_arcs"][2]},
            ]
        }
        _, user = vp.build_volume_plan_prompt(architecture=arch, planned_chapters=PLANNED)
        assert "占位默认值" not in user
        assert "架构里标为第 2 卷" in user


class TestStubArcBackfill:
    """模型经常把 arc_id 写成 null；弧的章节区间是权威的，按章号反查。"""

    def test_null_arc_id_is_filled_from_range(self):
        doc = _doc()
        for stub in doc.volume_one_chapters:
            stub.arc_id = ""
        filled = vp._backfill_stub_arcs(doc, ARCH)
        # 第 4、5 章都落在 arc_02（4-10）
        assert [s.arc_id for s in filled.volume_one_chapters] == ["arc_02", "arc_02"]

    def test_wrong_arc_id_is_corrected(self):
        doc = _doc()
        doc.volume_one_chapters[0].arc_id = "arc_03"  # 第 4 章不可能属于 11-20
        filled = vp._backfill_stub_arcs(doc, ARCH)
        assert filled.volume_one_chapters[0].arc_id == "arc_02"

    def test_out_of_range_stub_is_left_alone(self):
        doc = _doc()
        doc.volume_one_chapters.append(
            ChapterStub(chapter_no=99, title="越界", goal="越界", arc_id="arc_03")
        )
        filled = vp._backfill_stub_arcs(doc, ARCH)
        assert filled.volume_one_chapters[-1].arc_id == "arc_03"


class TestFallback:
    def test_groups_arcs_by_volume_no(self):
        doc = vp._fallback_volume_plan(ARCH, planned_chapters=PLANNED)
        assert [v.volume_no for v in doc.volumes] == [1, 2]
        assert doc.volumes[0].arc_ids == ["arc_01", "arc_02"]
        assert doc.volumes[1].arc_ids == ["arc_03"]
        # 兜底不编造章节骨架
        assert doc.volume_one_chapters == []
        assert "重新生成" in doc.notes

    def test_no_arcs_still_returns_one_volume(self):
        doc = vp._fallback_volume_plan({}, planned_chapters=None)
        assert len(doc.volumes) == 1


class _Resp:
    def __init__(self, parsed: Any, provider: str = "openai") -> None:
        self.parsed_json = parsed
        self.provider = provider


class TestGenerate:
    @pytest.mark.asyncio
    async def test_returns_model_document(self, monkeypatch):
        payload = _doc().model_dump(mode="json")
        calls: list[dict[str, Any]] = []

        async def _chat(**kwargs):
            calls.append(kwargs)
            return _Resp(payload)

        monkeypatch.setattr(vp.model_gateway, "chat_completion", _chat)
        doc = await vp.generate_volume_plan(
            None, architecture=ARCH, planned_chapters=PLANNED, story_scale="medium_15_50w"
        )
        assert [v.volume_no for v in doc.volumes] == [1, 2]
        assert len(calls) == 1

    @pytest.mark.asyncio
    async def test_validation_errors_are_fed_back_then_fall_back(self, monkeypatch):
        bad = _doc().model_dump(mode="json")
        bad["volumes"][1]["arc_ids"] = []  # arc_03 漏了
        prompts: list[str] = []

        async def _chat(**kwargs):
            prompts.append(kwargs["messages"][1]["content"])
            return _Resp(bad)

        monkeypatch.setattr(vp.model_gateway, "chat_completion", _chat)
        doc = await vp.generate_volume_plan(
            None, architecture=ARCH, planned_chapters=PLANNED, story_scale="medium_15_50w"
        )
        assert len(prompts) == 2
        assert "【重试】" in prompts[1] and "arc_03" in prompts[1]
        # 两次都不合格 → 确定性兜底，而不是抛异常
        assert doc.volumes[0].arc_ids == ["arc_01", "arc_02"]

    @pytest.mark.asyncio
    async def test_fake_provider_uses_fallback(self, monkeypatch):
        async def _chat(**kwargs):
            return _Resp(None, provider="fake")

        monkeypatch.setattr(vp.model_gateway, "chat_completion", _chat)
        doc = await vp.generate_volume_plan(
            None, architecture=ARCH, planned_chapters=PLANNED, story_scale="medium_15_50w"
        )
        assert doc.volumes[0].arc_ids == ["arc_01", "arc_02"]

    @pytest.mark.asyncio
    async def test_no_arcs_raises_with_actionable_message(self):
        from app.core.errors import HardValidationFailed

        with pytest.raises(HardValidationFailed) as exc:
            await vp.generate_volume_plan(None, architecture={"story_arcs": []})
        assert "叙事架构" in str(exc.value)


class TestGoalRows:
    """建书时卷行怎么写。旧草稿必须还能按老行为建。"""

    def test_uses_volume_plan_when_present(self):
        from app.services.onboarding import _volume_goal_rows

        class _Payload:
            volume_plan: ClassVar[dict[str, Any]] = {
                "volumes": [
                    {"volume_no": 1, "title": "静默之后", "goal": "立足", "exit_state": "拿到图"},
                    {"volume_no": 2, "title": "真相", "goal": "揭真相", "exit_state": ""},
                ]
            }

        rows = _volume_goal_rows(_Payload(), {"volume_goal": "老目标"})
        assert [r["volume_no"] for r in rows] == [1, 2]
        assert rows[0]["title"] == "静默之后"
        # 缺 exit_state 的卷不该变成空标题：goal 兜底
        assert rows[1]["exit_state"] == ""

    def test_falls_back_to_legacy_single_volume(self):
        from app.services.onboarding import _volume_goal_rows

        class _Payload:
            volume_plan: ClassVar[None] = None

        rows = _volume_goal_rows(
            _Payload(), {"volume_title": "第一卷：起势", "volume_goal": "击败前期阻碍"}
        )
        assert len(rows) == 1
        assert rows[0]["title"] == "第一卷：起势"
        assert rows[0]["goal"] == "击败前期阻碍"
