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

from app.core.config import settings
from app.core.errors import (
    BeatRepeated,
    Conflict,
    ConflictGateFailed,
    GateNotPassed,
    HardValidationFailed,
    IdempotencyMismatch,
    NotFound,
)
from app.core.model_config import model_config_manager
from app.db.session import fetch_one
from app.schemas.arc_blueprint import (
    ChapterBlueprint,
    ExitHookSpec,
    GravityPull,
    WordWindow,
)
from app.schemas.chapter_strategy import (
    ChapterAnchor,
    ChapterExitState,
    ChapterStrategy,
    ConvergenceState,
    anchor_states,
    beats_needed_for,
    clock_guard_ids,
    evaluate_exit,
    hook_ready,
)
from app.schemas.execution_v3 import (
    AutopilotRunResponse,
    ChapterExecutionContextView,
    ChapterRefineResult,
    ChapterReviewOutputV3,
    CheckItem,
    DirectorOptionV3,
    PressureClockView,
    PressureCostView,
    PressureEscalationView,
    PressurePackView,
    PressureSpentView,
    TurnExecutionRecord,
    TurnUpdateView,
)
from app.schemas.runtime_state import RuntimeStateV2
from app.schemas.pressure import ChapterPressure, PressureCanon, PressureExhausted
from app.services.beat_ledger import Beat, BeatLedger, clip_result
from app.services.rhythm import classify_track, derive_rhythm, is_pure_pressure, rhythm_block
from app.services.chapter_strategy import (
    build_strategy_block,
    clamp_scene_budget,
    convergence_for,
    derive_anchor_pool,
    derive_default_strategy,
    generate_chapter_strategies,
    settle_anchors,
    summarize_strategy,
)
from app.services.cold_reader import run_cold_reader
from app.services import chapter_draft, render as render_service, sandbox_store
from app.services.chapter_committer import (
    commit_chapter_and_rollover,
    run_chapter_state_committer,
)
from app.services.common import count_hanzi, count_words, word_count_label
from app.services.length import accept_band, beat_plan
from app.services.director_v3 import (
    apply_state_deltas_v3,
    generate_director_options_v3,
    resolve_turn_v3,
    settlement_deltas,
)
from app.services.narrator_v3 import (
    render_chapter_from_scenes,
    render_turn_scene_v3,
    summarize_turn_scene_v3,
)
from app.services.quality.edits import off_target_changes
from app.services.style_editor import propose_style_edit
from app.services.reviewer_v2 import (
    build_editor_context_summary,
    finalize_chapter_with_gate,
    run_chapter_editor,
    run_chapter_editor_edits,
    run_reviewer_v3,
)
from app.services.runtime_state import init_runtime_state_v2
from app.services.quality.baseline import BASELINE_VERSION
from app.services.style_context import (
    FINAL_REVIEWER_PROMPT_VERSION,
    NARRATOR_PROMPT_VERSION,
    STYLE_AUDITOR_PROMPT_VERSION,
    STYLE_EDITOR_PROMPT_VERSION,
)
from app.services.story_pressure import (
    activate_aftermath,
    advance_clock,
    load_or_create_canon,
    parse_chapter_pressure,
    record as record_pressure,
    regenerate_chapter_pressure as regenerate_one_chapter_pressure,
    resolve_antagonist,
)

logger = logging.getLogger("noveldirector.chapter_execution")

# 内存执行上下文缓存：chapter_id -> dict
_EXECUTION_STATE_CACHE: dict[str, dict[str, Any]] = {}

#: 「AI 一键精修」的在途标记。一次精修 = 编辑 + 复检两次模型调用（数分钟），
#: 双击或两个标签页同时点会同时改同一份正文，最后写回的那次覆盖前一次的复检结果。
_IN_FLIGHT_REFINES: set[str] = set()
#: 统一编辑器出建议稿的在途标记。与 refine 分开：那个会落库，这个不会，
#: 两者同时进行互不冲突（作者可以一边等建议、一边保存手改稿）。
_IN_FLIGHT_EDIT_PROPOSALS: set[str] = set()

# 并发任务互斥锁与结果复用缓存：cache_key -> Future
_IN_FLIGHT_OPTION_GENERATIONS: dict[str, asyncio.Future] = {}


