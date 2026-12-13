"""Unit tests for ChapterStateCommitter and Post-Chapter Commit & Rollover."""


from app.schemas.arc_blueprint import ChapterBlueprint, ExitHookSpec, GravityPull, SceneAffordance
from app.schemas.runtime_state import (
    ChapterReconciliationOutput,
    CharReconciliation,
    CharacterKnowledgeState,
    CharacterRuntimeState,
    EmergentInventoryChange,
    EmergentKnowledgeGain,
    EmergentNamedEntity,
    InventoryRuntimeItem,
    KnowledgeFact,
    MustHappenCheckItem,
    NarrativeTracker,
    RuntimeStateV2,
    WorldSnapshotCore,
)
from app.services.chapter_committer import (
    _fallback_reconciliation,
    build_committer_prompts,
    commit_chapter_and_rollover,
)


def _sample_working_state() -> RuntimeStateV2:
    return RuntimeStateV2(
        story_id="proj_1",
        state_version=10,
        volume_no=1,
        chapter_no=1,
        beat_no=3,
        world_snapshot=WorldSnapshotCore(
            world_conditions=["城外丧尸潮包围"],
            active_location_id="loc_tower",
            active_location_env="废弃钟楼",
            character_states={
                "c_protagonist": CharacterRuntimeState(
                    character_id="c_protagonist",
                    name="林越",
                    role_tier="protagonist",
                    status="alive",
                    physical_condition="正常",
                    emotional_state="警惕",
                ),
                "c_friend": CharacterRuntimeState(
                    character_id="c_friend",
                    name="陈默",
                    role_tier="key_partner",
                    status="alive",
                    physical_condition="正常",
                    emotional_state="焦虑",
                ),
            },
            inventory_states=[
                InventoryRuntimeItem(
                    owner_character_id="c_protagonist",
                    item_name="旧式左轮",
                    quantity_or_state="剩余2发子弹",
                )
            ],
            knowledge_states={
                "c_protagonist": CharacterKnowledgeState(
                    character_id="c_protagonist",
                    facts=[
                        KnowledgeFact(fact_key="k_gate_passcode", fact="知晓避难所后门密码是7890")
                    ],
                )
            },
        ),
        narrative_tracker=NarrativeTracker(
            current_chapter_waypoints=[
                MustHappenCheckItem(requirement_id="af_1", description="核实老电工身份", fulfilled=False),
            ],
        ),
        emergent_inventory_changes=[
            EmergentInventoryChange(
                action="gain",
                owner_character_id="c_protagonist",
                item_name="生锈军用铁铲",
                persistence="standard",
            ),
            EmergentInventoryChange(
                action="use",
                owner_character_id="c_protagonist",
                item_name="旧式左轮",
                persistence="standard",
            ),
        ],
        emergent_knowledge_gains=[
            EmergentKnowledgeGain(
                character_id="c_protagonist",
                fact_key="k_underground_generator",
                fact="防空洞内部备用发电机仍有三格燃料储备",
                persistence="standard",
            )
        ],
        emergent_named_entities=[
            EmergentNamedEntity(
                entity_type="character",
                name="老周",
                brief_description="防空洞幸存的老电工，右眼戴眼罩",
            )
        ],
        verified_fulfilled_waypoint_ids=["wp_1_1", "wp_1_2", "wp_1_3"],
        unfulfilled_or_dropped_notes=[],
        chapter_ending_physical_anchor="防空洞厚重钢门在身后轰然闭合，尘土落定，黑暗中传来机械低沉的转动声。",
        chapter_canon_summary="第1章中林越与陈默联手击退突袭尸怪，最终按线索摸入地下备用防空洞，在危机暂缓时结识了幸存老电工。",
    )


def _sample_next_blueprint() -> ChapterBlueprint:
    return ChapterBlueprint(
        chapter_no=2,
        working_title="黑暗中的机械心跳",
        chapter_goal="查清防空洞虚实并恢复最低限度照明供电",
        entry_premise="承接第1章末尾，防空洞大门闭合，主角与同伴处于黑暗据点内",
        active_conflict_and_pressure="老电工举枪戒备与外部丧尸拍门的双重致命紧迫感",
        target_word_count=2800,
        estimated_turns=3,
        scene_affordances=[
SceneAffordance(affordance_id="wp_2_1", label="核实老电工身份与防空洞电力配电箱状态"),
SceneAffordance(affordance_id="wp_2_2", label="启动主发电机时遭遇外部声响警告与变异威胁"),
],
        gravity_pull=GravityPull(
            advance_thread_ids=["t1"],
            tone_anchor="资源有限与陌生幸存者的戒备博弈",
        ),
        director_freedom_space="作者可自由决定与老周的交锋话术及是否分享军用铁铲",
        exit_hook=ExitHookSpec(hook_type="cliffhanger"),
    )


