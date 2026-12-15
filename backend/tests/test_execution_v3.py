"""Execution Tier v3.0 单元与集成测试。

覆盖：
1. Director v3.0: 选项生成、重试降级与强类型 StateDeltas 应用
2. Narrator v3.0: 600~1000 字场景渲染与防复读词黑名单
3. Reviewer v2.0 & ChapterEditor: 终审打分与定向精修闭环
4. Chapter Execution: 单回合执行流与 Autopilot 自动巡航模式
"""

from __future__ import annotations

import pytest
from unittest.mock import AsyncMock, patch

from app.schemas.arc_blueprint import (
    ChapterBlueprint,
    ExitHookSpec,
    GravityPull,
    SceneAffordance,
)
from app.schemas.execution_v3 import (
    CharacterUpdateV3,
    DirectorOptionV3,
    InventoryOpV3,
    KnowledgeGainV3,
    RelationshipUpdateV3,
    StateDeltasV3,
    ThreadProgressUpdateV3,
)
from app.schemas.runtime_state import (
    ChapterEditorialContext,
    CharacterKnowledgeState,
    CharacterRuntimeState,
    InventoryRuntimeItem,
    KnowledgeFact,
    NarrativeTracker,
    RelationshipRuntimeState,
    RuntimeStateV2,
    WorldSnapshotCore,
)
from app.services.director_v3 import (
    _fallback_director_options,
    apply_state_deltas_v3,
    generate_director_options_v3,
)
from app.services.narrator_v3 import _extract_recent_cliches, render_turn_scene_v3
from app.services.reviewer_v2 import (
    finalize_chapter_with_gate,
    run_reviewer_v2,
)


@pytest.fixture
def sample_runtime_state() -> RuntimeStateV2:
    return RuntimeStateV2(
        story_id="proj_001",
        state_version=0,
        world_snapshot=WorldSnapshotCore(
            active_location_id="loc_shelter",
            active_location_env="废弃地下车库，空气潮湿，弥漫着柴油味",
            character_states={
                "c1": CharacterRuntimeState(
                    character_id="c1",
                    name="林越",
                    role_tier="protagonist",
                    emotional_state="警惕",
                    current_location_id="loc_shelter",
                ),
                "c2": CharacterRuntimeState(
                    character_id="c2",
                    name="陈默",
                    role_tier="key_partner",
                    emotional_state="焦躁",
                    current_location_id="loc_shelter",
                ),
            },
            relationship_states=[
                RelationshipRuntimeState(
                    character_ids=["c1", "c2"],
                    relation_type="ally",
                    affinity=80,
                    trust=85,
                    current_dynamic="生死搭档",
                ),
            ],
            inventory_states=[
                InventoryRuntimeItem(
                    owner_character_id="c1",
                    item_id="item_watch",
                    item_name="青铜怀表",
                    quantity_or_state="完好",
                ),
            ],
            knowledge_states={
                "c1": CharacterKnowledgeState(
                    character_id="c1",
                    facts=[
                        KnowledgeFact(
                            fact_key="loop_trigger",
                            fact="怀表指针在零点会倒转",
                        ),
                    ],
                ),
            },
        ),
        narrative_tracker=NarrativeTracker(),
        editorial_context=ChapterEditorialContext(
            chapter_no=1,
            banned_repetitions_next_beat=["深吸一口气", "瞳孔骤缩"],
        ),
    )


@pytest.fixture
def sample_chapter_blueprint() -> ChapterBlueprint:
    return ChapterBlueprint(
        chapter_no=1,
        working_title="第一章 倒计时前的微光",
        chapter_goal="在旧城区废墟中找到失落的怀表并识破巡逻队陷阱",
        entry_premise="林越在隐蔽地下车库清点剩余物资，门外警报骤响",
        active_conflict_and_pressure="追捕巡逻队的搜查犬正在逼近避难所",
        target_word_count=2500,
        estimated_turns=3,
        involved_character_ids=["c1", "c2"],
        scene_affordances=[
SceneAffordance(affordance_id="wp_1_1", label="识破巡逻队陷阱，与陈默达成突围战术共识",
                tone_checkpoint="紧张压抑中的并肩默契"),
SceneAffordance(affordance_id="wp_1_2", label="在钟楼残骸前正面击退先头追兵，捡起神秘怀表",
                tone_checkpoint="短兵相接的硬核交锋"),
SceneAffordance(affordance_id="wp_1_3", label="启动怀表指针并发现时间重置的端倪",
                tone_checkpoint="世界观震撼展开"),
],
        gravity_pull=GravityPull(advance_thread_ids=["t1"]),
        director_freedom_space="突围走位路线，两人的配合对话与临场应变",
        exit_hook=ExitHookSpec(
            hook_type="cliffhanger",
            hook_target="远方钟楼大钟骤然逆转，世界陷入灰白色静止",
        ),
    )


