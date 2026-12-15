"""跨章状态继承 + 定稿状态入总账。

## 这次为什么补这个测试

两个问题叠在一起，症状是「每章都重新开始」：

1. `_load_or_init_runtime_state` 无条件从 Genesis 初始化。第 1 章拿到的神器、
   受的伤、得罪的人，第 2 章全部消失——作者看到的是一本每章重开的书。
2. `reconcile_and_commit_chapter` 从不改 `chapters.status`。定稿这件事只活在
   内存 ctx 里，一重启就没了；重新打开章节时判定「未定稿」，`current_turn`
   回到 1、待办路标全部恢复。

顺带修掉一个更隐蔽的问题：`state_snapshots` 唯一键含 `state_version`，而每章
都从 0 起算 → 每章定稿快照的 state_version 都是 1 → 第 2 章的快照**覆盖**第 1 章。
继承之后 state_version 跨章单调递增，撞车自然消失。
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.core.errors import HardValidationFailed
from app.schemas.runtime_state import RuntimeStateV2
from app.services import chapter_execution as ce


def _minimal_state(chapter_no: int = 1, state_version: int = 0) -> RuntimeStateV2:
    from app.schemas.runtime_state import (
        CharacterKnowledgeState,
        CharacterRuntimeState,
        InventoryRuntimeItem,
        KnowledgeFact,
        NarrativeTracker,
        RelationshipRuntimeState,
        WorldSnapshotCore,
    )

    return RuntimeStateV2(
        story_id="proj_x",
        state_version=state_version,
        chapter_no=chapter_no,
        beat_no=2,
        world_snapshot=WorldSnapshotCore(
            active_location_id="loc_a",
            active_location_env="废弃站台",
            character_states={
                "c1": CharacterRuntimeState(
                    character_id="c1",
                    name="林澈",
                    role_tier="protagonist",
                    emotional_state="警觉",
                    physical_condition="左肩划伤",
                )
            },
            relationship_states=[
                RelationshipRuntimeState(
                    character_ids=["c1", "c2"],
                    relation_type="ally",
                    affinity=70,
                    trust=75,
                    current_dynamic="临时同盟",
                )
            ],
            inventory_states=[
                InventoryRuntimeItem(
                    owner_character_id="c1",
                    item_id="item_watch",
                    item_name="锚点手表",
                    quantity_or_state="完好",
                )
            ],
            knowledge_states={
                "c1": CharacterKnowledgeState(
                    character_id="c1",
                    facts=[KnowledgeFact(fact_key="loop", fact="指针会倒转")],
                )
            },
        ),
        narrative_tracker=NarrativeTracker(),
    )


class TestRestorePreviousChapterState:
    @pytest.mark.asyncio
    async def test_chapter_one_starts_from_initial_snapshot(self):
        """第 1 章从 T=0 的 v0 快照起跑，不再重新读 Genesis 初始化。"""
        state = _minimal_state(chapter_no=0, state_version=0)
        row = {
            "snapshot": {"snapshot_state": state.model_dump(mode="json")},
            "kind": "initial",
            "state_version": 0,
            "snap_chapter_no": None,
        }
        with patch.object(ce, "fetch_one", AsyncMock(return_value=row)):
            restored = await ce._restore_previous_chapter_state(None, "p", 1)

        assert restored is not None
        assert restored.chapter_no == 1
        assert restored.beat_no == 0
        assert restored.state_version == 0

    @pytest.mark.asyncio
    async def test_chapter_one_without_snapshot_falls_back(self):
        with patch.object(ce, "fetch_one", AsyncMock(return_value=None)):
            assert await ce._restore_previous_chapter_state(None, "p", 1) is None

    @pytest.mark.asyncio
    async def test_none_chapter_no_does_not_restore(self):
        with patch.object(ce, "fetch_one", AsyncMock()) as fetch:
            assert await ce._restore_previous_chapter_state(None, "p", None) is None
        fetch.assert_not_called()

    @pytest.mark.asyncio
    async def test_restores_snapshot_state_and_rebases_chapter_no(self):
        state = _minimal_state(chapter_no=1, state_version=4)
        row = {
            "snapshot": {
                "chapter_no": 1,
                "state_version": 4,
                "snapshot_state": state.model_dump(mode="json"),
            },
            "snap_chapter_no": 1,
        }
        with patch.object(ce, "fetch_one", AsyncMock(return_value=row)):
            restored = await ce._restore_previous_chapter_state(None, "p", 2)

        assert restored is not None
        # 状态被继承下来了：神器还在、伤还在、state_version 接着往上走
        assert restored.state_version == 4
        assert "item_watch" in {i.item_id for i in restored.world_snapshot.inventory_states}
        assert restored.world_snapshot.character_states["c1"].physical_condition == "左肩划伤"
        assert restored.world_snapshot.knowledge_states["c1"].facts[0].fact_key == "loop"
        # 章号改成本章、节拍归零
        assert restored.chapter_no == 2
        assert restored.beat_no == 0

    @pytest.mark.asyncio
    async def test_no_snapshot_on_first_chapter_starts_from_genesis(self):
        """起跑章（前面没有定稿章）拿不到快照 → 从 Genesis 初始化，这是唯一合法的回退。"""
        with patch.object(ce, "fetch_one", AsyncMock(return_value=None)):
            assert await ce._restore_previous_chapter_state(None, "p", 1) is None

    @pytest.mark.asyncio
    async def test_missing_snapshot_after_finalized_chapter_raises(self):
        """前面已有定稿章却找不到快照：不能从 Genesis 重新起跑。

        那样第 2 章会把第 1 章攒下的物品、伤、得罪的人全部抹掉，交出去的是一条
        假起跑线。宁可报错让作者重试/修复快照。
        """
        fetch = AsyncMock(side_effect=[None, {"n": 1}])
        with patch.object(ce, "fetch_one", fetch):
            with pytest.raises(HardValidationFailed) as exc:
                await ce._restore_previous_chapter_state(None, "p", 2)
        assert "找不到上一章的状态快照" in str(exc.value.message)

    @pytest.mark.asyncio
    async def test_snapshot_without_payload_raises(self):
        """`snapshot` 缺 `snapshot_state` = 坏数据，同样不能拿 Genesis 顶替。"""
        row = {"snapshot": {"world": {}, "state_version": 0}, "snap_chapter_no": 1}
        with patch.object(ce, "fetch_one", AsyncMock(return_value=row)):
            with pytest.raises(HardValidationFailed) as exc:
                await ce._restore_previous_chapter_state(None, "p", 2)
        assert "缺少 snapshot_state" in str(exc.value.message)

    @pytest.mark.asyncio
    async def test_incompatible_snapshot_raises_instead_of_resetting_state(self):
        """快照结构与 schema 不兼容：报错，不要悄悄退回 T=0。"""
        row = {
            "snapshot": {"snapshot_state": {"story_id": "x", "unknown_field": 1}},
            "snap_chapter_no": 1,
        }
        with patch.object(ce, "fetch_one", AsyncMock(return_value=row)):
            with pytest.raises(HardValidationFailed) as exc:
                await ce._restore_previous_chapter_state(None, "p", 2)
        assert "无法还原" in str(exc.value.message)

    @pytest.mark.asyncio
    async def test_inherited_chapter_waypoints_are_dropped(self):
        """`current_chapter_waypoints` 是**本章**的必达清单，不能跟着状态继承。

        真实库里第 1 章收尾快照里躺着 3 条 `fulfilled=False` 的 `ch1_wp_*`。
        原样继承的话，第 2 章的 Director 会把「上一章该做的事」当成这一章的任务
        再写一遍——比失忆更隐蔽，因为文本看上去是连贯的。
        """
        from app.schemas.runtime_state import MustHappenCheckItem

        state = _minimal_state(chapter_no=1, state_version=4)
        state.narrative_tracker.current_chapter_waypoints = [
            MustHappenCheckItem(
                requirement_id="ch1_wp_1", description="上一章的事", fulfilled=False
            )
        ]
        row = {
            "snapshot": {"snapshot_state": state.model_dump(mode="json")},
            "snap_chapter_no": 1,
        }
        with patch.object(ce, "fetch_one", AsyncMock(return_value=row)):
            restored = await ce._restore_previous_chapter_state(None, "p", 2)

        assert restored is not None
        assert restored.narrative_tracker.current_chapter_waypoints == []
        # 其余跨章状态照常继承——只丢章节作用域的东西
        assert "item_watch" in {i.item_id for i in restored.world_snapshot.inventory_states}
        assert restored.world_snapshot.character_states["c1"].physical_condition == "左肩划伤"

    @pytest.mark.asyncio
    async def test_query_skips_snapshots_without_snapshot_state(self):
        """旧定稿路径写的 `chapter_finalize` 快照没有 `snapshot_state`，且 created_at 更晚。

        真实库里（「时间回溯，朋友先死」项目）第 1 章就有两条 `chapter_finalize`：
        一条 V3 写的带 `snapshot_state`（state_version=4），一条 `render.py` 旧路径写的
        working-state 转储（state_version=0），后者时间更晚。不在 SQL 里按载荷形状过滤，
        `ORDER BY created_at DESC LIMIT 1` 就会稳定命中坏行，于是每章都退回 Genesis
        —— 跨章继承等于没做。所以这个过滤条件本身要被锁住。
        """
        fetch = AsyncMock(return_value=None)
        with patch.object(ce, "fetch_one", fetch):
            await ce._restore_previous_chapter_state(None, "p", 2)

        # 第一次查询是找快照（后面那次是「前面有没有定稿章」的计数）。
        sql = fetch.await_args_list[0].args[1]
        assert "? 'snapshot_state'" in sql
        # 必须在 ORDER BY / LIMIT 之前生效，否则改不了「取哪一行」的结果
        assert sql.index("snapshot_state") < sql.index("ORDER BY")

    @pytest.mark.asyncio
    async def test_query_error_raises_instead_of_resetting_state(self):
        """读快照的 SQL 都失败了：报错让作者重试，别把这一章当成新书起跑。"""
        with patch.object(ce, "fetch_one", AsyncMock(side_effect=RuntimeError("db down"))):
            with pytest.raises(HardValidationFailed) as exc:
                await ce._restore_previous_chapter_state(None, "p", 2)
        assert "db down" in str(exc.value.message)


class TestPreviousChapterTail:
    @pytest.mark.asyncio
    async def test_chapter_one_has_no_tail(self):
        with patch.object(ce, "fetch_one", AsyncMock()) as fetch:
            assert await ce._load_previous_chapter_tail(None, "p", 1) == ""
        fetch.assert_not_called()

    @pytest.mark.asyncio
    async def test_tail_keeps_the_ending(self):
        content = "开头无关内容。" * 100 + "他终于把插销推了进去，灯灭了。"
        with patch.object(ce, "fetch_one", AsyncMock(return_value={"content": content})):
            tail = await ce._load_previous_chapter_tail(None, "p", 2)
        assert tail.endswith("灯灭了。")
        assert len(tail) <= 400

    @pytest.mark.asyncio
    async def test_missing_content_returns_empty(self):
        with patch.object(ce, "fetch_one", AsyncMock(return_value={"content": None})):
            assert await ce._load_previous_chapter_tail(None, "p", 2) == ""


class TestFinalizeWritesChapterStatus:
    """定稿必须真的写进 `chapters.status`，而不是只改内存。"""

    @pytest.mark.asyncio
    async def test_reconcile_marks_chapter_finalized(self):
        from app.schemas.arc_blueprint import (
            ChapterBlueprint,
            ExitHookSpec,
            GravityPull,
            SceneAffordance,
        )

        blueprint = ChapterBlueprint(
            chapter_no=1,
            working_title="第一章",
            chapter_goal="在站台里活下来并拿到怀表",
            entry_premise="t=0 站台坍塌",
            active_conflict_and_pressure="结构持续坍塌",
            target_word_count=2500,
            estimated_turns=2,
            involved_character_ids=["c1"],
            scene_affordances=[
                SceneAffordance(affordance_id="af_corridor", label="避开落石冲进通道"),
                SceneAffordance(affordance_id="af_trade", label="用怀表换一次逃生窗口"),
            ],
            gravity_pull=GravityPull(advance_thread_ids=[]),
            director_freedom_space="落石形态",
            exit_hook=ExitHookSpec(hook_type="cliffhanger", hook_target="应急灯只剩 40 分钟"),
        )

        state = _minimal_state(chapter_no=1, state_version=3)
        cache_key = "proj_x:chap_x"
        ce._EXECUTION_STATE_CACHE[cache_key] = {
            "project_id": "proj_x",
            "chapter_id": "chap_x",
            "chapter_no": 1,
            "working_title": "第一章",
            "blueprint": blueprint,
            "runtime_state": state,
            "full_prose": "林澈扑到闸门前，铁屑落进领口，他把手伸进缝隙去够插销。" * 10,
            "turn_history": [],
        }

        reconcile = SimpleNamespace(
            chapter_canon_summary="林澈撬开闸门，怀表指针开始倒转。",
            emergent_knowledge_gains=[],
            chapter_ending_physical_anchor="t+40min",
        )
        committed = state.model_copy(deep=True)
        committed.state_version = 4
        snapshot_record = {"chapter_no": 1, "snapshot_state": committed.model_dump(mode="json")}

        session = AsyncMock()

        with (
            patch.object(ce, "run_chapter_state_committer", AsyncMock(return_value=reconcile)),
            patch.object(ce, "_find_next_chapter_blueprint", AsyncMock(return_value=None)),
            # 结算的前置条件：正文已经入库（否则 409，见 test_commit_refuses_without_prose）。
            patch.object(ce, "fetch_one", AsyncMock(return_value={"id": "ver_1"})),
            patch.object(
                ce,
                "commit_chapter_and_rollover",
                return_value=(committed, snapshot_record, None),
            ),
            patch("app.services.arch_v2.canon.record_event", AsyncMock()),
            patch.object(ce, "get_or_create_execution_context", AsyncMock(return_value="view")),
        ):
            await ce.reconcile_and_commit_chapter(session, "proj_x", "chap_x")

        executed = [str(call.args[0]) for call in session.execute.call_args_list if call.args]
        finalize_sql = [sql for sql in executed if "status = 'finalized'" in sql]
        assert finalize_sql, f"必须写 chapters.status='finalized'，实际执行了：{executed}"

        # 参数要带上对账后的 state_version 和真实字数
        params = next(
            call.args[1]
            for call in session.execute.call_args_list
            if call.args and "status = 'finalized'" in str(call.args[0])
        )
        assert params["ver"] == 4
        assert params["cnt"] > 0
        assert params["pid"] == "proj_x"
        assert params["cid"] == "chap_x"

        ce._EXECUTION_STATE_CACHE.pop(cache_key, None)


@pytest.mark.asyncio
async def test_commit_refuses_when_chapter_has_no_prose_version():
    """没有正文版本就不能结算：否则 chapters.status 变成 finalized 而正文为空。

    2026-11-26 的真实事故：导演台推演完直接点「定稿」→ `commit-rollover`
    → status=finalized，chapter_versions 零条，正文与校审台显示「还没有正文」，
    渲染按钮又因为 finalized 被判 immutable 而全灰。
    """
    from app.core.errors import Conflict

    cache_key = "proj_y:chap_y"
    ce._EXECUTION_STATE_CACHE[cache_key] = {
        "project_id": "proj_y",
        "chapter_id": "chap_y",
        "chapter_no": 1,
        "blueprint": None,
        "runtime_state": None,
        "full_prose": "正文只活在内存里。",
        "turn_history": [],
    }

    session = AsyncMock()
    with (
        patch.object(ce, "fetch_one", AsyncMock(return_value=None)),
        patch.object(ce, "run_chapter_state_committer", AsyncMock()) as committer,
    ):
        with pytest.raises(Conflict) as exc:
            await ce.reconcile_and_commit_chapter(session, "proj_y", "chap_y")

    assert "正文还没入库" in str(exc.value)
    committer.assert_not_awaited(), "拦在花 LLM 对账之前，别先烧一次模型调用"
    executed = [str(c.args[0]) for c in session.execute.call_args_list if c.args]
    assert not [sql for sql in executed if "status = 'finalized'" in sql], (
        "没有正文时绝不能把章节标成 finalized"
    )

    ce._EXECUTION_STATE_CACHE.pop(cache_key, None)


@pytest.mark.asyncio
async def test_commit_explains_the_gate_rejection_instead_of_blaming_missing_prose():
    """闸门判死后草稿是 `is_current=false` 落库的，结算必须说"去放行/去改"。

    2026-11-28 的真实体验：点「确认定稿并跨章」像"没反应"——后端回的是
    「本章正文还没入库」，而正文明明在库里；真正该点的「人工放行」按钮在页面
    另一块区域，作者得自己找。现在换成 `GATE_NOT_PASSED` + 缺项清单，前端据此
    直接把按钮改道成「人工放行并跨章结算」。
    """
    from app.core.errors import GateNotPassed

    cache_key = "proj_z:chap_z"
    ce._EXECUTION_STATE_CACHE[cache_key] = {
        "project_id": "proj_z",
        "chapter_id": "chap_z",
        "chapter_no": 2,
        "blueprint": None,
        "runtime_state": None,
        "full_prose": "闸门判死的稿子。",
        "turn_history": [],
        "gate_detail": {
            "verdict": "REJECT",
            "route": "blueprint",
            "failed_checks": [{"check_id": "C3_event"}],
        },
    }

    session = AsyncMock()
    with (
        patch.object(
            ce,
            "fetch_one",
            AsyncMock(side_effect=[None, {"version": 3, "gate_status": "rejected"}]),
        ),
        patch.object(ce, "run_chapter_state_committer", AsyncMock()) as committer,
    ):
        with pytest.raises(GateNotPassed) as exc:
            await ce.reconcile_and_commit_chapter(session, "proj_z", "chap_z")

    msg = str(exc.value)
    assert "REJECT" in msg
    assert "人工放行" in msg, "提示必须指向真正的下一步，而不是让作者去重新渲染"
    assert exc.value.details["version"] == 3
    assert exc.value.details["gate_status"] == "rejected"
    assert exc.value.details["failed_checks"][0]["check_id"] == "C3_event"
    assert exc.value.details["override_endpoint"].endswith("/execution/override-gate")
    committer.assert_not_awaited(), "拦在花 LLM 对账之前"

    ce._EXECUTION_STATE_CACHE.pop(cache_key, None)
