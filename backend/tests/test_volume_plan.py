"""卷级升级阶梯（Volume Ladder v2）。

这一层存在的理由：架构只到「全书 + 1 条当前幕 + 3~4 条升级层级」，导演台只到
「当前这一幕的下一章」。中间缺一层——全书分几阶、每阶换到什么舞台、什么状态
算走完这一阶。

测试盯四件事：

1. **不预分配幕、不写章号、不排章节骨架**：v1 那三个字段运行时没人读，
   只让作者误以为已经排到第 30 章；
2. 每阶必须有状态级毕业条件，没有就永远封不了卷；
3. 模型失败 / 输出不合法时降级成「按升级层级抬台阶」，而不是 500；
4. 建书时写进 `volume_ladder` 的阶梯形状，旧草稿还能按老行为建。
"""

from __future__ import annotations

from typing import Any, ClassVar

import pytest
from pydantic import ValidationError

from app.schemas.volume_plan import (
    VolumeBudget,
    VolumePlanDocument,
    VolumePlanItem,
    ladder_rows,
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
            "arc_name": "逃亡与回溯初现",
            "order_hint": 1,
            "current": True,
            "arc_goal": "打通逃生窗口并被外部记下名字",
            "central_tension": "活命 vs 失忆",
            "entry_leverage": ["钟表店后门没锁"],
            "exit_conditions": ["林澈脱离追捕并被记录"],
            "exit_state_shift": "从猎物变猎手",
            "soft_span": {"min_chapters": 2, "max_chapters": 5},
        },
        {
            "arc_id": "arc_02",
            "arc_name": "第一次反击",
            "order_hint": 2,
            "current": False,
            "arc_goal": "扳倒中层",
            "central_tension": "复仇 vs 失真",
            "exit_conditions": ["拿到调度账本"],
            "exit_state_shift": "拿到组织结构图",
        },
        {
            "arc_id": "arc_03",
            "arc_name": "真相的代价",
            "order_hint": 3,
            "current": False,
            "arc_goal": "揭开真相",
            "central_tension": "真相 vs 代价",
            "exit_conditions": ["账本被公开"],
            "exit_state_shift": "旧秩序崩塌",
        },
    ],
}


def _item(no: int, **overrides) -> dict[str, Any]:
    payload = {
        "volume_no": no,
        "title": f"第 {no} 阶",
        "arena": "盐仓与七号塌陷区",
        "goal": "从底层跟班撞穿盐仓上层",
        "central_conflict": "活下去 vs 被记账",
        "exit_criteria": ["盐仓的压迫结构被打破", "主角脱离盐仓生态"],
        "exit_state": "主角进入更大的地图",
        "soft_chapter_budget": {"min_chapters": 20, "max_chapters": 55},
    }
    payload.update(overrides)
    return payload


def _doc(**overrides) -> VolumePlanDocument:
    payload = {
        "volumes": [_item(1), _item(2, title="出盐仓"), _item(3, title="跨区域")],
        "notes": "三阶换三次地图",
    }
    payload.update(overrides)
    return VolumePlanDocument.model_validate(payload)


# ---------------------------------------------------------------------------
# 形状：没有幕清单、没有章号
# ---------------------------------------------------------------------------
class TestShape:
    def test_volume_numbers_must_be_contiguous(self):
        with pytest.raises(ValidationError):
            VolumePlanDocument.model_validate({"volumes": [_item(1), _item(3)]})

    def test_budget_min_must_be_below_max(self):
        with pytest.raises(ValidationError):
            VolumeBudget(min_chapters=40, max_chapters=20)

    def test_climax_threshold_is_three_quarters(self):
        budget = VolumeBudget(min_chapters=20, max_chapters=60)
        assert budget.climax_threshold == 45

    def test_climax_threshold_never_goes_below_the_floor(self):
        """min 已经超过 75% 时以 min 为准：不能让「总爆发」比预算下限还早。"""
        budget = VolumeBudget(min_chapters=50, max_chapters=60)
        assert budget.climax_threshold == 50

    def test_no_arc_list_and_no_chapter_range(self):
        """v1 的三个字段必须真的不存在：留着就会有人再往里写。"""
        parsed = VolumePlanItem.model_validate(_item(1, arc_ids=["arc_01"], chapter_range="1-30"))
        assert not hasattr(parsed, "arc_ids")
        assert not hasattr(parsed, "chapter_range")
        doc = VolumePlanDocument.model_validate({"volumes": [_item(1)]})
        assert not hasattr(doc, "volume_one_chapters")