# ---------------------------------------------------------------------------
# 1. Director v3.0 选项生成与状态应用测试
# ---------------------------------------------------------------------------

def test_fallback_director_options(sample_chapter_blueprint, sample_runtime_state):
    """测试模型失败时的确定性兜底方案生成"""
    options = _fallback_director_options(
        sample_chapter_blueprint,
        current_turn=1,
        is_final_turn=False,
        runtime_state=sample_runtime_state,
    )
    assert len(options) == 3
    assert options[0].option_id == "A"
    assert options[1].option_id == "B"
    assert options[2].option_id == "C"
    assert options[0].strategy_type == "advance_main"
    # 兜底也是**轻意图**：一句打算干什么 + 一句赌什么，没有 beat、没有状态增量
    assert len(options[0].action_intent) >= 10
    assert options[0].stakes_and_risk
    assert {o.strategy_type for o in options.options} == {
        "advance_main",
        "conflict_escalation",
        "humor_relief",
    }


def test_apply_state_deltas_v3(sample_runtime_state):
    """测试强类型 StateDeltas 应用到 RuntimeStateV2"""
    deltas = StateDeltasV3(
        character_updates=[
            CharacterUpdateV3(
                character_id="c1",
                emotional_state="极度专注",
                location_name="钟楼废墟",
            ),
        ],
        relationship_updates=[
            RelationshipUpdateV3(
                character_ids=["c1", "c2"],
                affinity_delta=5,
                trust_delta=3,
                new_dynamic="患难与共",
            ),
        ],
        inventory_ops=[
            InventoryOpV3(
                action="gain",
                owner_character_id="c2",
                item_name="防暴盾牌",
            ),
        ],
        knowledge_gains=[
            KnowledgeGainV3(
                character_id="c1",
                fact_key="clock_secret",
                fact="大钟后方藏有军用电台",
            ),
        ],
        thread_progress_updates=[
            ThreadProgressUpdateV3(thread_id="t1", new_progress=0.35),
        ],
        fulfills_waypoint_ids=["wp_1_1"],
        timeline_event_summary="林越在钟楼击碎了追兵的盾牌，陈默缴获了防暴盾牌。",
    )

    new_state = apply_state_deltas_v3(sample_runtime_state, deltas)

    # 验证人物状态更新
    c1 = new_state.world_snapshot.character_states["c1"]
    assert c1.emotional_state == "极度专注"
    assert c1.current_location_id == "钟楼废墟"

    # 验证关系演变
    rel = new_state.world_snapshot.relationship_states[0]
    assert rel.affinity == 85
    assert rel.trust == 88
    assert rel.current_dynamic == "患难与共"

    # 验证道具流转
    items = [i.item_name for i in new_state.world_snapshot.inventory_states if i.owner_character_id == "c2"]
    assert "防暴盾牌" in items

    # 验证认知获悉
    c1_know = new_state.world_snapshot.knowledge_states["c1"]
    assert any(f.fact_key == "clock_secret" for f in c1_know.facts)


def test_settlement_condition_changes_reach_the_character_state(sample_runtime_state):
    """结算说"中了一刀"，状态里就必须真的有一道伤。

    `condition_changes` 走的是 `CharacterUpdateV3.physical_condition`。这个字段
    曾经不存在：结算把伤口映射进 kwargs，pydantic 默默丢掉，`apply_state_deltas`
    里那三行赋值就成了永远不执行的死代码——正文写了伤，状态还是"正常"。
    """
    from app.schemas.execution_v3 import DraftDeltasV3
    from app.services.director_v3 import settlement_deltas

    draft = DraftDeltasV3.model_validate(
        {
            "character_updates": [
                {"character_id": "c1", "condition_changes": ["左臂被划开一道口子", "体力见底"]}
            ],
            "timeline_event_summary": "林越挨了一刀才抢到电台。",
        }
    )
    new_state = apply_state_deltas_v3(sample_runtime_state, settlement_deltas(draft))
    assert "左臂被划开一道口子" in new_state.world_snapshot.character_states["c1"].physical_condition


