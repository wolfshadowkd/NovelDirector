"""单章执行层引擎 (Chapter Execution Engine v3.0)。

串联 Director v3.0 (场景导演台) + Actor v2.0 (按需微试演) + Narrator v3.0 (场景渲染) + Reviewer v2.0 / ChapterEditor (质量闸门)。
支持 Co-Director 互动模式与 Autopilot 自动巡航模式。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFound
from app.db.session import fetch_one
from app.schemas.arc_blueprint import (
    ChapterBlueprint,
    ChapterWaypoint,
    ExitHookSpec,
    ForeshadowOp,
    GravityPull,
)
from app.schemas.contract_v2 import StoryContractV2
from app.schemas.execution_v3 import (
    ActorPreviewResponse,
    AutopilotRunResponse,
    ChapterExecutionContextView,
    DirectorOptionV3,
    TurnExecutionRecord,
)
from app.schemas.runtime_state import RuntimeStateV2
from app.services.actor_v2 import run_actor_preview_v2
from app.services.chapter_committer import (
    commit_chapter_and_rollover,
    run_chapter_state_committer,
)
from app.services.director_v3 import (
    apply_state_deltas_v3,
    generate_director_options_v3,
)
from app.services.narrator_v3 import render_turn_scene_v3
from app.services.reviewer_v2 import finalize_chapter_with_gate, run_reviewer_v2
from app.services.runtime_state import init_runtime_state_v2

logger = logging.getLogger("noveldirector.chapter_execution")

# 内存执行上下文缓存：chapter_id -> dict
_EXECUTION_STATE_CACHE: dict[str, dict[str, Any]] = {}

# 并发任务互斥锁与结果复用缓存：cache_key -> Future
_IN_FLIGHT_OPTION_GENERATIONS: dict[str, asyncio.Future] = {}


async def _load_chapter_and_blueprint(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
) -> tuple[dict[str, Any], ChapterBlueprint]:
    """加载章节基本信息及对应的 ChapterBlueprint。"""
    chapter = await fetch_one(
        session,
        """
        SELECT c.*, p.title AS project_title
        FROM chapters c
        JOIN projects p ON p.id = c.project_id
        WHERE c.project_id = :pid AND c.id = :cid
        """,
        pid=project_id,
        cid=chapter_id,
    )
    if not chapter:
        raise NotFound("chapter not found", details={"chapter_id": chapter_id})

    chapter_dict = dict(chapter)
    ch_no = int(chapter_dict.get("chapter_no") or 1)

    # 尝试从 plan_versions 读取蓝图
    plan_row = await fetch_one(
        session,
        """
        SELECT plan_snapshot FROM plan_versions
        WHERE project_id = :pid AND is_current = TRUE
        ORDER BY version DESC LIMIT 1
        """,
        pid=project_id,
    )

    if plan_row and plan_row.get("plan_snapshot"):
        snapshot = plan_row["plan_snapshot"]
        if isinstance(snapshot, str):
            import json

            try:
                snapshot = json.loads(snapshot)
            except Exception:
                snapshot = {}
        chapters = snapshot.get("chapters", [])
        for ch in chapters:
            if ch.get("chapter_no") == ch_no:
                try:
                    # 尝试用 ChapterBlueprint 校验
                    # 若缺少 waypoints 则补充默认
                    wp_data = ch.get("waypoints") or []
                    if len(wp_data) < 2:
                        wp_data = [
                            {
                                "waypoint_id": f"wp_{ch_no}_1",
                                "order": 1,
                                "objective": ch.get("goal_text") or "破局与开场试探",
                            },
                            {
                                "waypoint_id": f"wp_{ch_no}_2",
                                "order": 2,
                                "objective": ch.get("conflict") or "核心交锋与阻碍升级",
                            },
                            {
                                "waypoint_id": f"wp_{ch_no}_3",
                                "order": 3,
                                "objective": ch.get("hook_text") or "化解当前危机并抛出悬念",
                            },
                        ]
                    hook_data = ch.get("exit_hook") or {
                        "hook_type": "cliffhanger",
                        "hook_target": ch.get("hook_text") or "章末悬念与下一章引力",
                    }
                    gravity_data = ch.get("gravity_pull") or {
                        "advance_thread_ids": ["t1"],
                    }

                    return chapter_dict, ChapterBlueprint(
                        chapter_no=ch_no,
                        working_title=ch.get("working_title")
                        or ch.get("title")
                        or f"第{ch_no}章",
                        chapter_goal=ch.get("chapter_goal")
                        or ch.get("goal_text")
                        or "推进本章核心目标",
                        entry_premise=ch.get("entry_premise")
                        or "承接上一幕状态，主角展开行动",
                        active_conflict_and_pressure=ch.get("active_conflict_and_pressure")
                        or ch.get("conflict")
                        or "外部压力持续逼近",
                        target_word_count=int(ch.get("target_word_count") or 2500),
                        estimated_turns=int(ch.get("estimated_turns") or 3),
                        involved_character_ids=ch.get("involved_character_ids") or [],
                        waypoints=[ChapterWaypoint(**w) for w in wp_data],
                        gravity_pull=GravityPull(**gravity_data),
                        director_freedom_space=ch.get("director_freedom_space")
                        or "主角应对的具体走位与临场策略抉择",
                        exit_hook=ExitHookSpec(**hook_data),
                    )
                except Exception as exc:
                    logger.warning("解析计划中的 ChapterBlueprint 失败: %s，使用标准蓝图", exc)

    # 兜底蓝图
    fallback_bp = ChapterBlueprint(
        chapter_no=ch_no,
        working_title=chapter_dict.get("title") or f"第{ch_no}章",
        chapter_goal="查明核心线索并化解眼前突发危机",
        entry_premise="危机刚过，主角在隐蔽处展开下一步行动",
        active_conflict_and_pressure="追捕与时间紧迫的双重压力",
        target_word_count=2500,
        estimated_turns=3,
        involved_character_ids=[],
        waypoints=[
            ChapterWaypoint(
                waypoint_id=f"wp_{ch_no}_1",
                order=1,
                objective="探查现场残存线索，识破潜藏埋伏",
            ),
            ChapterWaypoint(
                waypoint_id=f"wp_{ch_no}_2",
                order=2,
                objective="与关键阻碍正面遭遇，爆发激烈冲突周旋",
            ),
            ChapterWaypoint(
                waypoint_id=f"wp_{ch_no}_3",
                order=3,
                objective="利用底牌突围脱身，发现更大阴谋冰山一角",
            ),
        ],
        gravity_pull=GravityPull(advance_thread_ids=["t1"]),
        director_freedom_space="周旋战术选择，人物之间的临场对话与默契建立",
        exit_hook=ExitHookSpec(
            hook_type="cliffhanger",
            hook_target="暗处一双眼睛正在注视着两人的离去，警报骤响",
        ),
    )
    return chapter_dict, fallback_bp


async def _load_or_init_runtime_state(
    session: AsyncSession,
    project_id: str,
    user_id: str | None = None,
) -> tuple[RuntimeStateV2, dict[str, Any], dict[str, Any], dict[str, Any] | None]:
    """加载或初始化项目的 RuntimeStateV2。"""
    project = await fetch_one(
        session,
        """
        SELECT id, genesis, setup_state, narrative_architecture
        FROM projects WHERE id = :pid
        """,
        pid=project_id,
    )
    if not project:
        raise NotFound("project not found", details={"project_id": project_id})

    # 加载 Bible
    bible_row = await fetch_one(
        session,
        """
        SELECT document FROM story_bibles
        WHERE project_id = :pid
        ORDER BY version DESC LIMIT 1
        """,
        pid=project_id,
    )
    bible_doc = bible_row.get("document") if bible_row else {}

    # 加载 Contract
    contract_row = await fetch_one(
        session,
        """
        SELECT contract FROM world_bibles
        WHERE project_id = :pid
        """,
        pid=project_id,
    )
    contract_doc = contract_row.get("contract") if contract_row else {}

    genesis_doc = project.get("genesis") or {}
    arch_doc = project.get("narrative_architecture")

    rs = init_runtime_state_v2(
        story_id=project_id,
        genesis=genesis_doc,
        bible=bible_doc,
        contract=contract_doc,
    )
    return rs, bible_doc, contract_doc, arch_doc


async def get_or_create_execution_context(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    user_id: str | None = None,
) -> ChapterExecutionContextView:
    """获取或初始化章节推演上下文视界。"""
    cache_key = f"{project_id}:{chapter_id}"
    ctx = _EXECUTION_STATE_CACHE.get(cache_key)

    chapter_dict, blueprint = await _load_chapter_and_blueprint(
        session, project_id, chapter_id
    )

    if ctx is None:
        runtime_state, bible_doc, contract_doc, arch_doc = await _load_or_init_runtime_state(
            session, project_id, user_id=user_id
        )

        # 确保 runtime_state 中的 current_chapter_waypoints 与当前章节蓝图对齐
        from app.schemas.runtime_state import MustHappenCheckItem
        existing_wids = {
            getattr(w, "requirement_id", None)
            for w in runtime_state.narrative_tracker.current_chapter_waypoints
        }
        for wp in blueprint.waypoints:
            if wp.waypoint_id not in existing_wids:
                runtime_state.narrative_tracker.current_chapter_waypoints.append(
                    MustHappenCheckItem(
                        requirement_id=wp.waypoint_id,
                        description=wp.objective,
                        fulfilled=False,
                    )
                )

        ctx = {
            "project_id": project_id,
            "chapter_id": chapter_id,
            "chapter_no": blueprint.chapter_no,
            "working_title": blueprint.working_title,
            "blueprint": blueprint,
            "runtime_state": runtime_state,
            "contract": contract_doc,
            "bible": bible_doc,
            "architecture": arch_doc,
            "current_turn": 1,
            "estimated_turns": blueprint.estimated_turns,
            "target_word_count": blueprint.target_word_count,
            "current_chars": 0,
            "pending_waypoints": [w.model_dump(mode="json") for w in blueprint.waypoints],
            "completed_waypoints": [],
            "freedom_space": blueprint.director_freedom_space,
            "exit_hook": blueprint.exit_hook.model_dump(mode="json"),
            "current_options": [],
            "turn_history": [],
            "full_prose": "",
            "status": "in_progress",
            "review_result": None,
            "editor_result": None,
            "reconciliation_result": None,
            "chapter_snapshot": None,
            "is_committed": False,
        }
        _EXECUTION_STATE_CACHE[cache_key] = ctx

    # 若当前轮次尚未生成选项且处于进行中状态，自动生成 Director v3 选项
    if ctx["status"] == "in_progress" and not ctx["current_options"]:
        options = await generate_director_turn_options(
            session=session,
            project_id=project_id,
            chapter_id=chapter_id,
            user_id=user_id,
        )
        ctx["current_options"] = [opt.model_dump(mode="json") for opt in options]

    # 计算动态 turn_budget
    remaining_turns = max(1, ctx["estimated_turns"] - ctx["current_turn"] + 1)
    turn_budget = max(
        500, (ctx["target_word_count"] - ctx["current_chars"]) // remaining_turns
    )

    return ChapterExecutionContextView(
        project_id=ctx["project_id"],
        chapter_id=ctx["chapter_id"],
        chapter_no=ctx["chapter_no"],
        working_title=ctx["working_title"],
        current_turn=ctx["current_turn"],
        estimated_turns=ctx["estimated_turns"],
        target_word_count=ctx["target_word_count"],
        current_chars=ctx["current_chars"],
        turn_budget=turn_budget,
        pending_waypoints=ctx["pending_waypoints"],
        completed_waypoints=ctx["completed_waypoints"],
        freedom_space=ctx["freedom_space"],
        exit_hook=ctx["exit_hook"],
        current_options=[
            DirectorOptionV3.model_validate(opt) for opt in ctx["current_options"]
        ],
        turn_history=[
            TurnExecutionRecord.model_validate(th) for th in ctx["turn_history"]
        ],
        full_prose=ctx["full_prose"],
        status=ctx["status"],
        review_result=ctx["review_result"],
        editor_result=ctx["editor_result"],
        reconciliation_result=ctx.get("reconciliation_result"),
        chapter_snapshot=ctx.get("chapter_snapshot"),
        is_committed=ctx.get("is_committed", False),
    )


async def generate_director_turn_options(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    user_id: str | None = None,
    force_regenerate: bool = False,
) -> list[DirectorOptionV3]:
    """为当前回合调用 Director v3.0 生成 3 个差异化推进方案。"""
    cache_key = f"{project_id}:{chapter_id}"

    # 若已有正在执行的生成任务，直接复用等待，严禁并发打两次 LLM
    if not force_regenerate and cache_key in _IN_FLIGHT_OPTION_GENERATIONS:
        fut = _IN_FLIGHT_OPTION_GENERATIONS[cache_key]
        if not fut.done():
            logger.info("发现针对章节 %s 的在途选项生成任务，等待并复用其结果...", chapter_id)
            await fut
            ctx = _EXECUTION_STATE_CACHE.get(cache_key)
            if ctx and ctx.get("current_options"):
                return [DirectorOptionV3.model_validate(o) for o in ctx["current_options"]]

    ctx = _EXECUTION_STATE_CACHE.get(cache_key)
    if not ctx:
        await get_or_create_execution_context(session, project_id, chapter_id, user_id=user_id)
        ctx = _EXECUTION_STATE_CACHE[cache_key]

    if ctx["current_options"] and not force_regenerate:
        return [DirectorOptionV3.model_validate(o) for o in ctx["current_options"]]

    loop = asyncio.get_running_loop()
    fut = loop.create_future()
    _IN_FLIGHT_OPTION_GENERATIONS[cache_key] = fut

    try:
        blueprint: ChapterBlueprint = ctx["blueprint"]
        current_turn = ctx["current_turn"]
        estimated_turns = ctx["estimated_turns"]

        completed_ids = [
            w.get("waypoint_id")
            for w in ctx.get("completed_waypoints", [])
            if isinstance(w, dict) and w.get("waypoint_id")
        ]

        options_out = await generate_director_options_v3(
            session=session,
            chapter_no=ctx["chapter_no"],
            chapter_title=ctx["working_title"],
            current_turn=current_turn,
            estimated_turns=estimated_turns,
            chapter_blueprint=blueprint,
            runtime_state=ctx["runtime_state"],
            contract=ctx.get("contract") or {},
            architecture=ctx.get("architecture"),
            bible=ctx.get("bible"),
            rejected_option_titles=None,
            completed_waypoint_ids=completed_ids,
            project_id=project_id,
            user_id=user_id,
        )

        options = options_out.options
        ctx["current_options"] = [opt.model_dump(mode="json") for opt in options]
        if not fut.done():
            fut.set_result(True)
        return options
    except Exception as exc:
        if not fut.done():
            fut.set_exception(exc)
        raise
    finally:
        _IN_FLIGHT_OPTION_GENERATIONS.pop(cache_key, None)


async def preview_actor_turn(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    option_id: str,
    user_id: str | None = None,
) -> ActorPreviewResponse:
    """触发 Actor v2.0 对选定方案执行微试演。"""
    cache_key = f"{project_id}:{chapter_id}"
    ctx = _EXECUTION_STATE_CACHE.get(cache_key)
    if not ctx:
        await get_or_create_execution_context(session, project_id, chapter_id, user_id=user_id)
        ctx = _EXECUTION_STATE_CACHE[cache_key]

    target_opt = None
    for opt_data in ctx["current_options"]:
        if opt_data.get("option_id") == option_id:
            target_opt = DirectorOptionV3.model_validate(opt_data)
            break

    if not target_opt:
        raise NotFound("director option not found", details={"option_id": option_id})

    return await run_actor_preview_v2(
        session=session,
        selected_option=target_opt,
        runtime_state=ctx["runtime_state"],
        user_id=user_id,
    )


async def execute_turn_select_and_render(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    option_id: str | None = None,
    custom_option: DirectorOptionV3 | None = None,
    user_id: str | None = None,
) -> ChapterExecutionContextView:
    """确认选择推进方案并调用 Narrator v3.0 渲染完整场景，更新状态机。"""
    cache_key = f"{project_id}:{chapter_id}"
    ctx = _EXECUTION_STATE_CACHE.get(cache_key)
    if not ctx:
        await get_or_create_execution_context(session, project_id, chapter_id, user_id=user_id)
        ctx = _EXECUTION_STATE_CACHE[cache_key]

    selected_opt: DirectorOptionV3 | None = None
    if custom_option is not None:
        selected_opt = custom_option
    else:
        for opt_data in ctx["current_options"]:
            if opt_data.get("option_id") == option_id:
                selected_opt = DirectorOptionV3.model_validate(opt_data)
                break

    if not selected_opt:
        if ctx["current_options"]:
            selected_opt = DirectorOptionV3.model_validate(ctx["current_options"][0])
        else:
            raise NotFound("no valid director option available to execute")

    current_turn = ctx["current_turn"]
    estimated_turns = ctx["estimated_turns"]
    remaining_turns = max(1, estimated_turns - current_turn + 1)
    turn_budget = max(
        500, (ctx["target_word_count"] - ctx["current_chars"]) // remaining_turns
    )

    # 1. 状态引擎确定性执行 StateDelta
    updated_state = apply_state_deltas_v3(
        ctx["runtime_state"],
        selected_opt.state_deltas,
        scene_location=selected_opt.scene_location,
        bible=ctx.get("bible"),
    )
    # 同步路标达成状态进 narrative_tracker
    fulfilled_ids = set(selected_opt.state_deltas.fulfills_waypoint_ids)
    if isinstance(updated_state, RuntimeStateV2):
        for wp in updated_state.narrative_tracker.current_chapter_waypoints:
            if wp.requirement_id in fulfilled_ids or wp.description in fulfilled_ids:
                wp.fulfilled = True
    ctx["runtime_state"] = updated_state

    # 2. 调用 Narrator v3.0 渲染 600~1000 字完整场景
    prev_tail = ctx["full_prose"][-120:] if ctx["full_prose"] else ""
    render_res = await render_turn_scene_v3(
        session=session,
        chapter_no=ctx["chapter_no"],
        chapter_title=ctx.get("working_title") or "",
        contract=ctx.get("contract"),
        bible=ctx.get("bible"),
        current_turn=current_turn,
        estimated_turns=estimated_turns,
        selected_option=selected_opt,
        runtime_state=updated_state,
        turn_budget=turn_budget,
        last_turn_ending_text=prev_tail,
        user_id=user_id,
    )

    # 3. 记录正文与留痕
    prose_piece = render_res.prose.strip()
    if ctx["full_prose"]:
        ctx["full_prose"] += "\n\n" + prose_piece
    else:
        ctx["full_prose"] = prose_piece

    ctx["current_chars"] = len(ctx["full_prose"])

    if isinstance(updated_state, RuntimeStateV2):
        import re
        tail_sents = [s.strip() for s in re.split(r"[。！？\n]", prose_piece) if s.strip()]
        last_anchor = " ".join(tail_sents[-2:]) if len(tail_sents) >= 2 else (tail_sents[-1] if tail_sents else prose_piece[-80:])
        updated_state.editorial_context.last_beat_ending_state = last_anchor

    record = TurnExecutionRecord(
        turn_no=current_turn,
        selected_option=selected_opt,
        scene_text=prose_piece,
        word_count=render_res.word_count,
        state_deltas=selected_opt.state_deltas,
        timeline_summary=render_res.timeline_event_summary
        or selected_opt.state_deltas.timeline_event_summary,
    )
    ctx["turn_history"].append(record.model_dump(mode="json"))

    # 4. 更新已完成与待完成路标
    fulfilled_ids = set(selected_opt.state_deltas.fulfills_waypoint_ids)
    remaining_wps = []
    for w in ctx["pending_waypoints"]:
        wid = w.get("waypoint_id")
        wobj = w.get("objective")
        if (wid and wid in fulfilled_ids) or (wobj and wobj in fulfilled_ids) or (
            current_turn >= estimated_turns
            and w not in ctx["completed_waypoints"]
        ):
            ctx["completed_waypoints"].append(w)
        else:
            remaining_wps.append(w)
    ctx["pending_waypoints"] = remaining_wps

    # 5. 清空当前选项，推进轮次
    ctx["current_options"] = []
    if current_turn >= estimated_turns:
        ctx["status"] = "turns_completed"
    else:
        ctx["current_turn"] = current_turn + 1
        # 预先为下一轮生成选项
        next_options = await generate_director_turn_options(
            session=session,
            project_id=project_id,
            chapter_id=chapter_id,
            user_id=user_id,
        )
        ctx["current_options"] = [opt.model_dump(mode="json") for opt in next_options]

    return await get_or_create_execution_context(session, project_id, chapter_id, user_id=user_id)


async def finalize_chapter_quality_gate(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    user_id: str | None = None,
    max_edits: int = 1,
) -> ChapterExecutionContextView:
    """对已完成所有回合的章节执行 Reviewer v2.0 + ChapterEditor 质量闸门闭环。"""
    cache_key = f"{project_id}:{chapter_id}"
    ctx = _EXECUTION_STATE_CACHE.get(cache_key)
    if not ctx:
        await get_or_create_execution_context(session, project_id, chapter_id, user_id=user_id)
        ctx = _EXECUTION_STATE_CACHE[cache_key]

    full_text = ctx["full_prose"]
    blueprint: ChapterBlueprint = ctx["blueprint"]

    # 执行闭环质检与定向精修
    final_text, review_output, editor_result = await finalize_chapter_with_gate(
        session=session,
        chapter_text=full_text,
        contract=ctx.get("contract"),
        blueprint=blueprint,
        bible=ctx.get("bible"),
        runtime_state=ctx.get("runtime_state"),
        user_id=user_id,
        max_edits=max_edits,
    )

    ctx["full_prose"] = final_text
    ctx["current_chars"] = len(final_text)
    ctx["review_result"] = review_output
    ctx["editor_result"] = editor_result
    ctx["status"] = "finalized"

    # 落库到 chapter_versions 与 chapters
    try:
        ver_row = await fetch_one(
            session,
            """
            SELECT COALESCE(MAX(version), 0) + 1 AS next_ver
            FROM chapter_versions
            WHERE chapter_id = :cid
            """,
            cid=chapter_id,
        )
        next_ver = int(ver_row["next_ver"]) if ver_row else 1

        proj_row = await fetch_one(
            session,
            "SELECT state_version FROM projects WHERE id = :pid",
            pid=project_id,
        )
        current_state_ver = (
            int(proj_row["state_version"])
            if proj_row and proj_row.get("state_version") is not None
            else 0
        )

        await session.execute(
            text(
                """
                UPDATE chapter_versions SET is_current = FALSE
                WHERE chapter_id = :cid
                """
            ),
            {"cid": chapter_id},
        )

        await session.execute(
            text(
                """
                INSERT INTO chapter_versions
                    (chapter_id, project_id, version, content, word_count, state_version, is_current)
                VALUES
                    (:cid, :pid, :ver, :content, :cnt, :sv, TRUE)
                """
            ),
            {
                "cid": chapter_id,
                "pid": project_id,
                "ver": next_ver,
                "content": final_text,
                "cnt": len(final_text),
                "sv": current_state_ver,
            },
        )

        await session.execute(
            text(
                """
                UPDATE chapters
                SET status = 'ready_to_render', word_count = :cnt, updated_at = now()
                WHERE id = :cid
                """
            ),
            {"cid": chapter_id, "cnt": len(final_text)},
        )
        await session.commit()
    except Exception as exc:
        await session.rollback()
        logger.warning("落库 chapter_versions 异常: %s", exc)

    # 自动执行终稿状态对账与跨章结算 (ChapterStateCommitter)
    try:
        await reconcile_and_commit_chapter(session, project_id, chapter_id, user_id=user_id)
    except Exception as exc:
        await session.rollback()
        logger.warning("finalize 自动触发对账结算异常: %s", exc)

    return await get_or_create_execution_context(session, project_id, chapter_id, user_id=user_id)


async def _find_next_chapter_blueprint(
    session: AsyncSession,
    project_id: str,
    current_chapter_no: int,
) -> ChapterBlueprint | None:
    """寻找下一章的蓝图定义用于跨章 Rollover。"""
    plan_row = await fetch_one(
        session,
        """
        SELECT plan_snapshot FROM plan_versions
        WHERE project_id = :pid AND is_current = TRUE
        ORDER BY version DESC LIMIT 1
        """,
        pid=project_id,
    )
    if not plan_row or not plan_row.get("plan_snapshot"):
        return None
    snapshot = plan_row["plan_snapshot"]
    if isinstance(snapshot, str):
        import json

        try:
            snapshot = json.loads(snapshot)
        except Exception:
            return None
    chapters = snapshot.get("chapters", [])
    target_no = current_chapter_no + 1
    for ch in chapters:
        if ch.get("chapter_no") == target_no:
            try:
                return ChapterBlueprint.model_validate(ch)
            except Exception:
                pass
    return None


async def reconcile_and_commit_chapter(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    user_id: str | None = None,
) -> ChapterExecutionContextView:
    """整章终稿状态对账与跨章结算（Post-Chapter Commit & Rollover）。"""
    cache_key = f"{project_id}:{chapter_id}"
    ctx = _EXECUTION_STATE_CACHE.get(cache_key)
    if not ctx:
        await get_or_create_execution_context(session, project_id, chapter_id, user_id=user_id)
        ctx = _EXECUTION_STATE_CACHE[cache_key]

    blueprint: ChapterBlueprint = ctx["blueprint"]
    working_state: RuntimeStateV2 = ctx["runtime_state"]
    final_prose: str = ctx["full_prose"]
    working_deltas = [
        th.get("state_deltas")
        for th in ctx.get("turn_history", [])
        if th.get("state_deltas")
    ]

    # 实体 ID -> 名字映射
    char_map: dict[str, str] = {}
    for cid, cs in working_state.world_snapshot.character_states.items():
        char_map[cid] = cs.name

    # 1. 运行 LLM ChapterStateCommitter
    reconciliation = await run_chapter_state_committer(
        session=session,
        chapter_no=ctx["chapter_no"],
        chapter_title=ctx.get("working_title") or f"第{ctx['chapter_no']}章",
        chapter_blueprint=blueprint,
        working_state=working_state,
        working_deltas_summary=working_deltas,
        char_id_to_name_map=char_map,
        final_chapter_text=final_prose,
        user_id=user_id,
    )

    # 2. 寻找下一章蓝图
    next_bp = await _find_next_chapter_blueprint(session, project_id, ctx["chapter_no"])

    # 3. 确定性 Commit 与 Rollover
    committed_state, snapshot_record = commit_chapter_and_rollover(
        working_state=working_state,
        reconcile=reconciliation,
        next_chapter_blueprint=next_bp,
    )

    # 4. 落库 snapshot_record 到 state_snapshots
    try:
        import json

        await session.execute(
            text(
                """
                INSERT INTO state_snapshots
                    (project_id, chapter_id, state_version, branch_no, snapshot, kind)
                VALUES
                    (:pid, :cid, :ver, 1, CAST(:snap AS JSONB), 'chapter_finalize')
                ON CONFLICT (project_id, branch_no, state_version, kind)
                DO UPDATE SET snapshot = CAST(:snap AS JSONB)
                """
            ),
            {
                "pid": project_id,
                "cid": chapter_id,
                "ver": committed_state.state_version,
                "snap": json.dumps(snapshot_record, ensure_ascii=False),
            },
        )
        await session.commit()
    except Exception as exc:
        await session.rollback()
        logger.warning("落库 state_snapshots 异常: %s", exc)

    # 5. 更新上下文
    ctx["runtime_state"] = committed_state
    ctx["reconciliation_result"] = reconciliation
    ctx["chapter_snapshot"] = snapshot_record
    ctx["is_committed"] = True

    return await get_or_create_execution_context(session, project_id, chapter_id, user_id=user_id)


async def run_autopilot_chapter(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    user_id: str | None = None,
    max_edits: int = 1,
) -> AutopilotRunResponse:
    """自动巡航模式：自动选优推进完全部回合，并完成终审与精修交付。"""
    ctx_view = await get_or_create_execution_context(
        session, project_id, chapter_id, user_id=user_id
    )

    cache_key = f"{project_id}:{chapter_id}"
    turns_executed = 0

    while ctx_view.status == "in_progress":
        ctx = _EXECUTION_STATE_CACHE[cache_key]
        options = ctx_view.current_options
        if not options:
            opts = await generate_director_turn_options(
                session, project_id, chapter_id, user_id=user_id
            )
            options = opts

        # 选优：总分最高或第一项
        chosen = max(
            options,
            key=lambda o: (
                o.scores.waypoint_alignment
                + o.scores.character_arc_fit
                + o.scores.tone_and_hook_strength
                + o.scores.novelty
            ),
        )

        ctx_view = await execute_turn_select_and_render(
            session,
            project_id,
            chapter_id,
            option_id=chosen.option_id,
            user_id=user_id,
        )
        turns_executed += 1

    # 回合跑完后，触发质量闸门
    final_view = await finalize_chapter_quality_gate(
        session,
        project_id,
        chapter_id,
        user_id=user_id,
        max_edits=max_edits,
    )

    return AutopilotRunResponse(
        chapter_id=chapter_id,
        chapter_no=final_view.chapter_no,
        turns_executed=turns_executed,
        final_word_count=final_view.current_chars,
        final_prose=final_view.full_prose,
        review_result=final_view.review_result
        or (
            await run_reviewer_v2(
                session=session,
                full_text=final_view.full_prose,
                user_id=user_id,
            )
        ),
        editor_result=final_view.editor_result,
        turn_history=final_view.turn_history,
        reconciliation_result=final_view.reconciliation_result,
        chapter_snapshot=final_view.chapter_snapshot,
        is_committed=final_view.is_committed,
    )
