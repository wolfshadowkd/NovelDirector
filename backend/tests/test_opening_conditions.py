"""开局镜头（OpeningProposal）单元与集成测试。

覆盖：
1. `OpeningProposal` 的结构校验（单镜头自动推荐、多镜头恰好 1 个推荐、id 去重）
2. 提示词拼装（Kernel + 偏好 + 避免清单 + 手写开局）
3. LLM 输出自愈（坏镜头丢弃、id 去重、推荐位收敛、超长字段按句读截断）
4. `resolve_opening_option` / `render_opening_shot` 的提示词投影
5. 下游提示词（扩写 `initial_state_block`、规划 `_opening_block`、架构）
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.schemas.opening_conditions import (
    OpeningProposal,
    OpeningShot,
)
from app.services import opening_conditions as service


def _shot(
    option_id: str,
    preview: str,
    *,
    when: str = "停电后第 3 分钟",
    recommended: bool = False,
) -> OpeningShot:
    return OpeningShot(
        option_id=option_id,
        when=when,
        preview=preview,
        pacing_gain="第一秒就在危险里，读者立刻紧张。",
        pacing_cost="读者还不认识主角，共情要从零建立。",
        is_recommended=recommended,
    )


# ===========================================================================
# 1. schema 校验
# ===========================================================================


def test_three_distinct_shots_are_accepted():
    proposal = OpeningProposal(
        variation_axis="stage",
        options=[
            _shot("A", "主角蹲在配电箱前，黑雾正从窗缝渗进来。", recommended=True),
            _shot("B", "主角被一声巨响掀翻在地，天花板正在塌。"),
            _shot("C", "主角正在给一个陌生人倒茶，屋里安静得反常。"),
        ],
    )
    assert len(proposal.options) == 3


def test_shot_rejects_overlong_preview():
    with pytest.raises(ValidationError):
        _shot("A", "很长的画面" * 20)


def test_single_manual_shot_is_auto_recommended():
    proposal = OpeningProposal(variation_axis="manual", options=[_shot("A", "主角在停尸房醒来。")])
    assert proposal.options[0].is_recommended is True


def test_exactly_one_recommended_required():
    with pytest.raises(ValidationError, match="恰好有 1 个推荐开局"):
        OpeningProposal(
            variation_axis="stage",
            options=[
                _shot("A", "画面一", recommended=True),
                _shot("B", "画面二", recommended=True),
            ],
        )


def test_duplicate_option_id_is_rejected():
    with pytest.raises(ValidationError, match="option_id 不能重复"):
        OpeningProposal(
            variation_axis="stage",
            options=[
                _shot("A", "画面一", recommended=True),
                _shot("A", "画面二"),
            ],
        )


def test_stage_axis_rejects_identical_previews():
    with pytest.raises(ValidationError, match="第一画面必须不同"):
        OpeningProposal(
            variation_axis="stage",
            options=[
                _shot("A", "同一个画面", recommended=True),
                _shot("B", "同一个画面"),
            ],
        )


def test_shot_has_no_character_or_world_fields():
    """镜头不许带人物 / 地点 / 势力字段——那是 Bible 的活，重复写只会互相打脸。"""
    fields = set(OpeningShot.model_fields)
    assert not fields & {"stage", "protagonist", "on_stage", "immediate_pressure", "first_conflict", "scope"}
    assert fields == {"option_id", "when", "preview", "pacing_gain", "pacing_cost", "is_recommended"}


# ===========================================================================
# 2. 提示词
# ===========================================================================


def test_build_opening_prompt_contains_kernel_and_preferences():
    system_prompt, user_prompt = service.build_opening_prompt(
        kernel={"story_premise": "惊悚幽默异世界", "protagonist_core": {"role": "外卖员"}},
        user_preference=["第一幕必须下雨"],
        opening_style="in_medias_res",
        avoid=["鬼宅门厅"],
    )
    assert "Opening Designer" in system_prompt
    assert "严禁" in system_prompt and "人物档案" in system_prompt
    assert "variation_axis" in system_prompt
    assert "惊悚幽默异世界" in user_prompt
    assert "第一幕必须下雨" in user_prompt
    assert "偏强冲突" in user_prompt
    assert "- 鬼宅门厅" in user_prompt


def test_build_opening_prompt_switches_to_manual_template():
    system_prompt, user_prompt = service.build_opening_prompt(
        kernel={"story_premise": "测试"}, manual_opening="主角在停尸房醒来，手边有一张纸条"
    )
    assert "作者已经写了一句自己想要的开始" in system_prompt
    assert "主角在停尸房醒来" in user_prompt


# ===========================================================================
# 3. 自愈
# ===========================================================================


def _raw_payload() -> dict:
    return {
        "variation_axis": "stage",
        "options": [
            {
                "option_id": "A",
                "when": "停电后第 3 分钟",
                "preview": "主角蹲在配电箱前，黑雾正从窗缝渗进来。",
                "pacing_gain": "第一秒就在危险里。",
                "pacing_cost": "读者还不认识主角。",
                "is_recommended": True,
            },
            {
                "option_id": "B",
                "when": "午夜钟声响到一半",
                "preview": "主角正在给陌生人倒茶，屋里安静得反常。",
                "pacing_gain": "用日常反衬不安。",
                "pacing_cost": "开头偏慢。",
                "is_recommended": False,
            },
        ],
    }


def test_normalize_opening_proposal_reads_valid_payload():
    proposal = service.normalize_opening_proposal(_raw_payload())
    assert proposal.variation_axis == "stage"
    assert len(proposal.options) == 2
    assert proposal.options[0].when == "停电后第 3 分钟"


def test_normalize_opening_proposal_drops_broken_shot():
    payload = _raw_payload()
    payload["options"].append({"option_id": "C", "when": "某一刻"})
    proposal = service.normalize_opening_proposal(payload)
    assert [o.option_id for o in proposal.options] == ["A", "B"]


def test_normalize_opening_proposal_dedupes_option_ids():
    payload = _raw_payload()
    payload["options"][1]["option_id"] = "A"
    proposal = service.normalize_opening_proposal(payload)
    assert [o.option_id for o in proposal.options] == ["A", "B"]


def test_normalize_opening_proposal_fills_recommended_when_missing():
    payload = _raw_payload()
    for opt in payload["options"]:
        opt["is_recommended"] = False
    proposal = service.normalize_opening_proposal(payload)
    assert sum(1 for o in proposal.options if o.is_recommended) == 1
    assert proposal.options[0].is_recommended is True


def test_normalize_opening_proposal_manual_keeps_single_shot():
    proposal = service.normalize_opening_proposal(_raw_payload(), manual=True)
    assert proposal.variation_axis == "manual"
    assert len(proposal.options) == 1
    assert proposal.options[0].is_recommended is True


def test_normalize_opening_proposal_truncates_long_preview_at_punctuation():
    payload = _raw_payload()
    payload["options"][0]["preview"] = (
        "主角蹲在配电箱前，黑雾正从窗缝里一点点渗进来，"
        "走廊尽头的灯忽明忽暗，远处传来某种东西拖过地面的声音。"
    )
    proposal = service.normalize_opening_proposal(payload)
    preview = proposal.options[0].preview
    assert len(preview) <= 60
    assert preview.endswith(("。", "；", "，"))


def test_normalize_opening_proposal_raises_on_garbage():
    from app.core.errors import HardValidationFailed

    with pytest.raises(HardValidationFailed) as exc_info:
        service.normalize_opening_proposal("[1]")
    assert "不是 JSON 对象" in str(exc_info.value)

    with pytest.raises(HardValidationFailed) as exc_info2:
        service.normalize_opening_proposal({"options": []})
    assert "没有一个可用的镜头" in str(exc_info2.value)


def test_fallback_opening_proposal_is_valid():
    fallback = service._fallback_opening_proposal(
        {"protagonist_core": {"role": "守夜人", "primary_goal": "活到天亮"}}
    )
    assert len(fallback.options) == 3
    assert sum(1 for o in fallback.options if o.is_recommended) == 1
    assert all(o.preview for o in fallback.options)
    assert len({o.pacing_gain for o in fallback.options}) == 3


# ===========================================================================
# 4. 提示词投影
# ===========================================================================


_SELECTION = {
    "opening_conditions_version": "4.0",
    "variation_axis": "stage",
    "options": [
        _shot("A", "主角蹲在配电箱前，黑雾正从窗缝渗进来。", recommended=True).model_dump(mode="json"),
        _shot("B", "主角正在给陌生人倒茶，屋里安静得反常。").model_dump(mode="json"),
    ],
    "chosen_option_id": "A",
    "confirmed": True,
}


def test_resolve_opening_option_reads_chosen_shot():
    shot = service.resolve_opening_option(_SELECTION)
    assert shot["option_id"] == "A"
    assert shot["preview"] == "主角蹲在配电箱前，黑雾正从窗缝渗进来。"
    assert shot["pacing_gain"]


def test_resolve_opening_option_falls_back_to_first():
    raw = {k: v for k, v in _SELECTION.items() if k != "chosen_option_id"}
    shot = service.resolve_opening_option(raw)
    assert shot["option_id"] == "A"


def test_resolve_opening_option_empty_for_nothing():
    for empty in (None, {}, {"options": []}):
        assert service.resolve_opening_option(empty) == {}


def test_render_opening_shot_lists_the_four_things():
    shot = service.resolve_opening_option(_SELECTION)
    block = service.render_opening_shot(shot)
    assert "切入时刻" in block
    assert "第一画面" in block
    assert "换来的效果" in block
    assert "付出的代价" in block


def test_initial_state_block_projects_shot():
    from app.services.bible_pipeline import BibleContext

    ctx = BibleContext(kernel={}, opening_conditions=_SELECTION)
    block = ctx.initial_state_block
    assert "已选定的开局镜头" in block
    assert "黑雾正从窗缝渗进来" in block


def test_initial_state_block_empty_without_opening():
    from app.services.bible_pipeline import BibleContext

    assert BibleContext(kernel={}).initial_state_block == ""
    assert BibleContext(kernel={}, opening_conditions={}).initial_state_block == ""


def test_opening_block_projects_shot_for_planner():
    from app.services.onboarding import _opening_block

    block = _opening_block(_SELECTION)
    assert "开局镜头" in block
    assert "黑雾正从窗缝渗进来" in block
    assert "镜头以外的人、物、信息视为尚未发生" in block


def test_opening_block_empty_without_shot():
    from app.services.onboarding import _opening_block

    assert _opening_block(None) == ""
    assert _opening_block({}) == ""


def test_architecture_prompt_carries_the_shot():
    from app.services.architecture import build_architecture_prompt

    prompt = build_architecture_prompt(
        kernel={"story_premise": "末世"},
        bible={},
        contract=None,
        opening=_SELECTION,
        genesis=None,
    )
    assert "开局镜头" in prompt
    assert "黑雾正从窗缝渗进来" in prompt


# ===========================================================================
# 5. 接口
# ===========================================================================


@pytest.mark.asyncio
async def test_onboarding_opening_draft_endpoint(client, project):
    project_id = project["project"]["id"]
    base = f"/api/projects/{project_id}/architecture"

    response = await client.post(f"{base}/onboarding/opening/draft", json={})
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["source"] in {"model", "fallback", "fake"}
    assert data["proposal"]["options"]


@pytest.mark.asyncio
async def test_build_context_loads_raw_opening_from_store(client, project):
    """`/bible/expand` 不带 opening_conditions 时要能从库里补上选中镜头。"""
    from app.db.session import SessionLocal
    from app.services import opening_conditions as oc
    from app.services.bible_pipeline import build_context

    project_id = project["project"]["id"]
    selection, _ = oc.validate_selection(_SELECTION)
    async with SessionLocal() as session:
        await oc.write_selection(session, project_id, selection)
        await session.commit()

    async with SessionLocal() as session:
        ctx = await build_context(session, project_id, kernel={})

    assert ctx.opening_conditions, "库里明明有开局选择，却被当成没有"
    assert "黑雾正从窗缝渗进来" in ctx.initial_state_block


# ===========================================================================
# 6. 主角身份固定（Kernel 定身份，Bible 只定名字）
# ===========================================================================


_KERNEL_CORE = {
    "protagonist_core": {
        "role": "钟楼守夜人",
        "primary_goal": "找回妹妹",
        "stakes": "失败则忘记妹妹的名字",
    }
}


def test_protagonist_core_is_built_from_kernel():
    from app.schemas.opening_conditions import build_protagonist_core

    core = build_protagonist_core(_KERNEL_CORE)
    assert core is not None
    assert core.role == "钟楼守夜人"
    assert core.primary_goal == "找回妹妹"
    assert core.name == ""


def test_protagonist_core_empty_without_kernel_identity():
    from app.schemas.opening_conditions import build_protagonist_core

    assert build_protagonist_core({}) is None
    assert build_protagonist_core({"protagonist_core": {"role": ""}}) is None


def test_identity_paraphrased_in_own_words_is_accepted():
    """模型把「底层夜班跑腿」写成「夜城第七层夜班跑腿」是同一个人，不是换人。"""
    from app.schemas.opening_conditions import build_protagonist_core
    from app.services import protagonist_core as pc

    core = build_protagonist_core(_KERNEL_CORE)
    bible = {
        "characters": [
            {"character_id": "char_mc", "name": "陆见夜", "role_tier": "protagonist",
             "public_identity": "钟楼里夜班守夜的守夜人"}
        ]
    }
    assert pc.protagonist_identity_problems(bible, core) == []


def test_identity_kept_when_prefix_unchanged():
    """Bible 会在身份后面加细节（派单处、工牌号）；只要 Kernel 的身份没被换掉就算通过。"""
    from app.schemas.opening_conditions import build_protagonist_core
    from app.services import protagonist_core as pc

    core = build_protagonist_core(_KERNEL_CORE)
    extended = {
        "characters": [
            {"character_id": "char_mc", "name": "程七", "role_tier": "protagonist",
             "public_identity": "钟楼守夜人（城北钟楼，编外值守）"}
        ]
    }
    assert pc.protagonist_identity_problems(extended, core) == []


def test_identity_rewrite_is_rejected():
    from app.schemas.opening_conditions import build_protagonist_core
    from app.services import protagonist_core as pc

    core = build_protagonist_core(_KERNEL_CORE)
    rewritten = {
        "characters": [
            {"character_id": "char_mc", "name": "林澈", "role_tier": "protagonist",
             "public_identity": "废土拾荒者"}
        ]
    }
    problems = pc.protagonist_identity_problems(rewritten, core)
    assert problems and "拾荒者" in problems[0]


def test_identity_kept_with_detail_is_accepted():
    from app.schemas.opening_conditions import build_protagonist_core
    from app.services import protagonist_core as pc

    core = build_protagonist_core(_KERNEL_CORE)
    kept = {
        "characters": [
            {"character_id": "char_mc", "name": "林澈", "role_tier": "protagonist",
             "public_identity": "钟楼守夜人，夜里替全城守那口停摆的钟"}
        ]
    }
    assert pc.protagonist_identity_problems(kept, core) == []


def test_missing_protagonist_is_rejected():
    from app.schemas.opening_conditions import build_protagonist_core
    from app.services import protagonist_core as pc

    core = build_protagonist_core(_KERNEL_CORE)
    problems = pc.protagonist_identity_problems({"characters": []}, core)
    assert problems and "没有主角" in problems[0]


def test_new_side_character_is_not_checked():
    """镜头里新增的配角不在保护范围：Bible 自由命名。"""
    from app.schemas.opening_conditions import build_protagonist_core
    from app.services import protagonist_core as pc

    core = build_protagonist_core(_KERNEL_CORE)
    bible = {
        "characters": [
            {"character_id": "char_mc", "name": "林澈", "role_tier": "protagonist",
             "public_identity": "钟楼守夜人"},
            {"character_id": "char_butler", "name": "老周", "role_tier": "supporting",
             "public_identity": "钟楼看守"},
        ]
    }
    assert pc.protagonist_identity_problems(bible, core) == []


def test_name_is_filled_from_bible():
    from app.schemas.opening_conditions import build_protagonist_core, fill_protagonist_name

    core = build_protagonist_core(_KERNEL_CORE)
    filled = fill_protagonist_name(
        core,
        {"characters": [{"character_id": "char_mc", "name": "林澈", "role_tier": "protagonist"}]},
    )
    assert filled is not None and filled.name == "林澈"
    # 身份仍来自 Kernel，不被 Bible 覆盖
    assert filled.role == "钟楼守夜人"