def test_settlement_thread_update_is_recorded_without_a_fake_percentage(sample_runtime_state):
    """剧情线只记"走到哪了"，不记编出来的百分比。

    以前 `thread_progress_updates` 只有 `new_progress: 0.34` 这一个字段，模型每次
    都得编一个数字；现在结算给的是一句话。状态层把话记下来，`progress` 不动。
    """
    from app.schemas.execution_v3 import DraftDeltasV3
    from app.schemas.runtime_state import ThreadRuntimeState
    from app.services.director_v3 import settlement_deltas

    sample_runtime_state.narrative_tracker.threads["t1"] = ThreadRuntimeState(
        thread_id="t1", name="主角身份", thread_type="main"
    )
    draft = DraftDeltasV3.model_validate(
        {
            "thread_progress_updates": [
                {"thread_id": "t1", "update": "顾言开始怀疑林越不是原来的林越"}
            ]
        }
    )
    new_state = apply_state_deltas_v3(sample_runtime_state, settlement_deltas(draft))
    thread = new_state.narrative_tracker.threads["t1"]
    assert thread.updates[-1] == "顾言开始怀疑林越不是原来的林越"
    assert thread.progress == 0.0, "没人量过的进度不该被编一个数出来"
    assert thread.state == "advancing", "动过的线不该还停在 open"


def test_settlement_never_writes_a_placeholder_timeline_fact(sample_runtime_state):
    """没写 Canon 事实就不记时间线事件。

    旧版兜底写"本回合发生了一次状态位移"——这句话进了正典，后面所有章节都会
    读到一条谁都能填的空话。
    """
    from app.schemas.execution_v3 import DraftDeltasV3
    from app.services.director_v3 import settlement_deltas

    draft = DraftDeltasV3.model_validate({"timeline_event_summary": ""})
    deltas = settlement_deltas(draft)
    assert deltas.timeline_event_summary == ""
    new_state = apply_state_deltas_v3(sample_runtime_state, deltas)
    summaries = [e.summary for e in new_state.narrative_tracker.committed_events]
    assert not any("状态位移" in s for s in summaries)
    assert summaries == [], "空事实不该留下一条时间线事件"


def test_settlement_drops_knowledge_gains_without_fact(sample_runtime_state):
    """``fact`` 为空的情报增益是占位，不能写进运行时状态。

    旧实现原样收下 ``draft.knowledge_gains``，于是一条还没在正文里写出来的
    「情报」先被记成角色已知——下一回合的模型据此当作既成事实来写。
    """
    from app.schemas.execution_v3 import DraftDeltasV3
    from app.services.director_v3 import settlement_deltas

    draft = DraftDeltasV3.model_validate(
        {
            "knowledge_gains": [
                {"character_id": "char_mc", "fact_key": "empty_place", "fact": ""},
                {"character_id": "char_mc", "fact_key": "  ", "fact": "只有 key 没内容"},
                {"character_id": "char_mc", "fact_key": "watch_signal", "fact": "表盘裂纹里藏着信号"},
            ]
        }
    )
    deltas = settlement_deltas(draft)
    assert [kg.fact_key for kg in deltas.knowledge_gains] == ["watch_signal"]

    new_state = apply_state_deltas_v3(sample_runtime_state, deltas)
    facts = new_state.world_snapshot.knowledge_states["char_mc"].facts
    assert [f.fact_key for f in facts] == ["watch_signal"]


def test_turn_updates_only_keep_real_changes(sample_runtime_state):
    """「本回合更新」折叠条只列真的变了的项，且角色用名字不用 ID。"""
    from app.schemas.execution_v3 import DraftDeltasV3
    from app.services.chapter_execution import _summarize_turn_updates
    from app.services.director_v3 import settlement_deltas

    draft = DraftDeltasV3.model_validate(
        {
            "character_updates": [
                {"character_id": "char_mc", "status": "alive", "emotional_state": "警觉", "location_name": "配电房"},
            ],
            "relationship_updates": [
                {"character_ids": ["char_mc", "char_partner"], "new_dynamic": "互相试探"},
            ],
            "inventory_ops": [
                {"action": "gain", "owner_character_id": "char_mc", "item_name": "应急灯"},
                {"action": "pledge", "owner_character_id": "char_mc", "item_name": ""},
            ],
            "knowledge_gains": [
                {"character_id": "char_mc", "fact_key": "watch_signal", "fact": "表盘裂纹里藏着信号"},
            ],
        }
    )
    deltas = settlement_deltas(draft)
    updates = _summarize_turn_updates(
        deltas, {"characters": [{"character_id": "char_mc", "name": "林越"}]}
    )
    assert updates.total == 4
    assert updates.inventory == [
        {"action": "gain", "item_name": "应急灯", "owner": "林越"}
    ]
    assert updates.relationships[0]["characters"] == ["林越", "char_partner"]
    assert updates.knowledge == [{"character": "林越", "fact": "表盘裂纹里藏着信号"}]
    assert updates.characters[0]["emotional_state"] == "警觉"


