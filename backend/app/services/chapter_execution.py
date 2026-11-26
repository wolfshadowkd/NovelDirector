"""单章执行层引擎 (Chapter Execution Engine v3.0)。

串联 Director v3.0 (场景导演台) + Actor v2.0 (按需微试演) + Narrator v3.0 (场景渲染) + Reviewer v2.0 / ChapterEditor (质量闸门)。
支持 Co-Director 互动模式与 Autopilot 自动巡航模式。
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import BeatRepeated, ConflictGateFailed, IdempotencyMismatch, NotFound
from app.db.session import fetch_one
from app.schemas.arc_blueprint import (
    ChapterBlueprint,
    ChapterWaypoint,
    ExitHookSpec,
    GravityPull,
)
from app.schemas.execution_v3 import (
    ActorPreviewResponse,
    AutopilotRunResponse,
    ChapterExecutionContextView,
    DirectorOptionV3,
    TurnExecutionRecord,
)
from app.schemas.runtime_state import RuntimeStateV2
from app.schemas.pressure import ChapterPressure, PressureCanon, PressureExhausted
from app.services.actor_v2 import run_actor_preview_v2
from app.services.beat_ledger import Beat, BeatLedger
from app.services.cold_reader import run_cold_reader
from app.services.chapter_committer import (
    commit_chapter_and_rollover,
    run_chapter_state_committer,
)
from app.services.common import count_hanzi, count_words, word_count_label
from app.services.director_v3 import (
    apply_state_deltas_v3,
    generate_director_options_v3,
)
from app.services.narrator_v3 import render_turn_scene_v3
from app.services.reviewer_v2 import finalize_chapter_with_gate, run_reviewer_v3
from app.services.runtime_state import init_runtime_state_v2
from app.services.story_pressure import (
    advance_clock,
    load_or_create_canon,
    parse_chapter_pressure,
    record as record_pressure,
    regenerate_chapter_pressure as regenerate_one_chapter_pressure,
)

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


async def _restore_previous_chapter_state(
    session: AsyncSession,
    project_id: str,
    chapter_no: int | None,
) -> RuntimeStateV2 | None:
    """从上一章的定稿快照恢复运行时状态；恢复不了返回 None。

    ## 为什么需要

    原来每一章都无条件 `init_runtime_state_v2(genesis, bible, contract)`，
    等于把时间倒回开书那一刻：第 1 章打完 Boss 拿到的神器、受的伤、得罪的人，
    到第 2 章全部消失。作者看到的是一本「每章都重新开始」的书。

    快照里 `snapshot_state` 是**截至本章结束的全量 `RuntimeStateV2` 序列化**
    （`commit_chapter_and_rollover` 第 4 步写入，早于 rollover，所以拿到的是
    「第 N 章收尾那一刻」而不是「第 N+1 章起跑线」——正是我们要的起点）。

    ## 顺带修掉的唯一键撞车

    `state_snapshots` 的唯一键是 `(project_id, branch_no, state_version, kind)`。
    以前每章都从 `state_version=0` 起算，写完变 1，于是**每一章的定稿快照
    state_version 都是 1**，`ON CONFLICT DO UPDATE` 让第 2 章的快照直接覆盖
    第 1 章——历史只剩一条。恢复之后 state_version 跨章单调递增，撞车自然消失。

    ## 为什么不写 state_deltas

    回滚引擎和「最近几章摘要」读的是 `state_deltas`，而 V3 从不写它。补写需要
    完整的 delta 校验与幂等键链路（`app/services/state/service.py`），属于独立
    的一件事；这里先用快照把「状态连续性」修好，不顺手把账本做半套。
    """
    if chapter_no is None or int(chapter_no) <= 1:
        # 第 1 章没有「上一章」——从 Genesis 起跑是正确行为，不是降级。
        return None

    try:
        row = await fetch_one(
            session,
            """
            SELECT s.snapshot, c.chapter_no AS snap_chapter_no
              FROM state_snapshots s
              JOIN chapters c ON c.id = s.chapter_id
             WHERE s.project_id = :pid
               AND s.kind = 'chapter_finalize'
               AND c.chapter_no < :cur
               -- 同一个 kind 有两种载荷：V3 写 snapshot_state（可还原），
               -- render.py 的旧定稿路径写 working-state（不可还原）。
               -- 旧路径的 created_at 更晚、state_version 恒为 0，不过滤就会
               -- 每章都命中坏行、每章都退回 Genesis —— 修复等于没做。
               AND s.snapshot ? 'snapshot_state'
             ORDER BY c.chapter_no DESC, s.created_at DESC
             LIMIT 1
            """,
            pid=project_id,
            cur=int(chapter_no),
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("跨章状态：查询上一章快照失败，回退到 Genesis 初始化：%s", exc)
        return None

    if not row:
        logger.info(
            "跨章状态：第 %s 章找不到更早的定稿快照，从 Genesis 初始化", chapter_no
        )
        return None

    payload = (row.get("snapshot") or {}).get("snapshot_state")
    if not isinstance(payload, dict):
        # `kind='initial'` 的快照是另一套结构（没有 snapshot_state），
        # 以及历史遗留的坏数据都会走到这里。宁可重来，也不要拿半个状态起跑。
        logger.warning(
            "跨章状态：第 %s 章沿用的快照缺少 snapshot_state（来源章 %s），回退到 Genesis 初始化",
            chapter_no,
            row.get("snap_chapter_no"),
        )
        return None

    try:
        restored = RuntimeStateV2.model_validate(payload)
    except Exception as exc:  # noqa: BLE001
        # 快照结构版本落后于当前 schema 时会走到这里。回退 + 告警，
        # 绝不因为一份旧快照让作者打不开这一章。
        logger.warning(
            "跨章状态：快照结构与当前 schema 不兼容，回退到 Genesis 初始化：%s", exc
        )
        return None

    # 快照里的 chapter_no 是「上一章」，本章要改回自己；beat_no 归零重开。
    restored.chapter_no = int(chapter_no)
    restored.beat_no = 0

    # `current_chapter_waypoints` 是**本章**的必达清单，不是全书进度。
    # 不清掉的话，第 2 章会继承第 1 章那几条（真实库里是 fulfilled=False 的
    # `ch1_wp_*`），于是 Director 会把「上一章该做的事」当成这一章的任务再写一遍。
    # 这里只清空，真正的清单由 `get_or_create_execution_context` 按本章蓝图重新播种。
    inherited_waypoints = len(restored.narrative_tracker.current_chapter_waypoints)
    restored.narrative_tracker.current_chapter_waypoints = []

    logger.info(
        "跨章状态：第 %s 章继承第 %s 章收尾状态（state_version=%s，丢弃 %s 条上章路标）",
        chapter_no,
        row.get("snap_chapter_no"),
        restored.state_version,
        inherited_waypoints,
    )
    return restored


async def _load_previous_chapter_tail(
    session: AsyncSession,
    project_id: str,
    chapter_no: int | None,
) -> str:
    """上一章当前生效正文的尾部。

    只给「第 1 回合」用：那一回合 `full_prose` 还是空的，Narrator 看不到任何
    上文，于是章与章的接缝处经常突然跳场景、跳语气。冷读者也靠它判断
    「这一章接着什么」。

    取 400 字而不是 200：调用方各自截自己需要的长度（冷读者 200、Narrator 120），
    存一份长的比存两份短的更省事。
    """
    if chapter_no is None or int(chapter_no) <= 1:
        return ""
    try:
        row = await fetch_one(
            session,
            """
            SELECT cv.content
              FROM chapter_versions cv
              JOIN chapters c ON c.id = cv.chapter_id
             WHERE cv.project_id = :pid
               AND cv.is_current
               AND c.chapter_no < :cur
             ORDER BY c.chapter_no DESC
             LIMIT 1
            """,
            pid=project_id,
            cur=int(chapter_no),
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("跨章衔接：读取上一章正文失败：%s", exc)
        return ""
    return ((row or {}).get("content") or "").strip()[-400:]


async def _load_or_init_runtime_state(
    session: AsyncSession,
    project_id: str,
    user_id: str | None = None,
    *,
    chapter_no: int | None = None,
) -> tuple[RuntimeStateV2, dict[str, Any], dict[str, Any], dict[str, Any] | None]:
    """加载或初始化项目的 RuntimeStateV2。

    第 2 章起优先继承上一章的定稿快照；只有第 1 章、或上一章快照不可用时，
    才从 Genesis 重新初始化（见 `_restore_previous_chapter_state`）。
    """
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

    # 第 2 章起继承上一章收尾状态；拿不到就回退 Genesis（不是错误，是保底）。
    rs = await _restore_previous_chapter_state(session, project_id, chapter_no)
    if rs is None:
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
            session,
            project_id,
            user_id=user_id,
            # 章号是「继承上一章还是从 Genesis 起跑」的分水岭，必须传进去。
            chapter_no=blueprint.chapter_no,
        )

        # 定稿与否要在播种路标**之前**知道：已定稿章节重新打开时，本章路标应当
        # 直接是「已达成」，否则作者打开一个写完的章节会看到一串待完成项。
        is_chapter_finalized = chapter_dict.get("status") in ("finalized", "published")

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
                        fulfilled=is_chapter_finalized,
                    )
                )

        # 尝试拉取当前已有终稿或草稿正文
        existing_version = await fetch_one(
            session,
            "SELECT content FROM chapter_versions WHERE chapter_id = :cid AND is_current = TRUE",
            cid=chapter_id,
        )
        current_prose = (existing_version.get("content") or "") if existing_version else ""

        # 跨章接缝：上一章的结尾。以前 `_previous_chapter_tail` 只读不写，
        # ctx 里从来没有这个键，于是冷读者和 Narrator 的第 1 回合都是「凭空开写」。
        previous_tail = await _load_previous_chapter_tail(
            session, project_id, blueprint.chapter_no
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
            "previous_chapter_tail": previous_tail,
            "current_turn": blueprint.estimated_turns if is_chapter_finalized else 1,
            "estimated_turns": blueprint.estimated_turns,
            "target_word_count": blueprint.target_word_count,
            # 平台口径（含标点、去空白），和 target_word_count 同一把尺子，
            # 否则 turn_budget 会跟着正文里的换行数漂移。
            "current_chars": count_words(current_prose),
            "current_hanzi": count_hanzi(current_prose),
            "pending_waypoints": [] if is_chapter_finalized else [w.model_dump(mode="json") for w in blueprint.waypoints],
            "completed_waypoints": [w.model_dump(mode="json") for w in blueprint.waypoints] if is_chapter_finalized else [],
            "freedom_space": blueprint.director_freedom_space,
            "exit_hook": blueprint.exit_hook.model_dump(mode="json"),
            "current_options": [],
            "turn_history": [],
            "full_prose": current_prose,
            "status": "finalized" if is_chapter_finalized else "in_progress",
            "review_result": None,
            "gate_detail": None,
            "editor_result": None,
            "reconciliation_result": None,
            "chapter_snapshot": None,
            "is_committed": is_chapter_finalized,
        }
        _EXECUTION_STATE_CACHE[cache_key] = ctx
        # L2 断点：进程重启后从这里恢复，而不是从 Turn 1 重来
        await _restore_checkpoint(session, ctx)

    # 节拍账本：从 turn_history 派生，不单独持久化——两处存必然漂移。
    # 断点恢复后 turn_history 已回填，这里重建出的账本与断点前一致。
    if "_beat_ledger" not in ctx:
        ctx["_beat_ledger"] = BeatLedger.from_turn_history(ctx.get("turn_history") or [])
    ctx.setdefault("state_version", 0)

    # 外部同步检查：如果数据库中章节状态已被更新为定稿，强制对齐上下文状态
    if chapter_dict.get("status") in ("finalized", "published"):
        ctx["status"] = "finalized"
        ctx["is_committed"] = True
        ctx["current_options"] = []
        if not ctx.get("full_prose"):
            existing_ver = await fetch_one(
                session,
                "SELECT content FROM chapter_versions WHERE chapter_id = :cid AND is_current = TRUE",
                cid=chapter_id,
            )
            if existing_ver and existing_ver.get("content"):
                ctx["full_prose"] = existing_ver["content"]
                ctx["current_chars"] = len(ctx["full_prose"])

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
        current_hanzi=ctx.get("current_hanzi", count_hanzi(ctx.get("full_prose"))),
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
        beats=[
            b.model_dump(mode="json") for b in _beat_ledger_for(ctx).beats
        ],
        state_version=int(ctx.get("state_version", 0)),
        full_prose=ctx["full_prose"],
        status=ctx["status"],
        review_result=ctx["review_result"],
        # 闸门快照：前端靠它展示缺项清单与「人工放行」入口
        gate_detail=ctx.get("gate_detail"),
        editor_result=ctx["editor_result"],
        reconciliation_result=ctx.get("reconciliation_result"),
        chapter_snapshot=ctx.get("chapter_snapshot"),
        is_committed=ctx.get("is_committed", False),
    )


def _beat_ledger_for(ctx: dict[str, Any]) -> BeatLedger:
    """取本章节拍账本（懒建，从 turn_history 派生）。"""
    ledger = ctx.get("_beat_ledger")
    if isinstance(ledger, BeatLedger):
        return ledger
    ledger = BeatLedger.from_turn_history(ctx.get("turn_history") or [])
    ctx["_beat_ledger"] = ledger
    return ledger


def _required_new_events(ctx: dict[str, Any], ledger: BeatLedger, *, limit: int = 2) -> list[str]:
    """本回合"必须新发生"的事：尚未达成的路标目标，且没在账本里演过。

    不过滤的话每回合都会把同一句路标重复贴一遍——提示词里天天喊"必须发生"，
    模型反而把它当成已完成的背景。
    """
    out: list[str] = []
    for wp in ctx.get("pending_waypoints") or []:
        objective = str(wp.get("objective") or "").strip()
        if not objective:
            continue
        if ledger.find_repeat(objective) is not None:
            continue
        out.append(objective)
        if len(out) >= limit:
            break
    return out


async def _pressure_canon_for(
    ctx: dict[str, Any],
    session: AsyncSession,
    project_id: str,
    user_id: str | None,
) -> PressureCanon | None:
    """取 L0 压力法则（每章只取一次，缓存在 ctx 里）。"""
    if "_pressure_canon" in ctx:
        return ctx["_pressure_canon"]
    canon: PressureCanon | None = None
    try:
        canon = await load_or_create_canon(
            session,
            project_id=project_id,
            kernel=ctx.get("kernel"),
            bible=ctx.get("bible"),
            contract=ctx.get("contract"),
            user_id=user_id,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("pressure_canon: 获取失败，本回合无压力法则：%s", exc)
    ctx["_pressure_canon"] = canon
    return canon


async def _chapter_pressure_for(
    ctx: dict[str, Any],
    session: AsyncSession,
    project_id: str,
    user_id: str | None,
) -> ChapterPressure | None:
    """取本章 L1 压力包，并把回合内的消耗账（`spent`）挂在 ctx 上。

    `spent` 必须活在同一章的生命周期里：它决定"这一拍还能打哪张牌"，
    丢了它就回到"空罐演两次"。
    """
    cached = ctx.get("_chapter_pressure")
    if isinstance(cached, ChapterPressure):
        return cached

    blueprint: ChapterBlueprint = ctx["blueprint"]
    raw = getattr(blueprint, "pressure", None)
    if not raw:
        ctx["_chapter_pressure"] = None
        return None
    canon = await _pressure_canon_for(ctx, session, project_id, user_id)
    if canon is None:
        ctx["_chapter_pressure"] = None
        return None
    try:
        cp = parse_chapter_pressure(
            raw,
            canon=canon,
            chapter_no=ctx["chapter_no"],
            previous=ctx.get("_chapter_pressure_state"),
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("pressure: 本章压力包解析失败，降级为无压力包：%s", exc)
        ctx["_chapter_pressure"] = None
        return None
    ctx["_chapter_pressure"] = cp
    return cp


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
            chapter_pressure=await _chapter_pressure_for(ctx, session, project_id, user_id),
            pressure_canon=await _pressure_canon_for(ctx, session, project_id, user_id),
            # 把已演过的拍也喂给 Director：让它一开始就别提重复方案，
            # 而不是等作者选完、Narrator 渲染前才 409 拦下。
            played_beats=_beat_ledger_for(ctx).as_prompt() if _beat_ledger_for(ctx).beats else "",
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
    expected_state_version: int | None = None,
) -> ChapterExecutionContextView:
    """确认选择推进方案并调用 Narrator v3.0 渲染完整场景，更新状态机。

    `expected_state_version` 是本章执行上下文的版本（每完成一回合 +1）。
    带上它，双击「确认」不会渲染两遍同一拍、白烧一次模型调用并产出重复正文；
    不带则退化为旧行为（向后兼容，老前端不受影响）。
    """
    cache_key = f"{project_id}:{chapter_id}"
    ctx = _EXECUTION_STATE_CACHE.get(cache_key)
    if not ctx:
        await get_or_create_execution_context(session, project_id, chapter_id, user_id=user_id)
        ctx = _EXECUTION_STATE_CACHE[cache_key]

    if expected_state_version is not None and int(expected_state_version) != int(
        ctx.get("state_version", 0)
    ):
        # 幂等/乐观锁：这一拍已经被处理过了。返回 409 + 当前视图，
        # 前端刷新即可，不需要重新渲染。
        current = await get_or_create_execution_context(
            session, project_id, chapter_id, user_id=user_id
        )
        raise IdempotencyMismatch(
            "执行上下文版本已变化，本次提交基于过期视图",
            details={
                "expected_state_version": int(expected_state_version),
                "current_state_version": int(ctx.get("state_version", 0)),
                "retryable": True,
                "current": current.model_dump(mode="json"),
            },
        )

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

    # 0'. 节拍防复读（P1-7）：这一拍字面上已经演过就当场拦下。
    #     只拦"字面完全一致"——模糊判重会误杀合理承接（T3「打开门」接 T2「走向门」）。
    #     硬拦在渲染之前：渲染一次 600~1000 字，比让作者换一个方案贵得多。
    ledger = _beat_ledger_for(ctx)
    draft_beat = Beat.from_option(
        turn_no=current_turn, option=selected_opt, deltas=selected_opt.state_deltas
    )
    repeated = ledger.find_repeat(draft_beat.action, exact_only=True) if draft_beat.action else None
    if repeated is not None:
        remaining_ids = [
            str(o.get("option_id"))
            for o in (ctx.get("current_options") or [])
            if str(o.get("option_id")) and str(o.get("option_id")) != str(
                selected_opt.option_id or ""
            )
        ]
        raise BeatRepeated(
            f"这一拍（{draft_beat.action}）在 T{repeated.turn_no} 已经演过，换一个方案",
            turn_no=current_turn,
            action=draft_beat.action,
            repeated_from_turn=repeated.turn_no,
            remaining_option_ids=remaining_ids,
        )

    # 0. 压力记账：本回合打了哪张牌、倒计时推进了多少
    #    这一步必须在 apply_state_deltas 之前，因为倒计时到期要写进本回合的
    #    timeline_event_summary——到期不兑现，倒计时就成了装饰。
    chapter_pressure = await _chapter_pressure_for(ctx, session, project_id, user_id)
    if chapter_pressure is not None:
        opp, paid = selected_opt.opposition, selected_opt.cost_paid
        if opp and paid and (opp.actor or opp.method or paid.cost):
            record_pressure(
                chapter_pressure,
                turn_no=current_turn,
                actor=opp.actor or chapter_pressure.active_antagonist_id,
                method=opp.method,
                cost=paid.cost,
            )
        canon = await _pressure_canon_for(ctx, session, project_id, user_id)
        if canon is not None and chapter_pressure.clock_state.remaining > 0:
            # 均摊：把剩余时间按剩余回合数分掉，最后一回合正好归零
            hours = max(0.5, round(chapter_pressure.clock_state.remaining / max(1, remaining_turns), 2))
            try:
                chapter_pressure, pressure_event = advance_clock(chapter_pressure, canon, hours)
            except PressureExhausted as exc:
                logger.warning("pressure: %s", exc)
                pressure_event = None
            if pressure_event:
                summary = selected_opt.state_deltas.timeline_event_summary or ""
                selected_opt.state_deltas.timeline_event_summary = (
                    f"{summary}；{pressure_event}" if summary else pressure_event
                )
        ctx["_chapter_pressure_state"] = chapter_pressure

    # 1. 状态引擎确定性执行 StateDelta
    updated_state = apply_state_deltas_v3(        ctx["runtime_state"],
        selected_opt.state_deltas,
        scene_location=selected_opt.scene_location,
        bible=ctx.get("bible"),
        chapter_no=int(ctx["chapter_no"]),
    )
    # 同步路标达成状态进 narrative_tracker
    fulfilled_ids = set(selected_opt.state_deltas.fulfills_waypoint_ids)
    if isinstance(updated_state, RuntimeStateV2):
        for wp in updated_state.narrative_tracker.current_chapter_waypoints:
            if wp.requirement_id in fulfilled_ids or wp.description in fulfilled_ids:
                wp.fulfilled = True
    ctx["runtime_state"] = updated_state

    # 2. 调用 Narrator v3.0 渲染 600~1000 字完整场景
    #    账本是"本章已经演过什么"的结构化清单；120 字尾文只说明"上一句怎么收的"，
    #    不说明"这一章发生过什么"，所以两者都要给（诊断里的第 4 号根因）。
    #
    #    第 1 回合的 full_prose 是空的——那时该给的"上文"是**上一章的结尾**，
    #    否则章与章的接缝处必然跳场景、跳语气。以前这里恒为 ""，因为
    #    `previous_chapter_tail` 从来没有被写过。
    prev_tail = (
        ctx["full_prose"][-120:]
        if ctx["full_prose"]
        else (ctx.get("previous_chapter_tail") or "")[-120:]
    )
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
        beat_ledger_text=ledger.as_prompt() if ledger.beats else "",
        required_new_events=_required_new_events(ctx, ledger),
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

    # 3'. 把这一拍记进账本：下一回合的 Narrator 靠它避免重演。
    #     result 用渲染后确认的 timeline_summary（渲染可能补全了压力事件）。
    draft_beat.result = record.timeline_summary or draft_beat.result
    ledger.add(draft_beat)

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

    # 执行上下文版本 +1：前端拿着旧版本号再提交一次，会被 409 挡住。
    ctx["state_version"] = int(ctx.get("state_version", 0)) + 1
    ctx["_last_completed_turn"] = current_turn

    # 断点①：**先**把「这一回合已经完成」落库，**再**去预生成下一轮选项。
    #
    # 顺序反过来的代价（旧实现）：正文已经写好、回合也推进了，但下一轮选项
    # 生成失败（模型超时 / JSON 坏 / 被终止）会直接抛出，而这个 `await` 在
    # `_persist_checkpoint` 之前——于是刚花掉一回合的正文和推进一起丢失，
    # 作者刷新后从上一回合重演，钱和时间双输。
    #
    # 断点是容错设施，它自己写失败只告警（见 `_persist_checkpoint`），
    # 所以这里多加一次落库的成本可以忽略：一条 UPSERT。
    await _persist_checkpoint(session, project_id, chapter_id, ctx)

    if ctx["status"] != "turns_completed":
        # 预先为下一轮生成选项。失败就让异常照常上抛——但此时正文已经在库里，
        # 作者重试时断点会把这一回合恢复成「已完成」，而不是重演一遍。
        next_options = await generate_director_turn_options(
            session=session,
            project_id=project_id,
            chapter_id=chapter_id,
            user_id=user_id,
        )
        ctx["current_options"] = [opt.model_dump(mode="json") for opt in next_options]
        # 断点②：选项也存下来。恢复时不必再花一次模型调用重新生成，
        # 而且选项和正文属于同一回合，分两次存会让断点出现「有正文没选项」的中间态。
        await _persist_checkpoint(session, project_id, chapter_id, ctx)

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
        pressure=blueprint.pressure,
    )

    ctx["full_prose"] = final_text
    ctx["current_chars"] = count_words(final_text)
    ctx["current_hanzi"] = count_hanzi(final_text)
    ctx["review_result"] = review_output
    ctx["editor_result"] = editor_result

    # 冷读者：不给蓝图、不给契约，只读正文。它没有"踩没踩到路标"的先入之见，
    # 所以它能看见 Reviewer 看不见的东西——"这章读完我不想点下一章"。
    cold = await run_cold_reader(
        session,
        chapter_text=final_text,
        previous_tail=_previous_chapter_tail(ctx),
        user_id=user_id,
    )
    ctx["cold_reader"] = cold

    if review_output.verdict != "PASS" or cold.verdict != "PASS":
        # 未过闸：草稿要留（3 个回合的工作不能静默消失），但绝不能冒充定稿。
        ctx["status"] = "needs_human"
        ctx["gate_detail"] = _gate_detail(review_output, cold)
        await _save_rejected_draft(session, project_id, chapter_id, final_text, review_output, ctx)
        failed = [c.model_dump() for c in review_output.checks if not c.passed]
        raise ConflictGateFailed(
            f"本章未通过质量闸门（清单 {len(failed)} 项未达标，病灶在 {review_output.route} 层；"
            f"冷读者判决 {cold.verdict}），草稿已保留，可重出该层或人工放行。",
            details={
                "verdict": review_output.verdict,
                "route": review_output.route,
                "failed_checks": failed,
                "must_add": review_output.rewrite_brief.get("must_add", []),
                "cold_reader": cold.model_dump(),
                "draft_saved": True,
                "override_endpoint": f"/api/projects/{project_id}/chapters/{chapter_id}/execution/override-gate",
            },
        )

    ctx["status"] = "finalized"
    ctx["gate_detail"] = _gate_detail(review_output, cold)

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


async def _persist_checkpoint(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    ctx: dict[str, Any],
) -> None:
    """把当前回合的执行状态写进 `chapter_execution_checkpoints`。

    只存**能重建上下文的最小集**：runtime_state 快照、正文、回合史、当前选项、
    压力包状态。蓝图/契约/Bible 从 plan_snapshot 与库表重建，不重复存——
    存两份必然漂移。

    写失败只告警：断点是容错设施，不该因为它自己出问题而让作者的操作失败。
    """
    try:
        payload = {
            "current_turn": ctx.get("current_turn", 1),
            # 断点存的是"这一回合已完成"，恢复时下一回合 = completed_turn + 1。
            # 以前直接拿 current_turn 再 +1，一重启就跳掉一回合（§18 复盘时发现）。
            "completed_turn": int(
                ctx.get("_last_completed_turn") or max(0, int(ctx.get("current_turn", 1)) - 1)
            ),
            "state_version": int(ctx.get("state_version", 0)),
            "full_prose": ctx.get("full_prose") or "",
            "turn_history": ctx.get("turn_history") or [],
            "current_options": ctx.get("current_options") or [],
            "status": ctx.get("status") or "in_progress",
            "completed_waypoints": ctx.get("completed_waypoints") or [],
            "pending_waypoints": ctx.get("pending_waypoints") or [],
            "chapter_pressure": (
                ctx["_chapter_pressure_state"].model_dump(mode="json")
                if isinstance(ctx.get("_chapter_pressure_state"), ChapterPressure)
                else None
            ),
            "runtime_state": (
                ctx["runtime_state"].model_dump(mode="json")
                if isinstance(ctx.get("runtime_state"), RuntimeStateV2)
                else ctx.get("runtime_state")
            ),
        }
        await session.execute(
            text(
                """
                INSERT INTO chapter_execution_checkpoints
                    (project_id, chapter_id, turn_no, state, updated_at)
                VALUES (:pid, :cid, :turn, CAST(:state AS jsonb), now())
                ON CONFLICT (chapter_id, turn_no)
                DO UPDATE SET state = EXCLUDED.state, updated_at = now()
                """
            ),
            {
                "pid": project_id,
                "cid": chapter_id,
                "turn": int(payload["current_turn"]),
                "state": json.dumps(payload, ensure_ascii=False, default=str),
            },
        )
        await session.commit()
    except Exception as exc:  # noqa: BLE001
        await session.rollback()
        logger.warning("checkpoint: 写断点失败（不影响本次执行）：%s", exc)


async def _restore_checkpoint(session: AsyncSession, ctx: dict[str, Any]) -> bool:
    """从 DB 恢复最近一个断点。命中返回 True。

    只在"这一章还没定稿"时恢复：定稿章节的正文以 `chapter_versions` 为准，
    断点是过程状态，不该盖过成品。
    """
    if ctx.get("status") == "finalized":
        return False
    try:
        row = await fetch_one(
            session,
            """
            SELECT turn_no, state FROM chapter_execution_checkpoints
            WHERE chapter_id = :cid
            ORDER BY turn_no DESC LIMIT 1
            """,
            cid=ctx["chapter_id"],
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("checkpoint: 读断点失败：%s", exc)
        return False
    if not row or not row.get("state"):
        return False

    state = row["state"]
    if isinstance(state, str):
        try:
            state = json.loads(state)
        except Exception:  # noqa: BLE001
            return False
    if not isinstance(state, dict):
        return False

    if state.get("full_prose"):
        ctx["full_prose"] = state["full_prose"]
        ctx["current_chars"] = count_words(ctx["full_prose"])
        ctx["current_hanzi"] = count_hanzi(ctx["full_prose"])
    if state.get("turn_history"):
        ctx["turn_history"] = state["turn_history"]
    if state.get("current_options"):
        ctx["current_options"] = state["current_options"]
    if state.get("completed_waypoints"):
        ctx["completed_waypoints"] = state["completed_waypoints"]
    if state.get("pending_waypoints"):
        ctx["pending_waypoints"] = state["pending_waypoints"]
    if state.get("status"):
        ctx["status"] = state["status"]
    if state.get("state_version") is not None:
        ctx["state_version"] = int(state["state_version"])
    # 回合号取断点 +1：断点存的是"这一回合已完成"，下一步是下一回合。
    # 老断点没有 completed_turn 字段，退回 current_turn（旧语义下它已是下一回合）。
    if state.get("completed_turn") is not None:
        ctx["current_turn"] = int(state["completed_turn"]) + 1
        ctx["_last_completed_turn"] = int(state["completed_turn"])
    else:
        ctx["current_turn"] = int(state.get("current_turn") or 1) + 1
    # 定稿在即（全部回合已跑完）时不该再往前推一回合，否则会渲染出多余的一拍
    if ctx["status"] in ("turns_completed", "needs_human", "reviewed"):
        ctx["current_turn"] = min(
            ctx["current_turn"], int(ctx.get("estimated_turns") or ctx["current_turn"])
        )

    if state.get("runtime_state"):
        try:
            ctx["runtime_state"] = RuntimeStateV2.model_validate(state["runtime_state"])
        except Exception:  # noqa: BLE001
            logger.warning("checkpoint: runtime_state 反序列化失败，保留初始状态")

    if state.get("chapter_pressure"):
        try:
            cp = ChapterPressure.model_validate(state["chapter_pressure"])
            ctx["_chapter_pressure_state"] = cp
            ctx["_chapter_pressure"] = cp
        except Exception:  # noqa: BLE001
            pass

    logger.info(
        "checkpoint: 已从 Turn %s 恢复（正文 %s 字）",
        state.get("current_turn"),
        ctx.get("current_hanzi"),
    )
    return True


async def _save_rejected_draft(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    text: str,
    review: Any,
    ctx: dict[str, Any],
) -> None:
    """未过闸的草稿落库：`is_current=false` + `gate_status='rejected'`。

    为什么必须存：作者刚点了三四个回合，正文明明存在内存里，重开会话就没了——
    这比不过审更糟。`is_current=false` 保证它不会被当成定稿读出去。
    """
    try:
        ver_row = await fetch_one(
            session,
            "SELECT COALESCE(MAX(version), 0) + 1 AS next_ver FROM chapter_versions WHERE chapter_id = :cid",
            cid=chapter_id,
        )
        next_ver = int(ver_row["next_ver"]) if ver_row else 1
        proj_row = await fetch_one(
            session, "SELECT state_version FROM projects WHERE id = :pid", pid=project_id
        )
        state_ver = int((proj_row or {}).get("state_version") or 0)
        await session.execute(
            text(
                """
                INSERT INTO chapter_versions
                    (chapter_id, project_id, version, content, word_count, state_version,
                     is_current, gate_status)
                VALUES (:cid, :pid, :ver, :content, :cnt, :sv, FALSE, 'rejected')
                """
            ),
            {
                "cid": chapter_id,
                "pid": project_id,
                "ver": next_ver,
                "content": text,
                "cnt": count_words(text),
                "sv": state_ver,
            },
        )
        await session.execute(
            text(
                "UPDATE chapters SET gate_detail = CAST(:detail AS jsonb), updated_at = now() WHERE id = :cid"
            ),
            {
                "cid": chapter_id,
                "detail": json.dumps(_gate_detail(review), ensure_ascii=False),
            },
        )
        await session.commit()
    except Exception as exc:  # noqa: BLE001
        await session.rollback()
        logger.warning("gate: 保存未过闸草稿失败：%s", exc)


def _gate_detail(review: Any, cold: Any = None) -> dict[str, Any]:
    """闸门结果的可读快照，写进 `chapters.gate_detail`。

    `failed_checks` 的每一项必须和 409 `GATE_FAILED` 的 `details` 同形
    （`CheckItem` 的字段），否则同一个字段会有两套结构：视图里读到一套、
    异常里读到另一套，前端只能二选一地渲染，选错就是
    「Objects are not valid as a React child」整页白屏。
    """
    detail = {
        "verdict": getattr(review, "verdict", ""),
        "route": getattr(review, "route", ""),
        "failed_checks": [
            {
                "check_id": getattr(c, "check_id", "?"),
                "question": getattr(c, "question", ""),
                "passed": getattr(c, "passed", True),
                "evidence": getattr(c, "evidence", ""),
                "fix": getattr(c, "fix", ""),
            }
            for c in getattr(review, "checks", [])
            if not getattr(c, "passed", True)
        ],
        "must_add": (getattr(review, "rewrite_brief", {}) or {}).get("must_add", []),
    }
    if cold is not None:
        detail["cold_reader"] = {
            "verdict": getattr(cold, "verdict", ""),
            "binge_intent": getattr(cold, "binge_intent", 0),
            "continue_after_300": getattr(cold, "continue_after_300", 0),
            "why": getattr(cold, "why", ""),
        }
    return detail


def _previous_chapter_tail(ctx: dict[str, Any]) -> str:
    """上一章最后 200 字。没有就返回空——冷读者不该被"补一段设定"喂饱。"""
    for key in ("previous_chapter_tail", "prev_chapter_tail"):
        value = ctx.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()[-200:]
    return ""


async def override_chapter_gate(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    *,
    reason: str,
    user_id: str | None = None,
) -> dict[str, Any]:
    """人工放行：作者确认"这一章就这样发"。

    没有这个入口，`needs_human` 就是死胡同——稿子卡在那儿，谁也没法往下走。
    放行要留痕：`gate_detail.override = {by, at, reason}`。
    """
    cache_key = f"{project_id}:{chapter_id}"
    ctx = _EXECUTION_STATE_CACHE.get(cache_key)
    if not ctx:
        await get_or_create_execution_context(session, project_id, chapter_id, user_id=user_id)
        ctx = _EXECUTION_STATE_CACHE[cache_key]

    detail = dict(ctx.get("gate_detail") or {})
    detail["override"] = {
        "by": user_id,
        "at": datetime.now(timezone.utc).isoformat(),
        "reason": reason,
    }
    ctx["gate_detail"] = detail
    ctx["status"] = "finalized"

    text_value = ctx.get("full_prose") or ""
    try:
        ver_row = await fetch_one(
            session,
            "SELECT COALESCE(MAX(version), 0) + 1 AS next_ver FROM chapter_versions WHERE chapter_id = :cid",
            cid=chapter_id,
        )
        next_ver = int(ver_row["next_ver"]) if ver_row else 1
        proj_row = await fetch_one(
            session, "SELECT state_version FROM projects WHERE id = :pid", pid=project_id
        )
        state_ver = int((proj_row or {}).get("state_version") or 0)
        await session.execute(
            text("UPDATE chapter_versions SET is_current = FALSE WHERE chapter_id = :cid"),
            {"cid": chapter_id},
        )
        await session.execute(
            text(
                """
                INSERT INTO chapter_versions
                    (chapter_id, project_id, version, content, word_count, state_version,
                     is_current, gate_status)
                VALUES (:cid, :pid, :ver, :content, :cnt, :sv, TRUE, 'overridden')
                """
            ),
            {
                "cid": chapter_id,
                "pid": project_id,
                "ver": next_ver,
                "content": text_value,
                "cnt": count_words(text_value),
                "sv": state_ver,
            },
        )
        await session.execute(
            text(
                "UPDATE chapters SET status = 'ready_to_render', gate_detail = CAST(:detail AS jsonb), "
                "word_count = :cnt, updated_at = now() WHERE id = :cid"
            ),
            {
                "cid": chapter_id,
                "cnt": count_words(text_value),
                "detail": json.dumps(detail, ensure_ascii=False),
            },
        )
        await session.commit()
    except Exception as exc:  # noqa: BLE001
        await session.rollback()
        logger.warning("gate: 人工放行落库失败：%s", exc)

    return {"chapter_id": chapter_id, "gate_status": "overridden", "gate_detail": detail}


async def regenerate_chapter_pressure(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    *,
    reason: str = "",
    keep_spent: bool = True,
    user_id: str | None = None,
) -> dict[str, Any]:
    """重出本章压力包（`PressureExhausted` 的轻量出口）。

    只重出这一章，不动同 arc 的其他章；沿用已消耗记录与倒计时剩余。
    """
    cache_key = f"{project_id}:{chapter_id}"
    ctx = _EXECUTION_STATE_CACHE.get(cache_key)
    if not ctx:
        await get_or_create_execution_context(session, project_id, chapter_id, user_id=user_id)
        ctx = _EXECUTION_STATE_CACHE[cache_key]

    canon = await _pressure_canon_for(ctx, session, project_id, user_id)
    if canon is None:
        raise NotFound("这本书还没有压力法则（PressureCanon），无法重出本章压力包")

    blueprint: ChapterBlueprint = ctx["blueprint"]
    previous = ctx.get("_chapter_pressure_state")
    if previous is None and blueprint.pressure:
        try:
            previous = parse_chapter_pressure(
                blueprint.pressure, canon=canon, chapter_no=ctx["chapter_no"]
            )
        except Exception:  # noqa: BLE001
            previous = None

    cp = await regenerate_one_chapter_pressure(
        session,
        canon=canon,
        chapter_no=ctx["chapter_no"],
        chapter_goal=getattr(blueprint, "chapter_goal", "") or "",
        chapter_conflict=getattr(blueprint, "active_conflict_and_pressure", "") or "",
        previous=previous,
        keep_spent=keep_spent,
        reason=reason,
        user_id=user_id,
    )

    blueprint.pressure = cp.model_dump(mode="json")
    ctx["_chapter_pressure"] = cp
    ctx["_chapter_pressure_state"] = cp
    # 换了压力包，之前那批选项就过期了——它们打的是旧牌
    ctx["current_options"] = []

    persisted = await _persist_chapter_pressure(session, project_id, ctx["chapter_no"], cp)
    return {
        "chapter_no": ctx["chapter_no"],
        "pressure": cp.model_dump(mode="json"),
        "persisted": persisted,
        "options_cleared": True,
    }


async def _persist_chapter_pressure(
    session: AsyncSession,
    project_id: str,
    chapter_no: int,
    cp: ChapterPressure,
) -> bool:
    """把压力包写回 plan_versions.plan_snapshot.chapters[i].pressure。

    写不进去只告警不抛：当前会话的 ctx 已经生效，落库失败不该让作者的操作失败。
    """
    import json as _json

    row = await fetch_one(
        session,
        """
        SELECT id, plan_snapshot FROM plan_versions
        WHERE project_id = :pid AND is_current = TRUE
        ORDER BY version DESC LIMIT 1
        """,
        pid=project_id,
    )
    if not row:
        return False
    snapshot = row.get("plan_snapshot")
    if isinstance(snapshot, str):
        try:
            snapshot = _json.loads(snapshot)
        except Exception:  # noqa: BLE001
            return False
    chapters = (snapshot or {}).get("chapters") or []
    index = next(
        (i for i, ch in enumerate(chapters) if isinstance(ch, dict) and ch.get("chapter_no") == chapter_no),
        None,
    )
    if index is None:
        return False
    try:
        await session.execute(
            text(
                "UPDATE plan_versions SET plan_snapshot = jsonb_set("
                "plan_snapshot, ARRAY['chapters', :idx, 'pressure'], "
                "CAST(:pressure AS jsonb), true) WHERE id = :vid"
            ),
            {
                "idx": str(index),
                "pressure": _json.dumps(cp.model_dump(mode="json"), ensure_ascii=False),
                "vid": str(row["id"]),
            },
        )
        await session.commit()
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("pressure: 回写 plan_snapshot 失败：%s", exc)
        await session.rollback()
        return False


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

    # 4.1 写入 canon_events，让「正典与依赖」看板可见本章里程碑正典事件
    try:
        from app.services.arch_v2 import canon as canon_v2

        await canon_v2.record_event(
            session,
            project_id,
            chapter_no=int(ctx["chapter_no"]),
            chapter_id=chapter_id,
            event_type="chapter_finalize",
            description=reconciliation.chapter_canon_summary or f"第{ctx['chapter_no']}章定稿对账完成",
            knowledge_changes=[
                {
                    "character_id": k.character_id,
                    "change_type": "gain",
                    "content_ref": k.knowledge_item,
                    "certainty": "confirmed",
                }
                for k in (reconciliation.emergent_knowledge_gains or [])
            ],
            story_time=reconciliation.chapter_ending_physical_anchor or None,
            status="committed",
        )
        await session.commit()
    except Exception as exc:
        await session.rollback()
        logger.warning("落库 canon_events 异常: %s", exc)

    # 4.2 章节状态定稿。
    #
    # V3 之前只写 state_snapshots + canon_events，从不改 chapters.status——
    # 于是「这一章已经定稿」这个事实只活在内存 ctx 里（`ctx["is_committed"]=True`），
    # 一重启就没了。后果是重新打开这一章时 status 还是 ready_to_render，
    # `get_or_create_execution_context` 判定「未定稿」，于是 current_turn 回到 1、
    # 待完成路标全部恢复——作者看到的是一个「还没写完」的章节。
    #
    # 而旧链路 render.py 是会写 finalized 的。两条链路写同一个字段、谁后写谁赢，
    # 这是双真相源里最难查的形态：单看任何一条链路都「逻辑自洽」。
    #
    # 不覆盖 published：已发布的章节不该被一次重新对账打回 finalized。
    try:
        await session.execute(
            text(
                """
                UPDATE chapters
                   SET status = 'finalized',
                       state_version_after = :ver,
                       word_count = :cnt,
                       updated_at = now()
                 WHERE project_id = :pid
                   AND id = :cid
                   AND status <> 'published'
                """
            ),
            {
                "pid": project_id,
                "cid": chapter_id,
                "ver": committed_state.state_version,
                "cnt": count_words(final_prose),
            },
        )
        await session.commit()
    except Exception as exc:
        await session.rollback()
        logger.warning("回写 chapters.status='finalized' 异常: %s", exc)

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

        # 选优：总分最高，且不与本章已演过的拍字面重复。
        # 巡航模式没有人来换方案，撞上重复会直接抛 409 卡死，所以在这里先筛掉。
        ledger = _beat_ledger_for(ctx)
        ranked = sorted(
            options,
            key=lambda o: (
                o.scores.waypoint_alignment
                + o.scores.character_arc_fit
                + o.scores.tone_and_hook_strength
                + o.scores.novelty
            ),
            reverse=True,
        )
        chosen = None
        for cand in ranked:
            probe = Beat.from_option(
                turn_no=ctx["current_turn"], option=cand, deltas=cand.state_deltas
            )
            if not probe.action or ledger.find_repeat(probe.action, exact_only=True) is None:
                chosen = cand
                break
        if chosen is None:
            chosen = ranked[0]
            logger.warning(
                "autopilot: 全部方案都与已演过的拍重复，仍取最高分方案继续，避免巡航卡死"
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
        final_hanzi_count=count_hanzi(final_view.full_prose),
        final_word_count_label=word_count_label(final_view.full_prose),
        final_prose=final_view.full_prose,
        review_result=final_view.review_result
        or (
            await run_reviewer_v3(
                session=session,
                chapter_text=final_view.full_prose,
                blueprint=final_view.chapter_snapshot,
                user_id=user_id,
            )
        ),
        editor_result=final_view.editor_result,
        turn_history=final_view.turn_history,
        reconciliation_result=final_view.reconciliation_result,
        chapter_snapshot=final_view.chapter_snapshot,
        is_committed=final_view.is_committed,
    )