# ---------------------------------------------------------------------------
# 提示词
# ---------------------------------------------------------------------------
class TestPrompt:
    def test_prompt_forbids_arc_assignment_and_chapter_numbers(self):
        system, _ = vp.build_volume_plan_prompt(architecture=ARCH)
        assert "禁止分配幕" in system
        assert "禁止写章号" in system
        assert "禁止预排章节" in system
        assert "arc_ids" in system  # 以「不要输出」的形式出现
        assert "volume_one_chapters" not in system

    def test_prompt_lists_arcs_as_tiers_not_as_volumes(self):
        _, user = vp.build_volume_plan_prompt(architecture=ARCH)
        assert "arc_01" in user and "（当前幕）" in user
        assert "不要把它们一一对应成卷" in user

    def test_volume_count_hint_follows_scale(self):
        _, user = vp.build_volume_plan_prompt(architecture=ARCH, story_scale="medium_15_50w")
        assert "2~4 阶" in user
        _, user = vp.build_volume_plan_prompt(architecture=ARCH, story_scale="short_1_5w")
        assert "1 阶" in user

    def test_prompt_has_no_chapter_skeleton_request(self):
        _, user = vp.build_volume_plan_prompt(architecture=ARCH)
        assert "章节骨架" not in user


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------
class TestValidate:
    def test_clean_document_passes(self):
        assert (
            vp.validate_volume_plan(_doc(), architecture=ARCH, story_scale="medium_15_50w")
            == []
        )

    def test_long_book_needs_at_least_three_tiers(self):
        errors = vp.validate_volume_plan(
            _doc(volumes=[_item(1), _item(2)]),
            architecture=ARCH,
            story_scale="long_50w_plus",
        )
        assert any("至少应分 3 阶" in e for e in errors)

    def test_short_book_has_no_volume_floor(self):
        errors = vp.validate_volume_plan(
            _doc(volumes=[_item(1)]), architecture=ARCH, story_scale="short_1_5w"
        )
        assert errors == []

    def test_missing_exit_criteria_is_reported(self):
        """没有毕业条件就永远封不了卷——这是结构缺陷，不是措辞问题。"""
        errors = vp.validate_volume_plan(
            _doc(volumes=[_item(1, exit_criteria=[])]),
            architecture=ARCH,
            story_scale="short_1_5w",
        )
        assert any("毕业条件" in e for e in errors)

    def test_too_many_exit_criteria_looks_like_a_plot_list(self):
        errors = vp.validate_volume_plan(
            _doc(volumes=[_item(1, exit_criteria=["a", "b", "c", "d", "e"])]),
            architecture=ARCH,
            story_scale="short_1_5w",
        )
        assert any("收敛到 2~3 条" in e for e in errors)

    def test_far_more_tiers_than_arcs_is_reported(self):
        errors = vp.validate_volume_plan(
            _doc(volumes=[_item(i) for i in range(1, 7)]),
            architecture={"story_arcs": ARCH["story_arcs"][:1]},
            story_scale="short_1_5w",
        )
        assert any("不是按幕数或章数拆的" in e for e in errors)


# ---------------------------------------------------------------------------
# 兜底
# ---------------------------------------------------------------------------
class TestFallback:
    def test_falls_back_to_one_tier_per_arc(self):
        doc = vp._fallback_volume_plan(ARCH, story_scale="medium_15_50w")
        assert [v.volume_no for v in doc.volumes] == [1, 2, 3]
        assert doc.volumes[0].title == "逃亡与回溯初现"
        assert doc.volumes[0].exit_criteria == ["林澈脱离追捕并被记录"]
        assert "兜底" in doc.notes

    def test_fallback_does_not_invent_arena(self):
        doc = vp._fallback_volume_plan(ARCH)
        assert all(v.arena == "" for v in doc.volumes)

    def test_fallback_budget_is_sane(self):
        doc = vp._fallback_volume_plan(
            ARCH, word_count_target=500000, chapter_word_target=2500
        )
        for vol in doc.volumes:
            assert vol.soft_chapter_budget.min_chapters < vol.soft_chapter_budget.max_chapters

    def test_no_arcs_still_returns_one_tier(self):
        doc = vp._fallback_volume_plan({})
        assert len(doc.volumes) == 1
        assert doc.volumes[0].exit_criteria