@pytest.mark.asyncio
async def test_generate_director_options_v3_with_mock(sample_chapter_blueprint, sample_runtime_state):
    """选前只回三条轻意图：状态增量不在这一步产生。"""
    mock_response = AsyncMock()
    mock_response.parsed_json = {
        "options": [
            {
                "option_id": "A",
                "strategy_type": "advance_main",
                "title": "正面强攻突围",
                "scene_location": "地下车库通道",
                "action_intent": "林越借汽油桶挡住追兵视野，直接从侧门冲出去",
                "stakes_and_risk": "冲出去能抢到半分钟，但仅剩的半桶燃油会全部烧掉",
                "director_notes": {
                    "information_gap": "追兵不知道地下还有一条暗道",
                    "tone_hint": "短句、急促，动作压过对白",
                },
            }
        ]
    }

    with patch("app.services.model_gateway.model_gateway.chat_completion", return_value=mock_response):
        options = await generate_director_options_v3(
            session=AsyncMock(),
            chapter_no=1,
            chapter_title="第一章",
            current_turn=1,
            estimated_turns=3,
            chapter_blueprint=sample_chapter_blueprint,
            runtime_state=sample_runtime_state,
            contract=None,
        )

        assert len(options) == 1
        assert options[0].title == "正面强攻突围"
        assert options[0].action_intent.startswith("林越借汽油桶")
        # 选前绝不带状态增量：它只会在作者选定之后对那一条路算一次
        assert "state_deltas" not in options[0].model_dump()


# ---------------------------------------------------------------------------
# 3. Narrator v3.0 场景执笔与去重黑名单测试
# ---------------------------------------------------------------------------

def test_extract_recent_cliches():
    """测试从文本中自动提取高频四字词语"""
    prose = "瞳孔骤缩。他看着前方，眼神中瞳孔骤缩，心头一震随后又是心头一震。"
    cliches = _extract_recent_cliches(prose)
    assert "瞳孔骤缩" in cliches
    assert "心头一震" in cliches


@pytest.mark.asyncio
async def test_render_turn_scene_v3(sample_runtime_state):
    """测试 Narrator 场景渲染"""
    mock_response = AsyncMock()
    mock_response.content = (
        "雨水顺着破损的排风管道滴落在积水里，发出沉闷的单音。林越蹲在掩体后，食指压在怀表冰凉的表盖上。"
        "陈默猫着腰从另一侧翻过来，嘴里嚼着半截草茎，眼神却死死盯着入口处晃动的狼眼手电光柱。"
        "‘三组巡逻，带了两条杜宾。’陈默的声音压得很低，‘硬冲我们只有四成胜算。’"
        "林越看了一眼手腕：‘足够了。二十秒后变电箱短路，你盯左边。’"
    )

    option = _fallback_director_options(
        None, current_turn=1, is_final_turn=False, runtime_state=sample_runtime_state
    )[0]

    with patch("app.services.model_gateway.model_gateway.chat_completion", return_value=mock_response) as mock_call:
        res = await render_turn_scene_v3(
            session=AsyncMock(),
            chapter_no=1,
            current_turn=1,
            estimated_turns=3,
            selected_option=option,
            runtime_state=sample_runtime_state,
            turn_budget=800,
        )

        assert res.chapter_no == 1
        assert res.turn_no == 1
        assert "林越" in res.prose
        assert res.word_count > 50
        call_kwargs = mock_call.call_args[1]
        assert call_kwargs.get("no_think") is False


# ---------------------------------------------------------------------------
# 4. Reviewer v2.0 与 ChapterEditor 质量闭环测试
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_run_reviewer_v2_pass():
    """测试 Reviewer 打分全部 >= 7 时 overall_pass 为 True"""
    mock_response = AsyncMock()
    mock_response.parsed_json = {
        "overall_pass": True,
        "scores": {
            "hook_and_cliffhanger": 8,
            "tone_and_emotion_fit": 9,
            "pacing_and_anti_water": 8,
            "payoff_and_tension": 8,
            "character_voice_and_ooc": 9,
            "pov_consistency": 9,
        },
        "contract_violations": [],
        "repeated_cliches_detected": [],
        "actionable_fix_instructions": [],
    }

    with patch("app.services.model_gateway.model_gateway.chat_completion", return_value=mock_response):
        out = await run_reviewer_v2(
            session=AsyncMock(),
            chapter_text="长篇正文...",
        )
        assert out.overall_pass is True
        assert out.scores.hook_and_cliffhanger == 8