def _sample_reconciliation() -> ChapterReconciliationOutput:
    return ChapterReconciliationOutput(
        confirmed_final_location_name="钟楼地下备用防空洞",
        character_reconciliations=[
            CharReconciliation(
                character_id="c_protagonist",
                actual_end_status="alive",
                actual_physical_condition="右小腿轻微划伤但已包扎",
                actual_emotional_state="决然坚定",
            )
        ],
        emergent_inventory_changes=[
            EmergentInventoryChange(
                action="gain",
                owner_character_id="c_protagonist",
                item_name="生锈军用铁铲",
                persistence="standard",
            ),
            EmergentInventoryChange(
                action="use",
                owner_character_id="c_protagonist",
                item_name="旧式左轮",
                persistence="standard",
            ),
        ],
        emergent_knowledge_gains=[
            EmergentKnowledgeGain(
                character_id="c_protagonist",
                fact_key="k_underground_generator",
                fact="防空洞里还有一台主发电机",
                persistence="standard",
            )
        ],
        emergent_named_entities=[
            EmergentNamedEntity(
                entity_type="character",
                name="老周",
                brief_description="守着防空洞电力配电箱的老电工",
            )
        ],
        chapter_ending_physical_anchor="防空洞厚重钢门在身后轰然闭合",
        chapter_canon_summary="第1章中林越与陈默在废弃钟楼里拿到了军用铁铲。",
    )


def test_commit_chapter_and_rollover():
    working = _sample_working_state()
    reconcile = _sample_reconciliation()
    next_bp = _sample_next_blueprint()

    committed, snapshot, sandbox_record = commit_chapter_and_rollover(
        working_state=working,
        reconcile=reconcile,
        next_chapter_blueprint=next_bp,
    )

    # 没有舞台（旧章节）时不该凭空写一份沙盒结算。
    assert sandbox_record is None

    # 1. 版本号递增
    assert committed.state_version == 11

    # 2. 最终地点更新
    assert committed.world_snapshot.active_location_env == "钟楼地下备用防空洞"

    # 3. 角色状态核算
    protag = committed.world_snapshot.character_states["c_protagonist"]
    assert protag.physical_condition == "右小腿轻微划伤但已包扎"
    assert protag.emotional_state == "决然坚定"
    assert protag.status == "alive"

    # 4. 物资增减：军用铁铲 gain，旧式左轮 use（移除）
    inv_names = [i.item_name for i in committed.world_snapshot.inventory_states]
    assert "生锈军用铁铲" in inv_names
    assert "旧式左轮" not in inv_names

    # 5. 认知事实吸收
    facts = committed.world_snapshot.knowledge_states["c_protagonist"].facts
    fact_keys = [f.fact_key for f in facts]
    assert "k_underground_generator" in fact_keys
    assert "k_gate_passcode" in fact_keys

    # 6. 本章路标全部标记 fulfilled
    for wp in committed.narrative_tracker.current_chapter_waypoints:
        # 注意：rollover 之后装入的是下一章的 waypoints，初始 fulfilled 应为 False
        assert wp.fulfilled is False
        assert wp.requirement_id.startswith("wp_2_")  # 夹具里沿用旧的语义 id

    # 7. Rollover 跨章状态检查
    assert committed.chapter_no == 2
    assert committed.beat_no == 0
    # 词频黑名单清零
    assert committed.editorial_context.recent_phrase_frequency == {}
    assert committed.editorial_context.banned_repetitions_next_beat == []
    # 继承上一章末尾物理画面锚点
    assert "防空洞厚重钢门在身后轰然闭合" in committed.editorial_context.last_beat_ending_state

    # 8. 快照凭证检查
    assert snapshot["chapter_no"] == 1
    assert snapshot["state_version"] == 11
    assert "老周" in str(snapshot["emergent_entities_to_sync_bible"])
    assert "第1章中林越与陈默" in snapshot["canon_summary"]


def test_fallback_reconciliation():
    working = _sample_working_state()
    bp = ChapterBlueprint(
        chapter_no=1,
        working_title="测试章节",
        chapter_goal="探索周围环境并建立临时安全据点",
        entry_premise="危机刚刚爆发，主角处于未知建筑物内部",
        active_conflict_and_pressure="环境黑暗且随时可能有敌人入侵",
        target_word_count=2500,
        estimated_turns=3,
        scene_affordances=[
SceneAffordance(affordance_id="wp_1_1", label="初始探索并排除周边即时物理危险"),
SceneAffordance(affordance_id="wp_1_2", label="搜寻有用工具并发现暗道关键线索"),
],
        gravity_pull=GravityPull(advance_thread_ids=["t1"], tone_anchor="潜伏危险与生存本能"),
        director_freedom_space="空间自由探索",
        exit_hook=ExitHookSpec(hook_type="cliffhanger"),
    )
    fallback = _fallback_reconciliation(
        chapter_no=1,
        chapter_blueprint=bp,
        working_state=working,
        final_chapter_text="这里是测试定稿的一段正文，主角站在风中。",
    )
    assert fallback.confirmed_final_location_name == "废弃钟楼"
    assert len(fallback.character_reconciliations) == 2
    assert "wp_1_1" in fallback.verified_fulfilled_waypoint_ids
    assert len(fallback.chapter_canon_summary) > 0