# ---------------------------------------------------------------------------
# 生成
# ---------------------------------------------------------------------------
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
            None, architecture=ARCH, story_scale="medium_15_50w"
        )
        assert [v.volume_no for v in doc.volumes] == [1, 2, 3]
        assert len(calls) == 1

    @pytest.mark.asyncio
    async def test_validation_errors_are_fed_back_then_raise(self, monkeypatch):
        """两次都不合格 → 抛错让作者重试，不静默换成确定性阶梯。"""
        from app.core.errors import HardValidationFailed

        bad = _doc().model_dump(mode="json")
        bad["volumes"][0]["exit_criteria"] = []
        prompts: list[str] = []

        async def _chat(**kwargs):
            prompts.append(kwargs["messages"][1]["content"])
            return _Resp(bad)

        monkeypatch.setattr(vp.model_gateway, "chat_completion", _chat)
        with pytest.raises(HardValidationFailed) as exc:
            await vp.generate_volume_plan(
                None, architecture=ARCH, story_scale="medium_15_50w"
            )
        assert len(prompts) == 2
        assert "【重试】" in prompts[1] and "毕业条件" in prompts[1]
        assert "毕业条件" in str(exc.value)

    @pytest.mark.asyncio
    async def test_fake_provider_uses_fallback(self, monkeypatch):
        async def _chat(**kwargs):
            return _Resp(None, provider="fake")

        monkeypatch.setattr(vp.model_gateway, "chat_completion", _chat)
        doc = await vp.generate_volume_plan(
            None, architecture=ARCH, story_scale="medium_15_50w"
        )
        assert len(doc.volumes) == 3

    @pytest.mark.asyncio
    async def test_no_arcs_raises_with_actionable_message(self):
        from app.core.errors import HardValidationFailed

        with pytest.raises(HardValidationFailed) as exc:
            await vp.generate_volume_plan(None, architecture={"story_arcs": []})
        assert "叙事架构" in str(exc.value)


# ---------------------------------------------------------------------------
# 阶梯 -> 建书
# ---------------------------------------------------------------------------
class TestLadderRows:
    def test_ladder_rows_carry_the_runtime_fields(self):
        rows = ladder_rows(_doc())
        assert rows[0]["volume_no"] == 1
        assert rows[0]["arena"] == "盐仓与七号塌陷区"
        assert rows[0]["exit_criteria"] == ["盐仓的压迫结构被打破", "主角脱离盐仓生态"]
        assert rows[0]["soft_chapter_budget"] == {"min_chapters": 20, "max_chapters": 55}

    def test_goal_rows_use_volume_plan_when_present(self):
        from app.services.onboarding import _volume_goal_rows

        class _Payload:
            volume_plan: ClassVar[dict[str, Any]] = {
                "volumes": [_item(1), _item(2, title="出盐仓")]
            }

        rows = _volume_goal_rows(_Payload(), {"volume_goal": "老目标"})
        assert [r["volume_no"] for r in rows] == [1, 2]
        assert rows[0]["title"] == "第 1 阶"
        assert rows[0]["exit_criteria"] == ["盐仓的压迫结构被打破", "主角脱离盐仓生态"]

    def test_goal_rows_fall_back_to_legacy_single_volume(self):
        from app.services.onboarding import _volume_goal_rows

        class _Payload:
            volume_plan: ClassVar[None] = None

        rows = _volume_goal_rows(
            _Payload(), {"volume_title": "第一卷：起势", "volume_goal": "击败前期阻碍"}
        )
        assert len(rows) == 1
        assert rows[0]["title"] == "第一卷：起势"
        assert rows[0]["goal"] == "击败前期阻碍"
        assert rows[0]["exit_criteria"] == []