@pytest.mark.asyncio
async def test_finalize_chapter_with_gate_loop(sample_chapter_blueprint):
    """文字级病灶 → 触发 ChapterEditor 先补后删 → 二次通过。

    v4.0：闸门改成 9 条二值清单。这里刻意只让 C5/C6（文字级）失败，
    因为只有这两类该交给 Editor；C3_event 之类的蓝图级病灶会被直接打回上游。
    """
    draft = "林澈摸黑走到冷柜前，又摸黑走到冷柜前，手电早就没电了。"
    review_fail = AsyncMock()
    review_fail.provider = "omlx"
    review_fail.parsed_json = {
        "checks": [
            {"check_id": "C1_hook", "passed": True},
            {"check_id": "C2_agency", "passed": True},
            {"check_id": "C3_event", "passed": True},
            {"check_id": "C4_mechanism", "passed": True},
            {"check_id": "C5_voice", "passed": False, "evidence": "手电早就没电了", "fix": "改成具体动作"},
            {"check_id": "C6_repeat", "passed": False, "evidence": "又摸黑走到冷柜前", "fix": "删掉重复桥段"},
            {"check_id": "C7_prop", "passed": True},
            {"check_id": "C8_pov", "passed": True},
            {"check_id": "C9_leak", "passed": True},
            # 清单后来扩到 13 条：漏答会被按 false 记账（C12/C13 也一样）。
            {"check_id": "C12_ai_smell", "passed": True},
            {"check_id": "C13_style_quality", "passed": True},
        ],
        "rewrite_brief": {
            "must_add": ["林澈必须当场失去一样东西"],
            "must_cut": ["重复的摸黑走动"],
            "must_change": [],
        },
    }

    editor_mock = AsyncMock()
    editor_mock.content = "林澈摸到冷柜前，铁皮割开虎口，他把血抹在柜门上做了记号，转身撞见两个举着手电的人。"

    review_pass = AsyncMock()
    review_pass.provider = "omlx"
    review_pass.parsed_json = {
        "checks": [{"check_id": cid, "passed": True} for cid in (
            "C1_hook", "C2_agency", "C3_event", "C4_mechanism",
            "C5_voice", "C6_repeat", "C7_prop", "C8_pov", "C9_leak",
            "C12_ai_smell", "C13_style_quality",
        )],
        "rewrite_brief": {"must_add": [], "must_cut": [], "must_change": []},
    }

    with patch(
        "app.services.model_gateway.model_gateway.chat_completion",
        side_effect=[review_fail, editor_mock, review_pass],
    ):
        final_text, final_review, editor_res = await finalize_chapter_with_gate(
            session=AsyncMock(),
            chapter_text=draft,
            blueprint=sample_chapter_blueprint,
            max_edits=1,
        )

    assert final_review.verdict == "PASS"
    assert editor_res is not None
    assert "虎口" in final_text
    # 补稿优先：must_add 必须进 Editor 的指令，而不是只让它在原文上删
    assert editor_res.fixes_applied


@pytest.mark.asyncio
async def test_reviewer_fails_closed_when_model_returns_nothing(sample_chapter_blueprint):
    """模型挂了绝不能判通过。

    旧版 `_fallback_review()` 返回 `overall_pass=True` + 全 8 分，于是"LLM 挂了"
    被静默变成"本章合格"——这正是日志里两轮 overall_pass=false 却照样定稿的同源问题。
    """
    empty = AsyncMock()
    empty.provider = "omlx"
    empty.parsed_json = None

    with patch(
        "app.services.model_gateway.model_gateway.chat_completion",
        return_value=empty,
    ):
        _, review, _ = await finalize_chapter_with_gate(
            session=AsyncMock(),
            chapter_text="一段正文。",
            blueprint=sample_chapter_blueprint,
            max_edits=1,
        )

    assert review.verdict == "REJECT"
    assert review.overall_pass is False
    assert review.route == "blueprint"


