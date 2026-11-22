import pytest
from unittest.mock import AsyncMock
from pydantic import ValidationError

from app.schemas.arc_blueprint import (
    ArcBlueprintV3,
    ChapterBlueprint,
    ChapterWaypoint,
    ExitHookSpec,
    GravityPull,
)
from app.schemas.architecture import (
    CharacterArcPlan,
    CharacterArcStage,
    ForeshadowBlueprint,
    MysteryAndForeshadowBlueprint,
    MysteryBlueprintV2,
    MysteryRevealLayerV2,
    NarrativeArchitectureV2_1,
    StoryArcBlueprint,
    WorldClockStep,
)
from app.services.arc_blueprint import _fallback_blueprint, generate_arc_blueprint_v3
from app.services.architecture import normalize_architecture


def test_chapter_blueprint_waypoint_ordering_validation():
    # Valid ordering: 1, 2, 3
    valid_waypoints = [
        ChapterWaypoint(
            waypoint_id="wp_01",
            order=1,
            objective="主角在避难所完成初步检查，确认周围暂无威胁",
            tone_checkpoint="紧张压抑",
        ),
        ChapterWaypoint(
            waypoint_id="wp_02",
            order=2,
            objective="发现避难所氧气过滤装置异常报警，危机爆发",
            tone_checkpoint="危机爆发",
        ),
        ChapterWaypoint(
            waypoint_id="wp_03",
            order=3,
            objective="主角找到紧急备用电池，但发现时间出现诡异倒流",
            tone_checkpoint="悬念未决",
        ),
    ]
    chap = ChapterBlueprint(
        chapter_no=1,
        working_title="第一章 绝境初显",
        chapter_goal="确立绝境与核心机制",
        entry_premise="主角在地下避难所苏醒",
        active_conflict_and_pressure="据点防御被异种突破",
        waypoints=valid_waypoints,
        gravity_pull=GravityPull(advance_thread_ids=["t1"]),
        estimated_turns=3,
        director_freedom_space="允许自由探索避难所角落",
        exit_hook=ExitHookSpec(hook_type="cliffhanger", hook_target="门外传来重击声"),
    )
    assert len(chap.waypoints) == 3

    # Invalid ordering: discontinuous or non 1..N sequence
    invalid_waypoints = [
        ChapterWaypoint(
            waypoint_id="wp_01",
            order=1,
            objective="主角在避难所完成初步检查，确认周围暂无威胁",
            tone_checkpoint="平静",
        ),
        ChapterWaypoint(
            waypoint_id="wp_03",
            order=3,
            objective="主角找到紧急备用电池，但发现时间出现诡异倒流",
            tone_checkpoint="激变",
        ),
    ]
    with pytest.raises(ValidationError):
        ChapterBlueprint(
            chapter_no=1,
            working_title="错误测试",
            chapter_goal="测试异常排序",
            entry_premise="起点",
            active_conflict_and_pressure="冲突压力",
            waypoints=invalid_waypoints,
            gravity_pull=GravityPull(advance_thread_ids=["t1"]),
            estimated_turns=2,
            director_freedom_space="自由空间",
            exit_hook=ExitHookSpec(hook_type="cliffhanger", hook_target="悬念目标"),
        )


def test_chapter_waypoint_coerces_string_foreshadow_op_and_short_objective():
    """验证当模型只给出字符串 foreshadow_op ('f1') 以及 9 字 objective 时，能自愈且合法解析。"""
    wp = ChapterWaypoint.model_validate({
        "waypoint_id": "wp_01",
        "order": 1,
        "objective": "规则对抗的局限初现",  # 9 个字，不再报 string_too_short
        "foreshadow_op": "f1",  # 字符串形式，自愈为规范对象
    })
    assert wp.objective == "规则对抗的局限初现"
    assert wp.foreshadow_op is not None
    assert wp.foreshadow_op.foreshadow_id == "f1"
    assert wp.foreshadow_op.action == "plant"


def test_narrative_architecture_v2_1_validation():
    char_arcs = [
        CharacterArcPlan(
            character_id="char_mc",
            narrative_role="绝对主角，时间循环的核心承载者",
            starting_flaw_or_baseline="极度缺乏安全感，对危机反应被动且恐慌",
            arc_theme="从被动求生到主动掌控",
            arc_stages=[
                CharacterArcStage(
                    stage_id="stage_01",
                    stage_name="困惑绝望",
                    trigger_event="初次死亡与时间重置",
                    behavioral_and_emotional_shift="不愿相信轮回，极度恐慌",
                ),
                CharacterArcStage(
                    stage_id="stage_02",
                    stage_name="试探与理性",
                    trigger_event="记录死亡规律",
                    behavioral_and_emotional_shift="压抑情感，建立冰冷理性",
                ),
            ],
        )
    ]

    story_arcs = [
        StoryArcBlueprint(
            arc_id="arc_01",
            volume_no=1,
            arc_name="避难所破局",
            estimated_chapter_range="第1~3章",
            arc_goal="找出第一重循环出口",
            central_tension="时间倒计时 vs 怪物破门",
            target_character_arc_stages=["stage_01"],
            tone_and_relief_beat="惊悚压抑中夹带一丝智力博弈",
            exit_state_shift="主角确认自身处于时间循环",
        )
    ]

    world_clock = [
        WorldClockStep(
            clock_step=1,
            pressure_source="避难所空气过滤机故障",
            escalation_effect="氧气浓度下降，迫使主角在30分钟内离开据点",
        )
    ]

    mf_blueprint = MysteryAndForeshadowBlueprint(
        mysteries=[
            MysteryBlueprintV2(
                mystery_id="myst_01",
                question="是谁启动了怀表？",
                reveal_layers=[
                    MysteryRevealLayerV2(
                        layer="layer_01",
                        reader_revelation="表盘刻度倒流",
                        character_revelation="发现时间异常",
                    )
                ],
            )
        ],
        foreshadow_blueprints=[
            ForeshadowBlueprint(
                foreshadow_id="fs_01",
                summary="怀表暗纹",
                target_plant_arc_id="arc_01",
            )
        ],
    )

    arch = NarrativeArchitectureV2_1(
        core_theme="绝境中的人性光芒",
        story_arcs=story_arcs,
        world_escalation_clock=world_clock,
        character_arcs=char_arcs,
        mystery_and_foreshadow_blueprint=mf_blueprint,
    )
    assert arch.story_arcs[0].arc_id == "arc_01"

    # Test invalid cross-reference: non-existent stage_id
    invalid_story_arcs = [
        StoryArcBlueprint(
            arc_id="arc_01",
            volume_no=1,
            arc_name="测试弧",
            estimated_chapter_range="第1~3章",
            arc_goal="目标",
            central_tension="张力",
            target_character_arc_stages=["non_existent_stage"],
            tone_and_relief_beat="基调",
            exit_state_shift="状态跃迁",
        )
    ]
    with pytest.raises(ValidationError):
        NarrativeArchitectureV2_1(
            core_theme="绝境中的人性光芒",
            story_arcs=invalid_story_arcs,
            world_escalation_clock=world_clock,
            character_arcs=char_arcs,
            mystery_and_foreshadow_blueprint=mf_blueprint,
        )


