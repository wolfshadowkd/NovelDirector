import pytest
from unittest.mock import AsyncMock
from pydantic import ValidationError

from app.schemas.arc_blueprint import (
    ArcBlueprintV3,
    ChapterBlueprint,
    ExitHookSpec,
    GravityPull,
    SceneAffordance,
)
from app.schemas.architecture import (
    CharacterArcPlan,
    CharacterArcStage,
    ForeshadowBlueprint,
    MysteryAndForeshadowBlueprint,
    MysteryBlueprintV2,
    NarrativeArchitectureV2_1,
    StoryArcBlueprint,
    WorldClockStep,
)
from app.services.arc_blueprint import generate_arc_blueprint_v3
from app.services.architecture import normalize_architecture


def test_chapter_blueprint_has_no_waypoints():
    """waypoints 已删除：局面卡只由靶心 + 无序要素 + 压力 + 护栏组成。

    旧版每章 2~4 条「必须发生」被写成具体台词，模型为了对齐会把它们逐字抄进
    导演台选项——选项还没给作者点，这一章已经演完了。这里钉住它不会再回来。
    """
    chap = ChapterBlueprint(
        chapter_no=1,
        working_title="第一章 绝境初显",
        chapter_goal="确立绝境与核心机制",
        entry_premise="主角在地下避难所苏醒",
        active_conflict_and_pressure="据点防御被异种突破",
        gravity_pull=GravityPull(advance_thread_ids=["t1"]),
        estimated_turns=3,
        director_freedom_space="允许自由探索避难所角落",
        exit_hook=ExitHookSpec(hook_type="cliffhanger"),
    )
    assert not hasattr(chap, "waypoints")
    assert chap.commercial_guardrails.contract_slots == []
    assert chap.hook_requirement == ""


def test_legacy_waypoints_are_downgraded_not_replayed():
    """旧快照带 waypoints：只把目标降级成一句靶心补全，不再产生路标与契约槽位。

    旧章节打开时不能因为字段没有了就打不开；但也不能把那份剧本原样装回来。
    """
    chap = ChapterBlueprint.model_validate(
        {
            "chapter_no": 1,
            "working_title": "旧章节",
            "chapter_goal": "",
            "entry_premise": "起点",
            "word_window": {"min": 1800, "max": 3200, "target": 2500},
            "waypoints": [
                {"waypoint_id": "wp_1_1", "order": 1, "objective": "顶棚砸落", "contract_slots": ["W1"]},
                {"waypoint_id": "wp_1_2", "order": 2, "objective": "丢下背包"},
                {"waypoint_id": "wp_1_3", "order": 3, "objective": "冲向出口", "contract_slots": ["机制使用"]},
            ],
            "exit_hook": {"hook_type": "cliffhanger", "hook_target": "闸门下沉"},
        }
    )
    assert chap.chapter_goal == "顶棚砸落；丢下背包；冲向出口"
    assert chap.commercial_guardrails.word_window.max == 3200
    assert chap.commercial_guardrails.contract_slots == ["W1", "W2"]
    assert chap.commercial_guardrails.hook_requirement == "闸门下沉"
    assert not hasattr(chap, "waypoints")


def test_chapter_blueprint_accepts_affordance_only_chapter():
    """v4.0 局面卡：可以一条路标都没有，只要桌面上有要素。

    旧版要求 2~4 条有序路标，等于逼着模型在建书期把「第 1 步做什么」写死。
    只有要素时，锚点全部无顺序、整章可碰。
    """
    chap = ChapterBlueprint(
        chapter_no=2,
        working_title="第二章 断墙带",
        chapter_goal="在围追堵截中拿到旧军表",
        entry_premise="追兵从两侧压近",
        active_conflict_and_pressure="时间与地形的双重挤压",
        estimated_turns=4,
        scene_affordances=[
            SceneAffordance(affordance_id="af_exit", kind="exit", label="半塌窄道石缝", detail="余震中随时合拢"),
            SceneAffordance(affordance_id="af_watch", kind="opportunity", label="排水沟里的反光物件"),
            SceneAffordance(affordance_id="af_press", kind="pressure", label="稽核队从另一侧压近"),
        ],
        gravity_pull=GravityPull(advance_thread_ids=["t1"]),
        director_freedom_space="先碰哪张要素",
        exit_hook=ExitHookSpec(hook_type="cliffhanger"),
    )
    assert not hasattr(chap, "waypoints")
    assert chap.has_affordances
    window = chap.effective_word_window
    assert window.min <= window.effective_target <= window.max