@pytest.mark.asyncio
async def test_blueprint_level_failure_does_not_go_to_editor(sample_chapter_blueprint):
    """C3_event 失败（事件为 0）必须打回蓝图层，不能交给 Editor 硬改。

    日志里 Reviewer 说的是"事件为 0"，系统却让 Editor 去改，结果只能把废稿
    改得更通顺——这是原方案最致命的一处错配。
    """
    draft = "林澈站在门口，看着外面。风很大，他觉得很冷。"
    review_fail = AsyncMock()
    review_fail.provider = "omlx"
    review_fail.parsed_json = {
        "checks": [
            {"check_id": "C1_hook", "passed": False, "evidence": "他觉得很冷", "fix": "章末给威胁与剩余时间"},
            {"check_id": "C2_agency", "passed": True},
            {"check_id": "C3_event", "passed": False, "evidence": "风很大", "fix": "本章至少 3 个状态位移"},
            {"check_id": "C4_mechanism", "passed": True},
            {"check_id": "C5_voice", "passed": True},
            {"check_id": "C6_repeat", "passed": True},
            {"check_id": "C7_prop", "passed": True},
            {"check_id": "C8_pov", "passed": True},
            {"check_id": "C9_leak", "passed": True},
        ],
        "rewrite_brief": {"must_add": ["一个真正的事件"], "must_cut": [], "must_change": []},
    }

    with patch(
        "app.services.model_gateway.model_gateway.chat_completion",
        return_value=review_fail,
    ) as mocked:
        final_text, review, editor_res = await finalize_chapter_with_gate(
            session=AsyncMock(),
            chapter_text=draft,
            blueprint=sample_chapter_blueprint,
            max_edits=2,
        )

    assert review.verdict == "REJECT"
    assert review.route == "blueprint"
    assert editor_res is None, "蓝图级病灶不该触发 Editor"
    assert final_text == draft
    # 只调了一次 Reviewer，没有把预算浪费在改稿上
    assert mocked.call_count == 1


def test_apply_state_deltas_v3_location_and_revival(sample_runtime_state: RuntimeStateV2):
    """测试 apply_state_deltas_v3 地点同步、角色起死回生与路标达成更新"""
    # 模拟 c2 之前死亡
    sample_runtime_state.world_snapshot.character_states["c2"].status = "dead"
    sample_runtime_state.world_snapshot.character_states["c2"].physical_condition = "死亡"
    sample_runtime_state.world_snapshot.active_location_id = "loc_old"

    from app.schemas.runtime_state import MustHappenCheckItem
    sample_runtime_state.narrative_tracker.current_chapter_waypoints = [
        MustHappenCheckItem(requirement_id="wp_1_1", description="在废墟发现幸存者", fulfilled=False),
        MustHappenCheckItem(requirement_id="wp_1_2", description="突破包围圈", fulfilled=False),
    ]

    deltas = StateDeltasV3(
        character_updates=[
            CharacterUpdateV3(
                character_id="c2",
                status="alive",
                location_name="旧城区废墟",
            ),
            CharacterUpdateV3(
                character_id="c1",
                location_name="旧城区废墟",
            ),
        ],
        fulfills_waypoint_ids=["wp_1_1"],
        timeline_event_summary="时间回溯到伏击之前，陈默生还",
    )

    updated = apply_state_deltas_v3(sample_runtime_state, deltas, scene_location="旧城区废墟")

    # 1. 地点更新
    assert updated.world_snapshot.active_location_id == "旧城区废墟"
    assert updated.world_snapshot.character_states["c1"].current_location_id == "旧城区废墟"
    # 2. 角色复活与状态恢复
    assert updated.world_snapshot.character_states["c2"].status == "alive"
    assert updated.world_snapshot.character_states["c2"].physical_condition == "正常"
    # 3. 路标标记为已达成
    assert updated.narrative_tracker.current_chapter_waypoints[0].fulfilled is True
    assert updated.narrative_tracker.current_chapter_waypoints[1].fulfilled is False


@pytest.mark.asyncio
async def test_narrator_v3_protagonist_and_no_ghost_character(
    sample_runtime_state: RuntimeStateV2,
    sample_chapter_blueprint: ChapterBlueprint,
):
    """测试 Narrator v3.0 绝不出现硬编码的测试角色'沈淮'，POV严格使用真实主角"""
    captured_prompt = None

    async def mock_chat(**kwargs):
        nonlocal captured_prompt
        messages = kwargs.get("messages", [])
        for m in messages:
            if m.get("role") == "user":
                captured_prompt = m.get("content", "")
        res = AsyncMock()
        res.content = "林越握紧怀表，低声道：“跟紧我。”"
        res.provider = "test"
        return res

    with patch("app.services.model_gateway.model_gateway.chat_completion", side_effect=mock_chat):
        # 传入带有真实角色林越的 bible
        bible = {
            "characters": [
                {
                    "character_id": "c1",
                    "name": "林越",
                    "role_tier": "protagonist",
                    "speech_style": "冷静沉着",
                    "persona_tags": ["果断", "敏锐"],
                }
            ]
        }
        selected_opt = _fallback_director_options(sample_chapter_blueprint, current_turn=1).options[0]
        await render_turn_scene_v3(
            session=AsyncMock(),
            chapter_no=1,
            chapter_title="序章 废墟重启",
            contract=None,
            bible=bible,
            current_turn=1,
            estimated_turns=3,
            selected_option=selected_opt,
            runtime_state=sample_runtime_state,
        )

        assert captured_prompt is not None
        assert "主视角(POV)：林越" in captured_prompt
        assert "沈淮" not in captured_prompt
        assert "冷硬写实中夹带轻微荒诞感" not in captured_prompt
        assert "倒吸一口凉气" not in captured_prompt
        assert "序章 废墟重启" in captured_prompt


