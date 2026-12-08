"""开局 t=0 提案（OpeningProposal）单元与集成测试。

覆盖：
1. `OpeningProposal` 的变体轴校验（stage 换舞台 / position 换处境 / 单卡手动）
2. 提示词拼装（Kernel + 偏好 + Avoid List + 手写开局）
3. LLM 输出自愈（坏卡丢弃、option_id 去重、推荐位收敛、轴按数据判定）
4. `resolve_opening_option` / `render_opening_card` 的提示词投影
5. 下游提示词（扩写 `initial_state_block`、规划 `_opening_block`）
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.schemas.opening_conditions import (
    DEFAULT_T0_SCOPE,
    OpeningOption,
    OpeningProposal,
    T0Protagonist,
    T0Stage,
)
from app.services import opening_conditions as service


def _card(
    option_id: str,
    label: str,
    location: str,
    *,
    recommended: bool = False,
    on_stage: list[dict] | None = None,
) -> OpeningOption:
    return OpeningOption(
        option_id=option_id,
        label=label,
        stage=T0Stage(location=location, era="现代都市", local_rules=["主人问话必须答"]),
        protagonist=T0Protagonist(
            position="站在门厅中央",
            condition="浑身湿透",
            holding=["一把伞"],
            knows=["自己是来找人的"],
        ),
        on_stage=on_stage or [],
        immediate_pressure="管家正在倒数",
        first_conflict="主人要他立刻回答一个问题",
        is_recommended=recommended,
        scope=DEFAULT_T0_SCOPE,
    )


# ===========================================================================
# 1. schema 校验
# ===========================================================================


def test_stage_axis_requires_distinct_stages():
    proposal = OpeningProposal(
        variation_axis="stage",
        options=[
            _card("A", "鬼宅", "维多利亚活体鬼宅·门厅", recommended=True),
            _card("B", "公交", "末班公交·车厢"),
            _card("C", "灵堂", "灵堂·守夜间"),
        ],
    )
    assert len(proposal.options) == 3


def test_stage_axis_rejects_duplicate_stage():
    with pytest.raises(ValidationError, match="每个候选必须落在不同舞台"):
        OpeningProposal(
            variation_axis="stage",
            options=[
                _card("A", "门厅", "诡村·门厅", recommended=True),
                _card("B", "祠堂", "诡村·门厅"),
            ],
        )


def test_position_axis_requires_same_stage():
    proposal = OpeningProposal(
        variation_axis="position",
        options=[
            _card("A", "局外闯入", "诡村·祠堂", recommended=True),
            _card("B", "危险身份", "诡村·祠堂"),
        ],
    )
    assert {o.stage.location for o in proposal.options} == {"诡村·祠堂"}


def test_position_axis_rejects_different_stages():
    with pytest.raises(ValidationError, match="所有候选必须共享同一舞台"):
        OpeningProposal(
            variation_axis="position",
            options=[
                _card("A", "局外闯入", "诡村·祠堂", recommended=True),
                _card("B", "危险身份", "鬼宅·门厅"),
            ],
        )


def test_exactly_one_recommended_required():
    with pytest.raises(ValidationError, match="恰好有 1 个推荐开局"):
        OpeningProposal(
            variation_axis="stage",
            options=[
                _card("A", "鬼宅", "鬼宅·门厅", recommended=True),
                _card("B", "公交", "公交·车厢", recommended=True),
            ],
        )


def test_single_manual_card_is_auto_recommended():
    proposal = OpeningProposal(
        variation_axis="manual", options=[_card("A", "手写开局", "任意舞台")]
    )
    assert proposal.options[0].is_recommended is True


def test_duplicate_option_id_is_rejected():
    with pytest.raises(ValidationError, match="option_id 不能重复"):
        OpeningProposal(
            variation_axis="stage",
            options=[
                _card("A", "鬼宅", "鬼宅·门厅", recommended=True),
                _card("A", "公交", "公交·车厢"),
            ],
        )


# ===========================================================================
# 2. 提示词
# ===========================================================================


def test_build_opening_prompt_contains_kernel_and_preferences():
    system_prompt, user_prompt = service.build_opening_prompt(
        kernel={"story_premise": "惊悚幽默异世界", "protagonist_core": {"role": "外卖员"}},
        user_preference=["开局必须落在诡村"],
        opening_style="in_medias_res",
        avoid=["鬼宅礼仪"],
    )
    assert "Opening Designer" in system_prompt
    assert "严禁给主角起名字" in system_prompt
    assert "variation_axis" in system_prompt
    assert "惊悚幽默异世界" in user_prompt
    assert "开局必须落在诡村" in user_prompt
    assert "强冲突入场" in user_prompt
    assert "- 鬼宅礼仪" in user_prompt


def test_build_opening_prompt_switches_to_manual_template():
    system_prompt, user_prompt = service.build_opening_prompt(
        kernel={"story_premise": "测试"}, manual_opening="主角在停尸房醒来，手边有一张纸条"
    )
    assert "作者已经写好了自己想要的开局" in system_prompt
    assert "主角在停尸房醒来" in user_prompt


# ===========================================================================
# 3. 自愈
# ===========================================================================


def _raw_payload(axis: str = "stage") -> dict:
    return {
        "variation_axis": axis,
        "options": [
            {
                "option_id": "A",
                "label": "规则礼仪流",
                "stage": {"location": "维多利亚活体鬼宅·门厅", "era": "维多利亚", "local_rules": ["主人问话必须答"]},
                "protagonist": {"position": "门厅中央", "condition": "湿透", "holding": ["伞"], "knows": []},
                "on_stage": [{"name": "管家", "position": "楼梯口", "condition": "面带微笑", "holding": []}],
                "immediate_pressure": "管家在倒数",
                "first_conflict": "必须回答主人的问题",
                "is_recommended": True,
            },
            {
                "option_id": "B",
                "label": "末班车播报流",
                "stage": {"location": "末班公交·车厢", "era": "现代"},
                "protagonist": {"position": "最后一排", "condition": "困倦"},
                "on_stage": [],
                "immediate_pressure": "报站声念出了不存在的站名",
                "first_conflict": "没人敢下车",
                "is_recommended": False,
            },
        ],
    }


def test_normalize_opening_proposal_reads_valid_payload():
    proposal = service.normalize_opening_proposal(_raw_payload())
    assert proposal.variation_axis == "stage"
    assert len(proposal.options) == 2
    assert proposal.options[0].stage.local_rules == ["主人问话必须答"]
    assert proposal.options[0].on_stage[0].name == "管家"
    assert proposal.options[0].scope == DEFAULT_T0_SCOPE


def test_normalize_opening_proposal_drops_broken_card():
    payload = _raw_payload()
    payload["options"].append({"option_id": "C", "label": "没有舞台"})
    proposal = service.normalize_opening_proposal(payload)
    assert [o.option_id for o in proposal.options] == ["A", "B"]


def test_normalize_opening_proposal_dedupes_option_ids():
    payload = _raw_payload()
    payload["options"][1]["option_id"] = "A"
    proposal = service.normalize_opening_proposal(payload)
    assert [o.option_id for o in proposal.options] == ["A", "B"]


def test_normalize_opening_proposal_trusts_data_over_declared_axis():
    payload = _raw_payload()
    payload["variation_axis"] = "position"  # 嘴上说同舞台，实际两个舞台
    proposal = service.normalize_opening_proposal(payload)
    assert proposal.variation_axis == "stage"


def test_normalize_opening_proposal_fills_recommended_when_missing():
    payload = _raw_payload()
    for opt in payload["options"]:
        opt["is_recommended"] = False
    proposal = service.normalize_opening_proposal(payload)
    assert sum(1 for o in proposal.options if o.is_recommended) == 1
    assert proposal.options[0].is_recommended is True


def test_normalize_opening_proposal_manual_keeps_single_card():
    payload = _raw_payload()
    proposal = service.normalize_opening_proposal(payload, manual=True)
    assert proposal.variation_axis == "manual"
    assert len(proposal.options) == 1
    assert proposal.options[0].is_recommended is True


def test_normalize_opening_proposal_raises_on_garbage():
    from app.core.errors import HardValidationFailed

    with pytest.raises(HardValidationFailed) as exc_info:
        service.normalize_opening_proposal("[1]")
    assert "不是 JSON 对象" in str(exc_info.value)

    with pytest.raises(HardValidationFailed) as exc_info2:
        service.normalize_opening_proposal({"options": []})
    assert "没有一张可用的 t=0 卡" in str(exc_info2.value)


def test_fallback_opening_proposal_is_valid():
    fallback = service._fallback_opening_proposal({"protagonist_core": {"role": "守夜人", "primary_goal": "活到天亮"}})
    assert len(fallback.options) == 3
    assert sum(1 for o in fallback.options if o.is_recommended) == 1
    assert all(o.stage.location for o in fallback.options)


# ===========================================================================
# 4. 提示词投影
# ===========================================================================


_SELECTION = {
    "opening_conditions_version": "3.0",
    "variation_axis": "stage",
    "options": [
        _card(
            "A",
            "规则礼仪流",
            "维多利亚活体鬼宅·门厅",
            recommended=True,
            on_stage=[{"name": "老管家", "position": "楼梯口", "condition": "面带微笑", "holding": []}],
        ).model_dump(mode="json"),
        _card("B", "末班车播报流", "末班公交·车厢").model_dump(mode="json"),
    ],
    "chosen_option_id": "A",
    "confirmed": True,
}


def test_resolve_opening_option_reads_chosen_card():
    card = service.resolve_opening_option(_SELECTION)
    assert card["option_id"] == "A"
    assert card["stage"]["location"] == "维多利亚活体鬼宅·门厅"
    assert card["on_stage"][0]["name"] == "老管家"


def test_resolve_opening_option_falls_back_to_first():
    raw = {k: v for k, v in _SELECTION.items() if k != "chosen_option_id"}
    card = service.resolve_opening_option(raw)
    assert card["option_id"] == "A"


def test_resolve_opening_option_empty_for_nothing():
    for empty in (None, {}, {"options": []}):
        assert service.resolve_opening_option(empty) == {}


def test_render_opening_card_lists_stage_and_cast():
    card = service.resolve_opening_option(_SELECTION)
    block = service.render_opening_card(card)
    assert "维多利亚活体鬼宅·门厅" in block
    assert "主角此刻" in block
    assert "此刻在场" in block
    assert "老管家" in block
    assert "卡外的人、物、信息" in block


def test_initial_state_block_projects_card():
    from app.services.bible_pipeline import BibleContext

    ctx = BibleContext(kernel={}, opening_conditions=_SELECTION)
    block = ctx.initial_state_block
    assert "已选定的开局卡" in block
    assert "维多利亚活体鬼宅·门厅" in block
    assert "老管家" in block
    assert "（）" not in block


def test_initial_state_block_empty_without_opening():
    from app.services.bible_pipeline import BibleContext

    assert BibleContext(kernel={}).initial_state_block == ""
    assert BibleContext(kernel={}, opening_conditions={}).initial_state_block == ""


def test_opening_block_projects_card_for_planner():
    from app.services.onboarding import _opening_block

    block = _opening_block(_SELECTION)
    assert "开局卡" in block
    assert "维多利亚活体鬼宅·门厅" in block
    assert "卡外的人、物、信息视为尚未发生" in block


def test_opening_block_empty_without_card():
    from app.services.onboarding import _opening_block

    assert _opening_block(None) == ""
    assert _opening_block({}) == ""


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
    """`/bible/expand` 不带 opening_conditions 时要能从库里补上选中卡。"""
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
    assert "维多利亚活体鬼宅·门厅" in ctx.initial_state_block