def test_guardrails_normalise_slot_labels_the_model_writes_in_chinese():
    """模型会把原则 9 的描述抄进 contract_slots（实测：「机制使用」「代价兑现」）。

    这些不是 W1~W4 代号，旧的 Literal 校验会让整份蓝图报废，作者只能重新生成。
    现在按语义归一；认不出的丢掉，但不影响其余字段。
    """
    from app.schemas.arc_blueprint import CommercialGuardrails

    g = CommercialGuardrails.model_validate(
        {"contract_slots": ["机制使用", "代价兑现", "W4（带倒计时的钩子）", "再来一次的欲望"]}
    )
    assert g.contract_slots == ["W2", "W3", "W4"]


def test_books_without_a_mechanism_are_not_forced_to_show_one():
    """没有力量体系、没有关键道具的书，不该被要求第一章「机制显形」。"""
    from app.services.arc_blueprint import build_arc_blueprint_prompt

    system, user = build_arc_blueprint_prompt(
        kernel={},
        bible={"characters": [{"character_id": "c1", "name": "张三"}]},
        genesis={},
        contract={},
        architecture={},
    )
    assert "W2 也必填" not in user
    assert "W2" in system  # 槽位定义还在，只是本书不要求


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
            arc_name="避难所破局",
            order_hint=1,
            current=True,
            arc_goal="打通第一重循环的出口",
            central_tension="时间倒计时 vs 怪物破门",
            entry_leverage=["过滤机阀门的编号与门禁记录对不上"],
            exit_conditions=["主角确认自身处于时间循环并离开避难所"],
            target_character_arc_stages=["stage_01"],
            tone_and_relief_beat="惊悚压抑中夹带一丝智力博弈",
            exit_state_shift="主角确认自身处于时间循环",
            soft_span={"min_chapters": 2, "max_chapters": 5},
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
                initial_anomaly="表盘刻度在无风时自己倒流了一格。",
            )
        ],
        foreshadow_blueprints=[
            ForeshadowBlueprint(
                foreshadow_id="fs_01",
                summary="怀表暗纹",
                status="planted",
                potential_targets=["mys_01"],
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
        # 兜底只给结构：无序要素 + 护栏，不写台词，也不再有路标
        assert len(ch.scene_affordances) >= 3
        assert not hasattr(ch, "waypoints")
        assert ch.commercial_guardrails.hook_requirement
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



# ---------------------------------------------------------------------------
# 「只输出 1 章」回归：2026-11-24 22:51 实测，模型交了完整的一章就收尾，
# 这里当场 422，页面提示「规划章数不足，请点击重新生成」，点一次错一次。
# 根因是提示词自相矛盾：机制锁定提示把 W2 禁到了第 3 章，而原则 9 又要求
# 第 2、3 章必须用机制。下面三条锁住修复。
# ---------------------------------------------------------------------------


def _locked_bible_and_contract():
    bible = {
        "key_items": [
            {
                "id": "item_watch",
                "name": "锚点手表",
                "item_type": "goldfinger_carrier",
                "possession_rule": "主角随身",
            }
        ]
    }
    contract = {
        "timeline_guards": [
            {
                "guard_id": "tg_3",
                "event_description": "M3：林澈逃亡途中捡到锚点手表",
                "unlocked": False,
            }
        ]
    }
    return bible, contract


def test_lock_note_bans_w2_only_in_chapter_one():
    """机制锁定只该管第 1 章：第 2、3 章按原则 9 本来就该用机制。"""
    from app.services.arc_blueprint import build_arc_blueprint_prompt

    bible, contract = _locked_bible_and_contract()
    _system, user = build_arc_blueprint_prompt(
        kernel={}, bible=bible, genesis={}, contract=contract, architecture={}
    )

    # 旧写法把禁令铺到第 3 章，直接和原则 9 打架
    assert "第 1~3 章一律" not in user
    assert "第 2、3 章必须写机制" in user
    assert "第 1 章必须当场解锁" in user
    # 解锁的 guard_id 要能落到提示词里，模型才知道标哪个
    assert "tg_3" in user


def test_schema_block_says_chapters_is_three_objects():
    from app.services.arc_blueprint import build_arc_blueprint_prompt

    bible, contract = _locked_bible_and_contract()
    system, _user = build_arc_blueprint_prompt(
        kernel={}, bible=bible, genesis={}, contract=contract, architecture={}
    )
    assert "chapters` 是**数组**" in system
    assert "chapter_no 从第 1 章起连续递增" in system


def _chapter_payload(no: int, *, chapter_one: bool) -> dict:
    """一份能过开篇闸门的章节数据（闸门只逐条检查第 1 章）。"""
    if chapter_one:
        slots = ("W1", "W3", "W4")
        hook = "应急灯只剩 40 分钟"
        goal = "林澈在坍塌站台付出可见代价换取逃生窗口"
    else:
        slots = ("W1", "W3", "W4")
        hook = f"第 {no} 章末的悬念收束"
        goal = f"第 {no} 章把代价推高一层"

    waypoints = [
        {
            "waypoint_id": f"wp_{no}_1",
            "order": 1,
            "objective": "站台顶棚砸落，林澈抓住护栏避开落石",
            "contract_slots": [slots[0]],
        },
        {
            "waypoint_id": f"wp_{no}_2",
            "order": 2,
            "objective": "林澈为救同伴丢下背包，肩头被钢筋划开",
            "contract_slots": [slots[1]],
        },
        {
            "waypoint_id": f"wp_{no}_3",
            "order": 3,
            "objective": "两人退到检修通道口，应急灯亮起并显示剩余时间",
            "contract_slots": [slots[2]],
        },
    ]
    return {
        "chapter_no": no,
        "working_title": f"第{no}章 静默站台",
        "chapter_goal": goal,
        "entry_premise": "t=0，静默已经发生，两人在废弃站台前行。",
        "active_conflict_and_pressure": "站台结构持续坍塌，逃生窗口不断收窄。",
        "target_word_count": 2500,
        "estimated_turns": 3,
        "involved_character_ids": ["char_mc"],
        "waypoints": waypoints,
        "gravity_pull": {"advance_thread_ids": ["thread_01"]},
        "director_freedom_space": "落石的具体形态与逃生路线的选择",
        "exit_hook": {"hook_type": "cliffhanger", "hook_target": hook},
        "chapter_type": "action",
    }


def _blueprint_with(n_chapters: int) -> ArcBlueprintV3:
    chapters = [
        _chapter_payload(no, chapter_one=(no == 1)) for no in range(1, n_chapters + 1)
    ]
    return ArcBlueprintV3(
        target_arc_id="arc_01",
        arc_summary="静默后的中央车站，林澈在坍塌中失去同伴并捡到锚点手表。",
        chapters=chapters,
    )


@pytest.mark.asyncio
async def test_one_chapter_response_is_retried_not_rejected(monkeypatch):
    """第 1 次只给 1 章 → 带着「补齐第 2、3 章」的指令重试，而不是直接 422。"""
    from app.services import arc_blueprint as mod

    bible, contract = _locked_bible_and_contract()
    short = _blueprint_with(1)
    full = _blueprint_with(3)

    seen_prompts: list[str] = []

    async def fake_chat_completion(**kwargs):
        seen_prompts.append(kwargs["messages"][-1]["content"])
        bp = short if len(seen_prompts) == 1 else full
        return mod.GatewayResponse(
            content="{}",
            parsed_json=bp,
            node="onboarding",
            provider="local",
            model="local-model",
            latency_ms=10,
        )

    monkeypatch.setattr(mod.model_gateway, "chat_completion", fake_chat_completion)

    result = await generate_arc_blueprint_v3(
        session=AsyncMock(),
        kernel={},
        bible=bible,
        genesis={},
        contract=contract,
        architecture={},
        target_arc_id="arc_01",
    )

    assert len(result.chapters) == 3
    assert len(seen_prompts) == 2
    # 重试必须把「差几章、补哪几章」说清楚，否则模型重跑还是同一份输出
    assert "只输出了 1 章" in seen_prompts[1]
    assert "chapter_no = 1、2、3" in seen_prompts[1]


@pytest.mark.asyncio
async def test_one_chapter_on_every_attempt_still_fails_loudly(monkeypatch):
    """三轮都是 1 章 → 仍然要报错，但报错前已经把三次机会用完了。"""
    from app.services import arc_blueprint as mod
    from app.services.arc_blueprint import HardValidationFailed

    bible, contract = _locked_bible_and_contract()
    short = _blueprint_with(1)
    calls = 0

    async def fake_chat_completion(**kwargs):
        nonlocal calls
        calls += 1
        return mod.GatewayResponse(
            content="{}",
            parsed_json=short,
            node="onboarding",
            provider="local",
            model="local-model",
            latency_ms=10,
        )

    monkeypatch.setattr(mod.model_gateway, "chat_completion", fake_chat_completion)

    with pytest.raises(HardValidationFailed) as excinfo:
        await generate_arc_blueprint_v3(
            session=AsyncMock(),
            kernel={},
            bible=bible,
            genesis={},
            contract=contract,
            architecture={},
            target_arc_id="arc_01",
        )

    assert "规划章数不足" in str(excinfo.value)
    assert calls == 3


# ---------------------------------------------------------------------------
# 压力包闸门：不合格就重试，重试用尽直接报错
# ---------------------------------------------------------------------------


def _pressure_canon():
    from app.schemas.pressure import (
        Antagonist,
        Clock,
        CostEntry,
        EscalationStep,
        KillRule,
        PressureCanon,
    )

    return PressureCanon(
        genre_kill_rules=[
            KillRule(
                rule_id="kr_01",
                threat="落石",
                how_it_kills="砸穿站台",
                how_to_survive="贴墙快跑",
                tell="顶棚开始落灰",
            ),
            KillRule(
                rule_id="kr_02",
                threat="断电",
                how_it_kills="闸门锁死",
                how_to_survive="手动插销",
                tell="应急灯闪两下",
            ),
        ],
        antagonists=[
            Antagonist(
                antagonist_id="ant_01",
                name="守站人",
                want="守住检修通道",
                method_pool=["断退路", "放水"],
                resource="熟悉地形",
                weakness="腿脚不便",
            ),
            Antagonist(
                antagonist_id="ant_02",
                name="拾荒队",
                want="抢走锚点手表",
                method_pool=["设伏", "假意结盟"],
                resource="人多",
                weakness="内部不和",
            ),
        ],
        clock_pool=[
            Clock(
                clock_id="clk_01",
                name="应急灯倒计时",
                total_hours=6,
                visible_signal="应急灯每十分钟暗一格",
                on_expire="通道彻底黑死",
            ),
            Clock(
                clock_id="clk_02",
                name="塌方倒计时",
                total_hours=10,
                visible_signal="顶棚落灰变密",
                on_expire="站台塌陷",
            ),
        ],
        active_clock_id="clk_01",
        cost_table=[
            CostEntry(cost_id="cost_01", action="使用机制", cost="忘记同伴的名字", irreversible=True),
            CostEntry(cost_id="cost_02", action="救人", cost="丢下补给"),
            CostEntry(cost_id="cost_03", action="撒谎", cost="失去信任"),
        ],
        location_refs=["loc_01", "loc_02", "loc_03"],
        escalation_ladder=[
            EscalationStep(level=1, trigger="代价耗尽", new_pressure="第二对手到场", new_cost="暴露藏身点"),
            EscalationStep(level=2, trigger="未推进", new_pressure="塌方提前", new_cost="放弃物资"),
        ],
    )


def _blueprint_with_alias_pressure() -> ArcBlueprintV3:
    """模型真实的写法：代价给 id 数组、阶梯叫 escalation、倒计时是扁平小时数。

    2026-11-25 线上原始输出就是这样，解析器只认 `available_costs`，于是
    「可用代价 0 条」× 3 章 → 422。这份 fixture 就是那一次的复刻。
    """
    bp = _blueprint_with(3)
    for idx, chapter in enumerate(bp.chapters, start=1):
        chapter.pressure = {
            "active_antagonist_id": f"ant_0{1 if idx == 3 else 2}_patch_logic",
            "antagonist_intent": "把林缺逼回站台深处",
            "clock_remaining_hours": 72 - idx * 4,
            "available_cost_ids": [f"cost_0{idx}"],
            "required_material": ["锚点手表", "应急灯", "检修梯"],
            "escalation": [
                {
                    "level": 1,
                    "trigger": "理智见底",
                    "new_pressure": "守站人封死出口",
                    "new_cost": "cost_03",
                }
            ],
        }
    return bp


@pytest.mark.asyncio
async def test_alias_pressure_block_is_parsed_and_passes(monkeypatch):
    """换键名不算缺字段：`available_cost_ids` / `escalation` / `clock_remaining_hours` 都要认。"""
    from app.services import arc_blueprint as mod

    bible, contract = _locked_bible_and_contract()
    bp = _blueprint_with_alias_pressure()
    calls = 0

    async def fake_chat_completion(**kwargs):
        nonlocal calls
        calls += 1
        return mod.GatewayResponse(
            content="{}",
            parsed_json=bp,
            node="onboarding",
            provider="local",
            model="local-model",
            latency_ms=10,
        )

    monkeypatch.setattr(mod.model_gateway, "chat_completion", fake_chat_completion)

    result = await generate_arc_blueprint_v3(
        session=AsyncMock(),
        kernel={},
        bible=bible,
        genesis={},
        contract=contract,
        architecture={},
        target_arc_id="arc_01",
        pressure_canon=_pressure_canon(),
    )

    # 一轮就过，不该重试——重试一次就是 20~90 秒
    assert calls == 1
    assert result.warnings == []
    for chapter in result.chapters:
        pressure = chapter.pressure
        assert pressure is not None
        # 模型给的 1 条代价要被 canon 补到 2 条
        assert len(pressure["available_costs"]) >= 2
        # `ant_02_patch_logic` 要收敛到名册里的 `ant_02`
        assert pressure["active_antagonist_id"] in {"ant_01", "ant_02"}
        assert pressure["active_antagonist_id"].count("_") == 1
        # 扁平小时数要落到 clock_state 里
        assert pressure["clock_state"]["remaining"] > 0
        assert pressure["escalation_ladder"]


@pytest.mark.asyncio
async def test_unusable_pressure_raises_instead_of_degraded_delivery(monkeypatch):
    """压力包彻底不可用 + 契约有违规 → 重试用尽报错，不降级交付。

    「降级交付 arc_01（压力包 0 处 / 契约 5 处）」就是这里：旧 `_degrade`
    把 5 处未过的契约打包成 warnings 交出去，作者以为规划成功。
    现在必须抛 `HardValidationFailed`，并把两类缺陷原样放进 details。
    """
    from app.services import arc_blueprint as mod

    bible, contract = _locked_bible_and_contract()
    bp = _blueprint_with(3)
    for chapter in bp.chapters:
        # 既没有对手也没有代价——这一章真的没牌可打
        chapter.pressure = {"antagonist_intent": "随便拦一下"}
        # 契约槽位一个没填、钩子也只有抽象威胁——开篇契约必挂
        chapter.commercial_guardrails = mod.CommercialGuardrails(
            hook_requirement="危险即将爆发",
        )

    calls = 0

    async def fake_chat_completion(**kwargs):
        nonlocal calls
        calls += 1
        return mod.GatewayResponse(
            content="{}",
            parsed_json=bp,
            node="onboarding",
            provider="local",
            model="local-model",
            latency_ms=10,
        )

    monkeypatch.setattr(mod.model_gateway, "chat_completion", fake_chat_completion)

    with pytest.raises(mod.HardValidationFailed) as exc_info:
        await generate_arc_blueprint_v3(
            session=AsyncMock(),
            kernel={},
            bible=bible,
            genesis={},
            contract=contract,
            architecture={},
            target_arc_id="arc_01",
            pressure_canon=_pressure_canon(),
        )

    assert calls == 3, "重试了 3 次才放弃"
    message = str(exc_info.value)
    assert "连续重试仍未通过校验" in message
    details = exc_info.value.details or {}
    assert details.get("gate_errors"), "契约缺陷必须写进 details"
    assert len(details.get("problems") or []) == 3, "三章都没有对手和代价，压力包缺陷要报 3 条"


@pytest.mark.asyncio
async def test_zero_pressure_problems_still_reports_arc_contract_errors(monkeypatch):
    """压力包 0 处 / 契约 5 处：只要契约没过，就不能交出一份"成功"的蓝图。"""
    from app.services import arc_blueprint as mod

    bible, contract = _locked_bible_and_contract()
    bp = _blueprint_with(3)
    # 压力包完全得体（保留 _blueprint_with 的 canon 对齐），但契约槽位全空
    for chapter in bp.chapters:
        chapter.commercial_guardrails = mod.CommercialGuardrails(
            hook_requirement="危险即将爆发",
        )

    async def fake_chat_completion(**kwargs):
        return mod.GatewayResponse(
            content="{}",
            parsed_json=bp,
            node="onboarding",
            provider="local",
            model="local-model",
            latency_ms=10,
        )

    monkeypatch.setattr(mod.model_gateway, "chat_completion", fake_chat_completion)

    with pytest.raises(mod.HardValidationFailed) as exc_info:
        await generate_arc_blueprint_v3(
            session=AsyncMock(),
            kernel={},
            bible=bible,
            genesis={},
            contract=contract,
            architecture={},
            target_arc_id="arc_01",
            pressure_canon=_pressure_canon(),
        )

    details = exc_info.value.details or {}
    # 这一份夹具的 pressure 是扁平字段，`_blueprint_with` 没把它转成
    # ChapterPressure 形状，所以压力包也会报 3 条；关键断言是契约那 4 处
    # 一条不少地出现在 gate_errors 里，而不会被某份 warnings 吞掉。
    gate_errors = details.get("gate_errors") or []
    assert len(gate_errors) >= 4
    assert any("W1" in e for e in gate_errors)
    assert any("W3" in e for e in gate_errors)
    assert any("W4" in e for e in gate_errors)


def test_schema_example_carries_the_author_chapter_word_target():
    """JSON 样例里的 2500 是模型最爱照抄的地方，必须跟着作者设定的字数走。"""
    from app.services.arc_blueprint import build_arc_blueprint_prompt

    bible, contract = _locked_bible_and_contract()
    system, user = build_arc_blueprint_prompt(
        kernel={},
        bible=bible,
        genesis={},
        contract=contract,
        architecture={},
        chapter_word_target=2800,
    )

    assert '"target_word_count": 2800' in system
    assert '"target_word_count": 2500' not in system
    assert "单章目标字数：约 2800 字" in user


def test_align_chapter_targets_pins_what_the_model_copied_back():
    """模型把样例里的 2500 抄回来时，必须就地改成作者设定的值。"""
    from app.services.arc_blueprint import _align_chapter_targets

    bp = ArcBlueprintV3(
        arc_summary="开篇三章",
        chapters=[
            ChapterBlueprint(
                chapter_no=no,
                working_title=f"第{no}章",
                chapter_goal="把代价推高一层",
                entry_premise="站台坍塌",
                active_conflict_and_pressure="逃生窗口收窄",
                target_word_count=2500,
                estimated_turns=3,
                involved_character_ids=["c1"],
                gravity_pull=GravityPull(advance_thread_ids=["t1"]),
                director_freedom_space="怎么走",
                exit_hook=ExitHookSpec(hook_type="cliffhanger"),
            )
            for no in (1, 2, 3)
        ],
    )

    aligned = _align_chapter_targets(bp, 2800)

    assert [c.target_word_count for c in aligned.chapters] == [2800, 2800, 2800]
    # 回合数由情节密度决定，不跟着字数改
    assert [c.estimated_turns for c in aligned.chapters] == [3, 3, 3]


def test_align_chapter_targets_leaves_blueprint_alone_when_it_already_matches():
    from app.services.arc_blueprint import _align_chapter_targets

    bp = ArcBlueprintV3(
        arc_summary="开篇三章",
        chapters=[
            ChapterBlueprint(
                chapter_no=1,
                working_title="第1章",
                chapter_goal="把代价推高一层",
                entry_premise="站台坍塌",
                active_conflict_and_pressure="逃生窗口收窄",
                target_word_count=2800,
                estimated_turns=3,
                involved_character_ids=["c1"],
                gravity_pull=GravityPull(advance_thread_ids=["t1"]),
                director_freedom_space="怎么走",
                exit_hook=ExitHookSpec(hook_type="cliffhanger"),
            )
        ],
    )

    assert _align_chapter_targets(bp, 2800) is bp
    assert _align_chapter_targets(bp, 0) is bp, "拿不到目标时不许把字数清零"


def test_fallback_blueprint_uses_the_requested_target():
    from app.services.arc_blueprint import _fallback_blueprint

    bp = _fallback_blueprint("arc_01", {}, chapter_word_target=3200)

    assert [c.target_word_count for c in bp.chapters] == [3200, 3200, 3200]


# ---------------------------------------------------------------------------
# 建书只排当前章（v4.0 章粒度）
# ---------------------------------------------------------------------------
def test_only_current_keeps_exactly_one_chapter():
    """建书路径只保留第 1 章：多出来的章是省下的调用，不是坏数据。

    提示词里「至少 3 章」的描述很强，模型哪怕被要求只排一章也常常排满一幕。
    这里截断而不是报错——把它当错误让作者重等一轮，才是真正的浪费。
    """
    from app.services.arc_blueprint import _keep_first_chapter

    bp = _blueprint_with(3)
    kept = _keep_first_chapter(bp)
    assert len(kept.chapters) == 1
    assert kept.chapters[0].chapter_no == 1


def test_only_current_prompt_says_one_chapter():
    """只排一章时必须写在提示词里，而不是只靠代码截断。"""
    from app.services.arc_blueprint import build_arc_blueprint_prompt

    bible, contract = _locked_bible_and_contract()
    _system, user = build_arc_blueprint_prompt(
        kernel={},
        bible=bible,
        genesis={},
        contract=contract,
        architecture={},
        only_current=True,
    )
    assert "本次只排一章" in user
    assert "本次只排一章" not in build_arc_blueprint_prompt(
        kernel={}, bible=bible, genesis={}, contract=contract, architecture={}
    )[1]


def test_word_window_follows_the_author_chapter_size():
    """样例里的字数窗口必须跟着作者填的篇幅走，否则新蓝图会退回 1800~3200。"""
    from app.services.arc_blueprint import build_arc_blueprint_prompt

    bible, contract = _locked_bible_and_contract()
    system, user = build_arc_blueprint_prompt(
        kernel={},
        bible=bible,
        genesis={},
        contract=contract,
        architecture={},
        chapter_word_target=2800,
    )
    assert '"target_word_count": 2800' in system
    assert '"min": 2100' in system and '"max": 3500' in system
    assert '"target_word_count": 2500' not in system
    assert "1875" not in user


# ---------------------------------------------------------------------------
# 幽灵角色：involved_character_ids 只能是 Bible 建过档的人
# ---------------------------------------------------------------------------
def _ghost_bp(*, ids: list[str]) -> ArcBlueprintV3:
    return ArcBlueprintV3.model_validate(
        {
            "target_arc_id": "arc_01",
            "arc_summary": "开篇单元",
            "chapters": [
                {
                    "chapter_no": 1,
                    "working_title": "九哥，借过",
                    "chapter_goal": "主角在窄道被封时决定硬闯还是绕行",
                    "entry_premise": "他背着一个人跑进断墙带",
                    "active_conflict_and_pressure": "落石把窄道封了一半",
                    "estimated_turns": 3,
                    "involved_character_ids": ids,
                    "director_freedom_space": "允许自由选择先碰哪个要素",
                    "gravity_pull": {"advance_thread_ids": ["t1"]},
                    "exit_hook": {"hook_type": "cliffhanger", "hook_target": "碎石越掉越快"},
                }
            ],
        }
    )


def test_ghost_character_ids_are_dropped_and_reported():
    """日志 d61184d1 的实测：char_tanshu 不在 Bible 里，却出现在第 1 章名单上。

    它不会报错，只会在正文里长出一个没档案、没外貌、下一章就对不上的人。
    """
    from app.services.arc_blueprint import _drop_ghost_entities

    bp = _ghost_bp(ids=["char_qinjiu", "char_tanshu", "char_qinjiu"])
    warnings = _drop_ghost_entities(
        bp, {"characters": [{"character_id": "char_qinjiu", "name": "秦九"}]}
    )

    assert bp.chapters[0].involved_character_ids == ["char_qinjiu"], "幽灵要剔掉、重复要去重"
    assert len(warnings) == 1
    assert "char_tanshu" in warnings[0]
    assert "未建档" in warnings[0]


def test_inactive_backlog_characters_count_as_known():
    """后备库里登记过的人可以点名上场——他们只是还没登台，不是不存在。"""
    from app.services.arc_blueprint import _drop_ghost_entities

    bp = _ghost_bp(ids=["char_qinjiu", "char_suli"])
    warnings = _drop_ghost_entities(
        bp,
        {
            "characters": [
                {"character_id": "char_qinjiu", "stage": "active"},
                {"character_id": "char_suli", "stage": "inactive"},
            ]
        },
    )

    assert warnings == []
    assert bp.chapters[0].involved_character_ids == ["char_qinjiu", "char_suli"]


def test_without_any_bible_character_nothing_is_dropped():
    """Bible 还没建档时无从判断，不要凭空删人。"""
    from app.services.arc_blueprint import _drop_ghost_entities

    bp = _ghost_bp(ids=["char_a", "char_b"])
    assert _drop_ghost_entities(bp, {}) == []
    assert bp.chapters[0].involved_character_ids == ["char_a", "char_b"]


def test_character_states_do_not_vouch_for_a_character():
    """`character_states` 是"这一刻谁在哪"的快照，不能当白名单。

    拿它作证，等于让上一轮模型编出来的幽灵自己给自己背书。
    """
    from app.services.arc_blueprint import _drop_ghost_entities

    bp = _ghost_bp(ids=["char_tanshu"])
    warnings = _drop_ghost_entities(
        bp,
        {
            "characters": [{"character_id": "char_qinjiu"}],
            "character_states": [{"character_id": "char_tanshu", "location": "涵洞"}],
        },
    )

    assert warnings, "只出现在 character_states 里不算建档"
    assert bp.chapters[0].involved_character_ids == []