def test_commit_settles_the_sandbox_for_the_chapter():
    """有舞台时，章定稿要结算：线索是否被正文写到、时钟是否到期、触发器是否满足。"""
    from app.schemas.sandbox import Sandbox, SandboxClock, SandboxClue, SandboxTrigger

    working = _sample_working_state()
    reconcile = _sample_reconciliation()
    reconcile.chapter_canon_summary = "他触摸了扶手，也又一次在原地犹豫了很久。"

    sandbox = Sandbox(
        name="一层大厅",
        boundary="出口被封",
        exit_condition="离开大厅（flag:left_hall）",
        clocks=[
            SandboxClock(
                clock_id="clk_01",
                name="大厅封锁",
                kind="countdown",
                total_steps=2,
                on_expire="家具开始猎杀",
                ticks_on=["犹豫"],
            )
        ],
        clue_pool=[
            SandboxClue(
                clue_id="clue_01",
                surface="扶手上有一道编号",
                reveals="宅子被编号管理",
                discoverable_by=["触摸"],
            )
        ],
        triggers=[
            SandboxTrigger(
                trigger_id="trg_01",
                name="知道编号",
                when=[{"kind": "clue", "key": "clue_01", "op": "has"}],
                then="主角意识到有管理者",
            )
        ],
    )

    committed, snapshot, record = commit_chapter_and_rollover(
        working_state=working,
        reconcile=reconcile,
        next_chapter_blueprint=_sample_next_blueprint(),
        sandbox=sandbox,
    )

    assert record is not None
    assert record["found_clues"] == ["clue_01"]
    assert record["clock_events"] == ["大厅封锁到期：家具开始猎杀"]
    assert record["trigger_events"] == ["知道编号：主角意识到有管理者"]
    assert record["exit_ready"] is False
    # 结算写回的是同一个舞台对象：下一章接着用它。
    assert sandbox.clock("clk_01").spent is True


# ---------------------------------------------------------------------------
# 幕 / 卷的判定条件必须真的进提示词
# ---------------------------------------------------------------------------
def test_committer_prompt_carries_the_arc_and_volume_blocks():
    """指针推进全靠这两段：条件没进提示词，模型只会答「没达成」，书就永远不换幕。

    两段都挂在 `</final_chapter_prose>` 之后，并附一句「正文里没写到的事一律不算
    达成」——不加这句，模型会把「本该发生」当成「已经发生」。
    """
    system, user = build_committer_prompts(
        chapter_no=1,
        chapter_title="停摆的钟",
        chapter_blueprint=_sample_next_blueprint(),
        working_deltas_summary=[],
        char_id_to_name_map={"c_protagonist": "林越"},
        final_chapter_text="他在钟楼顶层看见了划痕。",
        arc_block="## 当前幕的退出条件（判断本章是否让这一幕走完）\n- 条件 1：他看见划痕重排\n\n只要**任意一条**条件成立，就算这一幕走完。",
        volume_block="## 当前卷的毕业条件（判断本章是否让这一卷可以封卷）\n- 条件 1：他拿到清点簿\n\n拿不准就判未毕业。",
    )

    assert "当前幕的退出条件" in user
    assert "他看见划痕重排" in user
    assert "当前卷的毕业条件" in user
    assert "他拿到清点簿" in user
    # 两段都在正文之后：模型先读完正文再判断
    assert user.index("</final_chapter_prose>") < user.index("当前幕的退出条件")
    assert "正文里没写到的事一律不算达成" in user
    # 输出契约里也要有这两个字段，否则模型答了也没地方落
    assert "arc_exit" in system
    assert "volume_graduated" in system


def test_committer_prompt_without_blocks_stays_clean():
    """没有幕/卷可判时不要塞空标题：空标题会让模型以为「条件为空 = 已达成」。"""
    _system, user = build_committer_prompts(
        chapter_no=1,
        chapter_title="停摆的钟",
        chapter_blueprint=_sample_next_blueprint(),
        working_deltas_summary=[],
        char_id_to_name_map={},
        final_chapter_text="他在钟楼顶层看见了划痕。",
    )
    assert "当前幕的退出条件" not in user
    assert "当前卷的毕业条件" not in user