@pytest.mark.asyncio
async def test_generate_arc_blueprint_v3_fallback():
    bible = {
        "world": {"world_name": "灰烬废土"},
        "characters": [
            {"character_id": "char_mc", "name": "沈淮", "role": "protagonist", "persona_tags": ["冷静", "果断"]},
            {"character_id": "char_ally", "name": "林遥", "role": "supporting", "persona_tags": ["热血", "忠诚"]},
        ],
        "key_items": [{"id": "item_watch", "name": "老式黄铜怀表", "possession_rule": "主角随身"}],
    }

    mock_session = AsyncMock()
    blueprint = await generate_arc_blueprint_v3(
        session=mock_session,
        kernel={},
        bible=bible,
        genesis={},
        contract={},
        architecture={},
        target_arc_id="arc_01",
    )

    assert isinstance(blueprint, ArcBlueprintV3)
    assert blueprint.target_arc_id == "arc_01"
    assert len(blueprint.chapters) == 3
    for ch in blueprint.chapters:
        assert 2 <= len(ch.waypoints) <= 4
        assert 2 <= ch.estimated_turns <= 4
        assert ch.exit_hook.hook_type in [
            "cliffhanger",
            "reversal_reveal",
            "mystery_question",
            "emotional_punch",
            "anticipation",
        ]


def test_normalize_architecture_preserves_v2_1():
    raw_arch = {
        "core_theme": "命运对抗",
        "story_arcs": [
            {
                "arc_id": "arc_01",
                "volume_no": 1,
                "arc_name": "初始危机",
                "estimated_chapter_range": "第1~3章",
                "arc_goal": "活过前三章",
                "central_tension": "生存危机",
                "target_character_arc_stages": ["stage_01"],
                "tone_and_relief_beat": "紧绷",
                "exit_state_shift": "发现循环",
            }
        ],
        "character_arcs": [
            {
                "character_id": "char_01",
                "narrative_role": "主角",
                "starting_flaw_or_baseline": "盲目",
                "arc_theme": "成长",
                "arc_stages": [
                    {
                        "stage_id": "stage_01",
                        "stage_name": "初探",
                        "trigger_event": "初遇危险",
                        "behavioral_and_emotional_shift": "惊惶转沉稳",
                    }
                ],
            }
        ],
        "world_escalation_clock": [
            {
                "clock_step": 1,
                "pressure_source": "外部异变",
                "escalation_effect": "辐射加剧",
            }
        ],
    }
    normalized, issues = normalize_architecture(raw_arch)
    assert len(normalized["story_arcs"]) == 1
    assert normalized["story_arcs"][0]["arc_id"] == "arc_01"
    assert len(normalized["character_arcs"]) == 1
    assert len(normalized["world_escalation_clock"]) == 1


def test_foreshadow_window_spec_alias_tolerance_and_blueprint_repair():
    from app.core.schema_repair import align_dict_to_schema
    from app.schemas.arc_blueprint import ForeshadowWindowSpec

    # 1. 验证单个 Spec 对 'id' 漂移的自愈
    spec = ForeshadowWindowSpec.model_validate({
        "id": "f1",
        "description": "怀表指针异常",
        "plant_by_chapter": 1,
        "no_reveal_before_chapter": 2,
    })
    assert spec.foreshadow_id == "f1"

    # 2. 验证整包蓝图在 align_dict_to_schema 下对 'id' 的对齐修复
    raw_bp = {
        "blueprint_version": "3.0",
        "lifecycle_status": "draft",
        "target_arc_id": "arc_01",
        "volume_no": 1,
        "arc_summary": "单元总述",
        "foreshadow_windows": [
            {"id": "f1", "description": "伏笔1", "plant_by_chapter": 1, "no_reveal_before_chapter": 2, "close_by_chapter": None},
            {"id": "f2", "description": "伏笔2", "plant_by_chapter": 1, "no_reveal_before_chapter": 3, "close_by_chapter": None},
        ],
        "chapters": [],
    }
    repaired, changes = align_dict_to_schema(raw_bp, ArcBlueprintV3)
    assert len(changes) == 2
    assert repaired["foreshadow_windows"][0]["foreshadow_id"] == "f1"
    assert repaired["foreshadow_windows"][1]["foreshadow_id"] == "f2"