def test_director_options_output_rejects_duplicate_options():
    """标题或意图雷同复制都要打回：三条路必须是三条，不是一条说三遍。"""
    from app.schemas.execution_v3 import DirectorOptionsOutputV3
    import pytest
    from pydantic import ValidationError

    opt_a = DirectorOptionV3(
        option_id="A",
        strategy_type="advance_main",
        title="潜入商场避难所",
        scene_location="旧商城",
        action_intent="林越翻过倒塌的卷帘门，从通风管道摸进商场内部",
        stakes_and_risk="进去能拿到物资，但一旦被发现就是死路",
    )

    # 标题重复
    opt_b_duplicate_title = opt_a.model_copy(
        update={"option_id": "B", "action_intent": "改走地库入口绕进去"}
    )
    with pytest.raises(ValidationError, match="选项标题重复"):
        DirectorOptionsOutputV3(options=[opt_a, opt_b_duplicate_title])

    # 意图雷同复制（同一件事换三种说法等于只有一条路）
    opt_c_duplicate_intent = opt_a.model_copy(
        update={"option_id": "C", "title": "完全不同的假标题"}
    )
    with pytest.raises(ValidationError, match="雷同复制"):
        DirectorOptionsOutputV3(options=[opt_a, opt_c_duplicate_intent])