async def _load_chapter_and_blueprint(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    user_id: str | None = None,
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

    snapshot: dict[str, Any] = {}
    if plan_row and plan_row.get("plan_snapshot"):
        raw_snapshot = plan_row["plan_snapshot"]
        if isinstance(raw_snapshot, str):
            import json

            try:
                raw_snapshot = json.loads(raw_snapshot)
            except Exception:
                raw_snapshot = {}
        if isinstance(raw_snapshot, dict):
            snapshot = raw_snapshot

    card = next(
        (ch for ch in (snapshot.get("chapters") or [])
         if isinstance(ch, dict) and ch.get("chapter_no") == ch_no),
        None,
    )
    if card is None:
        # 快照里没有这一章的局面卡：现场排一张并写回，**不要**退化成兜底蓝图。
        #
        # 兜底蓝图是一份写死的通用结构（"探查线索 → 遭遇周旋 → 底牌突围"）。
        # 局面卡不再在建书时预排，所以静默退化就等于让所有书的每一章都用同一副骨架，
        # 而作者完全看不出哪里错了。宁可多花一次模型调用。
        try:
            from app.services.next_chapter import blueprint_for_chapter

            card = await blueprint_for_chapter(
                session,
                project_id,
                chapter_id,
                chapter_no=ch_no,
                user_id=user_id,
            )
        except Exception as exc:  # noqa: BLE001
            # 不退回通用骨架：一份「探查线索 → 遭遇周旋 → 底牌突围」的兜底蓝图
            # 会让这一章看上去已经排好，实际用的是和别的书一样的骨架。
            if model_config_manager.get_config().provider != "fake":
                raise HardValidationFailed(
                    f"第 {ch_no} 章的局面卡没有排出来：{exc}，请重试"
                ) from exc
            logger.warning("blueprint: 第 %s 章补排局面卡失败，退回兜底蓝图：%s", ch_no, exc)
            card = None

    if card is not None:
        ch = card
        try:
            # 传闻：`commercial_guardrails` 在旧快照里不存在，模型也可能漏填；
            # 统一在这里补齐，下游只读 `blueprint.commercial_guardrails`。
            guardrails = dict(ch.get("commercial_guardrails") or {})
            legacy_window = ch.get("word_window")
            if legacy_window and not guardrails.get("word_window"):
                guardrails["word_window"] = legacy_window
            if not guardrails.get("hook_requirement"):
                guardrails["hook_requirement"] = str(
                    (ch.get("exit_hook") or {}).get("hook_target") or ""
                )
            gravity_data = ch.get("gravity_pull") or {}

            return chapter_dict, ChapterBlueprint(
                chapter_no=ch_no,
                working_title=ch.get("working_title") or ch.get("title") or f"第{ch_no}章",
                chapter_goal=ch.get("chapter_goal")
                or ch.get("goal_text")
                or "推进本章核心目标",
                entry_premise=ch.get("entry_premise") or "承接上一幕状态，主角展开行动",
                active_conflict_and_pressure=ch.get("active_conflict_and_pressure")
                or ch.get("conflict")
                or "外部压力持续逼近",
                target_word_count=int(ch.get("target_word_count") or 2500),
                estimated_turns=int(ch.get("estimated_turns") or 3),
                commercial_guardrails=guardrails,
                scene_affordances=ch.get("scene_affordances") or [],
                involved_character_ids=ch.get("involved_character_ids") or [],
                gravity_pull=gravity_data,
                director_freedom_space=ch.get("director_freedom_space")
                or "主角应对的具体走位与临场策略抉择",
                exit_hook=ch.get("exit_hook") or {},
                # L1 压力包必须原样带回来。生成蓝图时它是逐章产出的
                # （`_attach_chapter_pressure` 写进 `chapter.pressure`），
                # 这里漏传的后果不是"少显示一块"——`_chapter_pressure_for`
                # 直接返回 None，于是 `build_l2_block` 空转、Director 拿不到
                # 【本回合的牌】、结算拿不到对手与代价、`record_pressure`
                # 不记账：整套 L1 对抗层静默失效，而 plan_snapshot 里数据好好的。
                pressure=ch.get("pressure"),
            )
        except Exception as exc:
            # 解析失败说明快照里的局面卡坏了。拿一份标准蓝图顶上等于换掉作者
            # 已经确认过的局面，必须报错让他重排。
            if model_config_manager.get_config().provider != "fake":
                raise HardValidationFailed(
                    f"第 {ch_no} 章的局面卡解析失败：{exc}，请重排本章局面卡"
                ) from exc
            logger.warning("解析计划中的 ChapterBlueprint 失败: %s，使用标准蓝图", exc)

    # 走到这里只剩 fake provider：真实模型没给出局面卡就报错，不拿通用骨架顶上。
    if model_config_manager.get_config().provider != "fake":
        raise HardValidationFailed(
            f"第 {ch_no} 章没有可用的局面卡（plan_snapshot 缺这一章，补充也失败），请重排本章"
        )

    # fake provider 的确定性蓝图
    fallback_bp = ChapterBlueprint(
        chapter_no=ch_no,
        working_title=chapter_dict.get("title") or f"第{ch_no}章",
        chapter_goal="查明核心线索并化解眼前突发危机",
        entry_premise="危机刚过，主角在隐蔽处展开下一步行动",
        active_conflict_and_pressure="追捕与时间紧迫的双重压力",
        target_word_count=2500,
        estimated_turns=3,
        involved_character_ids=[],
        scene_affordances=[],
        gravity_pull=GravityPull(advance_thread_ids=["t1"]),
        director_freedom_space="周旋战术选择，人物之间的临场对话与默契建立",
        exit_hook=ExitHookSpec(hook_type="cliffhanger"),
    )
    return chapter_dict, fallback_bp


async def _has_finalized_chapter_before(
    session: AsyncSession, project_id: str, chapter_no: int
) -> bool:
    """本章之前是否已经有定稿/发布的章。用来区分「起跑章」与「快照丢了」。"""
    row = await fetch_one(
        session,
        """
        SELECT COUNT(*) AS n FROM chapters
         WHERE project_id = :pid
           AND chapter_no < :cur
           AND status IN ('finalized', 'published')
        """,
        pid=project_id,
        cur=chapter_no,
    )
    return int((row or {}).get("n") or 0) > 0


async def _restore_previous_chapter_state(
    session: AsyncSession,
    project_id: str,
    chapter_no: int | None,
) -> RuntimeStateV2 | None:
    """从当前分支最近一份可还原快照恢复运行时状态；起跑章返回 None。

    恢复不了**不再**退回 Genesis：前面已有定稿章却找不到/读不懂快照，说明数据
    出了问题，拿 Genesis 重来会把前几章的得失悄悄抹掉，交出去的是一条假起跑线。
    这种情况一律抛错，让作者看到「这一章的状态没接上」并重试/修复。

    ## 为什么需要

    原来每一章都无条件 `init_runtime_state_v2(genesis, bible, contract)`，
    等于把时间倒回开书那一刻：第 1 章打完 Boss 拿到的神器、受的伤、得罪的人，
    到第 2 章全部消失。作者看到的是一本「每章都重新开始」的书。

    快照里 `snapshot_state` 是**截至本章结束的全量 `RuntimeStateV2` 序列化**
    （`commit_chapter_and_rollover` 第 4 步写入，早于 rollover，所以拿到的是
    「第 N 章收尾那一刻」而不是「第 N+1 章起跑线」——正是我们要的起点）。

    ## T=0 也是快照

    `state_version=0 / kind='initial'` 现在与章节快照同构，也带
    `snapshot_state`。所以第 1 章不再重新读 Genesis 初始化，而是从 v0 快照
    起跑：Genesis 是 T=0 的来源文档，v0 才是运行时的权威状态。Bible / 契约
    在建书后即使再改，也不会悄悄改写这本书的起跑线。

    ## 唯一键与分支

    `state_snapshots` 的唯一键是 `(project_id, branch_no, state_version, kind)`。
    以前每章都从 `state_version=0` 起算，写完变 1，于是**每一章的定稿快照
    state_version 都是 1**，`ON CONFLICT DO UPDATE` 让第 2 章的快照直接覆盖
    第 1 章——历史只剩一条。恢复之后 state_version 跨章单调递增，撞车自然消失。

    读取必须按 `projects.current_branch` 过滤：回滚到新分支后，不能把主分支的
    上一章状态带过去。

    ## 为什么不写 state_deltas

    回滚引擎和「最近几章摘要」读的是 `state_deltas`，而 V3 从不写它。补写需要
    完整的 delta 校验与幂等键链路（`app/services/state/service.py`），属于独立
    的一件事；这里先用快照把「状态连续性」修好，不顺手把账本做半套。
    """
    if chapter_no is None:
        # 没有章号就没有「上一份」的判定依据，交给调用方从 Genesis 初始化。
        return None

    try:
        row = await fetch_one(
            session,
            """
            SELECT s.snapshot, s.kind, s.state_version,
                   c.chapter_no AS snap_chapter_no
              FROM projects p
              JOIN state_snapshots s
                ON s.project_id = p.id
               AND s.branch_no = COALESCE(p.current_branch, 1)
              LEFT JOIN chapters c ON c.id = s.chapter_id
             WHERE p.id = :pid
               -- 两种载荷：V3 / 统一后的 v0 写 snapshot_state（可还原），
               -- render.py 的旧定稿路径写 working-state（不可还原）。
               -- 旧路径的 created_at 更晚、state_version 恒为 0，不过滤就会
               -- 每章都命中坏行、每章都退回 Genesis —— 修复等于没做。
               AND s.snapshot ? 'snapshot_state'
               AND (
                    s.kind = 'initial'
                    OR (s.kind = 'chapter_finalize' AND c.chapter_no < :cur)
               )
             ORDER BY COALESCE(c.chapter_no, 0) DESC, s.created_at DESC
             LIMIT 1
            """,
            pid=project_id,
            cur=int(chapter_no),
        )
    except Exception as exc:  # noqa: BLE001
        raise HardValidationFailed(
            f"跨章状态：读取上一份状态快照失败：{exc}，请重试"
        ) from exc

    if not row:
        # 只有「这本书还没有定稿章」时，从 Genesis 起跑才是对的（第 1 章 / 新分支）。
        # 前面已经有定稿章却找不到可还原快照 = 数据缺失：从 Genesis 重来等于把
        # 前几章攒下的东西（物品、伤、得罪的人）悄悄抹掉，交出去的是一条假起跑线。
        if await _has_finalized_chapter_before(session, project_id, int(chapter_no)):
            raise HardValidationFailed(
                f"第 {chapter_no} 章找不到上一章的状态快照：前面已有定稿章节，"
                "从 Genesis 重新起跑会抹掉它们的结算结果。请重试，或先修复快照。"
            )
        logger.info("跨章状态：第 %s 章之前没有定稿章，从 Genesis 初始化", chapter_no)
        return None

    payload = (row.get("snapshot") or {}).get("snapshot_state")
    if not isinstance(payload, dict):
        raise HardValidationFailed(
            f"第 {chapter_no} 章沿用的状态快照缺少 snapshot_state"
            f"（来源章 {row.get('snap_chapter_no')}）：快照已损坏。"
            "不能拿 Genesis 顶替——那样前几章的结果会被抹掉。"
        )

    try:
        restored = RuntimeStateV2.model_validate(payload)
    except Exception as exc:  # noqa: BLE001
        raise HardValidationFailed(
            f"第 {chapter_no} 章的状态快照无法还原：{exc}。"
            "从 Genesis 重来会抹掉前几章的结果，所以这里不降级。"
        ) from exc

    # 快照里的 chapter_no 是「上一章 / T=0」，本章要改回自己；beat_no 归零重开。
    restored.chapter_no = int(chapter_no)
    restored.beat_no = 0

    # `current_chapter_waypoints` 是**本章**的岔口清单（可撞上也可错过），不是全书进度。
    # 不清掉的话，第 2 章会继承第 1 章那几条（真实库里是 fulfilled=False 的
    # `ch1_wp_*`），于是 Director 会把「上一章该做的事」当成这一章的任务再写一遍。
    # 这里只清空，真正的清单由 `get_or_create_execution_context` 按本章蓝图重新播种。
    inherited_waypoints = len(restored.narrative_tracker.current_chapter_waypoints)
    restored.narrative_tracker.current_chapter_waypoints = []

    source = (
        "T=0 快照"
        if str(row.get("kind")) == "initial"
        else f"第 {row.get('snap_chapter_no')} 章"
    )
    logger.info(
        "跨章状态：第 %s 章继承%s收尾状态（state_version=%s，丢弃 %s 条上章路标）",
        chapter_no,
        source,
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
        raise HardValidationFailed(
            f"跨章衔接：读取上一章正文失败：{exc}，请重试"
        ) from exc
    return ((row or {}).get("content") or "").strip()[-400:]


async def _load_or_init_runtime_state(
    session: AsyncSession,
    project_id: str,
    user_id: str | None = None,
    *,
    chapter_no: int | None = None,
) -> tuple[RuntimeStateV2, dict[str, Any], dict[str, Any], dict[str, Any] | None]:
    """加载或初始化项目的 RuntimeStateV2。

    优先从当前分支最近一份可还原快照恢复（含 T=0 的 v0 快照）；只有**起跑章**
    （之前没有定稿章）才从 Genesis 初始化。快照读不到/读不懂直接抛错，不用 Genesis
    顶替（见 `_restore_previous_chapter_state`）。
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

    # 加载 Bible：v3 实体表 -> 旧形状（`load_document` 自带老项目回退）
    from app.services import bible_store

    bible_doc = await bible_store.load_document(session, project_id) or {}

    # 加载 Contract 文档（`contract_documents`，与条款共用版本号）
    from app.services import contract_document as contract_document_service

    stored_contract = await contract_document_service.get_contract_document(
        session, project_id
    )
    contract_doc = (
        stored_contract.document.model_dump(mode="json")
        if hasattr(stored_contract.document, "model_dump")
        else (stored_contract.document if isinstance(stored_contract.document, dict) else {})
    ) or {}

    genesis_doc = project.get("genesis") or {}
    arch_doc = project.get("narrative_architecture")

    # 第 2 章起继承上一章收尾状态；第 1 章优先用 T=0 的 v0 快照。
    # 只有起跑章（前面没有定稿章）拿不到快照时才从 Genesis 初始化；其余情况
    # `_restore_previous_chapter_state` 会抛错，不会悄悄把状态退回 T=0。
    rs = await _restore_previous_chapter_state(session, project_id, chapter_no)
    if rs is None:
        rs = init_runtime_state_v2(
            story_id=project_id,
            genesis=genesis_doc,
            bible=bible_doc,
            contract=contract_doc,
            architecture=arch_doc,
        )
    return rs, bible_doc, contract_doc, arch_doc


async def _load_confirmed_kernel(session: AsyncSession, project_id: str) -> dict[str, Any]:
    """已确认的内核：文风护栏缺失时的兜底来源（`style_context` 从
    `story_identity.narrative_tone` 派最小护栏），压力法则也读它。"""
    from app.services import kernel as kernel_service

    try:
        kernel_view = await kernel_service.current_kernel(session, project_id)
        return kernel_view.get("confirmed") or kernel_view.get("kernel") or {}
    except Exception as exc:  # noqa: BLE001
        logger.warning("kernel: 读取已确认内核失败（护栏兜底将退回原始字段）：%s", exc)
        return {}


def _affordance_items(blueprint: ChapterBlueprint) -> list[dict[str, Any]]:
    """把局面要素摊成界面/断点用的清单。

    形状沿用旧的 `pending_waypoints`（`waypoint_id` + `objective`）：前端与恢复逻辑
    已经按这个形状读，改成新键只会让两边再对一次；语义变了——它们是**无序的岔口**，
    不是按顺序必须达成的路标。
    """
    items: list[dict[str, Any]] = []
    for aff in blueprint.scene_affordances:
        if not aff.affordance_id:
            continue
        items.append(
            {
                "waypoint_id": aff.affordance_id,
                "objective": aff.label,
                "kind": aff.kind,
                "detail": aff.detail,
                "trigger": aff.trigger,
            }
        )
    return items


def _resync_affordance_lists(ctx: dict[str, Any]) -> None:
    """按**当前蓝图**校正「还没碰的 / 已碰的」两张清单与锚点池。

    为什么不信断点里的副本：局面要素是蓝图的一部分，重排一次计划就整张换掉；
    断点却还留着上一张卡的元素 id。恢复旧断点等于把删掉的东西又摆回桌上。

    "碰过"认三个信号，按可靠性排序：
    1. 回合账本的 `fulfills_affordance_ids`（旧记录退回 `divergence.fulfillments`）；
    2. 运行态里本章要素的 `fulfilled` 标记（引擎每回合维护）；
    3. 断点里的 completed——但里面的 id 必须仍存在于当前蓝图，否则丢弃。

    **对得上的断点要尊重**：如果断点里的 id 全都能在当前蓝图里找到，说明这张卡
    没换过，那它就是"哪些碰过"的最准记录（包括"全都碰过、pending 为空"这种
    合法状态）。只有出现蓝图里已经没有的 id 时，才说明断点来自上一张卡。

    锚点池是 `(蓝图, 场景预算)` 的纯函数，所以只要池子里出现蓝图没有的锚点，
    就整池重派生——否则界面会拿旧卡的长标题标注新要素。
    """
    blueprint = ctx.get("blueprint")
    if blueprint is None:
        return
    items = _affordance_items(blueprint)
    known = {item["waypoint_id"] for item in items}
    saved_ids = {
        str(wp.get("waypoint_id") or "")
        for wp in (ctx.get("pending_waypoints") or []) + (ctx.get("completed_waypoints") or [])
        if isinstance(wp, dict)
    }

    if saved_ids and saved_ids <= known:
        pass  # 断点与当前蓝图一致：清单照用，只校正锚点池
    else:
        ctx["completed_waypoints"] = [
            wp
            for wp in (ctx.get("completed_waypoints") or [])
            if isinstance(wp, dict) and str(wp.get("waypoint_id") or "") in known
        ]
        fulfilled = _fulfilled_anchor_ids(ctx)
        runtime_state = ctx.get("runtime_state")
        tracker = getattr(runtime_state, "narrative_tracker", None)
        for item in getattr(tracker, "current_chapter_waypoints", None) or []:
            if getattr(item, "fulfilled", False):
                req_id = getattr(item, "requirement_id", None)
                if req_id:
                    fulfilled.add(str(req_id))
        ctx["pending_waypoints"] = [
            item for item in items if item["waypoint_id"] not in fulfilled
        ]
        ctx["completed_waypoints"] = [
            item for item in items if item["waypoint_id"] in fulfilled
        ]

    pool_ids = {
        str(a.get("anchor_id") or "")
        for a in (ctx.get("anchor_pool") or [])
        if isinstance(a, dict)
    }
    if pool_ids - known:
        budget = int(ctx.get("estimated_turns") or 1)
        strategy = ctx.get("chapter_strategy")
        if isinstance(strategy, dict):
            budget = int(strategy.get("scene_budget") or budget)
        ctx["anchor_pool"] = [
            a.model_dump(mode="json")
            for a in derive_anchor_pool(blueprint, scene_budget=budget)
        ]


def _sync_sandbox(ctx: dict[str, Any], stage: Any) -> None:
    """把刚读到的舞台同步进缓存。

    `stage is None` 只表示「这一刻没有读到舞台」（旧项目 / 暂时读不到），
    不能拿它擦掉缓存里已经确认过的舞台——否则一次读库抖动就会让导演台
    退回按章节目标推演。
    """
    if stage is not None:
        ctx["sandbox"] = stage


async def get_or_create_execution_context(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    user_id: str | None = None,
) -> ChapterExecutionContextView:
    """获取或初始化章节推演上下文视界。

    **纯读，不产生任何模型调用。** 打开导演台、切 tab 回来、刷新页面都走这里，
    所以它必须是毫秒级的：策略与场景一律由作者点按钮触发生成
    （`POST .../strategy/options`、`.../strategy/select`、`.../options`）。
    """
    cache_key = f"{project_id}:{chapter_id}"
    ctx = _EXECUTION_STATE_CACHE.get(cache_key)

    chapter_dict, blueprint = await _load_chapter_and_blueprint(
        session, project_id, chapter_id, user_id=user_id
    )
    # 章节所属的舞台。旧章节没有沙盒：`None` 时导演台退回按章节目标推演，
    # 而不是凭空给一份空的边界。
    try:
        stage = await sandbox_store.chapter_sandbox(session, chapter_id)
        # 章节还没有挂上舞台时，接当前分支正在进行的那个：舞台是项目级的，
        # 新开的章节本来就发生在同一个局里，不该因为还没绑定就退回旧逻辑。
        if stage is None:
            stage = await sandbox_store.current_sandbox(session, project_id)
    except Exception as exc:  # noqa: BLE001 - 老库还没有 sandboxes 表
        logger.warning("sandbox: 读取当前舞台失败，本章按章节目标推演：%s", exc)
        stage = None

    if ctx is None:
        runtime_state, bible_doc, contract_doc, arch_doc = await _load_or_init_runtime_state(
            session,
            project_id,
            user_id=user_id,
            # 章号是「继承上一章还是从 Genesis 起跑」的分水岭，必须传进去。
            chapter_no=blueprint.chapter_no,
        )

        # 定稿与否要在播种要素**之前**知道：已定稿章节重新打开时，本章的
        # 「可撞上的岔口」应当直接是「已落地」，否则作者打开写完的章节会看到一串待完成项。
        is_chapter_finalized = chapter_dict.get("status") in ("finalized", "published")

        # 蓝图不再有 waypoints，「必须发生」的清单就是这张局面卡上的要素（无序）。
        # 只登记进 `current_chapter_waypoints`（跨章结算仍读这一列），不再人为排序、
        # 不再有 `fulfills_waypoint_ids` 打分——锚点由 `derive_anchor_pool` 从要素派生。
        from app.schemas.runtime_state import MustHappenCheckItem
        existing_wids = {
            getattr(w, "requirement_id", None)
            for w in runtime_state.narrative_tracker.current_chapter_waypoints
        }
        for aff in blueprint.scene_affordances:
            aid = aff.affordance_id or ""
            if not aid or aid in existing_wids:
                continue
            runtime_state.narrative_tracker.current_chapter_waypoints.append(
                MustHappenCheckItem(
                    requirement_id=aid,
                    description=aff.label,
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
            "kernel": await _load_confirmed_kernel(session, project_id),
            "previous_chapter_tail": previous_tail,
            "current_turn": blueprint.estimated_turns if is_chapter_finalized else 1,
            "estimated_turns": blueprint.estimated_turns,
            "target_word_count": blueprint.target_word_count,
            # 平台口径（含标点、去空白），和 target_word_count 同一把尺子，
            # 否则 turn_budget 会跟着正文里的换行数漂移。
            "current_chars": count_words(current_prose),
            "current_hanzi": count_hanzi(current_prose),
            # 界面与提示词读的是「可撞上的岔口」：直接来自局面要素，无序。
            "pending_waypoints": [] if is_chapter_finalized else _affordance_items(blueprint),
            "completed_waypoints": _affordance_items(blueprint) if is_chapter_finalized else [],
            "freedom_space": blueprint.director_freedom_space,
            "exit_hook": blueprint.exit_hook.model_dump(mode="json"),
            "commercial_guardrails": blueprint.commercial_guardrails.model_dump(mode="json"),
            "current_options": [],
            "turn_history": [],
            "full_prose": current_prose,
            "status": "finalized" if is_chapter_finalized else "in_progress",
            "review_result": None,
            "gate_detail": None,
            "editor_result": None,
            "refine_result": None,
            "reconciliation_result": None,
            "chapter_snapshot": None,
            "is_committed": is_chapter_finalized,
            "sandbox": stage,
        }
        _EXECUTION_STATE_CACHE[cache_key] = ctx
        # L2 断点：进程重启后从这里恢复，而不是从 Turn 1 重来
        await _restore_checkpoint(session, ctx)
        # L3 草稿检查点：候选稿（选项 / 正文 / 账本）也要跨进程存活。
        # 只补空位，不会盖掉刚按定稿快照恢复出来的状态。
        await chapter_draft.load(ctx, session, chapter_id)
        _sync_sandbox(ctx, stage)

    # 节拍账本：从 turn_history 派生，不单独持久化——两处存必然漂移。
    # 断点恢复后 turn_history 已回填，这里重建出的账本与断点前一致。
    # 必须走 `_beat_ledger_for()` 而不是直接 `from_turn_history()`：前者还会把
    # 角色 ID 换成名字、用 `end_state` 修正"结果"，直接构造会绕过这两步，
    # 界面就会显示 `char_protagonist` 和 300 字的整段摘要。
    _beat_ledger_for(ctx)
    ctx.setdefault("state_version", 0)
    # 舞台可能在章节打开之后才被确认（作者在另一个 tab 里点了「确认舞台」）。
    # 缓存里的 `sandbox=None` 只代表「当时还没有」，不是结论——不刷新的话，
    # 导演台会一直说这本书没有舞台，直到进程重启。
    _sync_sandbox(ctx, stage)
    # 策略与锚点池是上下文的不变量：任何入口打开章节都先保证它们存在。
    ensure_chapter_strategy(ctx)

    # 字数目标：蓝图里的 `target_word_count` 是**规划时**写死的——旧版生成蓝图时
    # 根本没把作者填的字数传进去，于是它恒为默认值 2500。而渲染提示词、每回合预算、
    # 进度条读的都是这一个数。所以这里按「平台区间 + 本章档位 + 建书时填的字数」
    # 重新解析并覆盖，否则作者填 2800，正文仍按 2500 渲染，字数检查也按 2500 判。
    length_plan = await _length_plan_for(
        session,
        project_id,
        chapter_id,
        {"target_word_count": getattr(ctx.get("blueprint"), "target_word_count", 0)},
    )
    if length_plan:
        ctx["length_plan"] = length_plan
        target_words = int(length_plan["target_words"])
        current_bp = ctx.get("blueprint")
        if current_bp is not None and int(
            getattr(current_bp, "target_word_count", 0)
        ) != target_words:
            ctx["blueprint"] = current_bp.model_copy(
                update={"target_word_count": target_words}
            )
        ctx["target_word_count"] = target_words

    # 路标清单去重：老断点可能让同一路标同时出现在 completed 和 pending 里，
    # 界面就把它画两遍。每次打开都跑一遍（幂等、纯内存），既修显示也修
    # 「这一章还差什么」的计算。

    # 闸门报告的可恢复性：`review_result` 只活在内存里，进程重启就没了；但
    # `chapters.gate_detail` 是落库的。没有这一步，重启后再打开本章，报告区会
    # 退化成「立即触发终审质检」，连「一键精修」的入口都消失。
    #
    # 已定稿的章节不还原：它的 gate_detail 可能是"定稿前最后一次失败"的历史快照，
    # 还原出来会让界面在一本已封印的章节上显示「N 项未过」。
    if (
        ctx.get("review_result") is None
        and chapter_dict.get("status") not in ("finalized", "published")
    ):
        restored_review = _review_from_gate_detail(chapter_dict.get("gate_detail"))
        if restored_review is not None:
            ctx["review_result"] = restored_review
            if not ctx.get("gate_detail"):
                ctx["gate_detail"] = chapter_dict.get("gate_detail")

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

    # 打开章节（含切 tab 回来）**只读不生成**。
    #
    # 这里以前会自动打两次模型：先出 3 组章节策略，再出 3 个场景方案。后果是
    # 每次点进导演台、每次切走再切回来都触发一次 3~5 分钟的推演——作者只是想
    # "看一眼上一场写了什么"也要排队等一次整章构思，而且会和真正在跑的生成
    # 抢同一个缓存键，把在途任务挤掉。
    #
    # 现在这里只算"还差什么"（纯计算，零模型调用），生成一律由作者点按钮触发：
    # `POST .../strategy/options` 出策略，`POST .../strategy/select` 定策略后出
    # 第一批场景，`POST .../options` 刷新场景方案。

    # 计算动态 turn_budget
    remaining_turns = max(1, ctx["estimated_turns"] - ctx["current_turn"] + 1)
    turn_budget = max(
        500, (ctx["target_word_count"] - ctx["current_chars"]) // remaining_turns
    )

    # L1 压力包：作者要能看见这一章有哪些牌、打了几张、还剩多久。
    # 只在蓝图真的带 pressure 时才会走到 canon 读取；没压力包的项目连
    # `load_or_create_canon` 都不会碰，所以这里仍然是纯读路径。
    pressure_view = _pressure_pack_view(
        await _chapter_pressure_for(ctx, session, project_id, user_id),
        await _pressure_canon_for(ctx, session, project_id, user_id),
        _character_meta(ctx),
    )

    # 出视界前再对齐一次局面要素与锚点池。
    #
    # `_EXECUTION_STATE_CACHE` 是进程级的，一存就是很久；而蓝图会被重排
    # （「重新生成本章规划」只弹缓存，弹不动别的进程里的那份）。只要缓存里
    # 还留着上一张卡的要素，作者就会在页面上看到已经删掉的路标、以及拿旧卡
    # 长标题标注的新要素。这里是几次 dict 操作，纯计算，比"重启才生效"划算。
    _resync_affordance_lists(ctx)

    stage = ctx.get("sandbox")
    return ChapterExecutionContextView(
        project_id=ctx["project_id"],
        chapter_id=ctx["chapter_id"],
        chapter_no=ctx["chapter_no"],
        working_title=ctx["working_title"],
        current_turn=ctx["current_turn"],
        estimated_turns=ctx["estimated_turns"],
        target_word_count=ctx["target_word_count"],
        # 还没成稿时 `full_prose` 里装的是第二人称互动片段（参考稿），不算正文
        # 字数：已生成字数只在整章成稿后（prose_rendered=True）才报告。
        current_chars=int(ctx["current_chars"]) if ctx.get("prose_rendered", True) else 0,
        current_hanzi=(
            ctx.get("current_hanzi", count_hanzi(ctx.get("full_prose")))
            if ctx.get("prose_rendered", True)
            else 0
        ),
        turn_budget=turn_budget,
        pending_waypoints=ctx["pending_waypoints"],
        completed_waypoints=ctx["completed_waypoints"],
        freedom_space=ctx["freedom_space"],
        exit_hook=ctx["exit_hook"],
        commercial_guardrails=ctx.get("commercial_guardrails")
        or (ctx["blueprint"].commercial_guardrails.model_dump(mode="json")),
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
        # 摘要先行：`prose_rendered=False` 表示 `full_prose` 里现在装的是摘要，
        # 正文要等整章成稿。前端据此显示「N 个场景已规划，正文待渲染」。
        scene_summaries=ctx.get("scene_summaries") or [],
        prose_rendered=bool(ctx.get("prose_rendered", True)),
        # P2/P3：本章策略、锚点池与收敛状态。
        # `convergence` 是前端显示"还剩几场 / 这一场必须做什么"的唯一依据，
        # 也是后端判定三个选项合不合格的依据——两边同一份计算，不会各说各话。
        chapter_strategy=ctx.get("chapter_strategy"),
        strategy_options=ctx.get("strategy_options") or [],
        strategy_source=str(ctx.get("strategy_source") or "derived"),
        strategy_pending_selection=_strategy_pending(ctx),
        option_generation_error=str(ctx.get("option_generation_error") or ""),
        pressure=pressure_view,
        anchor_pool=ctx.get("anchor_pool") or [],
        anchor_states=_anchor_states_for_ctx(ctx),
        anchor_closure=(ctx.get("anchor_settlement") or {}).get("closure"),
        convergence=_convergence_view(ctx),
        # v4.0：收尾判定。视界里直接给"现在能不能收章 + 还差什么"，
        # 前端不必自己拿字数/回合数重算一套规则（两套必然漂移）。
        exit_state=_exit_view(ctx),
        chapter_exit=ctx.get("chapter_exit"),
        # v4.0：本章上场实体里，演出卡（外貌 / 声线 / 感官）还不齐的清单。
        # 只报告不阻断：缺了也能写，但正文里的写手会自己现编，下一章就对不上。
        performance_gaps=_performance_gaps_view(ctx),
        status=ctx["status"],
        review_result=ctx["review_result"],
        # 闸门快照：前端靠它展示缺项清单与「人工放行」入口
        gate_detail=ctx.get("gate_detail"),
        writing_context_version=ctx.get("writing_context_version"),
        editor_result=ctx["editor_result"],
        # 作者手动「一键精修」的结果；闸门自动闭环不写它，所以用 .get 兼容旧 ctx。
        refine_result=ctx.get("refine_result"),
        # 统一编辑器的 AI 精修建议；不落库，只在这次请求里返回。
        edit_proposal=ctx.get("edit_proposal"),        reconciliation_result=ctx.get("reconciliation_result"),
        chapter_snapshot=ctx.get("chapter_snapshot"),
        is_committed=ctx.get("is_committed", False),
        sandbox=stage.model_dump(mode="json") if hasattr(stage, "model_dump") else stage,
        # 角色 id → 名字。结算回执 / 物资变化 / 认知获取都只带主键，前端没有 Bible，
        # 拼不出映射；由后端给一张表，认不出的 id 前端原样显示（不编名字）。
        character_names=_character_names(ctx),
    )


async def _execution_view(
    session: AsyncSession, project_id: str, chapter_id: str
) -> ChapterExecutionContextView:
    """纯读地重建一次视图：`is_committed` 与全文长度必须现算。

    精修建议不落库，视图里的 `edit_proposal` 也得是**当时的**——直接拿
    `contexts` 里缓存的视图会让建议稿跨请求串台，作者看到的是上一章/上一轮的稿子。
    """
    view = await get_or_create_execution_context(session, project_id, chapter_id)
    ctx = _EXECUTION_STATE_CACHE.get(f"{project_id}:{chapter_id}") or {}
    return view.model_copy(
        update={
            "edit_proposal": ctx.get("edit_proposal"),
            "is_committed": ctx.get("is_committed", view.is_committed),
        }
    )


def _character_meta(ctx: dict[str, Any]) -> dict[str, dict[str, str]]:
    """角色 ID → `{name, goal}`。界面与提示词都不该显示内部主键。

    `char_protagonist` 对作者没有意义，对模型更糟：它会把 ID 当成专有名词抄进
    正文。Bible 里本来就有名字，没理由让界面显示内部主键。

    `goal`（`baseline_goal`）是给压力包用的：本章主对手有时直接写成角色实体
    （`char_mengliu`）而不是 L0 名册里的 `ant_0x`，这时「它要什么」只能从角色
    基线目标里取，否则界面上只剩一个 id。
    """
    bible = ctx.get("bible")
    chars = getattr(bible, "characters", None)
    if chars is None and isinstance(bible, dict):
        chars = bible.get("characters") or []
    meta: dict[str, dict[str, str]] = {}
    for item in chars or []:
        if isinstance(item, dict):
            cid = item.get("character_id")
            name = item.get("name")
            goal = item.get("baseline_goal")
        else:
            cid = getattr(item, "character_id", None)
            name = getattr(item, "name", None)
            goal = getattr(item, "baseline_goal", None)
        if cid:
            meta[str(cid)] = {"name": str(name or ""), "goal": str(goal or "")}
    return meta


def _character_names(ctx: dict[str, Any]) -> dict[str, str]:
    """角色 ID → 名字（只保留有名字的条目）。"""
    return {cid: meta["name"] for cid, meta in _character_meta(ctx).items() if meta["name"]}


def _resolve_beat_actors(ctx: dict[str, Any], beats: list[Beat]) -> None:
    """就地把 `actor` 从角色 ID 换成名字（认不出的保持原样，不猜）。"""
    names = _character_names(ctx)
    if not names:
        return
    for beat in beats:
        beat.actor = names.get(beat.actor, beat.actor)


def _apply_scene_end_states(ctx: dict[str, Any], beats: list[Beat]) -> None:
    """用 `scene_summaries[].end_state` 修正账本的"结果"。

    老回合的 `turn_history` 里没有 `beat_result`，只能拿整段场景摘要去截，
    截出来的是"开头 120 字"而不是"结果"。摘要先行模式下同一回合的
    `scene_summaries` 里有 `end_state`（这一场结束时人和物停在哪），
    它才是结果——有就用它，不必回填历史数据。
    """
    ends: dict[int, str] = {}
    for item in ctx.get("scene_summaries") or []:
        if not isinstance(item, dict):
            continue
        turn = int(item.get("turn_no") or 0)
        end = str(item.get("end_state") or "").strip()
        if turn and end:
            ends[turn] = end
    if not ends:
        return
    for beat in beats:
        end = ends.get(beat.turn_no)
        if end:
            beat.result = clip_result(end)


def _beat_ledger_for(ctx: dict[str, Any]) -> BeatLedger:
    """取本章节拍账本（懒建，从 turn_history 派生）。"""
    ledger = ctx.get("_beat_ledger")
    if isinstance(ledger, BeatLedger):
        return ledger
    ledger = BeatLedger.from_turn_history(ctx.get("turn_history") or [])
    # 账本同时喂提示词和界面：ID 在两边都是噪音
    _resolve_beat_actors(ctx, ledger.beats)
    _apply_scene_end_states(ctx, ledger.beats)
    ctx["_beat_ledger"] = ledger
    return ledger


def _rhythm_events(ctx: dict[str, Any]) -> list[dict[str, Any]]:
    """把本章已提交的回合压成节奏器要的事件序列。

    为什么从 `turn_history` 派生而不是读 `beat_performances`：那一列是跨重启的
    审计记录，但 `chapter_execution` 的上下文里本来就已经有按顺序的回合历史，
    再多查一次库只会让同一回合在两个来源之间对不上。
    """
    events: list[dict[str, Any]] = []
    for record in ctx.get("turn_history") or []:
        if not isinstance(record, dict):
            continue
        option = record.get("option") or {}
        summary = " ".join(
            str(part or "")
            for part in (
                option.get("title") if isinstance(option, dict) else "",
                record.get("summary"),
                record.get("cost"),
            )
        ).strip()
        if not summary:
            continue
        events.append(
            {
                "summary": summary,
                "track": classify_track(summary),
                "pure_pressure": is_pure_pressure(option) if option else False,
                "seeded_sidechar": bool(record.get("seeded_sidechar")),
            }
        )
    return events


def _strategy_block_for(ctx: dict[str, Any]) -> str:
    """策略段：这一章要论证什么、还差什么才能收。

    选前（构思三条路）与选后（推演这一条路）用的是同一段——两边口径不一致的话，
    作者选中的路和结算时被要求论证的东西会对不上。
    """
    current_turn = int(ctx.get("current_turn") or 1)
    estimated_turns = int(ctx.get("estimated_turns") or 1)
    return build_strategy_block(
        ensure_chapter_strategy(ctx),
        _convergence_for_ctx(ctx),
        _anchors_of(ctx),
        fulfilled_ids=_fulfilled_anchor_ids(ctx),
        # v4.0：把"这一章还差什么才能收"直接写进提示词，
        # 而不是只写"第几场 / 共几场"——后者会被理解成"到了场数就收"。
        exit_state=_exit_state_for_ctx(ctx),
        at_last_scene=current_turn >= estimated_turns,
        # 只有作者亲手选过策略，才按那张功能位表约束这一场；
        # 策略层关闭时（默认）S0 是代码派生的，没有"第 N 场该做什么"这回事。
        honor_slot_plan=ctx.get("strategy_source") == "user",
    )


def _rhythm_block_for(ctx: dict[str, Any]) -> str:
    """节奏温控块：本章已提交的回合序列；空序列时退回上一批方案作参考。"""
    events = _rhythm_events(ctx)
    return rhythm_block(
        derive_rhythm(
            events,
            turns=None if events else ctx.get("current_options"),
        )
    )


def _required_new_events(ctx: dict[str, Any], ledger: BeatLedger, *, limit: int = 2) -> list[str]:
    """本回合"还没碰到过"的局面要素（无序，不是必须达成）。

    旧实现贴的是路标目标句——注意，是**本回合必须发生的事**。现在没有路标了：
    要素只是"桌上有什么可以碰"，所以这里只把还没碰过的要素列出来当**机会**，
    不再要求模型逐条兑现，也不再因为没兑现而判失败。

    不过滤的话每回合都会把同一句要素重复贴一遍。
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


# ---------------------------------------------------------------------------
# P2 / P3: 章节策略、锚点池与收敛判定
# ---------------------------------------------------------------------------


def _landed_ids(resolution: Any) -> set[str]:
    """这一拍踩中了哪几个局面要素。

    唯一来源是结算的 `draft_deltas.fulfills_affordance_ids`——选前只有意图，
    说不出踩中了什么。旧快照里可能还是 `divergence.fulfillments` /
    `fulfills_waypoint_ids`，一并读掉，一律取空安全。
    """
    if resolution is None:
        return set()
    draft = getattr(resolution, "draft_deltas", None)
    if draft is None and isinstance(resolution, dict):
        draft = resolution.get("draft_deltas") or {}
    primary = getattr(draft, "fulfills_affordance_ids", None)
    if primary is None and isinstance(draft, dict):
        primary = draft.get("fulfills_affordance_ids")
    legacy: list[Any] = []
    for holder in (draft, resolution):
        if holder is None:
            continue
        for key in ("fulfills_waypoint_ids",):
            value = (
                holder.get(key) if isinstance(holder, dict) else getattr(holder, key, None)
            )
            if value:
                legacy.extend(value)
    divergence = getattr(resolution, "divergence", None) or (
        resolution.get("divergence") if isinstance(resolution, dict) else None
    )
    if divergence is not None:
        value = (
            divergence.get("fulfillments")
            if isinstance(divergence, dict)
            else getattr(divergence, "fulfillments", None)
        )
        if value:
            legacy.extend(value)
    return {str(x) for x in list(primary or []) + legacy if str(x)}


def _fulfilled_anchor_ids(ctx: dict[str, Any]) -> set[str]:
    """本章已经落地的锚点 id。

    锚点唯一来源是局面要素（`anchor_id == affordance_id`）。「落地了没有」只认
    结算的 `fulfills_affordance_ids` 与已完成的岔口——不认"正文里提到了"这种
    模糊信号：锚点是否落地是一个状态问题，不是文本相似度问题。
    """
    ids: set[str] = set()
    for record in ctx.get("turn_history") or []:
        if not isinstance(record, dict):
            continue
        for aid in record.get("fulfills_affordance_ids") or []:
            ids.add(str(aid))
        # 旧记录：要素藏在 `option.divergence.fulfillments` 里。
        option = record.get("option") or {}
        divergence = option.get("divergence") if isinstance(option, dict) else None
        if isinstance(divergence, dict):
            for aid in divergence.get("fulfillments") or []:
                ids.add(str(aid))
    for wp in ctx.get("completed_waypoints") or []:
        if isinstance(wp, dict) and wp.get("waypoint_id"):
            ids.add(str(wp["waypoint_id"]))
    return ids


def _anchors_of(ctx: dict[str, Any]) -> list[ChapterAnchor]:
    raw = ctx.get("anchor_pool") or []
    out: list[ChapterAnchor] = []
    for item in raw:
        try:
            out.append(item if isinstance(item, ChapterAnchor) else ChapterAnchor.model_validate(item))
        except Exception:  # noqa: BLE001
            continue
    return out


def _strategy_of(ctx: dict[str, Any]) -> ChapterStrategy | None:
    raw = ctx.get("chapter_strategy")
    if not raw:
        return None
    if isinstance(raw, ChapterStrategy):
        return raw
    try:
        return ChapterStrategy.model_validate(raw)
    except Exception:  # noqa: BLE001
        logger.warning("chapter_strategy: 上下文里的策略无法解析，退回默认策略")
        return None


def _closing_tail(text: str, *, sentences: int = 2) -> str:
    """取一段文本的收尾（末 `sentences` 句），用于接缝提示词。

    选项必须接住上一拍结尾的提问 / 动作，靠的就是这末两句。整段贴进去
    会把提示词挤满，只留收尾最合适。
    """
    raw = (text or "").strip()
    if not raw:
        return ""
    import re as _re

    parts = [s.strip() for s in _re.split(r"[。！？\n]+", raw) if s.strip()]
    if len(parts) <= sentences:
        return raw
    return "。".join(parts[-sentences:]) + "。"


def _previous_turn_tail(ctx: dict[str, Any]) -> str:
    """上一拍在互动层收在哪里（末两句）。首拍没有上一拍时返回空串。"""
    history = ctx.get("turn_history") or []
    if not history:
        return ""
    last = history[-1]
    if not isinstance(last, dict):
        return ""
    return _closing_tail(str(last.get("scene_text") or ""))


def _beats_total(ctx: dict[str, Any]) -> int:
    """本章已产出的 beat 总数（结构层）。

    互动片段 `summary` 的 150~250 字只是参考稿，不计入。收尾判据看这个数：
    按 `CHARS_PER_BEAT` 折算后够不够写成一章。
    """
    total = 0
    for scene in ctx.get("scene_summaries") or []:
        if isinstance(scene, dict):
            total += len(scene.get("beats") or [])
    return total


def _used_scenes(ctx: dict[str, Any]) -> int:
    """已经演完的场景数。

    摘要先行模式下等于 `len(scene_summaries)`；逐回合渲染模式下等于
    `len(turn_history)`。两者取大值，避免恢复中间态时少算一场。
    """
    return max(len(ctx.get("scene_summaries") or []), len(ctx.get("turn_history") or []))


def ensure_chapter_strategy(ctx: dict[str, Any]) -> ChapterStrategy:
    """保证上下文里一定有策略与锚点池（确定性，不花模型调用）。

    为什么默认策略不能依赖模型：章节上下文在任何入口都可能被打开（刷新、
    断点恢复、老数据）。如果"打开一个旧章节"必须先跑一次策略生成，
    那么一次模型抖动就会让作者打不开自己写完一半的章节。
    """
    strategy = _strategy_of(ctx)
    blueprint = ctx["blueprint"]

    if strategy is None:
        budget = clamp_scene_budget(blueprint, ctx.get("estimated_turns") or 3)
        anchors = derive_anchor_pool(blueprint, scene_budget=budget)
        strategy = derive_default_strategy(blueprint, scene_budget=budget, anchors=anchors)
        ctx["chapter_strategy"] = summarize_strategy(strategy)
        ctx["anchor_pool"] = [a.model_dump(mode="json") for a in anchors]
        ctx.setdefault("strategy_source", "derived")
        return strategy

    if not ctx.get("anchor_pool"):
        anchors = derive_anchor_pool(blueprint, scene_budget=strategy.scene_budget)
        ctx["anchor_pool"] = [a.model_dump(mode="json") for a in anchors]
    return strategy


def _convergence_for_ctx(ctx: dict[str, Any]) -> ConvergenceState:
    strategy = ensure_chapter_strategy(ctx)
    return convergence_for(
        strategy,
        _anchors_of(ctx),
        used_scenes=_used_scenes(ctx),
        fulfilled_ids=_fulfilled_anchor_ids(ctx),
    )


def _exit_state_for_ctx(ctx: dict[str, Any]) -> ChapterExitState:
    """本章此刻能不能收尾（v4.0）。纯计算，零模型调用。

    三个输入全部从**已经发生的事**派生，不新增任何持久化计数器：

    * 字数：`full_prose` 当前长度；
    * 钩子：最近一回合的 delta（未落地锚点 / 未偿代价 / 秘密外泄 / 解锁倒计时禁区）；
    * 预算：��略的场景数与已演场数。

    为什么不用模型自评"这里够不够悬念"：模型每回合都能自称埋了钩子，
    那样等于把切章权交回给它——而这正是旧版本「每回合都像章末」的来源。
    """
    strategy = ensure_chapter_strategy(ctx)
    anchor_pool = _anchors_of(ctx)
    used = _used_scenes(ctx)
    window = strategy.word_window
    if window is None:
        bp = ctx.get("blueprint")
        window = (
            bp.effective_word_window
            if isinstance(bp, ChapterBlueprint)
            else WordWindow(target=int(ctx.get("target_word_count") or 2500))
        )
    states = anchor_states(
        anchor_pool, used_scenes=used, fulfilled_ids=_fulfilled_anchor_ids(ctx)
    )
    history = ctx.get("turn_history") or []
    ready, reasons = hook_ready(
        history,
        anchor_pool,
        states=states,
        same_scene=(
            _fulfilled_anchor_ids(ctx)
            if history
            else set()
        ),
        clock_guards=clock_guard_ids(ctx.get("contract")),
    )
    return evaluate_exit(
        current_chars=int(ctx.get("current_chars") or 0),
        used_scenes=used,
        scene_budget=int(strategy.scene_budget),
        word_window=window,
        hook=(ready, reasons),
        beats_total=_beats_total(ctx),
        beats_needed=beats_needed_for(window),
    )


def _chapters_left_after(ctx: dict[str, Any]) -> int:
    """这本书里当前章之后还剩几章。用于报告「这一章被提前收了」的影响范围。"""
    total = ctx.get("_project_chapter_count")
    if isinstance(total, int) and total > 0:
        return max(0, total - int(ctx.get("chapter_no") or 1))
    return 0


def _exit_view(ctx: dict[str, Any]) -> dict[str, Any] | None:
    """收尾判定的视图快照（失败不影响打开章节）。"""
    try:
        return _exit_state_for_ctx(ctx).model_dump(mode="json")
    except Exception:  # noqa: BLE001
        logger.warning("exit_state: 计算失败，本次不展示收尾判定", exc_info=True)
        return None


def _performance_gaps_view(ctx: dict[str, Any]) -> list[dict[str, Any]]:
    """本章上场实体（`involved_character_ids` + 蓝图点名的地点/道具）的演出卡缺口。

    零模型调用：只比对 Bible 里已经写了什么。补全走 `bible_dispatch` 那条既有通道，
    不在打开章节时偷偷打模型——那会让"看一眼第二章"变成一次几十秒的等待。
    """
    try:
        from app.services import bible_dispatch

        bible = ctx.get("bible")
        document = bible if isinstance(bible, dict) else getattr(bible, "__dict__", {})
        if not isinstance(document, dict) or not document:
            return []
        gaps = bible_dispatch.performance_gaps(document, ("characters",))
        bp = ctx.get("blueprint")
        involved = set(getattr(bp, "involved_character_ids", None) or [])
        if not involved:
            return gaps
        # 只报本章点名上场的角色：全书所有人的演出卡是否齐，不是本章要管的事。
        return [g for g in gaps if not involved or g["entity_id"] in involved]
    except Exception:  # noqa: BLE001
        logger.warning("performance_gaps: 计算失败，本次不展示", exc_info=True)
        return []


def _forced_close(ctx: dict[str, Any], exit_state: ChapterExitState) -> bool:
    """救命阀：只有"再演下去会伤到下游"时才硬收。

    两条都很窄，且各只在一个真实事故里立过案：

    * **写穿**：字数已经超过窗口上限，还继续演就是在灌水；
    * **吃章**：回合已经超过软预算 + 2，再往下就不是"写长了一章"，而是"抢了后面两章的戏"。

    三个回合以内**永远不硬收**：那是"写字数"的活，交给整章渲染与质检修字，
    不是把一章砍成两段。硬收要留下 `reason`，前端必须显示，而不是静默切章。
    """
    if exit_state.current_chars >= exit_state.word_window.max:
        return True
    return exit_state.used_scenes > exit_state.scene_budget + 2 and _chapters_left_after(ctx) == 0


def _anchor_states_for_ctx(ctx: dict[str, Any]) -> list[dict[str, Any]]:
    from app.schemas.chapter_strategy import anchor_states

    return [
        s.model_dump(mode="json")
        for s in anchor_states(
            _anchors_of(ctx),
            used_scenes=_used_scenes(ctx),
            fulfilled_ids=_fulfilled_anchor_ids(ctx),
        )
    ]


def _convergence_view(ctx: dict[str, Any]) -> dict[str, Any] | None:
    try:
        return _convergence_for_ctx(ctx).model_dump(mode="json")
    except Exception:  # noqa: BLE001
        logger.warning("convergence: 计算失败，本次不展示收敛状态", exc_info=True)
        return None


async def generate_chapter_strategy_options(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    user_id: str | None = None,
    force: bool = False,
) -> list[dict[str, Any]]:
    """生成 3 组章节策略供作者选定。

    策略层默认关闭（`chapter_strategy_enabled=False`），这里直接返回当前派生策略。
    打开开关时模型失败**照实报错**（`HardValidationFailed`）——以前这里吞掉异常、
    返回一份默认策略，作者点了「生成策略」以为拿到模型方案，其实是确定性派生。
    """
    cache_key = f"{project_id}:{chapter_id}"
    ctx = _EXECUTION_STATE_CACHE.get(cache_key)
    if not ctx:
        await get_or_create_execution_context(session, project_id, chapter_id, user_id=user_id)
        ctx = _EXECUTION_STATE_CACHE[cache_key]

    if not settings.chapter_strategy_enabled:
        # 策略层关闭（默认）：这个入口退化成「读一眼当前策略」——不调模型、不出三套。
        # 保留它只是为了让旧前端/脚本点到这里时不至于 404，同时**不再白跑一次
        # 57 秒的调用**：日志里那三套策略的 anchor_ids 与 hook_target 和蓝图完全
        # 同构，选哪套都一样，却把"本章会丢什么、付哪个 cost_id"提前剧透给作者。
        # 真正的分化交给第一回合的行动选项（`director_v3` 从 scene_affordances 产出）。
        return [summarize_strategy(ensure_chapter_strategy(ctx))]

    if ctx.get("strategy_options") and not force:
        return list(ctx["strategy_options"])

    ensure_chapter_strategy(ctx)
    blueprint = ctx["blueprint"]
    anchors = _anchors_of(ctx)
    if not anchors:
        anchors = derive_anchor_pool(blueprint, scene_budget=int(ctx.get("estimated_turns") or 3))
        ctx["anchor_pool"] = [a.model_dump(mode="json") for a in anchors]

    try:
        strategies = await generate_chapter_strategies(
            session,
            chapter_no=int(ctx["chapter_no"]),
            blueprint=blueprint,
            anchors=anchors,
            arc_block=ctx.get("_arc_block") or "",
            pressure_block=await _strategy_pressure_block(ctx, session, project_id, user_id),
            previous_chapter_tail=ctx.get("previous_chapter_tail") or "",
            previous_summaries=[
                s.get("summary") or ""
                for s in (ctx.get("scene_summaries") or [])
                if isinstance(s, dict)
            ],
            user_id=user_id,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("章节策略: 生成失败：%s", exc)
        raise HardValidationFailed(f"章节策略生成失败：{exc}，请重试") from exc

    ctx["strategy_options"] = [summarize_strategy(s) for s in strategies]
    return list(ctx["strategy_options"])


async def _strategy_pressure_block(
    ctx: dict[str, Any],
    session: AsyncSession,
    project_id: str,
    user_id: str | None,
) -> str:
    """策略层只需要「这一章有什么牌」，不需要整段 L2 提示词。"""
    pressure = await _chapter_pressure_for(ctx, session, project_id, user_id)
    if pressure is None:
        return ""
    try:
        from app.services.story_pressure import build_l2_block, chapter_context_text

        return build_l2_block(
            pressure,
            await _pressure_canon_for(ctx, session, project_id, user_id),
            chapter_text=chapter_context_text(ctx.get("blueprint")),
        )
    except Exception:  # noqa: BLE001
        return ""


async def select_chapter_strategy(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    strategy_id: str,
    user_id: str | None = None,
) -> ChapterExecutionContextView:
    """作者选定一组策略：落地它，重建锚点窗口，并按新预算重排场景。

    预算变化会改 `estimated_turns`——那是本章"还有几场"的唯一来源。改它之前
    必须保证不小于已经演完的场景数，否则会把已经写好的场次挤出本章。
    """
    cache_key = f"{project_id}:{chapter_id}"
    ctx = _EXECUTION_STATE_CACHE.get(cache_key)
    if not ctx:
        await get_or_create_execution_context(session, project_id, chapter_id, user_id=user_id)
        ctx = _EXECUTION_STATE_CACHE[cache_key]

    options = list(ctx.get("strategy_options") or [])
    chosen: ChapterStrategy | None = None
    for item in options:
        if str(item.get("strategy_id")) == str(strategy_id):
            chosen = ChapterStrategy.model_validate(item)
            break
    if chosen is None:
        # 允许直接选当前（默认）策略，避免前端因为策略列表被刷新而选不了。
        current = _strategy_of(ctx)
        if current is not None and str(current.strategy_id) == str(strategy_id):
            chosen = current
    if chosen is None:
        raise NotFound("chapter strategy not found", details={"strategy_id": strategy_id})

    used = _used_scenes(ctx)
    budget = max(clamp_scene_budget(ctx["blueprint"], chosen.scene_budget), used, 2)
    if budget != chosen.scene_budget:
        # 预算被夹回来了：场景功能位必须跟着重排，否则最后一场不是 converge。
        from app.schemas.chapter_strategy import default_slot_plan

        object.__setattr__(chosen, "scene_budget", budget)
        object.__setattr__(chosen, "scene_slots", default_slot_plan(budget))

    pool = derive_anchor_pool(ctx["blueprint"], scene_budget=budget)
    # 策略没点名的锚点不再是"必须落地"——否则它会一直被算进收敛要求里，
    # 而作者的策略里根本没有它的位置。反过来，点名的要**标成必须**：
    # 无序要素默认 must_hit=False（它们是机会不是待办），作者亲手选了策略之后
    # 才由策略声明"这几样必须在章内碰到"，否则收敛判定永远是空的。
    wanted = set(chosen.anchor_ids) or {a.anchor_id for a in pool}
    for anchor in pool:
        object.__setattr__(anchor, "must_hit", anchor.anchor_id in wanted)

    object.__setattr__(chosen, "source", "user")
    ctx["chapter_strategy"] = summarize_strategy(chosen)
    ctx["anchor_pool"] = [a.model_dump(mode="json") for a in pool]
    # `strategy_source="user"` 就是"策略已定"的唯一开关，不再另存一个 bool——
    # 两个字段表达同一件事，迟早会一个真一个假。
    ctx["strategy_source"] = "user"
    ctx["estimated_turns"] = budget
    ctx["current_options"] = []
    ctx["state_version"] = int(ctx.get("state_version", 0)) + 1

    await _persist_checkpoint(session, project_id, chapter_id, ctx)

    if ctx.get("status") == "in_progress":
        # 场景方案是策略的**副作用**，不是策略本身。它生成失败（三案同构、模型超时）
        # 时策略已经存好了，把整个请求判成 422 会让前端丢掉一份成功的状态变更——
        # 页面停在"选策略"那一屏，作者以为点了没反应，其实服务端已经变了。
        # 所以这里分开报告：策略成功，方案失败带上原因，前端就地显示并给重试入口。
        try:
            options_out = await generate_director_turn_options(
                session=session,
                project_id=project_id,
                chapter_id=chapter_id,
                user_id=user_id,
            )
            ctx["current_options"] = [o.model_dump(mode="json") for o in options_out]
            ctx["option_generation_error"] = ""
            await _persist_checkpoint(session, project_id, chapter_id, ctx)
        except Exception as exc:  # noqa: BLE001
            message = str(getattr(exc, "message", "") or exc).strip()
            logger.warning("策略已定，但首批场景方案没生成出来：%s", message)
            ctx["option_generation_error"] = message or "场景方案生成失败，请重试"

    return await get_or_create_execution_context(session, project_id, chapter_id, user_id=user_id)


def _strategy_pending(ctx: dict[str, Any]) -> bool:
    """本章是否还卡在「等作者定策略」这一步。纯计算，**不调模型**。

    判据只有一条：策略层开着、一场都没演、作者还没亲手选过。这时场景选项
    不该出——先定"这一章要论证什么"，再谈"这一场演什么"，否则三个方案只能
    靠局部爽感取胜，整章方向没人负责。

    `strategy_options` 是否已生成不参与判定：没生成时前端给"生成策略"按钮，
    已生成时给三张可选卡，两者都算"还没定"，都拦着场景选项。
    """
    if not settings.chapter_strategy_enabled:
        return False
    if ctx.get("strategy_source") == "user":
        return False
    if _used_scenes(ctx) > 0 or ctx.get("full_prose"):
        return False
    return True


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
        # 压力法则拿不到就等于这一回合没有对手、没有倒计时、没有代价：
        # 不静默关掉对抗层，让作者看到失败并重试。fake provider 才允许继续。
        if model_config_manager.get_config().provider != "fake":
            raise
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
    # 上一章若有对手倒下，它的余波在这里接进本章：重出压力包时把它当作必须落地的新压力，
    # 否则"打倒开局反派"之后，本章只能凭升级阶梯硬撑。
    runtime = ctx.get("runtime_state")
    aftermath = (
        [str(p) for p in (runtime.world_snapshot.aftermath_pressures or []) if p]
        if runtime is not None
        else []
    )
    if aftermath:
        try:
            cp = await regenerate_one_chapter_pressure(
                session,
                canon=canon,
                chapter_no=ctx["chapter_no"],
                chapter_goal=getattr(ctx.get("blueprint"), "chapter_goal", "") or "",
                chapter_conflict=getattr(ctx.get("blueprint"), "core_conflict", "") or "",
                previous=ctx.get("_chapter_pressure_state"),
                reason="上一章对手已下线，本章必须承接其余波：" + "；".join(aftermath),
                user_id=user_id,
            )
            ctx["_chapter_pressure"] = cp
            return cp
        except Exception as exc:  # noqa: BLE001
            logger.warning("pressure: 余波承接的重出失败，沿用本章原压力包：%s", exc)
    try:
        cp = parse_chapter_pressure(
            raw,
            canon=canon,
            chapter_no=ctx["chapter_no"],
            previous=ctx.get("_chapter_pressure_state"),
        )
    except Exception as exc:  # noqa: BLE001
        # 压力包是 L1 对抗层的数据源：解析失败就明说，别让这一章悄悄变成
        # 「没有对手、没有代价」的空打。fake provider 才允许无压力包继续跑。
        if model_config_manager.get_config().provider != "fake":
            raise HardValidationFailed(
                f"第 {ctx.get('chapter_no')} 章的压力包解析失败：{exc}，请重排本章压力包"
            ) from exc
        logger.warning("pressure: 本章压力包解析失败，降级为无压力包：%s", exc)
        ctx["_chapter_pressure"] = None
        return None
    ctx["_chapter_pressure"] = cp
    return cp


def _pressure_pack_view(
    cp: ChapterPressure | None,
    canon: PressureCanon | None,
    characters: dict[str, dict[str, str]] | None = None,
) -> PressurePackView | None:
    """把 L1 压力包摊成界面能直接渲染的形状。

    作者要看的不是 JSON，而是四个问题的答案：谁在拦、怎么拦、要我付什么、
    还剩多久。所以这里把 id 换成名字、把"已打过"标到牌上、把下一级升级
    单独拎出来——这些判断在界面里做会各写一份，迟早和后端算法对不上。

    `characters` 是 `_character_meta(ctx)`：模型有时把本章主对手写成角色实体
    （`char_mengliu`）而不是 L0 名册的 `ant_0x`，只查 canon 会把 id 当名字显示。
    """
    if cp is None:
        return None

    # 主对手可能是 canon 的 ant_0x，也可能是模型直接抄来的 Bible 角色 id
    # （日志 d31e9d9b：`char_mengliu`）。收敛成「名册 id, 展示名」，界面与
    # 「已打过」都用名字，不再把 slug 摊到作者面前。
    antagonist_id, antagonist_name = resolve_antagonist(
        cp.active_antagonist_id, canon, characters
    )
    antagonist = canon.antagonist(antagonist_id) if canon else None
    char = (characters or {}).get(cp.active_antagonist_id) or {}
    # 两套 id 共用一个显示表：canon 的 ant_0x 与 Bible 的 char_xxx 都可能出现在
    # 「谁在拦」和「已打过」里，认不出时保留原样，不猜。
    name_by_id: dict[str, str] = {}
    if canon is not None:
        name_by_id.update(
            {a.antagonist_id: a.name for a in canon.antagonists if a.name}
        )
    name_by_id.update(
        {
            cid: meta["name"]
            for cid, meta in (characters or {}).items()
            if meta.get("name")
        }
    )

    clock: PressureClockView | None = None
    if cp.clock_state.name or cp.clock_state.clock_id:
        full = canon.clock(cp.clock_state.clock_id) if canon else None
        clock = PressureClockView(
            clock_id=cp.clock_state.clock_id,
            name=cp.clock_state.name,
            remaining=cp.clock_state.remaining,
            total_hours=float(getattr(full, "total_hours", 0.0) or 0.0),
            visible_signal=cp.clock_state.visible_signal,
            on_expire=cp.clock_state.on_expire,
        )

    used_costs = {s.cost for s in cp.spent}
    used_ids = {s.cost_id for s in cp.spent if s.cost_id}
    costs = [
        PressureCostView(
            cost_id=c.cost_id,
            action=c.action,
            cost=c.cost,
            irreversible=c.irreversible,
            # 与 `next_available` 同一把尺子：id 或文本任一命中就算打过。
            # 只比文本会让"已打过的牌"和"牌面"对不上——界面上明明记了一笔，
            # 牌却还亮着，作者会以为记账坏了。
            spent=(c.cost in used_costs)
            or bool(c.cost_id and c.cost_id in used_ids)
            or cp.is_spent(cp.active_antagonist_id, "*", c.cost, c.cost_id),
        )
        for c in cp.available_costs
    ]

    spent = [
        PressureSpentView(
            turn_no=s.turn_no,
            actor=name_by_id.get(s.actor, s.actor),
            method=s.method,
            cost=s.cost,
        )
        for s in cp.spent
    ]
    ladder = [
        PressureEscalationView(
            level=step.level,
            trigger=step.trigger,
            new_pressure=step.new_pressure,
            new_cost=step.new_cost,
        )
        for step in cp.escalation_ladder
    ]

    # 下一级升级 = 按已升级次数取的那一档；与 `next_available` 的算法一致。
    used_levels = len([s for s in cp.spent if s.escalated])
    next_step = ladder[used_levels] if used_levels < len(ladder) else None
    exhausted = not any(not c.spent for c in costs) and next_step is None

    return PressurePackView(
        chapter_no=cp.chapter_no,
        antagonist_id=antagonist_id or cp.active_antagonist_id,
        antagonist_name=(
            getattr(antagonist, "name", "")
            or antagonist_name
            or char.get("name")
            or cp.active_antagonist_id
        ),
        # 主对手不是 canon 名册里的人时，「他要什么」从角色基线目标补；
        # 两者都没有就留空，不编。
        antagonist_want=getattr(antagonist, "want", "") or char.get("goal", ""),
        antagonist_intent=cp.antagonist_intent,
        kill_rules=[
            f"{r.threat}：{r.how_it_kills}"
            for r in (getattr(canon, "genre_kill_rules", None) or [])
        ],
        clock=clock,
        costs=costs,
        spent=spent,
        escalation_ladder=ladder,
        next_escalation=next_step,
        required_material=list(cp.required_material),
        exhausted=exhausted,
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

    # 策略没定就生成场景，等于让三个方案先于「这一章要论证什么」出现。
    # 这条要放在在途任务复用之前：复用的也是"没有策略时生成的选项"。
    pending_ctx = _EXECUTION_STATE_CACHE.get(cache_key)
    if pending_ctx is not None and _strategy_pending(pending_ctx):
        raise Conflict(
            "本章还没选定章节策略：请先选定一组策略，再构思场景推进方案。",
            details={"strategy_options": pending_ctx.get("strategy_options") or []},
        )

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

    # 上面那次 `get_or_create` 可能刚把本章置为「待定策略」（它现在只读，
    # 但缓存里可能还留着上一轮的策略状态）。这里必须再查一次：否则
    # "先选策略再出场景"的约束会被这条嵌套路径绕过去。
    if _strategy_pending(ctx):
        raise Conflict(
            "本章还没选定章节策略：请先选定一组策略，再构思场景推进方案。",
            details={"strategy_options": ctx.get("strategy_options") or []},
        )

    if ctx["current_options"] and not force_regenerate:
        return [DirectorOptionV3.model_validate(o) for o in ctx["current_options"]]

    loop = asyncio.get_running_loop()
    fut = loop.create_future()
    _IN_FLIGHT_OPTION_GENERATIONS[cache_key] = fut

    try:
        blueprint: ChapterBlueprint = ctx["blueprint"]
        current_turn = ctx["current_turn"]
        estimated_turns = ctx["estimated_turns"]

        # 已经碰过的要素 id：导演台不再给它们「再碰一次」的选项机会。
        completed_ids = [
            w.get("waypoint_id")
            for w in ctx.get("completed_waypoints", [])
            if isinstance(w, dict) and w.get("waypoint_id")
        ]

        # P2/P3：策略段 + 收敛状态一起喂给导演台。
        # 提示词管"应该往哪走"，收敛判定管"还收不收得住"——两者必须来自同一份
        # 计算，否则前端显示余量 1 场、后端按余量 3 场放行，作者会被自己的界面骗。
        convergence = _convergence_for_ctx(ctx)
        strategy_block = _strategy_block_for(ctx)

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
            strategy_block=strategy_block,
            rhythm_block=_rhythm_block_for(ctx),
            convergence=convergence,
            sandbox=ctx.get("sandbox"),
            previous_tail=_previous_turn_tail(ctx),
        )

        options = options_out.options
        ctx["current_options"] = [opt.model_dump(mode="json") for opt in options]
        # 这一批成功了，上一次失败的提示必须清掉，否则界面会一直挂着旧错误。
        ctx["option_generation_error"] = ""
        # 方案本身也要跨重启存活：一次构思要花几分钟模型调用，刷新一下页面
        # 就丢掉整批方案，比丢一拍更亏。断点里本来就有 `current_options`，
        # 生成成功就写一次（失败只告警，不影响这次请求返回）。
        await _persist_checkpoint(session, project_id, chapter_id, ctx)
        if not fut.done():
            fut.set_result(True)
        return options
    except Exception as exc:
        if not fut.done():
            fut.set_exception(exc)
        raise
    finally:
        _IN_FLIGHT_OPTION_GENERATIONS.pop(cache_key, None)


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
    #     硬拦在推演之前：推演 + 渲染各是一次模型调用，比让作者换一个方案贵得多。
    #     判的是**意图**：作者选的是意图，账本记的也是意图，同一句话再选一次才是真重复。
    ledger = _beat_ledger_for(ctx)
    draft_beat = Beat(
        turn_no=current_turn,
        action=str(selected_opt.action_intent or "").strip(),
    )
    # 账本显示名字而不是 `char_protagonist`——它要进提示词，模型会把 ID 当人名抄
    _resolve_beat_actors(ctx, [draft_beat])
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

    # 0''. 压力包先取出来：结算提示词要带【本回合的牌】与倒计时，
    #      否则模型推演代价时看不见这一章能打哪几张牌。
    chapter_pressure = await _chapter_pressure_for(ctx, session, project_id, user_id)

    # 0'''. 选后单线推演：把这条意图展开成「真的发生了什么」。
    #       选前的选项只有一句 action_intent（不写结果），beat / 代价 / 状态增量
    #       都在这里才产生——而且只对作者选中的这一条算一次。
    resolution = await resolve_turn_v3(
        session,
        chapter_no=int(ctx["chapter_no"]),
        chapter_title=ctx.get("working_title") or "",
        current_turn=current_turn,
        estimated_turns=estimated_turns,
        chapter_blueprint=ctx["blueprint"],
        runtime_state=ctx["runtime_state"],
        contract=ctx["contract"],
        selected_option=selected_opt,
        architecture=ctx.get("architecture"),
        bible=ctx.get("bible"),
        completed_waypoint_ids=[
            str(w.get("waypoint_id") or "")
            for w in (ctx.get("completed_waypoints") or [])
            if isinstance(w, dict)
        ],
        user_id=user_id,
        chapter_pressure=chapter_pressure,
        pressure_canon=await _pressure_canon_for(ctx, session, project_id, user_id),
        played_beats=ledger.as_prompt() if ledger.beats else "",
        target_arc_id=ctx.get("target_arc_id"),
        strategy_block=_strategy_block_for(ctx),
        rhythm_block=_rhythm_block_for(ctx),
        sandbox=ctx.get("sandbox"),
    )
    draft_deltas = resolution.draft_deltas
    # 账本的「做了什么」用作者选中的意图，结果与代价来自结算——三者不能混着写，
    # 否则下一回合的判重会把"意图"和"结果"当同一句话比。
    last_beat_action = resolution.scene_beats[-1].action if resolution.scene_beats else ""
    draft_beat.result = clip_result(
        str(draft_deltas.timeline_event_summary or "") or last_beat_action
    )
    if draft_deltas.cost_paid and draft_deltas.cost_paid.summary:
        draft_beat.cost = draft_deltas.cost_paid.summary

    # 0. 压力记账：本回合打了哪张牌、倒计时推进了多少
    #    这一步必须在 apply_state_deltas 之前，因为倒计时到期要写进本回合的
    #    timeline_event_summary——到期不兑现，倒计时就成了装饰。
    if chapter_pressure is not None:
        paid = draft_deltas.cost_paid
        if paid and paid.summary:
            record_pressure(
                chapter_pressure,
                turn_no=current_turn,
                # 选后不再有 opposition 字段：这一拍是对手体系里谁在施压，
                # 由本章压力包的正牌对手回答，不让模型每次现编一个。
                actor=chapter_pressure.active_antagonist_id or "",
                method="",
                cost=paid.summary,
                cost_id=paid.cost_id,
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
                summary = draft_deltas.timeline_event_summary or ""
                draft_deltas.timeline_event_summary = (
                    f"{summary}；{pressure_event}" if summary else pressure_event
                )
        ctx["_chapter_pressure_state"] = chapter_pressure

    # 1. 状态引擎确定性执行 StateDelta（来自选后单线推演的 draft_deltas）
    deltas = settlement_deltas(draft_deltas)
    updated_state = apply_state_deltas_v3(
        ctx["runtime_state"],
        deltas,
        scene_location=selected_opt.scene_location,
        bible=ctx.get("bible"),
        chapter_no=int(ctx["chapter_no"]),
    )
    # 0.5 沙盒回合结算：这一拍的行动是否碰到线索、是否让时钟走格、是否满足触发器。
    #     必须在上面的倒计时记账之后、正文渲染之前：结果要作为本拍的既成事实
    #     写进事件摘要，Narrator 才能把它写成「时钟又走了一格」而不是凭空冒出。
    stage = ctx.get("sandbox")
    if stage is not None:
        from app.services import sandbox as sandbox_engine

        settlement = sandbox_engine.evaluate_persisted_turn(
            stage,
            updated_state.model_dump(mode="json") if hasattr(updated_state, "model_dump") else updated_state,
            "；".join(b.action for b in resolution.scene_beats) or str(selected_opt.action_intent or ""),
            selected_opt.scene_location or "",
        )
        extra_events = [
            *[f"发现线索：{clue['surface']}（{clue['reveals']}）" for clue in settlement["found_clues"]],
            *settlement["clock_events"],
            *settlement["trigger_events"],
        ]
        if settlement["found_clues"] or settlement["clock_events"] or settlement["trigger_events"]:
            summary = draft_deltas.timeline_event_summary or ""
            merged = "；".join([part for part in [summary, *extra_events] if part])
            draft_deltas.timeline_event_summary = merged
            try:
                await sandbox_store.save_sandbox(session, stage)
                await session.commit()
            except Exception as exc:  # noqa: BLE001
                await session.rollback()
                logger.warning("沙盒回合结算落库失败（本拍仍按结算结果继续）：%s", exc)
        ctx["sandbox_settlement"] = settlement

    # 同步岔口状态进 narrative_tracker：要素被这一拍踩中，就标成已落地。
    # 没有路标了，"达成"只认结算自己声明的 `fulfills_affordance_ids`——不认正文
    # 里提到了什么：要素是否落地是状态问题，不是文本相似度问题。
    fulfilled_ids = _landed_ids(resolution)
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

    # 摘要先行：逐回合只产出结构（摘要 + beats），正文留到整章末尾一次渲染。
    #
    # 逐回合渲染的问题是"写完才知道不行"——一次 500 秒跑完，闸门不过就整章重来；
    # 而且正文太长，每次调用只看得到部分上文，于是"Turn2 捡了表、Turn3 又捡一次"。
    # 摘要 300~500 字，短到可以全量喂给下一回合，改一个场景的成本只有几十秒。
    if settings.chapter_summary_first:
        scene_summary = await summarize_turn_scene_v3(
            session=session,
            chapter_no=ctx["chapter_no"],
            chapter_title=ctx.get("working_title") or "",
            bible=ctx.get("bible"),
            current_turn=current_turn,
            estimated_turns=estimated_turns,
            selected_option=selected_opt,
            resolution=resolution,
            runtime_state=updated_state,
            previous_scenes=ctx.get("scene_summaries") or [],
            beat_ledger_text=ledger.as_prompt() if ledger.beats else "",
            required_new_events=_required_new_events(ctx, ledger),
            user_id=user_id,
        )
        prose_piece = scene_summary.summary.strip()
        ctx.setdefault("scene_summaries", []).append(scene_summary.model_dump(mode="json"))
        ctx["prose_rendered"] = False
        # `timeline_summary` 是 Canon 事实记录，必须用**结算**的客观一句话；
        # 互动片段是第二人称的表演参考稿，不是事实记录。
        timeline_summary = (
            str(draft_deltas.timeline_event_summary or "").strip()
            or (scene_summary.end_state or "").strip()
            or scene_summary.summary
        )
        # 账本要的是"结果"，不是整段片段：`end_state`（这一场结束时人和物停在哪）
        # 才是结果；没有就退到最后一拍的动作。
        beat_result = (scene_summary.end_state or "").strip() or (
            scene_summary.beats[-1].action if scene_summary.beats else ""
        )
    else:
        render_res = await render_turn_scene_v3(
            session=session,
            chapter_no=ctx["chapter_no"],
            chapter_title=ctx.get("working_title") or "",
            contract=ctx.get("contract"),
            bible=ctx.get("bible"),
            kernel=ctx.get("kernel"),
            current_turn=current_turn,
            estimated_turns=estimated_turns,
            selected_option=selected_opt,
            resolution=resolution,
            runtime_state=updated_state,
            turn_budget=turn_budget,
            last_turn_ending_text=prev_tail,
            beat_ledger_text=ledger.as_prompt() if ledger.beats else "",
            required_new_events=_required_new_events(ctx, ledger),
            user_id=user_id,
        )
        prose_piece = render_res.prose.strip()
        timeline_summary = render_res.timeline_event_summary
        beat_result = render_res.timeline_event_summary

    # 3. 记录正文与留痕
    if ctx["full_prose"]:
        ctx["full_prose"] += "\n\n" + prose_piece
    else:
        ctx["full_prose"] = prose_piece

    ctx["current_chars"] = len(ctx["full_prose"])

    if isinstance(updated_state, RuntimeStateV2):
        updated_state.editorial_context.last_beat_ending_state = _closing_tail(prose_piece)

    turn_updates = _summarize_turn_updates(deltas, ctx.get("bible"))
    record = TurnExecutionRecord(
        turn_no=current_turn,
        selected_option=selected_opt,
        scene_text=prose_piece,
        word_count=count_words(prose_piece),
        state_deltas=deltas,
        updates=turn_updates,
        timeline_summary=timeline_summary or draft_deltas.timeline_event_summary,
        beat_result=clip_result(beat_result),
        resolution=resolution,
        fulfills_affordance_ids=list(draft_deltas.fulfills_affordance_ids or []),
    )
    ctx["turn_history"].append(record.model_dump(mode="json"))

    # 3'. 把这一拍记进账本：下一回合的 Narrator 靠它避免重演。
    #     result 用**短**结果（`beat_result`），不用整段 timeline_summary——
    #     那是"Canon 事实记录"，账本只需要"这一拍落到了哪"。
    draft_beat.result = record.beat_result or draft_beat.result
    ledger.add(draft_beat)

    # 4. 更新还没碰过的岔口
    #
    # 旧实现在最后一回合把**所有**剩余路标无条件塞进 `completed_waypoints`，
    # 于是"没发生的事"被记成了"已经发生"。那不只是显示问题：跨章结算会读这份
    # 清单，下一章的模型会以为这一章已经拿到过某样东西，然后它再也不会去拿。
    # 现在只记结算真正认领的要素；剩下的留在 pending，由锚点结算决定怎么收尾。
    fulfilled_ids = _landed_ids(resolution)
    remaining_wps = []
    for w in ctx["pending_waypoints"]:
        wid = w.get("waypoint_id")
        wobj = w.get("objective")
        if (wid and wid in fulfilled_ids) or (wobj and wobj in fulfilled_ids):
            ctx["completed_waypoints"].append(w)
        else:
            remaining_wps.append(w)
    ctx["pending_waypoints"] = remaining_wps

    # 4'. P3 锚点结算：这一场打完之后，哪些锚点落地了、哪些窗口已经过了。
    #     这份结算有两个读者：下一次收敛判定（决定下一场三个选项的硬要求），
    #     以及整章渲染（把没落地的锚点写成章末压力）。
    ctx["anchor_settlement"] = settle_anchors(
        _anchors_of(ctx),
        used_scenes=_used_scenes(ctx),
        fulfilled_ids=_fulfilled_anchor_ids(ctx),
    )

    # 5. 清空当前选项，推进轮次
    ctx["current_options"] = []
    # v4.0 收尾判定：**不再由回合数单独决定本章结束**。
    #
    # 旧实现是 `current_turn >= estimated_turns → turns_completed`，两种事故都发生过：
    # 第 2 场就达成局面（700 字）照样切章，发出去是残章；第 5 场还没达成也照样切章，
    # 后半章被压扁。现在要同时满足「字数进窗口」与「钩子成立」才切，
    # 回合预算只作为下一场"必须收束"的加压信号。
    exit_state = _exit_state_for_ctx(ctx)
    ctx["exit_state"] = exit_state.model_dump(mode="json")
    if exit_state.can_close or _forced_close(ctx, exit_state):
        ctx["status"] = "turns_completed"
        ctx["chapter_exit"] = exit_state.model_dump(mode="json")
        if not exit_state.can_close:
            logger.info(
                "chapter_exit: 第 %s 章在 %s 字时被强制收尾（%s）",
                ctx.get("chapter_no"),
                exit_state.current_chars,
                exit_state.reason,
            )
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


def _summarize_turn_updates(
    deltas: Any,
    bible: Any,
) -> TurnUpdateView:
    """把这一回合真的变了的实质状态收成一份列表（道具 / 关系 / 情报 / 角色状态）。

    只收「有变化」的项：空好感变化、重复获得的同名道具都不算。
    角色 ID 一律换成名字，前端不再需要自己拼名字表。
    """
    names: dict[str, str] = {}
    if isinstance(bible, dict):
        for c in bible.get("characters") or []:
            if isinstance(c, dict):
                cid = str(c.get("character_id") or c.get("id") or "")
                if cid:
                    names[cid] = str(c.get("name") or cid)

    def _name(cid: str) -> str:
        return names.get(cid, cid)

    inventory: list[dict[str, Any]] = []
    for op in getattr(deltas, "inventory_ops", []) or []:
        action = str(getattr(op, "action", "") or "")
        item = str(getattr(op, "item_name", "") or "").strip()
        if not item or action not in ("gain", "lose", "use", "transfer"):
            continue
        inventory.append(
            {
                "action": action,
                "item_name": item,
                "owner": _name(str(getattr(op, "owner_character_id", "") or "")),
            }
        )

    relationships: list[dict[str, Any]] = []
    for rel in getattr(deltas, "relationship_updates", []) or []:
        ids = [str(x) for x in (getattr(rel, "character_ids", None) or [])]
        dynamic = str(getattr(rel, "new_dynamic", "") or "").strip()
        if not ids and not dynamic:
            continue
        relationships.append(
            {
                "characters": [_name(x) for x in ids],
                "new_dynamic": dynamic,
            }
        )

    knowledge: list[dict[str, Any]] = []
    for kg in getattr(deltas, "knowledge_gains", []) or []:
        fact = str(getattr(kg, "fact", "") or "").strip()
        if not fact:
            continue
        knowledge.append(
            {
                "character": _name(str(getattr(kg, "character_id", "") or "")),
                "fact": fact,
            }
        )

    characters: list[dict[str, Any]] = []
    for cu in getattr(deltas, "character_updates", []) or []:
        cid = str(getattr(cu, "character_id", "") or "")
        status = str(getattr(cu, "status", "") or "").strip()
        emo = str(getattr(cu, "emotional_state", "") or "").strip()
        loc = str(getattr(cu, "location_name", "") or "").strip()
        physical = str(getattr(cu, "physical_condition", "") or "").strip()
        if not (status or emo or loc or physical):
            continue
        characters.append(
            {
                "character": _name(cid),
                "status": status,
                "emotional_state": emo,
                "location_name": loc,
                "physical_condition": physical,
            }
        )

    return TurnUpdateView(
        inventory=inventory,
        relationships=relationships,
        knowledge=knowledge,
        characters=characters,
    )


def _closing_pressure_text(ctx: dict[str, Any]) -> str:
    """把没落地的锚点写成章末压力清单。

    只列 `carried_to_hook`：有替代锚点顶上的（`substituted`）功能已经满足，
    再写一遍等于凭空多挖一个坑。
    """
    settlement = ctx.get("anchor_settlement") or {}
    closure = settlement.get("closure") or {}
    carried = closure.get("carried_to_hook") or []
    if not carried:
        return ""
    strategy = _strategy_of(ctx)
    lines = []
    if strategy is not None and strategy.hook_target:
        lines.append(f"- 本章钩子指向：{strategy.hook_target}")
    for item in carried:
        label = str(item.get("label") or item.get("anchor_id") or "").strip()
        if label:
            lines.append(f"- 没拿到：{label}")
    return "\n".join(lines)


def _source_version(ctx: dict[str, Any], key: str) -> int | str:
    """取某个来源对象的版本号；拿不到就返回空串，不编造数字。

    ctx 里的对象有 pydantic、dict 两种形态，Bible 还是按章快照。这里只认
    显式的版本字段，认不出来就是"未记录"——比写一个假的 0 更诚实。
    """
    source = ctx.get(key)
    if source is None:
        return ""
    for name in ("version", "version_no", "revision", "updated_at"):
        value = getattr(source, name, None)
        if value is None and isinstance(source, dict):
            value = source.get(name)
        if value not in (None, ""):
            return value if isinstance(value, (int, str)) else str(value)
    return ""


async def _render_chapter_prose(
    session: AsyncSession,
    ctx: dict[str, Any],
    *,
    user_id: str | None = None,
    render_mode: str = "polish",
) -> str:
    """把 `scene_summaries` **一次**渲染成整章正文，写回 `ctx["full_prose"]`。

    失败的语义是 fail-closed：没有正文就没有可交付的东西，宁可停在 needs_human，
    也不许把摘要当成正文入库（那会让章节"看起来定稿了，其实只有梗概"）。
    """
    blueprint = ctx.get("blueprint")
    if not ctx.get("anchor_settlement"):
        # 逐回合渲染的老链路不会在回合末结算，这里补一次——否则章末压力永远为空。
        ctx["anchor_settlement"] = settle_anchors(
            _anchors_of(ctx),
            used_scenes=_used_scenes(ctx),
            fulfilled_ids=_fulfilled_anchor_ids(ctx),
        )
    if isinstance(blueprint, ChapterBlueprint):
        chapter_goal = blueprint.chapter_goal
    elif isinstance(blueprint, dict):
        chapter_goal = str(blueprint.get("chapter_goal") or "")
    else:
        chapter_goal = ""

    prose, plan = await render_chapter_from_scenes(
        session=session,
        chapter_no=int(ctx.get("chapter_no") or 1),
        chapter_title=ctx.get("working_title") or "",
        chapter_goal=chapter_goal,
        scenes=ctx.get("scene_summaries") or [],
        target_word_count=int(ctx.get("target_word_count") or 2500),
        pov_mode=str(ctx.get("pov_mode") or "third_limited"),
        bible=ctx.get("bible"),
        contract=ctx.get("contract"),
        kernel=ctx.get("kernel"),
        previous_chapter_tail=ctx.get("previous_chapter_tail"),
        closing_pressure=_closing_pressure_text(ctx),
        render_mode=render_mode,
        user_id=user_id,
    )
    if not prose.strip():
        raise Conflict(
            "整章渲染没有产出正文（模型不可用或输出为空），本章无法继续质检与定稿。"
        )

    ctx["full_prose"] = prose.strip()
    ctx["current_chars"] = count_words(ctx["full_prose"])
    ctx["current_hanzi"] = count_hanzi(ctx["full_prose"])
    ctx["prose_rendered"] = True
    ctx["beat_plan"] = [
        {
            "beat_no": row["beat_no"],
            "budget": row["budget"],
            "min": row["min"],
            "max": row["max"],
        }
        for row in plan
    ]
    logger.info("整章成稿渲染完成：%s 字 / %s 拍", ctx["current_chars"], len(plan))
    return ctx["full_prose"]


async def _write_current_version(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    prose: str,
    *,
    gate_status: str = "passed",
    chapter_status: str = "ready_to_render",
) -> dict[str, Any] | None:
    """把正文写成唯一的 `is_current=TRUE` 版本。返回写入的版本行；失败返回 None。

    抽出来是因为「闸门通过后交付」与「一键精修复检通过」必须是同一段写库逻辑：
    两个入口各写一份，迟早漂移成"一个写 gate_status、一个不写"。失败只告警不抛出
    ——写库失败不该把一次已经通过的评审变成异常。
    """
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

        version_row = await fetch_one(
            session,
            """
            INSERT INTO chapter_versions
                (chapter_id, project_id, version, content, word_count, state_version,
                 is_current, gate_status)
            VALUES
                (:cid, :pid, :ver, :content, :cnt, :sv, TRUE, :gate_status)
            RETURNING *
            """,
            cid=chapter_id,
            pid=project_id,
            ver=next_ver,
            content=prose,
            cnt=count_words(prose),
            sv=current_state_ver,
            gate_status=gate_status,
        )

        await session.execute(
            text(
                """
                UPDATE chapters
                SET status = :status, word_count = :cnt, updated_at = now()
                WHERE id = :cid
                """
            ),
            {"cid": chapter_id, "cnt": count_words(prose), "status": chapter_status},
        )
        await session.commit()
        return version_row
    except Exception as exc:  # noqa: BLE001
        await session.rollback()
        logger.warning("落库 chapter_versions 异常: %s", exc)
        return None


async def _length_plan_for(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    ctx: dict[str, Any],
) -> dict[str, Any] | None:
    """本章的字数区间：平台档位优先，缺平台档案时退回蓝图目标 ±10%。

    必须和 `render.review_chapter` 里那条 hard check 用同一个 `length.beat_plan()`：
    两个地方各算一套区间，就会出现"校审说超了、闸门说没超"。

    为什么要在这里读库而不是直接用 `ctx["target_word_count"]`：蓝图目标是规划时
    的产物，平台区间是结算标准。作者改过篇幅档位后，两者会不一致，而"字数不达标"
    说的是后者。
    """
    row = await fetch_one(
        session,
        """
        SELECT c.length_preset, p.chapter_word_target,
               pp.chapter_word_min, pp.chapter_word_max
        FROM chapters c
        JOIN projects p ON p.id = c.project_id
        LEFT JOIN platform_profiles pp ON pp.id = p.platform_id
        WHERE c.project_id = :pid AND c.id = :cid
        """,
        pid=project_id,
        cid=chapter_id,
    )
    if row and row.get("chapter_word_min") is not None:
        return beat_plan(
            row["chapter_word_min"],
            row["chapter_word_max"],
            row.get("length_preset"),
            preferred_target=row.get("chapter_word_target"),
        )
    target = int(ctx.get("target_word_count") or 0)
    if target <= 0:
        return None
    # 没有平台档案时按"目标 ±10%"给区间，和 `beat_plan()` 的验收口径一致；
    # 这里没有平台数可报，所以 range_* 也填验收区间，免得下游两套数字打架。
    accept_min, accept_max = accept_band(target)
    return {
        "preset": "derived",
        "target_words": target,
        "range_min": accept_min,
        "range_max": accept_max,
        "accept_min": accept_min,
        "accept_max": accept_max,
    }


async def rerender_chapter_prose(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    user_id: str | None = None,
) -> ChapterExecutionContextView:
    """重出正文层：丢掉现有正文，用**同一份场景 beat 清单**重新渲染。

    为什么需要它：闸门 409 的文案写着"可重出该层"，`route()` 也算得出 `narrator`，
    但 API 上只有 `refine` / `override-gate` / `commit-rollover` / `autopilot`。
    于是 C1_hook、C6_repeat、C11_style 这些"病灶在正文，beat 是好的"的失败，
    作者唯一能走的路是 override——把这次的质量反馈直接扔掉。

    和 refine 的分工：
        refine    在现有正文上改（换词、删句、压缩）——beat 不动
        rerender  丢掉现有正文，从 beat 重新写一遍——立场、结构、镜头都可以变

    和 Director 的分工：它**不**重新调用 Director，beats 原样保留。所以要改剧情
    走向，仍然走 blueprint / director；这里只重出"怎么写的"。
    """
    cache_key = f"{project_id}:{chapter_id}"
    ctx = _EXECUTION_STATE_CACHE.get(cache_key)
    if not ctx:
        await get_or_create_execution_context(session, project_id, chapter_id, user_id=user_id)
        ctx = _EXECUTION_STATE_CACHE[cache_key]

    if not (ctx.get("scene_summaries") or []):
        raise Conflict(
            "本章还没有场景 beat 清单，无法只重出正文：请先完成场景规划（重出 director 层）。"
        )

    # 保留旧正文：重出可能更差（模型这一次把比喻写得更多），作者要能比。
    previous = str(ctx.get("full_prose") or "")
    if previous.strip():
        ctx.setdefault("prose_history", []).append(previous)

    render_round = int(ctx.get("render_round") or 0) + 1
    ctx["render_round"] = render_round
    ctx["prose_rendered"] = False

    logger.info(
        "重出正文层（第 %s 次）：章节 %s / %s 个场景",
        render_round,
        chapter_id,
        len(ctx["scene_summaries"]),
    )

    await _render_chapter_prose(session, ctx, user_id=user_id)
    await _persist_checkpoint(session, project_id, chapter_id, ctx)
    return await get_or_create_execution_context(
        session, project_id, chapter_id, user_id=user_id
    )


async def render_chapter_prose_from_scenes(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    user_id: str | None = None,
    target_word_count: int | None = None,
    render_mode: str = "polish",
) -> dict[str, Any]:
    """V3 章节的整章成稿：排一个渲染任务，渲染器把场景摘要写成正文。

    `finalize_chapter_quality_gate` 早就这么做（摘要一次渲染成整章），但它把
    渲染、Reviewer、Editor、冷读者、定稿全串在一条请求里。作者想在「正文与
    校审」页先看一眼稿子再决定改哪里时，唯一的按钮是旧 beat 链路的渲染，
    而 V3 章节没有 beats 行，它只会回 `chapter has no Beats to render`。

    和旧渲染走同一个 `render_jobs` 队列与轮询接口（`job_type` 区分），原因：
    整章成稿一次要 30~60 秒，同步 HTTP 请求在慢模型上会撞客户端超时；作者刷新
    页面后也要能接回进度、能终止假死的任务。差别只在正文怎么生成——这里是
    导演台的场景摘要一次成稿，旧渲染是逐 beat 生成。
    """
    cache_key = f"{project_id}:{chapter_id}"
    ctx = _EXECUTION_STATE_CACHE.get(cache_key)
    if not ctx:
        await get_or_create_execution_context(session, project_id, chapter_id, user_id=user_id)
        ctx = _EXECUTION_STATE_CACHE[cache_key]

    if not (ctx.get("scene_summaries") or []):
        raise Conflict(
            "本章还没有场景摘要：请先在导演台推演完本章的几拍，再来渲染正文。"
        )
    if ctx.get("status") in ("finalized", "published"):
        raise Conflict("本章已定稿：要重写正文请先回滚，不要覆盖已封存的正文。")

    blueprint = ctx.get("blueprint")
    word_target = int(
        target_word_count
        or getattr(blueprint, "target_word_count", 0)
        or ctx.get("target_word_count")
        or 2500
    )
    ctx["target_word_count"] = word_target
    job_id = await render_service.start_scene_render_job(
        session,
        project_id,
        chapter_id,
        beats_total=len(ctx["scene_summaries"]),
        target_word_count=word_target,
        render_mode=render_mode,
    )
    return {
        "queued": True,
        "render_job_id": job_id,
        "beats_total": len(ctx["scene_summaries"]),
    }


async def _render_and_store_chapter_prose(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    user_id: str | None = None,
    target_word_count: int | None = None,
    render_mode: str = "polish",
) -> dict[str, Any]:
    """场景摘要 → 整章正文 → 当前版本。后台任务与同步路径共用。"""
    cache_key = f"{project_id}:{chapter_id}"
    ctx = _EXECUTION_STATE_CACHE.get(cache_key)
    if not ctx:
        await get_or_create_execution_context(session, project_id, chapter_id, user_id=user_id)
        ctx = _EXECUTION_STATE_CACHE[cache_key]
    if target_word_count:
        ctx["target_word_count"] = int(target_word_count)
    ctx["prose_rendered"] = False
    prose = await _render_chapter_prose(
        session, ctx, user_id=user_id, render_mode=render_mode
    )
    # 这一版还没过闸：与「一键精修」的中间稿同一个标记（`gate_status='draft'`），
    # 不能被下游当成已过闸的定稿版本。
    version = await _write_current_version(
        session, project_id, chapter_id, prose, gate_status="draft"
    )
    if version is None:
        raise Conflict("正文已渲染，但写入版本失败：请稍后重试，或直接点「定稿并入库」重试一次。")
    await _persist_checkpoint(session, project_id, chapter_id, ctx)
    return {
        "chapter_id": chapter_id,
        "chapter_version_id": str(version["id"]),
        "version": int(version["version"]),
        "word_count": int(version["word_count"] or count_words(prose)),
        "beats_total": len(ctx.get("scene_summaries") or []),
    }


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

    # 摘要先行：整章正文在这里**一次**渲染，之后的闸门/冷读者/入库全都拿到真正文。
    #
    # 为什么不逐回合渲染：逐回合是"边写边想"，第 2 次调用看不到第 1 次到底写了什么
    # 细节，于是"Turn2 捡到手表、Turn3 又捡一次"（2026-11-25 的成稿）。一次渲染时
    # 全部 beat 同时在上下文里，道具与动作的连续性由模型自己盯住。
    if ctx.get("scene_summaries") and not ctx.get("prose_rendered"):
        await _render_chapter_prose(session, ctx, user_id=user_id)

    full_text = ctx["full_prose"]
    blueprint: ChapterBlueprint = ctx["blueprint"]
    # 字数区间：Reviewer 用它补一条 C10_length，Editor 用它决定"还要写多少字"。
    # 以前只把字数当"客观指标"提示，谁都不判、也不改——短章节照样过闸。
    length_plan = await _length_plan_for(session, project_id, chapter_id, ctx)

    # 执行闭环质检与定向精修
    final_text, review_output, editor_result = await finalize_chapter_with_gate(
        session=session,
        chapter_text=full_text,
        contract=ctx.get("contract"),
        blueprint=blueprint,
        bible=ctx.get("bible"),
        kernel=ctx.get("kernel"),
        runtime_state=ctx.get("runtime_state"),
        user_id=user_id,
        max_edits=max_edits,
        pressure=blueprint.pressure,
        length_plan=length_plan,
        # 结构闸门通过后再做风格审计与精修。这扇门开在这里而不是新阶段里，
        # 是因为它需要的全部东西（正文 / 契约 / Bible / beats）这一行已经齐了。
        style_pass=True,
        chapter_type=getattr(blueprint, "chapter_type", "") or "mixed",
        beats=[
            beat.model_dump(mode="json") if hasattr(beat, "model_dump") else beat
            for scene in (ctx.get("scene_summaries") or [])
            for beat in (scene.get("beats") or [])
        ],
    )

    ctx["full_prose"] = final_text
    ctx["current_chars"] = count_words(final_text)
    ctx["current_hanzi"] = count_hanzi(final_text)
    ctx["review_result"] = review_output
    ctx["editor_result"] = editor_result

    # 方案 §十二：记录这次成稿用的是哪版基线 / 契约 / Bible / Director / 提示词。
    # 只记版本号与来源指针，**不**把风格报告正文塞进 ctx——ctx 会整份喂给下游
    # prompt，多一个字段就多一次 token 膨胀（旧版 style_samples 就是栽在这）。
    ctx["writing_context_version"] = {
        "writing_quality_baseline": BASELINE_VERSION,
        "contract_source": _source_version(ctx, "contract"),
        "bible_source": _source_version(ctx, "bible"),
        "director_source": _source_version(ctx, "blueprint"),
        "narrator_prompt": NARRATOR_PROMPT_VERSION,
        "style_auditor_prompt": STYLE_AUDITOR_PROMPT_VERSION,
        "style_editor_prompt": STYLE_EDITOR_PROMPT_VERSION,
        "final_reviewer_prompt": FINAL_REVIEWER_PROMPT_VERSION,
    }
    # 风格审校与精修的过程记录（方案 §十二）。存在独立键里，不进视图、
    # 也不进下游 prompt：视图每次轮询都会拉，正文副本会让它翻倍。
    ctx["style_audit_report"] = ctx.pop("_style_audit_report", None)
    ctx["style_editor_output"] = ctx.pop("_style_editor_output", None)
    ctx["final_review_result"] = ctx.pop("_final_review_result", None)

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
        draft_saved = bool(
            await _save_rejected_draft(
                session, project_id, chapter_id, final_text, review_output, ctx
            )
        )
        failed = [c.model_dump() for c in review_output.checks if not c.passed]
        draft_note = (
            "草稿已保留，可重出该层或人工放行。"
            if draft_saved
            else "草稿落库失败：正文仍在当前会话内存中，请不要关闭页面，"
            "先复制正文或重试保存，再考虑重出该层或人工放行。"
        )
        raise ConflictGateFailed(
            f"本章未通过质量闸门（清单 {len(failed)} 项未达标，病灶在 {review_output.route} 层；"
            f"冷读者判决 {cold.verdict}），{draft_note}",
            details={
                "verdict": review_output.verdict,
                "route": review_output.route,
                "failed_checks": failed,
                "must_add": review_output.rewrite_brief.get("must_add", []),
                "cold_reader": cold.model_dump(),
                "draft_saved": draft_saved,
                "override_endpoint": f"/api/projects/{project_id}/chapters/{chapter_id}/execution/override-gate",
            },
        )

    ctx["status"] = "finalized"
    ctx["gate_detail"] = _gate_detail(review_output, cold)
    # 通过的快照也要落库，否则重启后从 gate_detail 还原出来的是上一份失败报告。
    await _persist_gate_detail(session, chapter_id, review_output, cold)

    # 落库到 chapter_versions 与 chapters
    await _write_current_version(
        session, project_id, chapter_id, final_text, gate_status="passed"
    )

    # 自动执行终稿状态对账与跨章结算 (ChapterStateCommitter)
    try:
        await reconcile_and_commit_chapter(session, project_id, chapter_id, user_id=user_id)
    except Exception as exc:
        await session.rollback()
        logger.warning("finalize 自动触发对账结算异常: %s", exc)

    return await get_or_create_execution_context(session, project_id, chapter_id, user_id=user_id)


async def propose_style_edit_for_chapter(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    user_id: str | None = None,
) -> ChapterExecutionContextView:
    """统一编辑器的「AI 精修」：风格审计 → 按问题单精修，返回**建议稿**。

    与「AI 一键精修」(refine) 的区别：

    - refine 走 ChapterEditor，按 Reviewer 的未过项（含结构问题）全文重写，
      然后**立刻复检并落库**，作者看到的是已经变了的正文；
    - 这里走 Style Editor，只处理风格审计点名的引文，产物不落库，作者先在
      编辑框里对比、微调，再自己点保存（走 polish 的事实对账）。

    两条路径共用同一个编辑框，作者随时可以手改；「问题单」和「AI 建议稿」只是
    编辑框内容的两种来源。
    """
    cache_key = f"{project_id}:{chapter_id}"
    ctx = _EXECUTION_STATE_CACHE.get(cache_key)
    if not ctx:
        await get_or_create_execution_context(
            session, project_id, chapter_id, user_id=user_id
        )
        ctx = _EXECUTION_STATE_CACHE[cache_key]

    if not str(ctx.get("full_prose") or "").strip():
        raise Conflict("本章还没有正文，无法精修：请先渲染第 1 版正文。")
    if not ctx.get("prose_rendered", True):
        raise Conflict("本章当前只有场景摘要，正文还没渲染：请先渲染正文。")

    # 在途标记只覆盖**这一段模型调用**：落库不再是这里的责任，没必要把
    # 「正在出建议稿」占住 `_IN_FLIGHT_REFINES`，否则同时点「保存」会被误拦。
    if cache_key in _IN_FLIGHT_EDIT_PROPOSALS:
        raise Conflict("本章正在生成 AI 精修建议，请等这一轮跑完再点。")
    _IN_FLIGHT_EDIT_PROPOSALS.add(cache_key)
    try:
        beats = [
            beat.model_dump(mode="json") if hasattr(beat, "model_dump") else beat
            for scene in (ctx.get("scene_summaries") or [])
            for beat in (scene.get("beats") or [])
        ]
        proposal = await propose_style_edit(
            session,
            chapter_text=str(ctx["full_prose"]),
            contract=ctx.get("contract"),
            bible=ctx.get("bible"),
            kernel=ctx.get("kernel"),
            beats=beats or None,
            chapter_type=getattr(ctx.get("blueprint"), "chapter_type", "") or "mixed",
            user_id=user_id,
        )
        ctx["edit_proposal"] = proposal.model_dump(mode="json")
    finally:
        _IN_FLIGHT_EDIT_PROPOSALS.discard(cache_key)

    return await _execution_view(session, project_id, chapter_id)


async def refine_chapter_with_ai(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    user_id: str | None = None,
) -> ChapterExecutionContextView:
    """AI 一键精修：全文精修一次，然后**立刻复检**。

    与 `finalize_chapter_quality_gate` 的区别只有一处：**不看 route**。

    自动闭环在 `route=blueprint` 时会把稿子直接退回上游，因为 Editor 拿着正文
    补不出一场不存在的戏——这个判断对"无人值守"是对的。但作者点下「一键精修」
    的语义是"先让 AI 在现有正文里把问题都补掉，补不掉再说"，代价只是一次编辑
    调用。所以这里显式走 `full_repair=True`，让结构层的缺口也尝试补写。

    返回视图而不是抛 409：精修后的报告本身就是结果，前端要拿它刷新整块面板。
    只有"没有正文 / 没有待修问题"才抛 Conflict。
    """
    cache_key = f"{project_id}:{chapter_id}"
    # 一次精修要跑两次模型（编辑 + 复检），双击会让两次调用同时改同一份正文，
    # 后写的那次覆盖前一次的复检结果——最后留在界面上的可能是"改过但没复检"的稿子。
    if cache_key in _IN_FLIGHT_REFINES:
        raise Conflict("本章正在进行 AI 精修，请等这一轮跑完再点。")
    _IN_FLIGHT_REFINES.add(cache_key)
    try:
        return await _refine_chapter_impl(
            session, project_id, chapter_id, user_id=user_id
        )
    finally:
        _IN_FLIGHT_REFINES.discard(cache_key)


def _refine_guard(
    before_words: int, after_words: int, length_plan: dict[str, Any] | None
) -> str:
    """精修不许把稿子改得**更**不达标。返回拒绝原因，空串表示放行。

    这是从日志里长出来的一条：三轮精修两次把字数压到平台下限以下
    （2033→1781、2042→1920），而这一章本来就离目标差 750 字。全文重写没有
    "只改病灶"的约束，缩水几乎是必然——所以护栏必须放在代码里，而不是提示词里。
    """
    if not length_plan:
        return ""
    # 护栏和 C10 用同一对边界（目标 ±10%），否则会出现"闸门判超限、护栏放行"。
    target = int(length_plan.get("target_words") or 0)
    low = int(length_plan.get("accept_min") or 0)
    high = int(length_plan.get("accept_max") or 0)
    if low <= 0 or high <= 0:
        low, high = accept_band(target)
    if low <= 0:
        return ""
    if after_words < before_words and before_words < low:
        return (
            f"这一稿在需要扩写时反而短了（{before_words} → {after_words} 字，"
            f"可接受下限 {low}）"
        )
    if before_words >= low and after_words < low:
        return (
            f"这一稿跌破了可接受下限（{before_words} → {after_words} 字，下限 {low}）"
        )
    if high > 0 and before_words > high and after_words > before_words:
        return (
            f"这一稿在需要压缩时反而更长了（{before_words} → {after_words} 字，"
            f"上限 {high}）"
        )
    return ""


def _retry_without_length_regression(
    report: dict[str, Any], draft_text: str, edited_text: str
) -> tuple[str, dict[str, Any]] | None:
    """护栏拦下时，先摘掉「把字数推向错误方向」的编辑，再贴一次。

    护栏是**整稿级**的：一稿里五条编辑，只要两条插入让稿子变长，另外三条修对的
    去重编辑也会一起被丢掉，原稿原样写回。日志实证（2026-12-08 01:38 / 01:41）：
    两次精修都带着正确的 `C6_repeat` 修复，却因为夹着「补事件」的插入被整轮拒绝，
    作者连点四次，同一个重复一次都没修掉。

    只在**退回原稿方向**上做取舍，不会把稿子推得更偏：这一稿变长了就摘掉加长的，
    变短了就摘掉删字的。摘不干净时返回 None，交回原来的「整轮拒绝」。
    """
    from app.services.quality.edits import apply_edits, parse_edits, split_by_length

    parsed = report.get("parsed") or []
    if not parsed:
        return None
    edits, _errors = parse_edits({"edits": parsed})
    if not edits:
        return None
    before_words = count_words(draft_text)
    after_words = count_words(edited_text)
    longer, shorter, same = split_by_length(edits)
    if after_words > before_words:
        drop, keep = longer, [*same, *shorter]
    elif after_words < before_words:
        drop, keep = shorter, [*same, *longer]
    else:
        return None
    if not drop or not keep:
        return None
    result = apply_edits(draft_text, keep)
    if not result.applied:
        return None
    dropped = [
        {
            **edit.to_dict(),
            "skip_reason": (
                "会让正文离字数区间更远（本章已超上限，需变短）"
                if after_words > before_words
                else "会让正文离字数区间更远（本章低于下限，需变长）"
            ),
        }
        for edit in drop
    ]
    new_report = {
        **report,
        "edits": result.applied,
        "skipped": [*report.get("skipped", []), *result.skipped, *dropped],
        "applied_checks": result.applied_checks,
        "after_words": count_words(result.text),
        "length_trimmed": len(dropped),
    }
    return result.text, new_report


async def _refine_chapter_impl(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    user_id: str | None = None,
) -> ChapterExecutionContextView:
    """`refine_chapter_with_ai` 的实现体（在途标记由外层负责）。"""
    cache_key = f"{project_id}:{chapter_id}"
    ctx = _EXECUTION_STATE_CACHE.get(cache_key)
    if not ctx:
        await get_or_create_execution_context(
            session, project_id, chapter_id, user_id=user_id
        )
        ctx = _EXECUTION_STATE_CACHE[cache_key]

    if not str(ctx.get("full_prose") or "").strip():
        raise Conflict("本章还没有正文，无法精修：请先点「终审交付」渲染整章正文。")
    if not ctx.get("prose_rendered", True):
        raise Conflict("本章当前只有场景摘要，正文还没渲染：请先点「终审交付」。")

    review = _review_for_refine(ctx)
    failed = [c for c in (review.checks if review else []) if not c.passed]
    if review is None or not failed:
        raise Conflict(
            "当前没有待精修的问题：请先点「立即触发终审质检」拿到未过项。"
        )

    before_text = str(ctx["full_prose"])
    before_words = count_words(before_text)
    targeted = [c.check_id for c in failed]
    round_no = int(ctx.get("refine_round") or 0) + 1

    blueprint: ChapterBlueprint = ctx["blueprint"]
    length_plan = await _length_plan_for(session, project_id, chapter_id, ctx)
    context_summary = build_editor_context_summary(blueprint, ctx.get("bible"))

    def _result(**kwargs: Any) -> ChapterRefineResult:
        """把这一轮的公共字段（轮次 / 字数 / 病灶 / 走哪条路）一次填齐。"""
        base: dict[str, Any] = {
            "round": round_no,
            "before_words": before_words,
            "targeted_checks": targeted,
            "verdict_before": review.verdict,
            "mode": mode,
            "edits_applied": list(report.get("edits") or []),
            "edits_skipped": list(report.get("skipped") or []),
            "off_target": list(report.get("off_target") or []),
        }
        base.update(kwargs)
        return ChapterRefineResult(**base)

    # 1) 先走定点改写：模型只提交编辑清单，锚点之外的文字由 `apply_edits()` 逐字节保留。
    edited, report = await run_chapter_editor_edits(
        session,
        draft_text=before_text,
        review=review,
        context_summary=context_summary,
        length_plan=length_plan,
        user_id=user_id,
    )
    mode = "edits"

    # 2) 兜底：模型没给出可定位的编辑（弱模型常把 JSON 写成正文）。退回全文重写，
    #    但把"病灶外改动"算出来一并交给作者——那是全文重写的固有代价，不该隐藏。
    if not report.get("edits"):
        logger.info("一键精修：定点模式没有产出可用编辑，退回全文重写")
        mode = "whole_text"
        edited = await run_chapter_editor(
            session,
            draft_text=before_text,
            review=review,
            context_summary=context_summary,
            full_repair=True,
            length_plan=length_plan,
            user_id=user_id,
        )
        report = {
            "mode": mode,
            "edits": [],
            "skipped": list(report.get("skipped") or []),
            "off_target": off_target_changes(
                before_text, edited or "", [c.evidence for c in failed]
            ),
        }

    edited = (edited or "").strip()

    # 3) 护栏：精修不许把稿子改得**更**不达标。
    #    日志实证：三轮精修里两次把 2033→1781、2042→1920，跌破了平台下限 2000，
    #    而这一章本来就离目标差 750 字。全文重写没有"只改病灶"的约束，缩水是常态。
    guard = _refine_guard(before_words, count_words(edited), length_plan)
    if guard and mode == "edits":
        # 定点模式下，字数跑偏只可能来自那几条会加减字的编辑。先摘掉它们重贴
        # 一次，保住这一轮修对的病灶——整轮丢掉等于把正确修复一起作废。
        retry = _retry_without_length_regression(report, before_text, edited)
        if retry is not None:
            candidate, candidate_report = retry
            if not _refine_guard(before_words, count_words(candidate), length_plan):
                logger.info(
                    "一键精修触发护栏，已摘掉 %s 条改动字数的编辑后放行（%s → %s 字）",
                    candidate_report.get("length_trimmed", 0),
                    before_words,
                    count_words(candidate),
                )
                edited = candidate
                report = candidate_report
                guard = ""
    if guard:
        logger.warning("一键精修被护栏拦下：%s（保留原稿）", guard)
        ctx["refine_round"] = round_no
        ctx["refine_result"] = _result(
            changed=False,
            after_words=before_words,
            remaining_checks=targeted,
            verdict_after=review.verdict,
            guard=guard,
            note=(
                f"这一稿被护栏拦下：{guard}。原稿已保留，没有写回。"
                "可以再点一次；连续两轮被拦，说明病灶需要回上游重出，而不是继续改字。"
            ),
        )
        return await get_or_create_execution_context(
            session, project_id, chapter_id, user_id=user_id
        )

    if not edited or edited == before_text.strip():
        # 模型没产出改动：不许把原稿标成"已精修"，也不值得再花一次审查。
        ctx["refine_round"] = round_no
        ctx["refine_result"] = _result(
            changed=False,
            after_words=before_words,
            remaining_checks=targeted,
            verdict_after=review.verdict,
            note=(
                "精修没有产出改动（模型返回空、与原文相同，或锚点全部对不上），"
                "原稿已保留。可以再点一次；若仍无改动，说明病灶不在文字层，"
                "应按路由回上游重出。"
            ),
        )
        return await get_or_create_execution_context(
            session, project_id, chapter_id, user_id=user_id
        )

    ctx["full_prose"] = edited
    ctx["current_chars"] = count_words(edited)
    ctx["current_hanzi"] = count_hanzi(edited)

    # 再次校审：同一份蓝图、同一份契约，只换正文。
    new_review = await run_reviewer_v3(
        session,
        chapter_text=edited,
        blueprint=blueprint,
        contract=ctx.get("contract"),
        pressure=getattr(blueprint, "pressure", None),
        length_plan=length_plan,
        user_id=user_id,
    )

    # 复检本身没跑成（模型不可用）时，绝不能把 fail-closed 的 9 条"未过"写进报告：
    # 那会让作者以为精修把稿子改坏了，还会覆盖掉上一份真正有用的 gate_detail。
    review_failed = bool(new_review.checks) and all(
        str(c.evidence).startswith("（审查未完成") for c in new_review.checks
    )
    if review_failed:
        ctx["status"] = "needs_human"
        ctx["review_result"] = review  # 保留上一份有效报告
        ctx["refine_round"] = round_no
        ctx["refine_result"] = _result(
            changed=True,
            after_words=count_words(edited),
            remaining_checks=targeted,
            verdict_after="REVIEW_FAILED",
            note=(
                "精修改动已生成并写回正文，但复检没有跑成（模型不可用）。"
                "这不是稿子的问题：可以稍后再点一次精修触发复检，或先看下面的精修全文。"
            ),
        )
        return await get_or_create_execution_context(
            session, project_id, chapter_id, user_id=user_id
        )

    ctx["review_result"] = new_review

    cold = None
    if new_review.verdict == "PASS":
        # 冷读者是闸门的另一半：只让 Reviewer 过就交付，等于把"读者想不想看"
        # 这一票悄悄作废。只在复检通过时才跑，失败路径不浪费这次调用。
        cold = await run_cold_reader(
            session,
            chapter_text=edited,
            previous_tail=_previous_chapter_tail(ctx),
            user_id=user_id,
        )
        ctx["cold_reader"] = cold

    passed = new_review.verdict == "PASS" and (cold is None or cold.verdict == "PASS")
    remaining = [c.check_id for c in new_review.checks if not c.passed]
    # 只有未过闸分支会写这份精稿；其余分支保持 None，表示「这一轮没尝试落库」。
    rejected_draft_saved: bool | None = None

    if passed:
        # 复检通过 → 写成唯一的 current 版本，作者点「确认定稿」时 commit-rollover
        # 才找得到正文。**不自动对账**：精修是交付前的一步，入库该由作者确认。
        await _write_current_version(
            session,
            project_id,
            chapter_id,
            edited,
            gate_status="passed",
            chapter_status="reviewing",
        )
        ctx["status"] = "reviewed"
        note = "精修后复检全部通过（Reviewer + 冷读者），可以确认定稿。"
        # 通过的快照落库：重启后报告区不能还原成精修前那份失败清单。
        await _persist_gate_detail(session, chapter_id, new_review, cold)
    else:
        ctx["status"] = "needs_human"
        rejected_draft_saved = bool(
            await _save_rejected_draft(
                session,
                project_id,
                chapter_id,
                edited,
                new_review,
                ctx,
                gate_status="refined",
                cold=cold,
            )
        )
        if new_review.verdict == "PASS":
            note = (
                f"Reviewer 已全过，但冷读者判 {cold.verdict if cold else 'REJECT'}："
                "读者仍然不想点下一章。可以再精修一次，或按病灶回上游重出。"
            )
        else:
            note = (
                f"复检仍有 {len(remaining)} 项未过：{'、'.join(remaining)}。"
                "可以再点一次精修；连续两轮无改善时，说明病灶不在文字层。"
            )
        if rejected_draft_saved is False:
            note += (
                "注意：这份精稿落库失败，只存在于当前会话内存中，关闭页面后无法恢复，"
                "请先复制正文或重试保存。"
            )

    ctx["gate_detail"] = _gate_detail(new_review, cold)
    ctx["refine_round"] = round_no
    ctx["refine_result"] = _result(
        changed=True,
        after_words=count_words(edited),
        remaining_checks=remaining,
        verdict_after=new_review.verdict,
        cold_verdict=(cold.verdict if cold is not None else ""),
        rejected_draft_saved=rejected_draft_saved,
        note=note,
    )
    return await get_or_create_execution_context(
        session, project_id, chapter_id, user_id=user_id
    )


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
            # 摘要先行：正文还没渲染时，断点里存的是摘要。不存这两项，
            # 重启后会把摘要当成正文直接送进闸门。
            "scene_summaries": ctx.get("scene_summaries") or [],
            "prose_rendered": bool(ctx.get("prose_rendered", True)),
            "turn_history": ctx.get("turn_history") or [],
            "current_options": ctx.get("current_options") or [],
            # P2/P3：策略与锚点必须一起存。只存策略不存锚点，恢复后锚点窗口会
            # 按 `estimated_turns` 重算一遍，作者看到的余量会莫名其妙变一次。
            "chapter_strategy": ctx.get("chapter_strategy"),
            "anchor_pool": ctx.get("anchor_pool") or [],
            "strategy_options": ctx.get("strategy_options") or [],
            "strategy_source": ctx.get("strategy_source") or "derived",
            # 「待定策略」不再单独存：它是 (开关, strategy_source, 已演场数) 的
            # 纯函数，存一份只会和这三个来源漂移。旧断点里残留的键恢复时忽略。
            "status": ctx.get("status") or "in_progress",
            # 手动精修的轮次：重启后不该从"第 1 轮"重新数，否则作者会看到
            # 一个已经修过三轮的章节显示「第 1 轮」。
            "refine_round": int(ctx.get("refine_round") or 0),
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
        # 草稿区检查点：同一份状态也落进 `chapters.annotations.checkpoint`。
        #
        # 为什么两处都要：`chapter_execution_checkpoints` 按回合存历史（只保留
        # 本回合的恢复点），`annotations` 存**最新**一份，且与章节一起被读取——
        # 打开章节时只要一次查询就能知道「那一拍到哪了」，不必再按回合号去猜。
        await chapter_draft.persist(
            session, project_id, chapter_id, payload, commit=False
        )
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
    if state.get("scene_summaries"):
        ctx["scene_summaries"] = state["scene_summaries"]
        ctx["prose_rendered"] = bool(state.get("prose_rendered", False))
    if state.get("turn_history"):
        ctx["turn_history"] = state["turn_history"]
    if state.get("current_options"):
        ctx["current_options"] = state["current_options"]
    # 空列表是合法状态，不能用真值判断："全部路标已达成"时 pending 就是 []，
    # 真值判断会跳过恢复，于是初始化时播下的全量 pending 留在原地——界面上
    # 4 个路标同时出现在"已达成"和"推进中"两栏（第 3/3 回合时必现）。
    if isinstance(state.get("completed_waypoints"), list):
        ctx["completed_waypoints"] = state["completed_waypoints"]
    if isinstance(state.get("pending_waypoints"), list):
        ctx["pending_waypoints"] = state["pending_waypoints"]
    if state.get("chapter_strategy"):
        ctx["chapter_strategy"] = state["chapter_strategy"]
    if state.get("anchor_pool"):
        ctx["anchor_pool"] = state["anchor_pool"]
    if state.get("strategy_options"):
        ctx["strategy_options"] = state["strategy_options"]
    if state.get("strategy_source"):
        ctx["strategy_source"] = state["strategy_source"]
    # 旧断点里的 `strategy_pending_selection` 故意不恢复：它是派生值，恢复一份
    # 过期快照会让「已演过 2 场」的章节又被判成"待定策略"。
    if state.get("status"):
        ctx["status"] = state["status"]
    if state.get("refine_round"):
        ctx["refine_round"] = int(state["refine_round"])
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

    # 断点里的两张要素清单会**过期**：重排过计划之后，旧断点还揣着上一张卡的
    # `wp_2_1` 这类路标（新蓝图已经没有路标了）。直接恢复的后果是作者重排完
    # 打开章节，界面上又冒出三条早就不存在的路标——而且长得像"局面要素"。
    # 局面要素来自蓝图，是静态的；"碰过哪些"来自回合账本与运行态。两边都能
    # 重算，所以这里不信断点的副本，只把它当成"碰过哪些"的一条线索。
    # 必须放在 `runtime_state` 恢复之后：运行态里也记着哪几张已经落地。
    _resync_affordance_lists(ctx)

    logger.info(
        "checkpoint: 已从 Turn %s 恢复（正文 %s 字）",
        state.get("current_turn"),
        ctx.get("current_hanzi"),
    )
    return True


async def _persist_gate_detail(
    session: AsyncSession,
    chapter_id: str,
    review: Any,
    cold: Any = None,
) -> None:
    """把闸门快照写回 `chapters.gate_detail`。

    **通过也要写**。只写失败的话，重启后从 `gate_detail` 还原出来的永远是那份
    失败快照，界面会对一个已经通过的章节显示「N 项未过」——而 `review_result`
    只活在内存里，作者重启前根本看不出这个矛盾。
    """
    try:
        await session.execute(
            text(
                "UPDATE chapters SET gate_detail = CAST(:detail AS jsonb), updated_at = now() WHERE id = :cid"
            ),
            {
                "cid": chapter_id,
                "detail": json.dumps(_gate_detail(review, cold), ensure_ascii=False),
            },
        )
        await session.commit()
    except Exception as exc:  # noqa: BLE001
        await session.rollback()
        logger.warning("gate: 写 gate_detail 失败：%s", exc)


async def _save_rejected_draft(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    content: str,
    review: Any,
    ctx: dict[str, Any],
    *,
    gate_status: str = "rejected",
    cold: Any = None,
) -> bool:
    """未过闸的草稿落库：`is_current=false` + `gate_status`。

    为什么必须存：作者刚点了三四个回合，正文明明存在内存里，重开会话就没了——
    这比不过审更糟。`is_current=false` 保证它不会被当成定稿读出去。

    `gate_status` 默认 `rejected`（闸门自动闭环）；作者手动「一键精修」产生的稿子
    传 `refined`，版本历史里就能分清"机器判死的"和"作者让 AI 改过一轮的"。

    返回是否真的落库成功（失败已回滚）。调用方必须据此如实向作者报告，不许
    假定成功——以前这里吞异常返回 `None`，调用方写死 `draft_saved=True`，
    结果是草稿一次都没存住、界面还说「草稿已保留」。

    正文形参名叫 `content` 不叫 `text`：同名形参会遮蔽模块级导入的
    `sqlalchemy.text`，函数里的 `text("INSERT ...")` 会变成在对正文字符串
    做调用，直接抛 `'str' object is not callable`（2026-12-13 第 1 章实证，
    autopilot 409 前置的那条 warning 就是它）。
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
                VALUES (:cid, :pid, :ver, :content, :cnt, :sv, FALSE, :gate_status)
                """
            ),
            {
                "cid": chapter_id,
                "pid": project_id,
                "ver": next_ver,
                "content": content,
                "cnt": count_words(content),
                "sv": state_ver,
                "gate_status": gate_status,
            },
        )
        await session.execute(
            text(
                "UPDATE chapters SET gate_detail = CAST(:detail AS jsonb), updated_at = now() WHERE id = :cid"
            ),
            {
                "cid": chapter_id,
                "detail": json.dumps(_gate_detail(review, cold), ensure_ascii=False),
            },
        )
        await session.commit()
        return True
    except Exception:  # noqa: BLE001
        await session.rollback()
        # logger.exception 带堆栈：只记一行消息的话，下次有人再踩同类坑时无从定位。
        logger.exception(
            "gate: 保存未过闸草稿失败（已回滚；正文只存在于当前会话内存，重启后会丢）"
        )
        return False


def _gate_detail(review: Any, cold: Any = None) -> dict[str, Any]:
    """闸门结果的可读快照，写进 `chapters.gate_detail`。

    `failed_checks` 的每一项必须和 409 `GATE_FAILED` 的 `details` 同形
    （`CheckItem` 的字段），否则同一个字段会有两套结构：视图里读到一套、
    异常里读到另一套，前端只能二选一地渲染，选错就是
    「Objects are not valid as a React child」整页白屏。
    """
    brief = getattr(review, "rewrite_brief", {}) or {}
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
        "must_add": brief.get("must_add", []),
        # 三个清单都存：`gate_detail` 是重启后唯一能还原"该怎么改"的地方，
        # 只存 must_add 会让「一键精修」在重启后退化成只会补事件。
        "must_change": brief.get("must_change", []),
        "must_cut": brief.get("must_cut", []),
    }
    if cold is not None:
        detail["cold_reader"] = {
            "verdict": getattr(cold, "verdict", ""),
            "binge_intent": getattr(cold, "binge_intent", 0),
            "continue_after_300": getattr(cold, "continue_after_300", 0),
            "why": getattr(cold, "why", ""),
        }
    return detail


def _review_from_gate_detail(detail: Any) -> ChapterReviewOutputV3 | None:
    """把落库的 `chapters.gate_detail` 还原成一份「只含未过项」的 review。

    只能还原未过的项——`gate_detail` 不存 passed=true 的条目。这不影响用途：
    「一键精修」只需要知道"哪里不对、怎么改"，通过与否看 `verdict`。

    存在的理由：`review_result` 只活在内存 ctx 里，进程一重启就没了，而
    `gate_detail` 是落库的。没有这条还原，作者重启后再打开本章，报告区会退化成
    「立即触发终审质检」，连精修入口都没有。
    """
    if not isinstance(detail, dict):
        return None
    checks: list[CheckItem] = []
    for item in detail.get("failed_checks") or []:
        if isinstance(item, str):
            checks.append(CheckItem(check_id=item, passed=False))
            continue
        if not isinstance(item, dict):
            continue
        check_id = str(item.get("check_id") or "").strip()
        if not check_id:
            continue
        checks.append(
            CheckItem(
                check_id=check_id,
                question=str(item.get("question") or ""),
                passed=False,
                evidence=str(item.get("evidence") or ""),
                fix=str(item.get("fix") or ""),
            )
        )
    if not checks:
        return None
    verdict = str(detail.get("verdict") or "REWRITE")
    if verdict not in {"PASS", "REWRITE", "REJECT"}:
        verdict = "REWRITE"
    if verdict == "PASS":
        # 有未过项就不可能是 PASS。落库值与条目自相矛盾时，以条目为准。
        verdict = "REWRITE"
    return ChapterReviewOutputV3(
        verdict=verdict,
        checks=checks,
        rewrite_brief={
            "must_add": [str(x) for x in (detail.get("must_add") or [])],
            "must_change": [str(x) for x in (detail.get("must_change") or [])],
            "must_cut": [str(x) for x in (detail.get("must_cut") or [])],
        },
        route=str(detail.get("route") or ""),
    )


def _review_for_refine(ctx: dict[str, Any]) -> ChapterReviewOutputV3 | None:
    """取当前可用于精修的 review：内存优先，其次从 `gate_detail` 还原。"""
    review = ctx.get("review_result")
    if isinstance(review, ChapterReviewOutputV3):
        return review
    if isinstance(review, dict):
        try:
            return ChapterReviewOutputV3.model_validate(review)
        except Exception:  # noqa: BLE001
            pass
    return _review_from_gate_detail(ctx.get("gate_detail"))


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


async def prepare_chapter_cast(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    *,
    user_id: str | None = None,
) -> dict[str, Any]:
    """补全本章上场实体的演出卡（外貌 / 口吻 / 地点感官 / 道具外观）。

    这是「演出卡补全」的**手动出口**：新排的章在 `next_chapter` 里已经自动跑过一次，
    但已经开着的章（补全上线前就排好的局面卡）不会重排，导演台上的缺口提示会一直挂着。
    这个入口让作者就地补齐，不用为了补一句外貌去重排整章。

    补谁由蓝图决定：`involved_character_ids` / `_location_ids` / `_item_ids` 就是
    这一章真正上台的名单，与 `next_chapter` 走同一条路。旧快照没有这三个键，名单为空，
    `cast_for_chapter` 退回"核心档位"超集——补得比需要的多，但不会一章都不补。

    补完立刻刷新 ctx 里的 Bible——否则下一次读视图还是旧档案，缺口提示不消失，
    作者会以为按钮没生效。
    """
    from app.services import bible_store
    from app.services.cast_prep import ensure_cast_ready, only_ids_of

    cache_key = f"{project_id}:{chapter_id}"
    ctx = _EXECUTION_STATE_CACHE.get(cache_key)
    if not ctx:
        await get_or_create_execution_context(session, project_id, chapter_id, user_id=user_id)
        ctx = _EXECUTION_STATE_CACHE[cache_key]

    bible = ctx.get("bible")
    document = bible if isinstance(bible, dict) else getattr(bible, "__dict__", {})
    runtime = ctx.get("runtime_state")
    starting_state = (
        runtime.model_dump(mode="json") if hasattr(runtime, "model_dump") else runtime
    )
    blueprint = ctx.get("blueprint")

    report = await ensure_cast_ready(
        session,
        project_id,
        document=document,
        starting_state=starting_state,
        chapter_no=int(ctx.get("chapter_no") or 0),
        user_id=user_id,
        only_ids=only_ids_of(blueprint),
    )

    if report.get("written"):
        refreshed = await bible_store.load_document(session, project_id)
        if refreshed:
            ctx["bible"] = refreshed
    # 无论写没写，都把**当前**缺口回给前端。
    #
    # 以前只在 `written` 为真时才带这个键，于是"模型没给出可用内容""字段都是 id
    # 被过滤掉"这类情况会让前端拿不到新缺口，只能继续显示旧的那一份——作者点了
    # 按钮、弹了"已补齐"，提示却一直挂着，看上去像没生效。
    report["performance_gaps"] = _performance_gaps_view(ctx)
    return report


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

    # 0. 没有正文版本，就没有可结算的终稿。
    #
    # 这个入口同时被「跨章结算」和导演台的「定稿」按钮调用，但它从不写
    # chapter_versions——正文只活在内存 ctx 与断点里。于是「推演完直接点定稿」
    # 会把 chapters.status 改成 finalized，而正文与校审台一条正文都读不到，
    # 又因为 finalized 被判 immutable、渲染/校审按钮全灰（2026-11-26 第 1 章）。
    #
    # 结算的语义是「给已经定稿的正文对账」，不是「把没有正文的章节标成定稿」。
    # 所以在花一次 LLM 对账之前先确认正文在库里。
    current_version = await fetch_one(
        session,
        "SELECT id FROM chapter_versions WHERE chapter_id = :cid AND is_current LIMIT 1",
        cid=chapter_id,
    )
    if not current_version:
        # 没有 is_current 版本有两种完全不同的原因，必须分开说：
        #
        #   a) 一条版本都没有 → 真的还没渲染，去正文校审台；
        #   b) 有版本但都不是 current → 闸门判死，草稿是 `is_current=false` 落库的。
        #      这时建议作者"去重新渲染"是错的（正文明明在库里），他真正该做的是
        #      人工放行或先改掉未过项。以前两种情况共用一句"正文还没入库"，
        #      作者点「确认定稿并跨章」只看到一句指错方向的提示，像"没反应"。
        latest = await fetch_one(
            session,
            "SELECT version, gate_status FROM chapter_versions "
            "WHERE chapter_id = :cid ORDER BY version DESC LIMIT 1",
            cid=chapter_id,
        )
        if latest:
            gate_detail = ctx.get("gate_detail") or {}
            verdict = str(gate_detail.get("verdict") or "REJECT")
            failed = gate_detail.get("failed_checks") or []
            raise GateNotPassed(
                f"本章闸门判 {verdict}"
                f"{f'（{len(failed)} 项未过）' if failed else ''}，"
                f"草稿 v{latest['version']} 已保存但未置为定稿版本，不能直接跨章结算："
                "请先「人工放行」填写理由，或「AI 一键精修」把未过项改掉后重试。",
                details={
                    "verdict": verdict,
                    "version": int(latest["version"]),
                    "gate_status": latest.get("gate_status"),
                    "failed_checks": failed,
                    "route": gate_detail.get("route"),
                    "must_add": gate_detail.get("must_add") or [],
                    "override_endpoint": (
                        f"/api/projects/{project_id}/chapters/{chapter_id}"
                        "/execution/override-gate"
                    ),
                },
            )
        raise Conflict(
            "本章正文还没入库，无法结算定稿：请先在「正文与校审」完成渲染与校审，"
            "或在导演台点「终审交付」。"
        )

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
    #
    #    顺手把「这一幕走完了吗 / 这一卷毕业了吗」交给它判：它已经在读整章正文，
    #    多回答两个布尔值是零额外成本。单独再发一次调用既慢，又会出现两个模型
    #    对同一件事各说一套。判定结果只用来移动指针，不参与正文。
    arc_block, volume_block = "", ""
    try:
        from app.services import volume_state as volume_state_service

        arc_block, volume_block = await volume_state_service.committer_context(
            session, project_id
        )
    except Exception as exc:  # noqa: BLE001 - 拿不到指针就不判，不影响对账
        logger.warning("读取幕/卷指针失败（本次不做幕卷推进）：%s", exc)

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
        arc_block=arc_block,
        volume_block=volume_block,
    )

    # 2. 寻找下一章蓝图
    next_bp = await _find_next_chapter_blueprint(session, project_id, ctx["chapter_no"])

    # 3. 确定性 Commit 与 Rollover
    committed_state, snapshot_record, sandbox_record = commit_chapter_and_rollover(
        working_state=working_state,
        reconcile=reconciliation,
        next_chapter_blueprint=next_bp,
        sandbox=ctx.get("sandbox"),
    )

    # 3a. 本章有对手被打倒 / 甩掉：把它的 aftermath_hook 接进下一章的压力。
    #
    # 这是"压力不会断档"的机械实现：余波来自对手自己登记的那条失衡后果，
    # 不是导演台现场另刷一个反派。失败不阻断定稿——余波是叙事续航，不是正典前提。
    try:
        defeated = set(committed_state.world_snapshot.defeated_character_ids or [])
        if defeated:
            canon = await _pressure_canon_for(ctx, session, project_id, user_id)
            if canon is not None:
                aftermath = await activate_aftermath(
                    session,
                    project_id=project_id,
                    canon=canon,
                    defeated_ids=defeated,
                    chapter_no=int(ctx["chapter_no"]),
                    user_id=user_id,
                )
                if aftermath:
                    committed_state.world_snapshot.aftermath_pressures = [
                        aftermath["aftermath_hook"]
                    ]
                    snapshot_record["activated_aftermath"] = aftermath
    except Exception as exc:  # noqa: BLE001
        logger.warning("激活余波压力失败（不影响定稿）：%s", exc)

    # 4. 落库 snapshot_record 到 state_snapshots
    try:
        import json
        # 分支号必须跟 projects.current_branch 走：写死 1 会让回滚到新分支后
        # 的章节快照仍然落在主分支，实时状态与恢复都会读到错的状态。
        branch_row = await fetch_one(
            session,
            "SELECT current_branch FROM projects WHERE id = :pid",
            pid=project_id,
        )
        branch_no = int((branch_row or {}).get("current_branch") or 1)

        await session.execute(
            text(
                """
                INSERT INTO state_snapshots
                    (project_id, chapter_id, state_version, branch_no, snapshot, kind)
                VALUES
                    (:pid, :cid, :ver, :branch, CAST(:snap AS JSONB), 'chapter_finalize')
                ON CONFLICT (project_id, branch_no, state_version, kind)
                DO UPDATE SET snapshot = CAST(:snap AS JSONB)
                """
            ),
            {
                "pid": project_id,
                "cid": chapter_id,
                "ver": committed_state.state_version,
                "branch": branch_no,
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
                    # `EmergentKnowledgeGain` 的字段是 `fact_key` / `fact`，不是
                    # `knowledge_item`。旧代码在这里 AttributeError，被下面的
                    # `except Exception` 吞成一句 WARNING + rollback——于是
                    # canon_events 一条都没写，「正典与依赖」看板永远是空的，
                    # 而 chapters.status 照样被改成 finalized（2026-11-26）。
                    "content_ref": k.fact,
                    "fact_key": k.fact_key,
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

    # 4.3 沙盒结算：线索 / 时钟 / 触发器写回沙盒行。
    #
    # 结算结果也写进 `chapters.annotations`：换舞台与回滚都要能回答「这一章
    # 在舞台上留下了什么」，只活在内存里等于丢。
    if sandbox_record is not None and any(
        sandbox_record.get(key) for key in ("found_clues", "clock_events", "trigger_events")
    ):
        # 只有真的留下了痕迹才落库。空结算每次定稿都会写一遍同一份 `{}`，
        # 回滚读它时会把「什么都没发生」当成「回滚到这个点」，覆盖掉真正的
        # 权威状态——一份空记录比没有记录更糟。
        sandbox = ctx.get("sandbox")
        if sandbox is not None:
            try:
                await sandbox_store.save_sandbox(session, sandbox)
                await session.execute(
                    text(
                        "UPDATE chapters SET annotations = jsonb_set("
                        "COALESCE(annotations, '{}'::jsonb), '{sandbox_settlement}', "
                        "CAST(:rec AS jsonb), true) WHERE id = :cid"
                    ),
                    {
                        "cid": chapter_id,
                        "rec": json.dumps(sandbox_record, ensure_ascii=False),
                    },
                )
                await session.commit()
            except Exception as exc:  # noqa: BLE001
                await session.rollback()
                logger.warning("沙盒结算落库失败（正文已定稿，不影响章节状态）：%s", exc)

    # 5. 更新上下文
    ctx["runtime_state"] = committed_state
    ctx["reconciliation_result"] = reconciliation
    ctx["chapter_snapshot"] = snapshot_record
    ctx["is_committed"] = True
    ctx["sandbox_settlement"] = sandbox_record

    # 6. 草稿区收尾：把定稿现场写进 `annotations.final`，清掉候选稿检查点。
    #
    #    不清的话，重新打开这一章会把「定稿前最后一拍的候选选项」灌回 ctx，
    #    作者在已完成的章节里看到三个可以再选的方案。
    if session is not None:
        try:
            await chapter_draft.save_final(session, project_id, chapter_id, ctx)
        except Exception as exc:  # noqa: BLE001
            logger.warning("定稿现场落库失败（不影响章节状态）：%s", exc)

    # 7. 续排下一章：建书只排了当前章，这里必须保证「下一章」真的存在。
    #
    #    用**刚刚提交的 Canon** 现场排——人还在哪、丢了什么、谁盯上了他，都在
    #    状态里。排不出来不阻断定稿（本章已经写完了），但要把原因写进视图，
    #    否则作者会以为「写完就没反应了」。
    #
    #    顺序很关键：**先移动幕/卷指针，再续排**。续排读的是 `current` 幕与
    #    `active` 卷；先排后移，新章会挂在刚刚结束的那一幕上，整卷错位一章。
    pointer_report: dict[str, Any] | None = None
    if session is not None:
        try:
            from app.services import volume_state as volume_state_service

            pointer_report = await volume_state_service.advance_after_chapter(
                session,
                project_id,
                chapter_no=int(ctx["chapter_no"]),
                arc_met=bool(reconciliation.arc_exit.met),
                arc_evidence=reconciliation.arc_exit.evidence,
                volume_graduated=bool(reconciliation.volume_graduated),
                volume_evidence=reconciliation.volume_evidence,
                summary=reconciliation.chapter_canon_summary,
                user_id=user_id,
            )
        except Exception as exc:  # noqa: BLE001 - 指针推进失败不该把定稿拖回去
            await session.rollback()
            logger.warning("幕/卷指针推进失败（本章已定稿，下次续排会重试）：%s", exc)

    next_chapter: dict[str, Any] | None = None
    if session is not None:
        try:
            from app.services.next_chapter import ensure_next_chapter

            next_chapter = await ensure_next_chapter(
                session, project_id, user_id=user_id
            )
        except Exception as exc:  # noqa: BLE001
            await session.rollback()
            logger.warning("下一章续排失败（不妨碍本章定稿）：%s", exc)
            next_chapter = {
                "created": False,
                "chapter_id": None,
                "chapter_no": None,
                "source": "error",
                "error": str(getattr(exc, "message", "") or exc),
            }

    view = await get_or_create_execution_context(
        session, project_id, chapter_id, user_id=user_id
    )
    # 续排结果与指针推进结果只是给页面看的附加信息：视图对象不认它时原样返回，
    # 不影响定稿。
    updates: dict[str, Any] = {}
    if next_chapter is not None:
        updates["next_chapter"] = next_chapter
    if pointer_report:
        updates["pointer_advance"] = pointer_report
    if updates and hasattr(view, "model_copy"):
        try:
            return view.model_copy(update=updates)
        except Exception:  # noqa: BLE001
            logger.warning("next_chapter: 视图无法附加续排结果，已忽略")
    return view


#: 巡航模式的选路次序。主线推进优先，纯调剂最后——没有人来挑的时候，
#: "把故事往前推"比"换个气氛"重要。同级按出场顺序，保证同一批选项每次选同一条。
_AUTOPILOT_STRATEGY_ORDER = (
    "advance_main",
    "conflict_escalation",
    "character_arc",
    "reversal",
    "foreshadow",
    "humor_relief",
)


def _autopilot_rank(option: Any) -> tuple[int, str]:
    stype = str(getattr(option, "strategy_type", "") or "")
    try:
        rank = _AUTOPILOT_STRATEGY_ORDER.index(stype)
    except ValueError:
        rank = len(_AUTOPILOT_STRATEGY_ORDER)
    return rank, str(getattr(option, "option_id", "") or "")


async def run_autopilot_chapter(    session: AsyncSession,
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

        # 选优：巡航模式没有人来挑方案，只能按「这条路的性质」排一个稳定顺序，
        # 再筛掉与本章已演过的拍字面重复的。
        #
        # 以前按 `scores` 四维打分求和——那套分数已经整体删掉了：它既是模型
        # 自评（不可信），又逼着模型在选前就替三条路各算一遍推演。现在只按
        # strategy_type 的主次排：主线推进优先，纯调剂最后。
        ledger = _beat_ledger_for(ctx)
        ranked = sorted(options, key=_autopilot_rank)
        chosen = None
        for cand in ranked:
            probe = Beat(
                turn_no=ctx["current_turn"],
                action=str(cand.action_intent or "").strip(),
            )
            if not probe.action or ledger.find_repeat(probe.action, exact_only=True) is None:
                chosen = cand
                break
        if chosen is None:
            chosen = ranked[0]
            logger.warning(
                "autopilot: 全部方案都与已演过的拍重复，仍取首选方案继续，避免巡航卡死"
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
