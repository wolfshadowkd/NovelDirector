"""Step 3A：开局锚点提案（OpeningAnchorProposal）单元与集成测试。

覆盖：
1. StoryMilestone 与 AnchorOption 数据校验
2. OpeningAnchorProposal.validate_timeline_partition 数学级时间轴划分校验
   - 连续前缀 + 连续后缀严格校验
   - 重复 milestone_id 拦截
   - 推荐项数量校验（恰好 1 个）
   - 不连续/缺失/重叠划分拦截
3. 提示词拼装（Kernel + Bible + Preference）
4. LLM 输出自愈与兜底机制
5. API 接口测试（POST /onboarding/opening/draft）
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.schemas.opening_conditions import (
    AnchorOption,
    OpeningAnchorProposal,
    StoryMilestone,
)
from app.services import opening_conditions as service


def _sample_milestones() -> list[StoryMilestone]:
    return [
        StoryMilestone(milestone_id="M1", summary="世界异变，危机前置发生"),
        StoryMilestone(milestone_id="M2", summary="主角在避难所发现异常"),
        StoryMilestone(milestone_id="M3", summary="危机突破外防线"),
        StoryMilestone(milestone_id="M4", summary="主角被迫深入险境"),
    ]


def _sample_options() -> list[AnchorOption]:
    return [
        AnchorOption(
            option_id="A",
            label="异动初现（日常铺垫）",
            opening_scene_preview="主角在据点整备物资，暗流涌动",
            pacing_note="节奏平稳，人物性格充分展现",
            occurred_milestone_ids=["M1"],
            excluded_milestone_ids=["M2", "M3", "M4"],
            is_recommended=True,
        ),
        AnchorOption(
            option_id="B",
            label="危机爆发（强冲突切入）",
            opening_scene_preview="警报轰鸣，据点被突破",
            pacing_note="黄金三章强抓手，即时生死考验",
            occurred_milestone_ids=["M1", "M2"],
            excluded_milestone_ids=["M3", "M4"],
            is_recommended=False,
        ),
    ]


def test_valid_timeline_partition_passes():
    proposal = OpeningAnchorProposal(
        story_milestones=_sample_milestones(),
        anchor_options=_sample_options(),
    )
    assert len(proposal.story_milestones) == 4
    assert len(proposal.anchor_options) == 2
    assert proposal.anchor_options[0].is_recommended is True


def test_duplicate_milestone_id_is_rejected():
    milestones = [
        StoryMilestone(milestone_id="M1", summary="事件一"),
        StoryMilestone(milestone_id="M1", summary="事件二"),
    ]
    options = [
        AnchorOption(
            option_id="A",
            label="切入点A",
            opening_scene_preview="场景预览",
            pacing_note="节奏说明",
            occurred_milestone_ids=["M1"],
            excluded_milestone_ids=[],
            is_recommended=True,
        ),
        AnchorOption(
            option_id="B",
            label="切入点B",
            opening_scene_preview="场景预览",
            pacing_note="节奏说明",
            occurred_milestone_ids=[],
            excluded_milestone_ids=["M1"],
            is_recommended=False,
        ),
    ]
    with pytest.raises(ValidationError, match="milestone_id 不能重复"):
        OpeningAnchorProposal(story_milestones=milestones, anchor_options=options)


def test_no_recommended_option_is_rejected():
    options = _sample_options()
    options[0].is_recommended = False
    options[1].is_recommended = False
    with pytest.raises(ValidationError, match="必须恰好有 1 个 is_recommended=True"):
        OpeningAnchorProposal(story_milestones=_sample_milestones(), anchor_options=options)


def test_multiple_recommended_options_is_rejected():
    options = _sample_options()
    options[0].is_recommended = True
    options[1].is_recommended = True
    with pytest.raises(ValidationError, match="必须恰好有 1 个 is_recommended=True"):
        OpeningAnchorProposal(story_milestones=_sample_milestones(), anchor_options=options)


def test_discontinuous_timeline_partition_is_rejected():
    options = [
        AnchorOption(
            option_id="A",
            label="乱序切入",
            opening_scene_preview="场景预览",
            pacing_note="节奏说明",
            occurred_milestone_ids=["M2"],  # 跳过了 M1
            excluded_milestone_ids=["M1", "M3", "M4"],
            is_recommended=True,
        ),
        AnchorOption(
            option_id="B",
            label="正常切入",
            opening_scene_preview="场景预览",
            pacing_note="节奏说明",
            occurred_milestone_ids=["M1"],
            excluded_milestone_ids=["M2", "M3", "M4"],
            is_recommended=False,
        ),
    ]
    with pytest.raises(ValidationError, match="时间轴切分不连续或不完整"):
        OpeningAnchorProposal(story_milestones=_sample_milestones(), anchor_options=options)


def test_incomplete_timeline_partition_is_rejected():
    options = [
        AnchorOption(
            option_id="A",
            label="遗漏切入",
            opening_scene_preview="场景预览",
            pacing_note="节奏说明",
            occurred_milestone_ids=["M1"],
            excluded_milestone_ids=["M2", "M3"],  # 遗漏了 M4
            is_recommended=True,
        ),
        AnchorOption(
            option_id="B",
            label="正常切入",
            opening_scene_preview="场景预览",
            pacing_note="节奏说明",
            occurred_milestone_ids=["M1"],
            excluded_milestone_ids=["M2", "M3", "M4"],
            is_recommended=False,
        ),
    ]
    with pytest.raises(ValidationError, match="时间轴切分不连续或不完整"):
        OpeningAnchorProposal(story_milestones=_sample_milestones(), anchor_options=options)


def test_build_anchor_proposal_prompt_contains_kernel_and_bible():
    sys_prompt, user_prompt = service.build_anchor_proposal_prompt(
        kernel={"title": "测试小说", "protagonist_core": {"name": "林巡"}},
        bible={"characters": [{"character_id": "c_protagonist", "name": "林巡"}]},
        user_opening_preference="希望开局直接爆发危机",
    )
    assert "Opening Anchor Designer" in sys_prompt
    assert "occurred_milestone_ids" in sys_prompt
    assert "林巡" in user_prompt
    assert "希望开局直接爆发危机" in user_prompt


def test_normalize_anchor_proposal_heals_partition():
    # 模拟模型输出切分不完整，规整逻辑自动修复为合法的前缀/后缀切分
    raw_payload = {
        "story_milestones": [
            {"milestone_id": "M1", "summary": "异变初起"},
            {"milestone_id": "M2", "summary": "庇护所失守"},
            {"milestone_id": "M3", "summary": "主角逃离"},
        ],
        "anchor_options": [
            {
                "option_id": "A",
                "label": "前哨站切入",
                "opening_scene_preview": "主角收拾行囊",
                "pacing_note": "节奏适中",
                "occurred_milestone_ids": ["M1"],
                "excluded_milestone_ids": [],  # 模型漏填了 excluded
                "is_recommended": True,
            },
            {
                "option_id": "B",
                "label": "突围战切入",
                "opening_scene_preview": "战火纷飞",
                "pacing_note": "激烈",
                "occurred_milestone_ids": ["M1", "M2"],
                "excluded_milestone_ids": ["M3"],
                "is_recommended": False,
            },
        ],
    }
    proposal = service.normalize_anchor_proposal(raw_payload)
    assert proposal.anchor_options[0].occurred_milestone_ids == ["M1"]
    assert proposal.anchor_options[0].excluded_milestone_ids == ["M2", "M3"]
    assert proposal.anchor_options[0].is_recommended is True


def test_fallback_anchor_proposal_is_valid():
    fallback = service._fallback_anchor_proposal()
    assert len(fallback.story_milestones) >= 2
    assert len(fallback.anchor_options) >= 2
    assert sum(1 for o in fallback.anchor_options if o.is_recommended) == 1


def test_normalize_anchor_proposal_raises_hard_validation_on_array_or_invalid():
    from app.core.errors import HardValidationFailed

    # 测试模型仅返回 [1] 时必须直接抛出异常，绝不静默换成假数据模板
    with pytest.raises(HardValidationFailed) as exc_info:
        service.normalize_anchor_proposal("[1]")
    assert "不是合法的 JSON 对象" in str(exc_info.value)

    # 测试返回缺少 milestones 时报错
    with pytest.raises(HardValidationFailed) as exc_info2:
        service.normalize_anchor_proposal({"story_milestones": []})
    assert "缺失或少于 2 个阶段" in str(exc_info2.value)


def test_normalize_anchor_proposal_preserves_empty_occurred_and_8_milestones():
    raw_payload = {
        "story_milestones": [
            {"milestone_id": "M1", "summary": "林寻与陈默在废墟中遭遇怪物袭击"},
            {"milestone_id": "M2", "summary": "陈默为救林寻而惨死"},
            {"milestone_id": "M3", "summary": "林寻触发‘回溯之表’，世界重置"},
            {"milestone_id": "M4", "summary": "林寻在重置后的时间线中惊醒"},
            {"milestone_id": "M5", "summary": "林寻利用前世记忆尝试改变陈默的命运"},
            {"milestone_id": "M6", "summary": "林寻发现‘无论如何陈默仍会死亡’的绝望"},
            {"milestone_id": "M7", "summary": "林寻开始收集信息，寻找循环真相"},
            {"milestone_id": "M8", "summary": "外部势力线索浮现，冲突升级"},
        ],
        "anchor_options": [
            {
                "option_id": "A",
                "label": "血溅时刻：挚友牺牲的瞬间",
                "opening_scene_preview": "林寻满脸是血，死死盯着倒在血泊中的陈默，周围是嘶吼的怪物。",
                "pacing_note": "危机爆发切入式",
                "occurred_milestone_ids": ["M1"],
                "excluded_milestone_ids": ["M2", "M3", "M4", "M5", "M6", "M7", "M8"],
                "is_recommended": False,
            },
            {
                "option_id": "B",
                "label": "重置惊醒：死循环的起点",
                "opening_scene_preview": "林寻从床上猛然惊醒，冷汗浸透衣衫，看了一眼墙上的挂钟。",
                "pacing_note": "悬念倒叙切入式",
                "occurred_milestone_ids": ["M1", "M2", "M3", "M4"],
                "excluded_milestone_ids": ["M5", "M6", "M7", "M8"],
                "is_recommended": True,
            },
            {
                "option_id": "C",
                "label": "日常反衬：末日前的平静",
                "opening_scene_preview": "林寻正用黑历史嘲笑陈默，两人坐在废墟上分食罐头。",
                "pacing_note": "日常铺垫推进式",
                "occurred_milestone_ids": [],
                "excluded_milestone_ids": ["M1", "M2", "M3", "M4", "M5", "M6", "M7", "M8"],
                "is_recommended": False,
            },
        ],
    }
    proposal = service.normalize_anchor_proposal(raw_payload)
    # 验证 8 个里程碑完整保留，没有被粗暴截断为 6 个
    assert len(proposal.story_milestones) == 8
    assert [m.milestone_id for m in proposal.story_milestones] == [
        "M1", "M2", "M3", "M4", "M5", "M6", "M7", "M8"
    ]

    opt_c = next(o for o in proposal.anchor_options if o.option_id == "C")
    # 核心回归测试：选项 C 的 occurred_milestone_ids 必须严格保持为空列表 []，严禁被篡改为 ['M1', 'M2', 'M3']
    assert opt_c.occurred_milestone_ids == []
    assert opt_c.excluded_milestone_ids == [
        "M1", "M2", "M3", "M4", "M5", "M6", "M7", "M8"
    ]


@pytest.mark.asyncio
async def test_onboarding_opening_draft_endpoint(client, project, session_factory):
    project_id = project["project"]["id"]
    base = f"/api/projects/{project_id}/architecture"

    response = await client.post(f"{base}/onboarding/opening/draft", json={})
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["source"] in {"model", "fallback", "fake"}
    assert "proposal" in data or "anchor_options" in data["document"]


# ===========================================================================
# resolve_anchor：扩写提示词里的开局锚点不能是空括号
#
# 线上现象：扩写提示词出现「- 已锁定开局锚点：（）」，模型拿到空锚点等于没有约束。
# 根因：`initial_state_block` 读的是 `opening_anchor.label` / `opening_anchor.story_moment`，
# 但库里存的是提案形态（`story_milestones` + `anchor_options[].is_recommended`），
# 那两个键在任何形态里都不存在。
# ===========================================================================

_PROPOSAL_DOC = {
    "opening_conditions_version": "2.0",
    "story_milestones": [
        {"milestone_id": "M1", "summary": "陈屿与苏晚在废弃医院并肩逃亡"},
        {"milestone_id": "M2", "summary": "苏晚为救陈屿而牺牲"},
        {"milestone_id": "M3", "summary": "陈屿捡到具备回溯能力的手表"},
    ],
    "anchor_options": [
        {
            "option_id": "A",
            "label": "危机爆发：废弃医院中苏晚为救陈屿牺牲",
            "opening_scene_preview": "废弃医院走廊，危险声响逼近，苏晚挡在陈屿前",
            "pacing_note": "强冲突切入",
            "occurred_milestone_ids": ["M1"],
            "excluded_milestone_ids": ["M2", "M3"],
            "is_recommended": True,
        },
        {
            "option_id": "B",
            "label": "回溯之后：第二次醒来",
            "opening_scene_preview": "陈屿在病床上惊醒",
            "pacing_note": "悬念倒叙切入",
            "occurred_milestone_ids": ["M1", "M2", "M3"],
            "excluded_milestone_ids": [],
            "is_recommended": False,
        },
    ],
}


def test_resolve_anchor_reads_proposal_shape():
    """提案形态：标签取自 is_recommended 那一项，事件 id 要展开成「M1：摘要」。"""
    anchor = service.resolve_anchor(_PROPOSAL_DOC)

    assert anchor["label"] == "危机爆发：废弃医院中苏晚为救陈屿牺牲"
    assert anchor["preview"] == "废弃医院走廊，危险声响逼近，苏晚挡在陈屿前"
    assert anchor["occurred"] == ["M1：陈屿与苏晚在废弃医院并肩逃亡"]
    assert anchor["excluded"] == ["M2：苏晚为救陈屿而牺牲", "M3：陈屿捡到具备回溯能力的手表"]


def test_resolve_anchor_falls_back_to_flat_shape():
    """扁平形态（旧文档）：只有 opening_anchor 与顶层 excluded_events。"""
    flat = {
        "opening_anchor": {
            "relative_position": {"value": "故事开始前三天", "status": "confirmed"},
            "description": {"value": "城市尚未陷落", "status": "confirmed"},
        },
        "excluded_events": [{"event": "丧尸潮爆发"}, "苏晚死亡"],
    }
    anchor = service.resolve_anchor(flat)

    assert anchor["label"] == "故事开始前三天"
    assert anchor["preview"] == "城市尚未陷落"
    assert anchor["excluded"] == ["丧尸潮爆发", "苏晚死亡"]


def test_resolve_anchor_returns_empty_when_nothing_usable():
    """空文档要返回 {}，调用方据此跳过整段——而不是打印「（）」。"""
    for empty in (None, {}, {"opening_anchor": {}}, {"story_milestones": []}):
        assert service.resolve_anchor(empty) == {}


def test_initial_state_block_never_emits_empty_anchor():
    """扩写提示词里不能再出现「已锁定开局锚点：（）」这种空锚点。"""
    from app.services.bible_pipeline import BibleContext

    ctx = BibleContext(kernel={}, opening_conditions=_PROPOSAL_DOC)
    block = ctx.initial_state_block

    assert "已锁定开局锚点" in block
    assert "（）" not in block
    # 锚点标签本身带冒号，必须用「」括住，否则读成两层冒号
    assert "「危机爆发：废弃医院中苏晚为救陈屿牺牲」" in block
    # 已发生 / 未发生事件都要落进提示词，且带缩进（不能拼成「：- M1：…」）
    assert "  - M1：陈屿与苏晚在废弃医院并肩逃亡" in block
    assert "  - M2：苏晚为救陈屿而牺牲" in block
    assert "：- M1" not in block


def test_initial_state_block_skips_anchor_section_when_absent():
    """没有开局条件时整段省略，不留空标题。"""
    from app.services.bible_pipeline import BibleContext

    ctx = BibleContext(kernel={})
    assert ctx.initial_state_block == ""
    assert "开局时间锚点" not in BibleContext(kernel={}, opening_conditions={}).initial_state_block


def test_opening_block_keeps_time_anchor_for_proposal_shape():
    """规划师提示词也要拿到时间起点。

    `_opening_block` 原来只读 `opening_anchor.relative_position`，提案形态的库
    直接返回 ""——规划师既不知道三章从哪一刻开始，也看不到哪些事件尚未发生，
    于是自己挑一个起点，跟作者确认的锚点打架。
    """
    from app.services.onboarding import _opening_block

    block = _opening_block(_PROPOSAL_DOC)

    assert "故事开局" in block
    assert "「危机爆发：废弃医院中苏晚为救陈屿牺牲」" in block
    assert "起点之前已发生：M1：" in block
    # 「尚未发生」不能写成禁令，否则三章之后全被这条约束住
    assert "此刻尚未发生" in block
    assert "M3：陈屿捡到具备回溯能力的手表" in block
    # 扁平形态一条都没有时不能凭空造出「一无所有」之外的世界条件
    assert "开局人物状态" not in block


@pytest.mark.asyncio
async def test_build_context_loads_raw_opening_conditions_from_store(client, project):
    """`/bible/expand` 不带 opening_conditions 时要能从库里补上，且不能丢锚点。

    `get_opening_conditions` 返回的是界面视图，提案形态的 `document` 是 None，
    照它取会让整段开局锚点被静默跳过。
    """
    from app.db.session import SessionLocal
    from app.services import opening_conditions as oc
    from app.services.bible_pipeline import build_context

    project_id = project["project"]["id"]
    async with SessionLocal() as session:
        await oc.write_opening_conditions(session, project_id, _PROPOSAL_DOC)
        await session.commit()

    async with SessionLocal() as session:
        ctx = await build_context(session, project_id, kernel={})

    assert ctx.opening_conditions, "库里明明有开局条件，却被当成没有"
    assert "「危机爆发：废弃医院中苏晚为救陈屿牺牲」" in ctx.initial_state_block
    assert "（）" not in ctx.initial_state_block