@pytest.mark.asyncio
async def test_generate_director_turn_options_concurrent_lock(sample_chapter_blueprint, sample_runtime_state):
    """测试并发请求同一章节推演台时，通过 Future 互斥锁复用，绝不发起两次 LLM 请求"""
    import asyncio
    from app.services.chapter_execution import (
        _EXECUTION_STATE_CACHE,
        _IN_FLIGHT_OPTION_GENERATIONS,
        generate_director_turn_options,
    )
    from unittest.mock import patch, AsyncMock

    project_id = "test_p_concurrent"
    chapter_id = "test_c_concurrent"
    cache_key = f"{project_id}:{chapter_id}"

    _EXECUTION_STATE_CACHE[cache_key] = {
        "project_id": project_id,
        "chapter_id": chapter_id,
        "chapter_no": 1,
        "working_title": "第一章",
        "blueprint": sample_chapter_blueprint,
        "runtime_state": sample_runtime_state,
        "contract": {},
        "bible": {},
        "architecture": {},
        "current_turn": 1,
        "estimated_turns": 3,
        "target_word_count": 2500,
        "current_chars": 0,
        "pending_waypoints": [],
        "completed_waypoints": [],
        "freedom_space": "自由设计",
        "exit_hook": {},
        "current_options": [],
        "turn_history": [],
        "full_prose": "",
        "status": "in_progress",
    }
    _IN_FLIGHT_OPTION_GENERATIONS.clear()

    call_count = 0

    async def mock_generate(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        await asyncio.sleep(0.05)  # 模拟网络与模型推理延迟
        from app.services.director_v3 import _fallback_director_options
        return _fallback_director_options(sample_chapter_blueprint, current_turn=1)

    with patch("app.services.chapter_execution.generate_director_options_v3", side_effect=mock_generate):
        # 模拟 3 个并发请求同时到达
        tasks = [
            generate_director_turn_options(AsyncMock(), project_id, chapter_id),
            generate_director_turn_options(AsyncMock(), project_id, chapter_id),
            generate_director_turn_options(AsyncMock(), project_id, chapter_id),
        ]
        results = await asyncio.gather(*tasks)

        # 3 个调用都成功拿到了选项
        assert len(results) == 3
        assert len(results[0]) == 3
        assert results[0][0].title == results[1][0].title

        # 但底层的 LLM 选项生成函数只被调用了 1 次！
        assert call_count == 1




@pytest.mark.asyncio
async def test_generated_options_are_written_to_the_checkpoint(
    sample_chapter_blueprint, sample_runtime_state
):
    """一次构思要花几分钟模型调用：刷新页面不该把整批方案丢掉。

    真实故障：方案生成成功后只写进了进程内缓存，进程一重启（后端 --reload、
    崩溃、重启服务）就什么都不剩，作者要再等一次完整的模型调用。
    """
    from unittest.mock import AsyncMock, patch

    from app.services.chapter_execution import (
        _EXECUTION_STATE_CACHE,
        _IN_FLIGHT_OPTION_GENERATIONS,
        generate_director_turn_options,
    )
    from app.services.director_v3 import _fallback_director_options

    project_id, chapter_id = "test_p_persist", "test_c_persist"
    cache_key = f"{project_id}:{chapter_id}"
    _EXECUTION_STATE_CACHE[cache_key] = {
        "project_id": project_id,
        "chapter_id": chapter_id,
        "chapter_no": 1,
        "working_title": "第一章",
        "blueprint": sample_chapter_blueprint,
        "runtime_state": sample_runtime_state,
        "contract": {},
        "bible": {},
        "architecture": {},
        "current_turn": 1,
        "estimated_turns": 3,
        "target_word_count": 2500,
        "current_chars": 0,
        "pending_waypoints": [],
        "completed_waypoints": [],
        "freedom_space": "自由设计",
        "exit_hook": {},
        "current_options": [],
        "turn_history": [],
        "full_prose": "",
        "status": "in_progress",
    }
    _IN_FLIGHT_OPTION_GENERATIONS.clear()

    fake_persist = AsyncMock()
    with patch("app.services.chapter_execution._persist_checkpoint", fake_persist):
        with patch(
            "app.services.chapter_execution.generate_director_options_v3",
            AsyncMock(return_value=_fallback_director_options(sample_chapter_blueprint, current_turn=1)),
        ):
            options = await generate_director_turn_options(AsyncMock(), project_id, chapter_id)

    assert len(options) == 3
    fake_persist.assert_awaited_once()
    saved_ctx = fake_persist.await_args.args[3]
    assert len(saved_ctx["current_options"]) == 3

    _EXECUTION_STATE_CACHE.pop(cache_key, None)


@pytest.mark.asyncio
async def test_render_chapter_does_not_stitch_interaction_snippets():
    """互动片段不再有「原味实录」模式：成稿只按 beat 渲染，片段是第二人称参考稿。

    模型返回 `{"prose": ...}`（旧拼接模式的形状）时按 fail-closed 返回空，
    绝不把片段或半截稿当正文交出去。
    """
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, patch

    from app.services.narrator_v3 import render_chapter_from_scenes

    scenes = [
        {
            "turn_no": 1,
            "summary": "你推开铁门，冷风灌进衣领。门口的人举起手电：“别动。”",
            "beats": [{"action": "推开铁门与守卫对峙", "weight": 2}],
        },
        {
            "turn_no": 2,
            "summary": "你亮出旧铜牌，对方脸色微变，侧身让出半步。",
            "beats": [{"action": "亮出旧铜牌通行", "weight": 2}],
        },
    ]
    fake_resp = SimpleNamespace(
        parsed_json={"prose": "你推开铁门。\n\n你亮出旧铜牌。"},
        content="",
        provider="omlx",
    )
    gateway = AsyncMock(return_value=fake_resp)
    with patch("app.services.narrator_v3.model_gateway.chat_completion", gateway):
        prose, plan = await render_chapter_from_scenes(
            AsyncMock(),
            chapter_no=1,
            scenes=scenes,
            render_mode="verbatim_light",
        )
    assert prose == "", "不得把互动片段拼成正文"
    assert len(plan) == 2


@pytest.mark.asyncio
async def test_render_chapter_prompt_does_not_carry_interaction_snippets():
    """成稿提示词只给结构化 beat 与 end_state，不给第二人称互动片段。"""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, patch

    from app.services.narrator_v3 import render_chapter_from_scenes

    scenes = [
        {
            "turn_no": 1,
            "summary": "你推开铁门，冷风灌进衣领。",
            "beats": [{"action": "推开铁门与守卫对峙", "dialogue": "“别动。”", "weight": 2}],
            "end_state": "守卫举着手电对准门口",
        },
    ]
    fake_resp = SimpleNamespace(
        parsed_json={"beats": [{"beat_no": 1, "text": "铁门被推开，冷风灌进衣领。"}]},
        content="",
        provider="omlx",
    )
    gateway = AsyncMock(return_value=fake_resp)
    with patch("app.services.narrator_v3.model_gateway.chat_completion", gateway):
        await render_chapter_from_scenes(
            AsyncMock(), chapter_no=1, scenes=scenes, target_word_count=2500
        )
    prompt = gateway.await_args.kwargs["messages"][1]["content"]
    assert "推开铁门与守卫对峙" in prompt
    assert "守卫举着手电对准门口" in prompt
    assert "你推开铁门" not in prompt, "互动片段的「你」不许进成稿提示词"
