from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from typing import Any

from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.errors import (
    Conflict,
    HardValidationFailed,
    NotFound,
    RerollBudgetExhausted,
)
from app.core.model_config import model_config_manager
from app.db.session import SessionLocal, fetch_all, fetch_one
from app.schemas.contracts import CommitResult, CustomInput, DeltaDraft
from app.services import director_context, fake_llm
from app.services.analytics import record_event
from app.services.common import (
    clip_text,
    coerce_progress,
    json_dumps,
    normalize_knowledge_value,
    transaction,
    uuid_or_none,
)
from app.services.model_gateway import model_gateway
from app.services.state.enums import enum_item_errors
from app.services.state.field_dictionary import (
    CREATION_FIELDS,
    PROJECT_KEYED_ENTITIES,
    is_allowed_field,
)
from app.services.state.rules import RULE_TYPES, validate_action_contract
from app.services.state.service import commit_delta, result_for_delta
from app.services.state.state_view import load_state
from app.services.state.value_shape import coerce_value

logger = logging.getLogger("noveldirector.director")

#: PRD 7.3 六维评分与权重。权重之和为 1，总分因此落在 0-10。
SCORE_WEIGHTS: dict[str, float] = {
    "narrative_progress": 0.25,
    "emotion": 0.25,
    "character_arc": 0.15,
    "foreshadow_balance": 0.15,
    "pacing": 0.10,
    "novelty": 0.10,
}
SCORE_MAX = 10.0
RISK_MAX = 1.0

#: `choice_options.title` 是 VARCHAR(60)。标题来自模型输出，也来自状态里那些
#: 长度不可控的字符串（`threads.name` 常是模型写的整句），所以每个写入口都
#: 必须过一道裁剪：一个 61 字的标题会让**整轮选项** 500，而作者只看到一句
#: 「服务内部错误」。降级可以，但不能把整轮炸掉。
OPTION_TITLE_LIMIT = 60


def _clip(text: Any, limit: int = OPTION_TITLE_LIMIT) -> str:
    """压到列宽以内；超长时留一个省略号，而不是硬切。"""
    return clip_text(text, limit)


def _short_label(text: Any, limit: int = 14) -> str:
    """把一整句压成能塞进选项标题的短标签。

    `threads.name` 可能是「主线：某人在某地反复尝试改变结果……」这样的整句。
    直接拼进「推进「…」」会撑爆列宽，而且卡片上也读不出重点。优先取第一个分句
    （通常就是「主线」「调查某件事」这类短语），实在没有分句才裁剪。
    """
    cleaned = " ".join(str(text or "").split())
    if not cleaned:
        return ""
    for sep in ("：", "，", "；", "。", "、", ":", ",", ";", "."):
        # `split` 在分隔符不存在时返回整串——不先判存在，第一轮就会把带逗号的
        # 整句当成「第一个分句」返回。
        if sep not in cleaned:
            continue
        head = cleaned.split(sep, 1)[0].strip()
        if 2 <= len(head) <= limit:
            return head
    return _clip(cleaned, limit)


#: risk=1 时最多扣掉 2 分（满分的 20%）。PRD 只说「风险惩罚」，量级由实现定。
RISK_PENALTY_MAX = 2.0
WEIGHTS_VERSION = "prd-7.3-v1"

#: 分数缺失时的中性值。宁可给中性分也不要编一个高分。
NEUTRAL_SCORE = 6.0

#: 一次生成最多下发几个选项（PRD 15.6：每轮 3 个选项卡 + 1 个自定义输入框）。
MAX_OPTIONS = 3

#: 提交时按 `WHERE id = :eid` 直接定位、且没有「按名字/标题找回」兜底的实体类型。
#: 这些类型的 `entity_id` 必须是真 UUID，否则 asyncpg 会在绑定参数阶段报
#: `invalid input syntax for type uuid` → 500。
_ROW_ID_ONLY_ENTITY_TYPES = {
    "relationship",
    "foreshadow",
    "truth_fragment",
    "item_holding",
}

SCORE_LABELS = {
    "narrative_progress": "叙事推进",
    "emotion": "情绪强度",
    "character_arc": "人物弧光",
    "foreshadow_balance": "伏笔平衡",
    "pacing": "节奏适配",
    "novelty": "新颖度",
    "risk": "风险",
}

#: 试演缓存与 in-flight 合并（评审 §2.1：同一选项被预演三次，共 84 秒）。
#: FR-DIR-07 要求「试演不落库」，所以这是进程内缓存，不是表。
_PREVIEW_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_PREVIEW_CACHE_MAX = 512
_PREVIEW_INFLIGHT: dict[str, asyncio.Task[dict[str, Any]]] = {}


async def _project_intent(session: AsyncSession, project_id: str) -> dict[str, str]:
    """FR-DIR-13：作者意图 + 当前焦点，注入 Director 上下文（保存即生效，不升版）。"""
    row = await fetch_one(
        session,
        "SELECT author_intent, current_focus FROM projects WHERE id = :pid",
        pid=project_id,
    )
    return {
        "author_intent": (row or {}).get("author_intent") or "",
        "current_focus": (row or {}).get("current_focus") or "",
    }


def _intent_block(intent: dict[str, str]) -> str:
    lines: list[str] = []
    if intent.get("author_intent"):
        lines.append(f"【全书作者意图】{intent['author_intent']}")
    if intent.get("current_focus"):
        lines.append(f"【当前焦点】{intent['current_focus']}")
    return ("\n".join(lines) + "\n") if lines else ""


async def _session(session: AsyncSession, project_id: str, session_id: str) -> dict[str, Any]:
    row = await fetch_one(
        session,
        "SELECT * FROM director_sessions WHERE project_id = :pid AND id = :sid",
        pid=project_id,
        sid=session_id,
    )
    if not row:
        raise NotFound("director session not found", details={"session_id": session_id})
    return row


async def _ensure_directable(
    session: AsyncSession, project_id: str, chapter_id: str
) -> dict[str, Any]:
    chapter = await fetch_one(
        session,
        "SELECT id, status FROM chapters WHERE project_id = :pid AND id = :cid",
        pid=project_id,
        cid=chapter_id,
    )
    if not chapter:
        raise NotFound("chapter not found", details={"chapter_id": chapter_id})
    if chapter["status"] in {"finalized", "published"}:
        raise Conflict(
            "chapter is finalized; roll back before directing new state changes",
            details={"chapter_id": chapter_id, "status": chapter["status"]},
        )
    if chapter["status"] == "goal_reached":
        raise Conflict(
            "chapter goal is reached; render it or roll back before directing new options",
            details={"chapter_id": chapter_id, "status": chapter["status"]},
        )
    return chapter


async def create_session(
    session: AsyncSession, project_id: str, chapter_id: str, user_id: str
) -> dict[str, Any]:
    async with transaction(session):
        await _ensure_directable(session, project_id, chapter_id)
        # 章节单活会话不变量：开启新会话前，先清理本章历史遗留的未关闭会话
        await session.execute(
            text(
                "UPDATE director_sessions SET status = 'closed', closed_at = now() "
                "WHERE project_id = :pid AND chapter_id = :cid AND status = 'active'"
            ),
            {"pid": project_id, "cid": chapter_id},
        )
        project = await fetch_one(
            session, "SELECT state_version FROM projects WHERE id = :pid", pid=project_id
        )
        scene = await fetch_one(
            session,
            "SELECT id FROM scenes WHERE project_id = :pid AND chapter_id = :cid "
            "ORDER BY seq ASC LIMIT 1",
            pid=project_id,
            cid=chapter_id,
        )
        row = await fetch_one(
            session,
            """
            INSERT INTO director_sessions
                (project_id, chapter_id, scene_id, base_state_version, status)
            VALUES (:pid, :cid, :sid, :version, 'active')
            RETURNING *
            """,
            pid=project_id,
            cid=chapter_id,
            sid=str(scene["id"]) if scene else None,
            version=int(project["state_version"]),
        )
        await session.execute(
            text(
                "UPDATE chapters SET status = 'directing', updated_at = now() "
                "WHERE project_id = :pid AND id = :cid AND status IN ('outlined', 'ready_to_render')"
            ),
            {"pid": project_id, "cid": chapter_id},
        )
    return row


# ---------------------------------------------------------------------------
# 轮次（D4）：`turn_no` 是「生成批次」，`round_no` 才是作者看到的「推进轮」
# ---------------------------------------------------------------------------


#: 模型这次为什么没给出可用选项（`degraded` 只回答「是不是模型给的」，回答不了
#: 「模型到底怎么了」）。前端按这张表分文案：说「超时」和说「模型不可用」对作者
#: 是两回事——前者换个批次可能就好，后者点了也白点。
DROP_REASONS: dict[str, str] = {
    "llm_timeout": "模型这次超时了，没有在时限内写完全部选项",
    "llm_invalid_json": "模型写出的选项不是完整 JSON（通常在长提示下中途被截断或串了格式）",
    "llm_empty_output": "模型这次返回了空内容",
    "llm_all_options_filtered": "模型给出了选项，但全部被状态规则拦下，没有一条能落进世界状态",
    "llm_unusable_options": "模型这次确实写了内容，但写崩了（结构不成形），没有一条能用作选项",
    "llm_unavailable": "模型服务连不上或拒绝请求",
    "llm_refused": "模型这次回复的是一段说明，而不是选项",
}

#: `llm_error` 只是「异常」的兜底，不是判断依据：网关把底层异常重新抛出来时保留
#: 了类型（例如解析失败仍是 `JSONDecodeError`），这里按类型归到上面的口径上。
_EXCEPTION_REASONS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("Timeout",), "llm_timeout"),
    (("JSONDecodeError",), "llm_invalid_json"),
    (("Connect", "Network", "Connection"), "llm_unavailable"),
)


def _llm_reason(exc: BaseException | None) -> str:
    """把一次模型异常的裸露类名翻成作者能读懂的归因。"""
    if exc is None:
        return "llm_error"
    name = type(exc).__name__
    for needles, reason in _EXCEPTION_REASONS:
        if any(needle.lower() in name.lower() for needle in needles):
            return reason
    return "llm_error"


def _dropped_payload(title: str, violations: list[dict[str, Any]]) -> dict[str, Any]:
    """一条被硬过滤拦下的选项：留着标题和原因，往前端抽屉里送。

    以前 `dropped` 只在**模型层**丢选项时填，被状态规则拦下的选项只落了个
    `filtered_count`。于是「模型给了 3 个、拦下 3 个」和「模型一个没给」在页面上
    长得一样——一个说「模型不行」，另一个其实在说「本书的规则不让这样走」。
    """
    rules = sorted({str(v.get("rule")) for v in violations if v.get("rule")})
    return {
        "title": title,
        "reason": "filtered:" + (",".join(rules) or "unknown"),
        "rules": rules,
        "details": violations[:6],
    }


async def _open_turn(
    session: AsyncSession,
    project_id: str,
    session_id: str,
    idempotency_key: str,
    state_version: int,
    stage: str,
) -> dict[str, Any]:
    """为这一次生成开一个批次，并算出它属于第几轮推进。

    评审 §2.4：`turn_no` 原本记的是「生成过几次选项」，UI 却当轮次展示，
    于是「1 次提交 = 3 turn」。这里拆成两个字段：

    * `turn_no`：会话内单调递增的生成批次号（幂等键与选项归属用它）；
    * `round_no`：推进轮。只有上一批已提交/被拒时才 +1，所以「换一批」不会
      凭空多出一轮，而每次确认提交恰好 +1。

    并发保护：先对会话行 `FOR UPDATE`，两个并发的「生成选项」不会算出同一个
    `turn_no` 再撞唯一键。
    """
    await session.execute(
        text("SELECT id FROM director_sessions WHERE id = :sid FOR UPDATE"),
        {"sid": session_id},
    )
    latest = await fetch_one(
        session,
        "SELECT turn_no, round_no, stage FROM director_turns "
        "WHERE session_id = :sid ORDER BY turn_no DESC LIMIT 1",
        sid=session_id,
    )
    if not latest:
        turn_no, round_no = 1, 1
    else:
        turn_no = int(latest["turn_no"]) + 1
        round_no = int(latest.get("round_no") or 1)
        if latest["stage"] in {"committed", "rejected"}:
            round_no += 1

    return await fetch_one(
        session,
        """
        INSERT INTO director_turns
            (session_id, turn_no, round_no, stage, expected_state_version,
             idempotency_key, project_id)
        VALUES (:sid, :turn, :round, :stage, :version, :key, :pid)
        RETURNING *
        """,
        sid=session_id,
        turn=turn_no,
        round=round_no,
        stage=stage,
        version=state_version,
        key=idempotency_key,
        pid=project_id,
    )


async def _current_turn(
    session: AsyncSession,
    project_id: str,
    session_id: str,
    state_version: int,
    *,
    stage: str = "delta_validating",
) -> dict[str, Any]:
    """自定义推进挂在**当前轮**上，而不是新开一轮。

    自定义输入是一个「决策」，和点选选项同级；如果它自己开一轮，作者点一次
    自定义就会看到 Round 跳两格。
    """
    latest = await fetch_one(
        session,
        "SELECT * FROM director_turns WHERE session_id = :sid "
        "ORDER BY turn_no DESC LIMIT 1",
        sid=session_id,
    )
    if latest and latest["stage"] not in {"committed", "rejected"}:
        return latest
    return await _open_turn(
        session,
        project_id,
        session_id,
        f"custom-turn:{uuid.uuid4()}",
        state_version,
        stage,
    )


async def _advance_turn_stage(
    session: AsyncSession, turn_id: str | None, stage: str
) -> None:
    if not turn_id:
        return
    await session.execute(
        text("UPDATE director_turns SET stage = :stage WHERE id = :tid"),
        {"stage": stage, "tid": turn_id},
    )


async def _peek_round_no(session: AsyncSession, session_id: str) -> int:
    """下一次落库会落在第几轮。

    只用于给 usage/log 打标（评审 D6：成本要按轮汇总），不参与业务判断——
    自定义抽取必须在建 turn 之前调用模型，那时轮次号还没定下来。
    """
    row = await fetch_one(
        session,
        "SELECT round_no, stage FROM director_turns WHERE session_id = :sid "
        "ORDER BY turn_no DESC LIMIT 1",
        sid=session_id,
    )
    if not row:
        return 1
    current = int(row.get("round_no") or 1)
    return current + (1 if row.get("stage") in {"committed", "rejected"} else 0)


# ---------------------------------------------------------------------------
# 重 roll 预算（FR-DIR-06）
# ---------------------------------------------------------------------------


async def _consume_reroll_budget(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    scene_id: str | None,
) -> dict[str, Any]:
    """Charge one re-roll against the chapter/scene budget (PRD cost breaker).

    Counters live on `chapters` / `scenes` rather than on the session, so a
    second Director session on the same chapter cannot reset the budget.
    """
    chapter = await fetch_one(
        session,
        "SELECT id, reroll_count FROM chapters "
        "WHERE project_id = :pid AND id = :cid FOR UPDATE",
        pid=project_id,
        cid=chapter_id,
    )
    if not chapter:
        raise NotFound("chapter not found", details={"chapter_id": chapter_id})
    chapter_used = int(chapter["reroll_count"] or 0)
    if chapter_used >= settings.max_rerolls_per_chapter:
        logger.warning(
            "reroll budget exhausted chapter=%s used=%s limit=%s",
            chapter_id,
            chapter_used,
            settings.max_rerolls_per_chapter,
        )
        raise RerollBudgetExhausted(
            "chapter re-roll budget exhausted; pick an option or edit state instead",
            details={
                "scope": "chapter",
                "chapter_id": chapter_id,
                "reroll_count": chapter_used,
                "limit": settings.max_rerolls_per_chapter,
                "remaining": 0,
            },
        )

    scene_used: int | None = None
    if scene_id:
        scene = await fetch_one(
            session,
            "SELECT id, reroll_count FROM scenes "
            "WHERE project_id = :pid AND id = :sid FOR UPDATE",
            pid=project_id,
            sid=scene_id,
        )
        if scene:
            scene_used = int(scene["reroll_count"] or 0)
            if scene_used >= settings.max_rerolls_per_scene:
                logger.warning(
                    "reroll budget exhausted scene=%s used=%s limit=%s",
                    scene_id,
                    scene_used,
                    settings.max_rerolls_per_scene,
                )
                raise RerollBudgetExhausted(
                    "scene re-roll budget exhausted; pick an option or edit state instead",
                    details={
                        "scope": "scene",
                        "scene_id": scene_id,
                        "reroll_count": scene_used,
                        "limit": settings.max_rerolls_per_scene,
                        "remaining": 0,
                    },
                )
            await session.execute(
                text(
                    "UPDATE scenes SET reroll_count = reroll_count + 1 "
                    "WHERE project_id = :pid AND id = :sid"
                ),
                {"pid": project_id, "sid": scene_id},
            )

    await session.execute(
        text(
            "UPDATE chapters SET reroll_count = reroll_count + 1, updated_at = now() "
            "WHERE project_id = :pid AND id = :cid"
        ),
        {"pid": project_id, "cid": chapter_id},
    )
    return {
        "chapter_reroll_count": chapter_used + 1,
        "scene_reroll_count": (scene_used + 1) if scene_used is not None else None,
        "chapter_limit": settings.max_rerolls_per_chapter,
        "scene_limit": settings.max_rerolls_per_scene if scene_used is not None else None,
        "chapter_remaining": max(0, settings.max_rerolls_per_chapter - chapter_used - 1),
    }


# ---------------------------------------------------------------------------
# 评分（PRD 7.3）
# ---------------------------------------------------------------------------


def _as_float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def compose_scores(raw: dict[str, Any] | None, *, source: str) -> dict[str, Any]:
    """六维原始分 + 按 PRD 7.3 合成的总分。

    原始分与总分一起落库（`choice_options.scores`），权重版本也一起存——否则
    以后调权重就再也解释不清历史选项为什么是这个排序。
    """
    raw = raw or {}
    dims = {
        dim: round(_clamp(_as_float(raw.get(dim), NEUTRAL_SCORE), 0.0, SCORE_MAX), 2)
        for dim in SCORE_WEIGHTS
    }
    risk = round(_clamp(_as_float(raw.get("risk"), 0.0), 0.0, RISK_MAX), 3)
    weighted = sum(dims[dim] * weight for dim, weight in SCORE_WEIGHTS.items())
    total = round(max(0.0, weighted - risk * RISK_PENALTY_MAX), 2)
    missing = [dim for dim in SCORE_WEIGHTS if dim not in raw]
    return {
        **dims,
        "risk": risk,
        "total": total,
        "scale": {"dimensions": SCORE_MAX, "risk": RISK_MAX},
        "weights": SCORE_WEIGHTS,
        "weights_version": WEIGHTS_VERSION,
        "source": source,
        "missing": missing,
    }


def _rule_template_scores(kind: str) -> dict[str, Any]:
    table = {
        "advance_main": {
            "narrative_progress": 8.6,
            "emotion": 7.0,
            "character_arc": 6.6,
            "foreshadow_balance": 6.8,
            "pacing": 7.6,
            "novelty": 6.4,
            "risk": 0.35,
        },
        "character_growth": {
            "narrative_progress": 6.4,
            "emotion": 8.8,
            "character_arc": 8.2,
            "foreshadow_balance": 6.6,
            "pacing": 7.2,
            "novelty": 6.8,
            "risk": 0.30,
        },
        "conflict_escalation": {
            "narrative_progress": 8.0,
            "emotion": 7.8,
            "character_arc": 6.2,
            "foreshadow_balance": 6.4,
            "pacing": 8.4,
            "novelty": 7.0,
            "risk": 0.70,
        },
        "reversal": {
            "narrative_progress": 6.8,
            "emotion": 8.0,
            "character_arc": 7.4,
            "foreshadow_balance": 8.6,
            "pacing": 6.6,
            "novelty": 8.2,
            "risk": 0.45,
        },
    }
    return compose_scores(table.get(kind, table["advance_main"]), source="rule_template")


# ---------------------------------------------------------------------------
# 规则模板选项（LLM 不可用时的显式降级，不再是默认路径）
# ---------------------------------------------------------------------------


def _option_specs(state: dict[str, Any], chapter: dict[str, Any]) -> list[dict[str, Any]]:
    """Build Director options from the current StateView.

    Everything here is derived from state + plan; no story-specific strings are
    hard-coded, so an onboarded project gets usable options on day one.

    这是**降级路径**：只在模型不可用、或模型返回的选项全部缺契约时使用，
    落库时 `choice_options.source = 'rule_template'`，UI 会打「规则选项」角标。
    它不再参与 LLM 选项的拼装（旧的 `baseline[i % len]` 按位兜底已删除——
    那会把「向某人交底」的文字配上「推进主线」的状态变更）。
    """
    chapter_no = int(chapter.get("chapter_no") or 1)
    chapter_title = str(chapter.get("title") or f"第{chapter_no}章")

    characters = state.get("characters", [])
    alive = [c for c in characters if c.get("status") == "alive"]
    protagonist = next((c for c in alive if c.get("role") == "protagonist"), None) or (
        alive[0] if alive else None
    )
    antagonist = next((c for c in alive if c.get("role") == "antagonist"), None)
    ally = next(
        (
            c
            for c in alive
            if protagonist and str(c.get("id")) != str(protagonist.get("id"))
        ),
        None,
    )
    protagonist_id = protagonist.get("id") if protagonist else None
    protagonist_name = (protagonist or {}).get("name") or "主角"
    antagonist_id = antagonist.get("id") if antagonist else None
    antagonist_name = (antagonist or {}).get("name") or "对手"

    open_threads = [
        t for t in state.get("threads", []) if t.get("state") not in {"closed", "abandoned"}
    ]
    main_thread = next((t for t in open_threads if t.get("type") == "main"), None) or (
        open_threads[0] if open_threads else None
    )
    main_thread_id = main_thread.get("id") if main_thread else None
    thread_name = (main_thread or {}).get("name") or chapter_title

    open_foreshadows = [
        f
        for f in state.get("foreshadows", [])
        if f.get("state") in {"planted", "reinforced", "misdirected"}
    ]
    relationship = next(
        (
            r
            for r in state.get("relationships", [])
            if protagonist_id
            and str(r.get("from_character")) == str(protagonist_id)
        ),
        (state.get("relationships") or [None])[0],
    )

    last_sort = max(
        [int(e.get("story_time_sort") or 0) for e in state.get("timeline", [])] or [0]
    )
    next_sort = last_sort + 1000

    base_contract = {
        "actors": [protagonist_id] if protagonist_id else [],
        "required_knowledge": [],
        "referenced_threads": [main_thread_id] if main_thread_id else [],
        "target_entities": (
            [{"type": "character", "id": protagonist_id}] if protagonist_id else []
        ),
        "rule_refs": ["character_alive", "thread_open"],
    }

    specs: list[dict[str, Any]] = []

    # 1) advance_main — always available when there is a protagonist and a thread.
    if protagonist_id and main_thread_id:
        specs.append(
            {
                "type": "advance_main",
                "title": f"推进「{_short_label(thread_name) or chapter_title}」",
                "description": (
                    f"{protagonist_name}直接推进「{chapter_title}」的核心目标，"
                    f"把「{thread_name}」往前推一步。"
                ),
                "risk_warning": "推进会消耗时间与筹码，留给其他线的余量变少。",
                "scores": _rule_template_scores("advance_main"),
                "items": [
                    {
                        "seq": 1,
                        "entity_type": "character_goal",
                        "field": "add",
                        "to_value": {
                            "character_id": protagonist_id,
                            "content": f"完成「{chapter_title}」的核心目标",
                            "horizon": "scene",
                            "priority": 2,
                        },
                        "reason": "主线推进",
                    },
                    {
                        "seq": 2,
                        "entity_type": "thread",
                        "entity_id": main_thread_id,
                        "field": "progress",
                        "to_value": min(1.0, round(float(main_thread.get("progress") or 0) + 0.1, 3)),
                        "reason": "主线推进",
                    },
                    {
                        "seq": 3,
                        "entity_type": "timeline",
                        "field": "add_event",
                        "to_value": {
                            "summary": f"{protagonist_name}推进「{thread_name}」。",
                            "story_time_sort": next_sort,
                            "chapter_no": chapter_no,
                            "loop_iteration": int(chapter.get("loop_iteration") or 1),
                        },
                        "reason": "主线推进",
                    },
                ],
                "action_contract": base_contract,
            }
        )

    # 2) character_growth — needs a second character to play against.
    if protagonist_id and relationship and ally is not None:
        ally_name = ally.get("name") or "同伴"
        specs.append(
            {
                "type": "character_growth",
                "title": f"向{ally_name}交底",
                "description": (
                    f"{protagonist_name}把已知的线索摊给{ally_name}，"
                    "换取对方的立场与情报。"
                ),
                "risk_warning": f"{ally_name}可能反过来利用这些信息，信任会被消耗。",
                "scores": _rule_template_scores("character_growth"),
                "items": [
                    {
                        "seq": 1,
                        "entity_type": "relationship",
                        "entity_id": relationship.get("id"),
                        "field": "affinity",
                        "to_value": min(100, int(relationship.get("affinity") or 0) + 10),
                        "reason": "角色关系推进",
                    },
                    {
                        "seq": 2,
                        "entity_type": "character",
                        "entity_id": protagonist_id,
                        "field": "current_emotion",
                        "to_value": {"label": "动摇"},
                        "reason": "角色成长",
                    },
                    {
                        "seq": 3,
                        "entity_type": "knowledge",
                        "entity_id": protagonist_id,
                        "field": "add",
                        "to_value": {
                            "fact_key": f"growth_ch{chapter_no}",
                            "fact": f"{ally_name}在第{chapter_no}章透露了一条关键信息。",
                            "known_at_chapter": chapter_no,
                            "known_at_loop": int(chapter.get("loop_iteration") or 1),
                            "retention": "persistent_across_loops",
                        },
                        "reason": "角色成长",
                    },
                ],
                "action_contract": base_contract,
            }
        )

    # 3) conflict_escalation — needs an antagonist.
    if protagonist_id and antagonist_id:
        items: list[dict[str, Any]] = [
            {
                "seq": 1,
                "entity_type": "world",
                "field": "plugin_state.danger_index",
                "to_value": 0.55,
                "reason": "冲突升级",
            },
            {
                "seq": 2,
                "entity_type": "character_goal",
                "field": "add",
                "to_value": {
                    "character_id": antagonist_id,
                    "content": f"阻止{protagonist_name}完成「{chapter_title}」",
                    "horizon": "mid",
                    "priority": 2,
                },
                "reason": "冲突升级",
            },
        ]
        if open_foreshadows:
            items.append(
                {
                    "seq": 3,
                    "entity_type": "foreshadow",
                    "entity_id": open_foreshadows[0].get("id"),
                    "field": "reinforce",
                    "to_value": {"chapter_no": chapter_no},
                    "reason": "冲突升级时强调伏笔",
                }
            )
        specs.append(
            {
                "type": "conflict_escalation",
                "title": f"逼{antagonist_name}先动手",
                "description": (
                    f"{protagonist_name}故意留下破绽，引{antagonist_name}提前出手。"
                ),
                "risk_warning": "冲突升级会波及无关的人，读者可能反感主角拿他人冒险。",
                "scores": _rule_template_scores("conflict_escalation"),
                "items": items,
                "action_contract": {
                    **base_contract,
                    "actors": [antagonist_id],
                    "target_entities": [{"type": "character", "id": antagonist_id}],
                    "rule_refs": [
                        "character_alive",
                        "thread_open",
                        "foreshadow_window",
                    ],
                },
            }
        )

    # 4) reversal — needs a second, still-open foreshadow to pay off differently.
    if protagonist_id and open_foreshadows and relationship:
        second = open_foreshadows[-1]
        specs.append(
            {
                "type": "reversal",
                "title": "换一条线查下去",
                "description": (
                    f"{protagonist_name}放弃正面推进，转而从"
                    f"「{str(second.get('content') or '那条伏笔')[:18]}」查起。"
                ),
                "risk_warning": "会把节奏从外部冲突拉回调查，部分读者可能觉得拖。",
                "scores": _rule_template_scores("reversal"),
                "items": [
                    {
                        "seq": 1,
                        "entity_type": "relationship",
                        "entity_id": relationship.get("id"),
                        "field": "affinity",
                        "to_value": min(100, int(relationship.get("affinity") or 0) + 12),
                        "reason": "反转：选择相信",
                    },
                    {
                        "seq": 2,
                        "entity_type": "foreshadow",
                        "entity_id": second.get("id"),
                        "field": "reinforce",
                        "to_value": {"chapter_no": chapter_no},
                        "reason": "反转前强调伏笔",
                    },
                    {
                        "seq": 3,
                        "entity_type": "character",
                        "entity_id": protagonist_id,
                        "field": "plugin_data.time_rewind_used",
                        "to_value": 1,
                        "reason": "反转：第一次主动使用底牌",
                    },
                ],
                "action_contract": base_contract,
            }
        )

    # 落库的 `source` 必须诚实：界面靠它给选项打「模板」角标，统计靠它算降级率。
    # 之前这里没写，`spec.get("source", "llm")` 兜成 'llm'，于是模板选项在库里
    # 和模型选项长得一模一样——作者以为自己在选模型给的方案。
    for spec in specs:
        spec["source"] = "rule_template"
        spec.setdefault(
            "dramatic_intent",
            {
                "dramatic_goal": spec.get("title", ""),
                "emotional_shift": "",
                "information_gap": "",
                "dialogue_subtext": spec.get("description", "")[:100],
                "forbidden_reveals": [],
            },
        )
    return specs


# ---------------------------------------------------------------------------
# 选项生成（D2：上下文补齐 + 契约由模型产出）
# ---------------------------------------------------------------------------

_OPTIONS_SYSTEM = (
    "你是商业网文导演节点（Director）。\n"
    "根据【当前状态】与本章目标，构思恰好 3 个彼此不同的剧情推进方案。\n"
    "硬性要求：\n"
    "1. 只输出 JSON：{\"options\": [...]}，不要任何解释或 Markdown 围栏。\n"
    "2. 每个方案必须自带 items（真正改变世界状态的明细，1-4 条）、action_contract"
    "（前置条件契约）与 dramatic_intent（戏剧冲突与潜台词意图）。缺契约或戏剧意图会被降级。\n"
    "3. items 的 entity_id 必须逐字取自【实体白名单】里的短代号（如 c1、t1、g1），"
    "不得编造，也不要写完整 UUID；"
    "entity_type.field 只能取【允许的组合】。\n"
    "4. action_contract 结构：{\"actors\":[角色代号], \"required_knowledge\":[], "
    "\"referenced_threads\":[剧情线代号], \"target_entities\":[{\"type\":\"...\",\"id\":\"代号\"}], "
    "\"rule_refs\":[...]}；required_knowledge 只能填【当前状态】中已知的事实 key。如果该事件是角色去'发现'新事实，required_knowledge 填空数组 []，不要填尚未发现的事实。rule_refs 只能取："
    + " / ".join(sorted(RULE_TYPES))
    + "。\n"
    "5. dramatic_intent 结构：{\"dramatic_goal\":\"戏剧冲突焦点与核心目的\",\"emotional_shift\":\"情绪转折曲线（如：意外->怀疑->克制）\","
    "\"information_gap\":\"信息差/认知不对称（如：谁知道什么、谁被瞒在鼓里）\",\"dialogue_subtext\":\"对话潜台词与行动掩饰\","
    "\"forbidden_reveals\":[\"本拍绝对禁止提前透露的秘密或事实\"]}。\n"
    "6. scores 六维（0-10）：narrative_progress 叙事推进、emotion 情绪强度、"
    "character_arc 人物弧光贴合、foreshadow_balance 伏笔平衡、pacing 节奏适配、"
    "novelty 新颖度；risk 是 0-1 的风险系数（越高扣分越多）。\n"
    "7. 必须基于【最近几轮已提交】与【上一批选项】：不要重复已经做过的事，"
    "也不要重复上一批的标题。\n"
    "8. 三个方案的类型尽量分散（advance_main / character_growth / "
    "conflict_escalation / reversal / foreshadow / relief_humor）。\n"
    "9. title 8-16 字，description 40-80 字，risk_warning 一句代价说明。\n"
    "10. to_value 的量纲：thread.progress 是 0-1 的小数（25% 写 0.25），"
    "goal.structural_progress 是 0-100 的数（25% 写 25）；timeline.add_event 与 "
    "knowledge.add 的 to_value 是对象，形状见【允许的 entity_type.field 组合】。"
)

_OPTION_SCHEMA_SAMPLE = """{
  "options": [
    {
      "type": "advance_main",
      "title": "试探对方虚实",
      "description": "主角在临时停留处向同行者试探口风，确认对方对现场异常的反应。",
      "risk_warning": "若盘问过深可能引起对方的怀疑与警惕。",
      "scores": {
        "narrative_progress": 8.0,
        "emotion": 7.0,
        "character_arc": 6.0,
        "foreshadow_balance": 6.0,
        "pacing": 7.0,
        "novelty": 6.0,
        "risk": 0.3
      },
      "items": [
        {
          "seq": 1,
          "entity_type": "character",
          "entity_id": "c1",
          "field": "current_emotion",
          "to_value": {"label": "警惕"},
          "reason": "试探对方时保持高度戒备"
        }
      ],
      "action_contract": {
        "actors": ["c1"],
        "required_knowledge": [],
        "referenced_threads": ["t1"],
        "target_entities": [{"type": "character", "id": "c1"}],
        "rule_refs": ["character_alive"]
      },
      "dramatic_intent": {
        "dramatic_goal": "试探对方",
        "emotional_shift": "警惕->掩饰",
        "information_gap": "主角知道秘密但对方不知情",
        "dialogue_subtext": "用家常话试探口风",
        "forbidden_reveals": ["本拍禁止提前揭示的秘密"]
      }
    }
  ]
}"""


def _build_options_tail_prompt(option_count: int, emphasize_shape: bool = False) -> str:
    """构建位于用户消息最末尾的硬性输出形状约束。

    实测表明（与 contract_constitution 经验一致）：本地模型（如 Qwen3.6-35B）
    在长提示词下若末尾写「请构思 3 个剧情选项：」，很容易被诱导直接输出裸数组或平铺 token 流；
    将缩进规整的 JSON 范式与结构硬约束放置于用户消息末尾，能从根源上防止模型结构写崩。
    """
    warning = (
        "注意：items 是一个数组，数组里每一条都必须是完整的 {...} 对象；"
        "不要把对象写成用逗号分隔的键值平铺串，不要把 { } 放进引号里。\n"
        if emphasize_shape
        else ""
    )
    return (
        f"\n\n## 最终指令与输出形状（必须严格遵守）\n\n"
        f"{warning}"
        f"请构思 {option_count} 个剧情选项：\n\n"
        f"【硬性格式要求】\n"
        f"1. 顶层必须是一个 JSON 对象：第一个非空白字符必须是 '{{'，最后一个非空白字符必须是 '}}'。\n"
        f"2. 严禁直接输出数组（绝不能以 '[' 开头），选项必须放在根对象的 \"options\" 字段中。\n"
        f"3. 每个选项的 items 必须是一个对象数组：数组里每一项必须是独立的 {{...}} 对象，包含 seq, entity_type, entity_id, field, to_value, reason 字段。\n"
        f"4. 绝不要把对象写成用逗号分隔的键值平铺串，绝不要把 '{{' 或 '}}' 放进引号中；键与值之间必须使用冒号 ':' 连接，绝不要使用逗号 ',' 代替冒号。\n"
        f"5. 每个选项必须包含完整的 action_contract 与 dramatic_intent 对象。\n"
        f"6. 只输出合法 JSON 文本，不要任何 Markdown 标记（如 ```json）或前后解释。\n\n"
        f"标准 JSON 输出格式范例（字段名与层级必须一致）：\n"
        f"{_OPTION_SCHEMA_SAMPLE}\n"
    )


def _resolve_knowledge(raw: Any, ref) -> list[Any]:
    """`required_knowledge` 里的 `character_id` 同样要换回真 UUID。

    非字典条目原样透传：`validate_action_contract` 本来就只处理字典条目，
    在这里改变形状会让「缺 fact_key」的报错变成「条目不是字典」。
    """
    if not isinstance(raw, list):
        return raw or []
    out: list[Any] = []
    for req in raw:
        if not isinstance(req, dict) or not req.get("character_id"):
            out.append(req)
            continue
        out.append({**req, "character_id": ref(req["character_id"], "character")})
    return out


def _normalize_contract(
    raw: Any, context: director_context.DirectorContext | None = None
) -> tuple[dict[str, Any] | None, list[str]]:
    """校验模型给的 action_contract。返回 (contract, errors)。

    契约是硬过滤的唯一依据（FR-DIR-03「不许仅凭 predicted_delta 反推前置条件」），
    所以这里不接受「缺字段就用默认值补齐」——缺就是缺，选项直接丢弃。

    `context` 用来把短代号（`c1`）换回真 UUID。换不回来的原样保留：硬过滤会把它
    判成「实体不存在」，这是降级，不是崩溃——绝不能让模型编的 id 直接进 SQL。
    """
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw.strip())
            if isinstance(parsed, dict):
                raw = parsed
        except Exception:
            pass
    if not isinstance(raw, dict) or not raw:
        return None, ["missing_action_contract"]
    errors: list[str] = []
    actors = raw.get("actors") or []
    threads = raw.get("referenced_threads") or []
    targets = raw.get("target_entities") or []
    rules = raw.get("rule_refs") or []
    if not isinstance(actors, list) or not isinstance(threads, list):
        errors.append("actors/referenced_threads must be arrays")
    if not isinstance(targets, list) or not isinstance(rules, list):
        errors.append("target_entities/rule_refs must be arrays")
    if errors:
        return None, errors
    unknown_rules = [r for r in rules if r not in RULE_TYPES]
    if unknown_rules:
        # 未知规则名不是「过滤失败」，是契约本身不成立：直接判该选项无效。
        return None, [f"unknown_rule_ref:{r}" for r in unknown_rules]

    def _ref(value: Any, entity_type: str) -> str:
        raw_ref = str(value)
        if context is None:
            return raw_ref
        return context.resolve(value, entity_type) or raw_ref

    return (
        {
            "actors": [_ref(a, "character") for a in actors if a],
            "required_knowledge": _resolve_knowledge(
                raw.get("required_knowledge"), _ref
            ),
            "referenced_threads": [_ref(t, "thread") for t in threads if t],
            "target_entities": [
                {
                    "type": str(t.get("type")),
                    # 单例实体没有 id：`{"type":"world","id":"g3"}` 里的 `g3`
                    # 是模型自己猜的代号，留着只会让硬过滤判「实体不存在」。
                    "id": ""
                    if str(t.get("type")) in PROJECT_KEYED_ENTITIES
                    else _ref(t.get("id"), str(t.get("type"))),
                }
                for t in targets
                if isinstance(t, dict)
                and (t.get("id") or str(t.get("type")) in PROJECT_KEYED_ENTITIES)
            ],
            "rule_refs": list(rules),
        },
        [],
    )


def _unflatten_token_stream(
    raw_list: list[Any],
) -> tuple[list[dict[str, Any]], dict[str, Any], list[dict[str, Any]]]:
    """从模型退化生成的平铺 token 流中解包出 items、extra_fields 与 extra_options。

    本地模型在注意力漂移或长生成时，可能会把 JSON 结构退化为扁平的逗号分隔 token 序列，
    例如 `[{"seq":1,...}, "{", "seq", 2, "entity_type", "character", ..., "action_contract", "{...}"]`。
    本函数恢复其中的对象结构，不丢弃模型已经构思好的状态变更。
    """
    items: list[dict[str, Any]] = []
    extra_fields: dict[str, Any] = {}
    extra_options: list[dict[str, Any]] = []

    cleaned_tokens: list[Any] = []
    for elem in raw_list:
        if isinstance(elem, str) and elem.strip() in {"{", "}", "[", "]", ","}:
            continue
        cleaned_tokens.append(elem)

    i = 0
    cur_item: dict[str, Any] = {}
    cur_opt: dict[str, Any] = {}

    item_keys = {"seq", "entity_type", "entity_id", "field", "to_value", "from_value", "reason"}
    opt_keys = {
        "type",
        "title",
        "description",
        "risk_warning",
        "scores",
        "items",
        "action_contract",
        "dramatic_intent",
    }

    while i < len(cleaned_tokens):
        token = cleaned_tokens[i]

        if isinstance(token, dict):
            if cur_item:
                items.append(cur_item)
                cur_item = {}
            if "title" in token and "description" in token:
                extra_options.append(token)
            else:
                items.append(token)
            i += 1
            continue

        if isinstance(token, str) and token.strip().startswith(("{", "[")):
            try:
                parsed = json.loads(token)
                if isinstance(parsed, dict):
                    if cur_item:
                        items.append(cur_item)
                        cur_item = {}
                    if "title" in parsed and "description" in parsed:
                        extra_options.append(parsed)
                    else:
                        items.append(parsed)
                    i += 1
                    continue
                elif isinstance(parsed, list):
                    if cur_item:
                        items.append(cur_item)
                        cur_item = {}
                    for sub in parsed:
                        if isinstance(sub, dict):
                            items.append(sub)
                    i += 1
                    continue
            except Exception:
                pass

        if isinstance(token, str) and i + 1 < len(cleaned_tokens):
            k = token.strip()
            v = cleaned_tokens[i + 1]

            if isinstance(v, str) and v.strip().startswith(("{", "[")):
                try:
                    v = json.loads(v)
                except Exception:
                    pass

            if k == "type" and isinstance(v, str) and v in {
                "advance_main",
                "character_growth",
                "conflict_escalation",
                "reversal",
                "foreshadow",
                "relief_humor",
            }:
                if cur_item:
                    items.append(cur_item)
                    cur_item = {}
                if cur_opt and cur_opt.get("title"):
                    extra_options.append(cur_opt)
                cur_opt = {"type": v}
                i += 2
                continue

            if cur_opt:
                if k in opt_keys:
                    cur_opt[k] = v
                    i += 2
                    continue

            if k in {"action_contract", "dramatic_intent"}:
                if cur_item:
                    items.append(cur_item)
                    cur_item = {}
                extra_fields[k] = v
                i += 2
                continue

            if k in item_keys:
                if k == "entity_type" and "entity_type" in cur_item:
                    items.append(cur_item)
                    cur_item = {}
                elif k == "seq" and "seq" in cur_item:
                    items.append(cur_item)
                    cur_item = {}
                cur_item[k] = v
                i += 2
                continue

        i += 1

    if cur_item:
        items.append(cur_item)
    if cur_opt and cur_opt.get("title"):
        extra_options.append(cur_opt)

    return items, extra_fields, extra_options


def _normalize_items(
    raw_items: Any,
    context: director_context.DirectorContext | None = None,
    extra_out: dict[str, Any] | None = None,
) -> list[dict[str, Any]] | None:
    """把模型给的 items 收敛成可落库的形状。

    `entity_id` 可能是短代号（`c1`），在这里换回真 UUID。换不回来的原样保留，
    交给硬过滤判「实体不存在」——模型编的 id 不能直接进 SQL。
    """
    if isinstance(raw_items, str):
        s = raw_items.strip()
        if s.startswith(('"[', "'[")) and s.endswith((']"', "]'")):
            try:
                s = json.loads(s)
            except Exception:
                pass
        try:
            parsed = json.loads(s)
            if isinstance(parsed, list):
                raw_items = parsed
            elif isinstance(parsed, dict):
                raw_items = [parsed]
        except Exception:
            pass

    if not isinstance(raw_items, list) or not raw_items:
        return None

    unflattened, extra_fields, extra_opts = _unflatten_token_stream(raw_items)
    if extra_out is not None:
        extra_out.update(extra_fields)
        if extra_opts:
            extra_out.setdefault("extra_options", []).extend(extra_opts)

    if not unflattened:
        return None

    items: list[dict[str, Any]] = []
    for index, item in enumerate(unflattened):
        if not isinstance(item, dict):
            continue
        entity_type = str(item.get("entity_type") or "")
        field = str(item.get("field") or "")
        raw_eid = item.get("entity_id") or ""
        str_eid = str(raw_eid).strip().lower()

        # 智能纠偏：针对模型常见的实体类型和字段对应偏差进行修复
        if not is_allowed_field(entity_type, field):
            if field in {"structural_progress"} or str_eid.startswith("g"):
                entity_type = "goal"
                if field == "progress":
                    field = "structural_progress"
            elif field in {"add_event"}:
                entity_type = "timeline"
            elif field in {"rule_exception"}:
                entity_type = "world"
            elif field in {"plant", "reinforce", "close"}:
                entity_type = "foreshadow"
            elif field in {"affinity", "relation_type"}:
                entity_type = "relationship"
            elif field in {"gain", "lose", "use", "destroy", "transfer"}:
                entity_type = "item_holding"
            elif str_eid.startswith("c") and field in {
                "status", "core_desire", "core_fear", "flaw", "current_emotion", "arc", "traits", "speech_style"
            }:
                entity_type = "character"
            elif str_eid.startswith("t") and field in {"state", "progress"}:
                entity_type = "thread"

        # 严格校验：若纠偏后仍不在词表中，跳过该条明细而不是全盘丢弃选项
        if not is_allowed_field(entity_type, field):
            continue

        raw_eid = (
            item.get("entity_id")
            or item.get("entity_key")
            or item.get("character_id")
            or item.get("character")
            or item.get("goal_id")
            or item.get("thread_id")
            or item.get("target_id")
            or item.get("target")
            or ""
        )
        entity_id = None
        if raw_eid:
            if context is not None:
                entity_id = context.resolve(raw_eid, entity_type) or str(raw_eid).strip()
            else:
                entity_id = str(raw_eid).strip()

        # 智能兜底推断：如果模型省略了 entity_id，根据实体类型与上下文推导
        if not entity_id and context is not None:
            if entity_type in {"character", "knowledge"}:
                entity_id = context.protagonist_id or (
                    context.whitelist.get("character")[0]["id"]
                    if context.whitelist.get("character")
                    else None
                )
            elif entity_type == "goal":
                entity_id = context.chapter_goal_id or (
                    context.whitelist.get("goal")[0]["id"]
                    if context.whitelist.get("goal")
                    else None
                )
            elif entity_type == "thread":
                entity_id = context.main_thread_id or (
                    context.whitelist.get("thread")[0]["id"]
                    if context.whitelist.get("thread")
                    else None
                )

        is_creation = (entity_type, field) in CREATION_FIELDS
        # 这几类的 entity_id 必须是**真实行 id**：提交时直接 `WHERE id = :eid`，
        # 提交路径也没有「按名字/标题找回」的兜底（只有角色/剧情线/目标有）。
        # 模型把角色代号写进 `relationship.affinity` 时（实测 turn 7：
        # `{"entity_type":"relationship","entity_id":"c1"}`），非 UUID 字符串会
        # 被 asyncpg 当场拒掉 —— invalid input syntax for type uuid → 500。
        # 宁可丢掉这一条明细，也不要让作者在「确认推进此步」才炸。
        if (
            entity_type in _ROW_ID_ONLY_ENTITY_TYPES
            and entity_id
            and uuid_or_none(entity_id) is None
        ):
            logger.warning(
                "Dropping item whose entity_id is not a row id: %s.%s id=%r",
                entity_type,
                field,
                entity_id,
            )
            continue
        if entity_type == "world":
            entity_id = None
        elif entity_type == "timeline" and field == "add_event":
            pass
        elif entity_type == "knowledge" and not entity_id:
            logger.warning("Dropping knowledge item missing character entity_id: %s", item)
            continue
        elif not entity_id and not is_creation:
            logger.warning("Dropping orphan item missing entity_id: %s.%s", entity_type, field)
            continue

        to_value = item.get("to_value")
        if isinstance(to_value, str) and to_value.strip().startswith(("{", "[")):
            try:
                to_value = json.loads(to_value.strip())
            except Exception:
                pass

        if entity_type == "knowledge" and field == "add":
            to_value = normalize_knowledge_value(to_value)
        elif field in {"progress", "structural_progress"}:
            # 两个同名字段两套量纲：`plot_threads.progress` 是 NUMERIC(4,3)（0~1），
            # `goals.progress` 是 NUMERIC(5,2)（0~100）。模型一律按百分数写，于是
            # thread 那条在 UPDATE 时抛 `numeric field overflow` → DBAPIError → 500
            # （2026-11-01 线上）。量纲在提示词里写清楚，在这里也兜住。
            to_value = coerce_progress(entity_type, to_value)
        # 列限制（VARCHAR 长度、SMALLINT 范围）在模型边界就收敛：选项一生成
        # 就是能落库的形状，作者不会在「确认推进此步」时才撞上长度错误。
        to_value, _ = coerce_value(entity_type, field, to_value)
        items.append(
            {
                "seq": int(item.get("seq") or len(items) + 1),
                "entity_type": entity_type,
                "entity_id": entity_id,
                "entity_key": item.get("entity_key") or None,
                "field": field,
                "from_value": item.get("from_value"),
                "to_value": to_value,
                "reason": (str(item.get("reason"))[:60] if item.get("reason") else None),
            }
        )
    return items if items else None


def _partial_dropped(got: int, repaired: bool, expected: int = MAX_OPTIONS) -> dict[str, Any]:
    """「这一批只交回 N/3 套」的记录。

    `repaired=True` 说明原文不合法、是网关把结构修回来之后才读到这些的——
    那和「模型自己只想了一个方向」不是一回事，文案必须分开。
    """
    return {
        "reason": "llm_output_partial",
        "detail": (
            f"模型输出结构损坏，补回括号后也只读到 {got}/{expected} 套"
            if repaired
            else f"模型这次只交回 {got}/{expected} 套"
        ),
        "recovered": got,
        "expected": expected,
    }


async def _generate_director_options_llm(
    session: AsyncSession,
    project_id: str,
    state: dict[str, Any],
    chapter: dict[str, Any],
    scene_id: str | None,
    intent: dict[str, str] | None = None,
    *,
    context: director_context.DirectorContext | None = None,
    round_no: int | None = None,
    user_id: str | None = None,
    option_count: int = MAX_OPTIONS,
    emphasize_shape: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], bool]:
    """让 Director 节点发散候选选项。返回 (可用选项, 被丢弃的选项, 模型是否写了内容)。

    与旧实现的差别：**选项的 items 与 action_contract 也由模型产出**。旧代码
    只取文案、状态变更永远来自模板，于是「点『向某人交底』却落了『推进主线』
    的三条 item」，而硬过滤校验的是模板契约 → `passed_filter` 对 LLM 选项恒真。

    `option_count` / `emphasize_shape` 是给「整批写崩之后的重试」用的：少要几个
    方案、把结构要求再说一遍，模型就更容易写出成形的对象。
    """
    chapter_no = chapter.get("chapter_no") or 1
    chapter_title = chapter.get("title") or f"第{chapter_no}章"
    goal_text = chapter.get("goal_text") or "推进核心大纲主线"

    ctx_block = (context.block() if context else "") + (
        director_context.whitelist_block(context) if context else ""
    )

    messages = [
        {"role": "system", "content": _OPTIONS_SYSTEM},
        {
            "role": "user",
            "content": (
                f"【当前章节】第{chapter_no}章《{chapter_title}》\n"
                f"【本章大纲目标】{goal_text}\n"
                + _intent_block(intent or {})
                + ctx_block
                + director_context.field_block()
                + _build_options_tail_prompt(option_count, emphasize_shape)
            ),
        },
    ]

    res = await model_gateway.invoke(
        node="director",
        task_name="构思剧情走向 (Director)",
        messages=messages,
        project_id=project_id,
        chapter_id=str(chapter.get("id")) if chapter else None,
        user_id=user_id,
        session=session,
        response_format="json_object",
        prompt_template="director_options",
        prompt_version="v2",
        round_no=round_no,
        max_tokens=16384,
        # 一批 3 个选项是本项目最长的模型输出，本地模型最容易在末尾断掉。
        # 允许救回已写完整的条目；剩下的按下面的 dropped 如实上报。
        json_repair=True,
    )
    raw_json = res.parsed_json
    llm_options: list[Any] = []
    if isinstance(raw_json, list):
        # `[{"option": {...}}, ...]` 是本地方模型抄提示词示例的常见外壳：
        # 每项只有 `option` 键，真正的方案在它里面。直接当选项用会让
        # `opt.get("title")` 恒为空 → 整批报 missing_title。
        llm_options = [
            item["option"] if isinstance(item, dict) and isinstance(item.get("option"), dict) else item
            for item in raw_json
        ]
    elif isinstance(raw_json, dict):
        llm_options = (
            raw_json.get("options")
            or raw_json.get("choices")
            or raw_json.get("items")
            or []
        )
    else:
        return [], [{"reason": "director_returned_no_json"}], False
    if not isinstance(llm_options, list):
        return [], [{"reason": "options_not_a_list"}], True

    specs: list[dict[str, Any]] = []
    dropped: list[dict[str, Any]] = []
    candidates = list(llm_options)

    for opt in candidates:
        if not isinstance(opt, dict):
            dropped.append({"reason": "option_not_an_object"})
            continue
        title = str(opt.get("title") or "").strip()
        opt_extras: dict[str, Any] = {}
        items = _normalize_items(opt.get("items"), context, extra_out=opt_extras)

        # 救援：若模型将 action_contract / dramatic_intent 扁平化混入了 items
        if not opt.get("action_contract") and opt_extras.get("action_contract"):
            opt["action_contract"] = opt_extras["action_contract"]
        if not opt.get("dramatic_intent") and opt_extras.get("dramatic_intent"):
            opt["dramatic_intent"] = opt_extras["dramatic_intent"]

        # 若在 items 序列中提取到额外 option，且候选数不足时补入
        if opt_extras.get("extra_options"):
            for extra_opt in opt_extras["extra_options"]:
                if isinstance(extra_opt, dict) and extra_opt not in candidates:
                    candidates.append(extra_opt)

        contract, contract_errors = _normalize_contract(
            opt.get("action_contract"), context
        )
        if not title:
            dropped.append({"reason": "missing_title"})
            continue
        if items is None:
            dropped.append({"title": title, "reason": "items_invalid_or_empty"})
            continue
        if contract is None:
            dropped.append({"title": title, "reason": ";".join(contract_errors)})
            continue
        dramatic_intent = opt.get("dramatic_intent")
        if isinstance(dramatic_intent, str):
            try:
                parsed_intent = json.loads(dramatic_intent.strip())
                if isinstance(parsed_intent, dict):
                    dramatic_intent = parsed_intent
            except Exception:
                pass
        if not isinstance(dramatic_intent, dict):
            dramatic_intent = {
                "dramatic_goal": _clip(title),
                "emotional_shift": "",
                "information_gap": "",
                "dialogue_subtext": str(opt.get("description") or "")[:100],
                "forbidden_reveals": [],
            }
        specs.append(
            {
                "type": str(opt.get("type") or "advance_main"),
                "title": _clip(title),
                "description": str(opt.get("description") or "")[:500],
                "risk_warning": (str(opt.get("risk_warning"))[:200] if opt.get("risk_warning") else None),
                "scores": compose_scores(opt.get("scores"), source="llm"),
                "items": items,
                "action_contract": contract,
                "dramatic_intent": dramatic_intent,
                "source": "llm",
            }
        )
        if len(specs) >= option_count:
            break

    # 少给了几套，必须说出来：界面拿到 1 个选项时，「模型只想了一个」和
    # 「模型想了 3 个、但输出坏了 2 个」是完全不同的两件事。以前这两种情况
    # 在 `director_turns` / `dropped` / 横幅里都没有区别——作者只会以为模型懒。
    if len(llm_options) < option_count:
        dropped.append(_partial_dropped(len(llm_options), res.json_repaired, option_count))
    return specs, dropped, bool(llm_options)


# ---------------------------------------------------------------------------
# 生成选项
# ---------------------------------------------------------------------------


def _sort_options(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    def total(row: dict[str, Any]) -> float:
        return _as_float((row.get("scores") or {}).get("total"), 0.0)

    return sorted(rows, key=total, reverse=True)


async def _bundle(
    session: AsyncSession,
    project_id: str,
    session_id: str,
    turn: dict[str, Any],
) -> dict[str, Any]:
    """统一响应体：选项 + 它们依据的版本 + 轮次（D4）。

    旧接口返回裸数组，前端只能拿父组件 prop 猜 `state_version`，于是乐观锁
    基准值是猜出来的——这是评审里最硬的一处错误。
    """
    rows = await fetch_all(
        session,
        "SELECT * FROM choice_options WHERE project_id = :pid AND turn_id = :tid "
        "ORDER BY created_at",
        pid=project_id,
        tid=str(turn["id"]),
    )
    passed = _sort_options([row for row in rows if row.get("passed_filter")])
    filtered = [row for row in rows if not row.get("passed_filter")]
    return {
        "options": passed,
        "filtered_count": len(filtered),
        "state_version": int(turn.get("expected_state_version") or 0),
        "round_no": int(turn.get("round_no") or 1),
        "turn_no": int(turn.get("turn_no") or 1),
        "turn_id": str(turn["id"]),
    }


async def generate_options(
    session: AsyncSession,
    project_id: str,
    session_id: str,
    user_id: str,
    idempotency_key: str | None = None,
    *,
    reroll: bool = False,
) -> dict[str, Any]:
    key = idempotency_key or f"opt:{uuid.uuid4()}"
    async with transaction(session):
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:pid))"), {"pid": project_id}
        )
        ds = await _session(session, project_id, session_id)
        if ds["status"] != "active":
            raise Conflict(
                "session is not active", details={"session_id": session_id, "status": ds["status"]}
            )
        await _ensure_directable(session, project_id, str(ds["chapter_id"]))
        existing_turn = await fetch_one(
            session,
            "SELECT * FROM director_turns WHERE session_id = :sid AND idempotency_key = :key",
            sid=session_id,
            key=key,
        )
        if existing_turn:
            shown = await fetch_one(
                session,
                "SELECT count(*) AS n FROM choice_options WHERE turn_id = :tid",
                tid=str(existing_turn["id"]),
            )
            if int((shown or {}).get("n") or 0) == 0:
                # A concurrent request with the same key is still waiting on the
                # model. Returning an empty bundle would look like "no options".
                raise Conflict(
                    "option generation for this idempotency key is still in progress",
                    details={"session_id": session_id, "turn_id": str(existing_turn["id"])},
                )
            return await _bundle(session, project_id, session_id, existing_turn)

        budget: dict[str, Any] | None = None
        if reroll:
            budget = await _consume_reroll_budget(
                session,
                project_id,
                str(ds["chapter_id"]),
                str(ds["scene_id"]) if ds.get("scene_id") else None,
            )

        state = await load_state(session, project_id)
        chapter = await fetch_one(
            session,
            """
            SELECT c.id, c.chapter_no, c.title, c.goal_id,
                   (SELECT current_loop FROM projects WHERE id = c.project_id) AS loop_iteration,
                   g.description AS goal_text, g.must_happen, g.completion_detail,
                   g.hook_type, g.promised_payoff
            FROM chapters c LEFT JOIN goals g ON g.id = c.goal_id
            WHERE c.project_id = :pid AND c.id = :cid
            """,
            pid=project_id,
            cid=str(ds["chapter_id"]),
        )
        chapter = chapter or {}
        turn = await _open_turn(
            session,
            project_id,
            session_id,
            key,
            int(state["state_version"]),
            "options_generated",
        )
        context = await director_context.build(
            session, project_id, session_id, state, chapter
        )
        intent = await _project_intent(session, project_id)
        scene_id = str(ds["scene_id"]) if ds.get("scene_id") else None

    # The model call happens outside the transaction: one round takes seconds to
    # tens of seconds and must not hold `pg_advisory_xact_lock` plus a pooled
    # connection (review P0-6). The turn row reserved above keeps the round
    # number and idempotency key stable while we wait.
    specs: list[dict[str, Any]] = []
    dropped: list[dict[str, Any]] = []
    #: 模型这一侧到底出了什么事（见 `DROP_REASONS`）。`degraded` 只说「现在的
    #: 选项卡不是模型给的」，说不清是超时、截断，还是模型给了但全被规则拦了——
    #: 而这三种情况下作者该做的事完全不同。
    degrade_reason: str | None = None
    is_fake = model_config_manager.get_config().provider == "fake"
    if is_fake:
        degrade_reason = "fake_provider"
    else:
        try:
            specs, dropped, saw_options = await _generate_director_options_llm(
                session,
                project_id=project_id,
                state=state,
                chapter=chapter,
                scene_id=scene_id,
                intent=intent,
                context=context,
                round_no=int(turn["round_no"]),
                user_id=user_id,
            )
        except Exception as exc:  # noqa: BLE001 - 模型失败要降级，但不能静默
            reason = _llm_reason(exc)
            degrade_reason = reason
            logger.warning(
                "Director option generation failed (%s); rule template fallback: %s",
                reason,
                exc,
            )
            dropped.append({"reason": reason})
            specs = []
        else:
            if not specs:
                # 模型写了东西，但一条都成不了形。实测（2026-11-14 turn 10）它把
                # items 写成了「键,值,键,值」的平铺串，17KB 里连一个完整对象都
                # 没有。这种情况**再问一次**，而且只问 1 个方案：结构负担小一半，
                # 通常这一次就能拿到能用的选项，比直接退回模板对作者有用得多。
                logger.warning(
                    "Director batch produced no usable option (saw_options=%s, dropped=%s); retrying with 1 option",
                    saw_options,
                    [d.get("reason") for d in dropped],
                )
                try:
                    specs, retry_dropped, _ = await _generate_director_options_llm(
                        session,
                        project_id=project_id,
                        state=state,
                        chapter=chapter,
                        scene_id=scene_id,
                        intent=intent,
                        context=context,
                        round_no=int(turn["round_no"]),
                        user_id=user_id,
                        option_count=1,
                        emphasize_shape=True,
                    )
                except Exception as exc:  # noqa: BLE001 - 重试也失败就走模板
                    reason = _llm_reason(exc)
                    degrade_reason = reason
                    logger.warning("Director retry failed (%s): %s", reason, exc)
                    dropped.append({"reason": reason})
                    specs = []
                else:
                    dropped = retry_dropped
                    if not specs:
                        # 两次都不成形：说清楚是「写崩了」而不是「什么都没写」。
                        degrade_reason = (
                            "llm_unusable_options" if saw_options else "llm_empty_output"
                        )
    # Flush the usage record the gateway wrote on this session before the write
    # transaction starts.
    await session.commit()

    async with transaction(session):
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:pid))"), {"pid": project_id}
        )
        degraded = not specs
        if degraded:
            # 真实模型两次都没给出可用选项就报错，让作者重试；不拿规则模板顶上，
            # 否则界面上会出现三张「和模型选项长得一模一样」的卡片。
            # 规则模板只留给 fake provider（端到端测试需要确定性选项）。
            if not is_fake:
                raise HardValidationFailed(
                    "本回合没有生成出可用选项"
                    f"（{degrade_reason or 'llm_all_options_filtered'}），请重试"
                )
            specs = _option_specs(state, chapter)[:MAX_OPTIONS]
            degrade_reason = degrade_reason or "fake_provider"
        await session.execute(
            text("UPDATE director_turns SET degrade_reason = :r WHERE id = :tid"),
            {"r": degrade_reason if degraded else None, "tid": turn["id"]},
        )
        await record_event(
            session,
            event_type="round_started",
            user_id=user_id,
            project_id=project_id,
            payload={
                "session_id": session_id,
                "round_no": int(turn["round_no"]),
                "turn_no": int(turn["turn_no"]),
                "state_version": int(state["state_version"]),
                "reroll": reroll,
                "degraded": degraded,
                "degrade_reason": degrade_reason,
                "dropped": len(dropped),
            },
        )

        for spec in specs:
            draft = {
                "source": "system_option",
                "chapter_id": str(ds["chapter_id"]),
                "scene_id": str(ds["scene_id"]) if ds.get("scene_id") else None,
                "summary": spec["description"],
                "items": spec["items"],
            }
            violations = await validate_action_contract(
                session, project_id, spec["action_contract"]
            )
            # 枚举字段写错值（如 status="Early-Appearance (提前登场)"）会在提交阶段
            # 炸在 UPDATE 上（DBAPIError → 500）。这里与契约违规同等对待：选项照样
            # 区分硬性拦截与软性提醒：
            # 硬拦截：角色死亡(character_alive)、枚举非法(enum_item_errors)、实体不存在等物理硬边界
            # 软提醒：认知不对称(character_knows)等，在探索未知或打探秘密时仅作风险提醒，不全盘拦截选项
            violations += enum_item_errors(spec["items"])
            hard_violations = [
                v for v in violations if v.get("rule") != "character_knows"
            ]
            passed = not hard_violations
            if hard_violations:
                dropped.append(_dropped_payload(spec["title"], hard_violations))
            row = await fetch_one(
                session,
                """
                INSERT INTO choice_options
                    (project_id, session_id, turn_id, scene_id, type, title, description,
                     predicted_delta, action_contract, dramatic_intent, risk_warning, scores,
                     passed_filter, filter_reason, source)
                VALUES
                    (:pid, :sid, :tid, :scene, :type, :title, :description,
                     CAST(:predicted AS JSONB), CAST(:contract AS JSONB), CAST(:dramatic AS JSONB), :risk,
                     CAST(:scores AS JSONB), :passed, :reason, :source)
                RETURNING *
                """,
                pid=project_id,
                sid=session_id,
                tid=turn["id"],
                scene=str(ds["scene_id"]) if ds.get("scene_id") else None,
                type=spec["type"],
                title=_clip(spec["title"]),
                description=spec["description"],
                predicted=json_dumps(draft),
                contract=json_dumps(spec["action_contract"]),
                dramatic=json_dumps(spec.get("dramatic_intent") or {}),
                risk=spec.get("risk_warning"),
                scores=json_dumps(spec["scores"]),
                passed=passed,
                reason=json_dumps(violations) if violations else None,
                source=spec.get("source", "llm"),
            )
            await record_event(
                session,
                event_type="option_shown",
                user_id=user_id,
                project_id=project_id,
                payload={
                    "session_id": session_id,
                    "turn_id": str(turn["id"]),
                    "turn_no": int(turn["turn_no"]),
                    "round_no": int(turn["round_no"]),
                    "option_id": str(row["id"]),
                    "option_type": spec["type"],
                    "passed_filter": passed,
                    "filter_rules": sorted({v.get("rule") for v in violations}),
                    "reroll": reroll,
                    "source": spec.get("source", "llm"),
                },
            )
        if reroll and budget is not None:
            await record_event(
                session,
                event_type="option_rerolled",
                user_id=user_id,
                project_id=project_id,
                payload={
                    "session_id": session_id,
                    "turn_id": str(turn["id"]),
                    "round_no": int(turn["round_no"]),
                    "option_count": len(specs),
                    **budget,
                },
            )
        bundle = await _bundle(session, project_id, session_id, turn)
        bundle["degraded"] = degraded
        bundle["degrade_reason"] = degrade_reason if degraded else None
        bundle["degrade_reason_text"] = (
            DROP_REASONS.get(degrade_reason or "") if degraded else None
        )
        bundle["dropped"] = dropped
        bundle["reroll_budget"] = budget
        return bundle


# ---------------------------------------------------------------------------
# 试演（FR-DIR-07）：缓存 + in-flight 合并 + 超时降级
# ---------------------------------------------------------------------------


def _cache_get(option_id: str) -> dict[str, Any] | None:
    entry = _PREVIEW_CACHE.get(option_id)
    if not entry:
        return None
    created, value = entry
    if time.monotonic() - created > settings.preview_cache_seconds:
        _PREVIEW_CACHE.pop(option_id, None)
        return None
    return value


async def _render_preview(
    session: AsyncSession,
    project_id: str,
    option: dict[str, Any],
    state: dict[str, Any],
    user_id: str | None = None,
) -> dict[str, Any]:
    title = option.get("title") or "选择"
    desc = option.get("description") or ""
    contract = option.get("action_contract") or {}
    intent = await _project_intent(session, project_id)

    messages = [
        {
            "role": "system",
            "content": (
                "你是商业网文共创系统的Actor（试演）节点。\n"
                "请根据作者选中的剧情推进方案，生成一段≤120字的角色微试演（关键动作/对话预演）。\n"
                "严格遵守出场角色的语言指纹与认知约束，严禁写大段旁白，不计入正文。"
            ),
        },
        {
            "role": "user",
            "content": (
                _intent_block(intent)
                + f"选项标题：{title}\n"
                f"选项描述：{desc}\n"
                f"动作契约：{json_dumps(contract)}\n"
                f"请生成≤120字的关键对话/动作预演片段："
            ),
        },
    ]

    res = await model_gateway.invoke(
        node="actor",
        task_name="剧情走向试演 (Actor)",
        messages=messages,
        project_id=project_id,
        user_id=user_id,
        session=session,
        prompt_template="actor_preview",
        prompt_version="v1",
        fallback_fn=(
            (lambda: fake_llm.preview_option(option, state))
            if model_config_manager.get_config().provider == "fake"
            else None
        ),
        round_no=option.get("round_no"),
    )
    return {"text": res.content, "cached": False, "degraded": False}


def _cache_put(option_id: str, value: dict[str, Any]) -> None:
    """Store a preview, evicting expired entries and enforcing a hard cap.

    The old cache was an unbounded process dict: a long-running server slowly
    accumulated every preview it ever rendered.
    """
    now = time.monotonic()
    for key, (created, _) in list(_PREVIEW_CACHE.items()):
        if now - created > settings.preview_cache_seconds:
            _PREVIEW_CACHE.pop(key, None)
    if len(_PREVIEW_CACHE) >= _PREVIEW_CACHE_MAX:
        oldest = min(_PREVIEW_CACHE.items(), key=lambda item: item[1][0])[0]
        _PREVIEW_CACHE.pop(oldest, None)
    _PREVIEW_CACHE[option_id] = (now, value)


async def preview_option(
    session: AsyncSession, project_id: str, option_id: str, user_id: str | None = None
) -> dict[str, Any]:
    """试演：同一选项只算一次（缓存 + in-flight 合并 + 超时降级）。

    评审 §2.1：同一个选项被预演三次、共 84 秒，而真正要落库的提交只花 0.1 秒。
    缓存放进程内是因为 FR-DIR-07 明确要求「试演不落库」。
    """
    cached = _cache_get(option_id)
    if cached:
        return {**cached, "cached": True}

    task = _PREVIEW_INFLIGHT.get(option_id)
    started = time.monotonic()
    round_no: int | None = None
    if task is None:
        option = await fetch_one(
            session,
            """
            SELECT o.*, t.round_no
            FROM choice_options o
            LEFT JOIN director_turns t ON t.id = o.turn_id
            WHERE o.project_id = :pid AND o.id = :oid
            """,
            pid=project_id,
            oid=option_id,
        )
        if not option:
            raise NotFound("option not found", details={"option_id": option_id})
        round_no = option.get("round_no")
        state = await load_state(session, project_id)

        async def _run() -> dict[str, Any]:
            # The task outlives the HTTP request when the preview times out, so
            # it must not touch the request-scoped session (already returned to
            # the pool by then). Open a dedicated short session instead.
            try:
                async with SessionLocal() as task_session:
                    result = await _render_preview(
                        task_session, project_id, option, state, user_id=user_id
                    )
                    await task_session.commit()
                _cache_put(option_id, result)
                return result
            finally:
                _PREVIEW_INFLIGHT.pop(option_id, None)

        task = asyncio.create_task(_run())
        _PREVIEW_INFLIGHT[option_id] = task

    try:
        result = await asyncio.wait_for(
            asyncio.shield(task), timeout=settings.preview_timeout_seconds
        )
    except TimeoutError:
        # 超时不取消任务：结果仍会落进缓存，作者点「重试」时立刻命中。
        await record_event(
            session,
            event_type="option_previewed",
            user_id=user_id,
            project_id=project_id,
            payload={
                "option_id": option_id,
                "round_no": round_no,
                "latency_ms": int((time.monotonic() - started) * 1000),
                "timeout": True,
            },
            commit=True,
        )
        return {
            "text": None,
            "cached": False,
            "degraded": True,
            "reason": "preview_timeout",
            "hint": "试演超时，可直接查看下方状态变更或稍后重试。",
        }

    latency_ms = int((time.monotonic() - started) * 1000)
    await record_event(
        session,
        event_type="option_previewed",
        user_id=user_id,
        project_id=project_id,
        payload={
            "option_id": option_id,
            "round_no": round_no,
            "latency_ms": latency_ms,
            "timeout": False,
        },
        commit=True,
    )
    return {**result, "latency_ms": latency_ms}


# ---------------------------------------------------------------------------
# 选择并提交
# ---------------------------------------------------------------------------


async def select_option(
    session: AsyncSession,
    project_id: str,
    session_id: str,
    option_id: str,
    user_id: str,
    *,
    expected_state_version: int | None = None,
    idempotency_key: str | None = None,
) -> CommitResult:
    ds = await _session(session, project_id, session_id)
    option = await fetch_one(
        session,
        "SELECT * FROM choice_options WHERE project_id = :pid AND session_id = :sid AND id = :oid",
        pid=project_id,
        sid=session_id,
        oid=option_id,
    )
    if not option:
        raise NotFound("option not found", details={"option_id": option_id})
    if not option["passed_filter"]:
        raise HardValidationFailed(
            "option did not pass the hard filter",
            details={"reason": option.get("filter_reason")},
        )
    if option.get("state_delta_id"):
        return await result_for_delta(session, project_id, str(option["state_delta_id"]))

    # 模板选项可以展示，但不能进正典。
    #
    # 模板选项（`source='rule_template'`）的文字是按当前状态套出来的通用句
    # （「X 在 Y 章透露了一条关键信息」），评分是固定常数，不含任何针对本章的
    # 判断。它一旦提交，就会写成 `state_deltas` / `delta_items`，再被派生进
    # BeatRenderSpec，最后被 Narrator 的「只呈现 facts_to_present」规则逼着写进
    # 正文——通用句就这样变成了故事事实。这与 `finalize` 拒绝降级正文是同一条
    # 原则：降级可以，不可逆的那一步必须拦住。
    #
    # `provider=fake` 是显式的模拟模式（测试与离线演示），整条链路都是模拟的，
    # 不适用这条限制。
    if (
        settings.director_block_template_commit
        and option.get("source") == "rule_template"
        and model_config_manager.get_config().provider != "fake"
    ):
        raise Conflict(
            "这批选项由状态规则模板兜底生成，不能写入正典。请「换一批」重新生成，"
            "或改用自定义输入。",
            details={
                "option_id": str(option["id"]),
                "source": "rule_template",
                "reason": "template_option_not_committable",
            },
        )

    turn = None
    if option.get("turn_id"):
        turn = await fetch_one(
            session,
            "SELECT id, round_no, turn_no, expected_state_version FROM director_turns "
            "WHERE id = :tid",
            tid=str(option["turn_id"]),
        )

    draft_data = dict(option["predicted_delta"])
    draft_data["source"] = "system_option"
    draft_data["option_id"] = str(option["id"])
    draft_data.setdefault("chapter_id", str(ds["chapter_id"]))
    draft = DeltaDraft(**draft_data)

    # 乐观锁基准：选项生成时的版本，而不是会话开启时的版本。旧代码用
    # `base_state_version`，第 2 轮起必然 409。
    lock_version = (
        expected_state_version
        if expected_state_version is not None
        else int((turn or {}).get("expected_state_version") or ds["base_state_version"])
    )
    await _advance_turn_stage(session, str(option["turn_id"]) if option.get("turn_id") else None, "delta_confirmed")
    result = await commit_delta(
        session,
        project_id,
        draft,
        user_id=user_id,
        expected_state_version=lock_version,
        idempotency_key=idempotency_key or f"select:{option_id}",
    )
    async with transaction(session):
        await session.execute(
            text("UPDATE choice_options SET is_chosen = TRUE, state_delta_id = :did WHERE id = :oid"),
            {"oid": option_id, "did": result.delta_id},
        )
        # 记录工作态明细（Chapter Working Deltas 沙盒记录）
        try:
            from app.services.working_state import (
                append_working_delta,
                get_or_create_working_session,
            )

            ws = await get_or_create_working_session(session, project_id, str(ds["chapter_id"]))
            await append_working_delta(
                session,
                str(ws["id"]),
                delta_draft=draft.model_dump(mode="json"),
                dramatic_intent=option.get("dramatic_intent") or {},
                source_option_id=str(option["id"]),
            )
        except Exception as exc:  # noqa: BLE001 - 沙盒记录失败不得阻断正典提交
            logger.warning("Failed to record into working session: %s", exc)

        await _advance_turn_stage(
            session,
            str(option["turn_id"]) if option.get("turn_id") else None,
            "committed",
        )
        await record_event(
            session,
            event_type="option_chosen",
            user_id=user_id,
            project_id=project_id,
            payload={
                "session_id": session_id,
                "option_id": str(option_id),
                "option_type": option.get("type"),
                "round_no": int((turn or {}).get("round_no") or 1),
                "state_version": result.state_version,
                "delta_id": str(result.delta_id),
                "idempotent_replay": result.idempotent_replay,
            },
        )
        await record_event(
            session,
            event_type="round_committed",
            user_id=user_id,
            project_id=project_id,
            payload={
                "session_id": session_id,
                "round_no": int((turn or {}).get("round_no") or 1),
                "option_id": str(option_id),
                "state_version": result.state_version,
                "chapter_goal_reached": result.chapter_goal_reached,
            },
        )
    return result


async def reroll_options(
    session: AsyncSession,
    project_id: str,
    session_id: str,
    user_id: str,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    return await generate_options(
        session,
        project_id,
        session_id,
        user_id,
        idempotency_key or f"reroll:{uuid.uuid4()}",
        reroll=True,
    )


# ---------------------------------------------------------------------------
# 自定义推进（D1）
# ---------------------------------------------------------------------------

_CUSTOM_SYSTEM = (
    "你是商业网文共创系统的 DeltaExtractor 节点。\n"
    "任务：把作者的一句推进意图，翻译成**最小**的 StateDelta（世界状态变更清单）。\n"
    "硬性要求：\n"
    "1. 只输出 JSON：{\"summary\": \"…\", \"items\": [...]}，不要解释。\n"
    "2. 作者的输入是**导演指令**（想要发生什么、气氛与节奏怎么走），不是角色台词。"
    "指令里的写作要求（「重点突出」「铺垫后续」「气氛与节奏」）不得写成任何状态值。\n"
    "3. 人物此刻想做什么用 entity_type=character_goal / field=add 表达，"
    "to_value={\"character_id\":\"c1\",\"content\":\"一句具体目标（≤30 字）\","
    "\"horizon\":\"scene|mid|long\",\"priority\":1-5}；"
    "**禁止把作者原话整段搬进 content**。\n"
    "4. entity_id 必须逐字取自【实体白名单】里的短代号（如 c1、t1），"
    "不得编造，也不要写完整 UUID；entity_type.field 只能取【允许的组合】。\n"
    "5. to_value 是变更后的值：character.current_emotion 是对象 "
    "{\"label\":\"一个词\",\"intensity\":0-1,\"cause\":\"为什么\"}；"
    "thread.progress 是 0-1 小数；goal.structural_progress 是 0-100；"
    "timeline.add_event 的 to_value 是对象 "
    "{\"summary\":\"…\",\"story_time_sort\":<比现有最大值更大的整数>,"
    "\"chapter_no\":<本章号>,\"loop_iteration\":1}。\n"
    "6. 最多 4 条 items。没有真正改变状态的指令，就只给一条 timeline.add_event。\n"
    '输出示例：{"summary":"主角核对了那件物品的来历","items":['
    '{"seq":1,"entity_type":"character_goal","field":"add","to_value":'
    '{"character_id":"c1","content":"查清那件物品的来历","horizon":"scene","priority":2},'
    '"reason":"作者指定行动"},'
    '{"seq":2,"entity_type":"timeline","field":"add_event","to_value":'
    '{"summary":"主角在现场核对了那件物品的来历","story_time_sort":9000,'
    '"chapter_no":1,"loop_iteration":1},"reason":"作者指定行动"}]}'
)


def _coerce_custom_payload(
    raw: Any,
    *,
    chapter_id: str,
    scene_id: str | None,
    context: director_context.DirectorContext | None = None,
) -> dict[str, Any]:
    """把模型输出收敛成 DeltaDraft 能接受的形状。

    容忍三种常见外壳（`{items}` / `{state_delta:{items}}` / `{delta:{items}}`），
    但**不容忍静默降级**：形状实在不对就抛 422，把原始输出放进 details。
    旧代码 `if "items" in res.parsed_json else fake_llm...` 会把一次 4.4 秒的
    真实调用悄悄丢掉，然后拿桩函数的结果落库（评审 §2.3）。
    """
    if not isinstance(raw, dict):
        raise HardValidationFailed(
            "DeltaExtractor 的输出不是 JSON 对象",
            details={"raw": raw},
        )
    body: Any = raw
    if "items" not in body:
        for key in ("state_delta", "delta", "draft", "data"):
            nested = body.get(key)
            if isinstance(nested, dict) and "items" in nested:
                body = nested
                break
    if "items" not in body:
        raise HardValidationFailed(
            "DeltaExtractor 的输出里没有 items",
            details={"raw": raw, "expected": "{items:[...]}"},
        )
    items = _normalize_items(body.get("items"), context)
    if items is None:
        raise HardValidationFailed(
            "DeltaExtractor 的 items 结构不合法",
            details={"raw": raw, "expected": "entity_type/field 必须在字段字典内"},
        )
    summary = str(body.get("summary") or "").strip()[:200]
    if not summary:
        summary = "作者自定义行动"
    payload = {
        "source": "custom_input",
        "chapter_id": chapter_id,
        "scene_id": scene_id,
        "summary": summary,
        "items": items,
    }
    try:
        DeltaDraft(**payload)
    except ValidationError as exc:
        raise HardValidationFailed(
            "DeltaExtractor 的输出不满足 DeltaDraft 契约",
            details={"raw": raw, "errors": exc.errors(include_url=False)},
        ) from exc
    return payload


def _contract_from_items(items: list[dict[str, Any]]) -> dict[str, Any]:
    """由 draft 反推真实契约（FR-DIR-03 的过滤依据）。

    `actors` 只取「行为主体」——current_emotion / core_desire 这类「他自己的状态」
    的归属角色，以及新建人物目标的归属人物。
    `status` 明确排除：把某人改成 dead 时，那个人不该被要求「还活着才能行动」。
    """
    actors: list[str] = []
    threads: list[str] = []
    targets: list[dict[str, str]] = []
    rules: set[str] = set()
    for item in items:
        entity_type = item.get("entity_type")
        entity_id = item.get("entity_id")
        field = item.get("field")
        if entity_type == "character" and entity_id:
            if field in {
                "current_emotion",
                "core_desire",
                "core_fear",
                "flaw",
                "speech_style",
            } or str(field or "").startswith("plugin_data."):
                actors.append(str(entity_id))
            targets.append({"type": "character", "id": str(entity_id)})
        elif entity_type == "character_goal":
            payload = item.get("to_value") if isinstance(item.get("to_value"), dict) else {}
            owner = entity_id or payload.get("character_id")
            if owner:
                actors.append(str(owner))
        elif entity_type == "thread" and entity_id:
            threads.append(str(entity_id))
            targets.append({"type": "thread", "id": str(entity_id)})
        elif entity_type in {
            "relationship",
            "foreshadow",
            "item_holding",
            "goal",
            "truth_fragment",
        } and entity_id:
            targets.append({"type": str(entity_type), "id": str(entity_id)})
        if entity_type == "foreshadow" and field == "reveal":
            rules.add("foreshadow_window")
        if entity_type == "item_holding" and field in {"use", "lose", "destroy", "transfer"}:
            rules.add("item_available")
    if actors:
        rules.add("character_alive")
    if threads:
        rules.add("thread_open")
    return {
        "actors": sorted(set(actors)),
        "required_knowledge": [],
        "referenced_threads": sorted(set(threads)),
        "target_entities": targets,
        "rule_refs": sorted(rules),
    }


def _human_preview(items: list[dict[str, Any]], summary: str) -> str:
    """自定义推进的「人话摘要」。不调用模型：draft 已经结构化，直接读字段。"""
    labels = {
        "current_emotion": "情绪变为",
        "core_desire": "核心欲望改为",
        "status": "状态变为",
        "progress": "进度推进到",
        "structural_progress": "完成度推进到",
        "add_event": "时间线新增",
        "reinforce": "强调伏笔",
        "reveal": "揭示伏笔",
        "affinity": "亲近度变为",
        "danger_index": "危险度变为",
        "add": "新增",
    }
    lines = [f"这一轮会发生：{summary}"]
    for item in items:
        label = labels.get(str(item.get("field")), str(item.get("field")))
        value = item.get("to_value")
        if isinstance(value, dict):
            value = (
                value.get("summary")
                or value.get("fact")
                or value.get("label")
                or value.get("content")
                or json_dumps(value)
            )
        lines.append(f"· {item.get('entity_type')}：{label} {str(value)[:60]}")
    return "\n".join(lines)


async def draft_custom_input(
    session: AsyncSession,
    project_id: str,
    session_id: str,
    payload: CustomInput,
    user_id: str,
) -> dict[str, Any]:
    """自定义推进第一步：抽取 → 校验 → 生成可确认的草案（不落状态）。"""
    ds = await _session(session, project_id, session_id)
    if ds["status"] != "active":
        raise Conflict("session is not active", details={"session_id": session_id})
    state = await load_state(session, project_id)
    chapter = await fetch_one(
        session,
        """
        SELECT c.id, c.chapter_no, c.title,
               (SELECT current_loop FROM projects WHERE id = c.project_id) AS loop_iteration,
               g.description AS goal_text, g.must_happen, g.completion_detail
        FROM chapters c LEFT JOIN goals g ON g.id = c.goal_id
        WHERE c.project_id = :pid AND c.id = :cid
        """,
        pid=project_id,
        cid=str(ds["chapter_id"]),
    )
    chapter = chapter or {}
    context = await director_context.build(
        session, project_id, session_id, state, chapter
    )
    intent = await _project_intent(session, project_id)

    messages = [
        {"role": "system", "content": _CUSTOM_SYSTEM},
        {
            "role": "user",
            "content": (
                _intent_block(intent)
                + f"【当前章节】第{chapter.get('chapter_no') or 1}章《{chapter.get('title') or ''}》\n"
                + f"【本章大纲目标】{chapter.get('goal_text') or '推进主线'}\n"
                + context.block()
                + director_context.whitelist_block(context)
                + director_context.field_block()
                + f"\n【作者输入】{payload.text.strip()}\n请输出 StateDelta 草案："
            ),
        },
    ]

    res = await model_gateway.invoke(
        node="delta_extractor",
        task_name="自定义剧情抽取",
        messages=messages,
        project_id=project_id,
        chapter_id=str(ds["chapter_id"]),
        user_id=user_id,
        session=session,
        prompt_template="custom_delta",
        prompt_version="v2",
        response_format="json_object",
        round_no=await _peek_round_no(session, session_id),
        fallback_fn=(
            (
                lambda: fake_llm.custom_delta(
                    payload.text,
                    state,
                    str(ds["chapter_id"]),
                    chapter_no=int(chapter.get("chapter_no") or 1),
                    loop_iteration=int(chapter.get("loop_iteration") or 1),
                )
            )
            if model_config_manager.get_config().provider == "fake"
            else None
        ),
    )

    draft_data = _coerce_custom_payload(
        res.parsed_json,
        chapter_id=str(ds["chapter_id"]),
        scene_id=str(ds["scene_id"]) if ds.get("scene_id") else None,
        context=context,
    )
    draft = DeltaDraft(**draft_data)
    contract = _contract_from_items([item.model_dump() for item in draft.items])
    violations = await validate_action_contract(session, project_id, contract)
    # 枚举取值不合法同样算硬校验失败：草案阶段就告诉作者，别等到提交时 500。
    violations += enum_item_errors([item.model_dump() for item in draft.items])
    preview = _human_preview([item.model_dump() for item in draft.items], draft.summary)

    async with transaction(session):
        turn = await _current_turn(
            session, project_id, session_id, int(state["state_version"])
        )
        option = await fetch_one(
            session,
            """
            INSERT INTO choice_options
                (project_id, session_id, turn_id, scene_id, type, title, description,
                 predicted_delta, action_contract, risk_warning, scores,
                 passed_filter, filter_reason, source)
            VALUES
                (:pid, :sid, :tid, :scene, 'advance_main', :title, :description,
                 CAST(:predicted AS JSONB), CAST(:contract AS JSONB), NULL,
                 CAST(:scores AS JSONB), :passed, :reason, 'custom')
            RETURNING *
            """,
            pid=project_id,
            sid=session_id,
            tid=turn["id"],
            scene=str(ds["scene_id"]) if ds.get("scene_id") else None,
            title=_clip("自定义：" + payload.text.strip()),
            description=payload.text.strip()[:500],
            predicted=json_dumps({**draft_data, "option_id": None}),
            contract=json_dumps(contract),
            scores=json_dumps(compose_scores(None, source="custom")),
            passed=not violations,
            reason=json_dumps(violations) if violations else None,
        )
    return {
        "option": option,
        "draft": {**draft_data, "option_id": str(option["id"])},
        "preview": preview,
        "violations": violations,
        "passed_filter": not violations,
        "state_version": int(state["state_version"]),
        "round_no": int(turn["round_no"]),
    }


async def commit_custom_option(
    session: AsyncSession,
    project_id: str,
    session_id: str,
    option_id: str,
    user_id: str,
    *,
    expected_state_version: int | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """自定义推进第二步：确认草案并落库（与系统选项走同一条提交路径）。"""
    ds = await _session(session, project_id, session_id)
    if ds["status"] != "active":
        raise Conflict("session is not active", details={"session_id": session_id})
    option = await fetch_one(
        session,
        "SELECT * FROM choice_options WHERE project_id = :pid AND session_id = :sid "
        "AND id = :oid AND source = 'custom'",
        pid=project_id,
        sid=session_id,
        oid=option_id,
    )
    if not option:
        raise NotFound("custom draft not found", details={"option_id": option_id})
    if not option["passed_filter"]:
        raise HardValidationFailed(
            "custom draft did not pass the hard filter",
            details={"reason": option.get("filter_reason")},
        )
    if option.get("state_delta_id"):
        return {
            "option": option,
            "commit": await result_for_delta(session, project_id, str(option["state_delta_id"])),
        }

    turn = None
    if option.get("turn_id"):
        turn = await fetch_one(
            session,
            "SELECT id, round_no, expected_state_version FROM director_turns WHERE id = :tid",
            tid=str(option["turn_id"]),
        )
    draft_data = dict(option["predicted_delta"])
    draft_data["source"] = "custom_input"
    draft_data["option_id"] = str(option["id"])
    draft_data.setdefault("chapter_id", str(ds["chapter_id"]))
    draft_data["user_custom_input"] = option.get("description")
    draft = DeltaDraft(**draft_data)

    lock_version = (
        expected_state_version
        if expected_state_version is not None
        else int((turn or {}).get("expected_state_version") or ds["base_state_version"])
    )
    result = await commit_delta(
        session,
        project_id,
        draft,
        user_id=user_id,
        expected_state_version=lock_version,
        idempotency_key=idempotency_key or f"custom:{option['id']}",
    )
    async with transaction(session):
        await session.execute(
            text(
                "UPDATE choice_options SET is_chosen = TRUE, state_delta_id = :did "
                "WHERE id = :oid"
            ),
            {"did": str(result.delta_id), "oid": option["id"]},
        )
        # 记录工作态明细（Chapter Working Deltas 沙盒记录）
        try:
            from app.services.working_state import (
                append_working_delta,
                get_or_create_working_session,
            )

            ws = await get_or_create_working_session(session, project_id, str(ds["chapter_id"]))
            await append_working_delta(
                session,
                str(ws["id"]),
                delta_draft=draft.model_dump(mode="json"),
                dramatic_intent=option.get("dramatic_intent") or {},
                source_option_id=str(option["id"]),
            )
        except Exception as exc:  # noqa: BLE001 - 同上，沙盒是旁路
            logger.warning("Failed to record custom into working session: %s", exc)

        await _advance_turn_stage(
            session,
            str(option["turn_id"]) if option.get("turn_id") else None,
            "committed",
        )
        await record_event(
            session,
            event_type="custom_input",
            user_id=user_id,
            project_id=project_id,
            payload={
                "session_id": session_id,
                "option_id": str(option["id"]),
                "round_no": int((turn or {}).get("round_no") or 1),
                "delta_id": str(result.delta_id),
                "state_version": result.state_version,
                "text_length": len(str(option.get("description") or "")),
                "item_count": len(draft.items),
            },
        )
        await record_event(
            session,
            event_type="round_committed",
            user_id=user_id,
            project_id=project_id,
            payload={
                "session_id": session_id,
                "round_no": int((turn or {}).get("round_no") or 1),
                "source": "custom",
                "state_version": result.state_version,
                "chapter_goal_reached": result.chapter_goal_reached,
            },
        )
    return {"option": option, "commit": result}


async def custom_input(
    session: AsyncSession,
    project_id: str,
    session_id: str,
    payload: CustomInput,
    user_id: str,
    *,
    expected_state_version: int | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """一步式自定义推进：抽取 + 校验 + 落库。

    保留它是因为脚本/测试需要一个原子入口；界面上走 draft → commit 两步，
    这样作者能先看到「这一轮会改什么」再决定（FR-DIR-05 的确认环节）。
    """
    drafted = await draft_custom_input(session, project_id, session_id, payload, user_id)
    if not drafted["passed_filter"]:
        raise HardValidationFailed(
            "自定义推进与硬规则冲突",
            details={
                "violations": drafted["violations"],
                "option_id": str(drafted["option"]["id"]),
                "draft": drafted["draft"],
            },
        )
    return await commit_custom_option(
        session,
        project_id,
        session_id,
        str(drafted["option"]["id"]),
        user_id,
        expected_state_version=expected_state_version,
        idempotency_key=idempotency_key,
    )


# ---------------------------------------------------------------------------
# 会话读取与收束
# ---------------------------------------------------------------------------


async def get_session_detail(
    session: AsyncSession, project_id: str, session_id: str
) -> dict[str, Any]:
    ds = await _session(session, project_id, session_id)
    turns = await fetch_all(
        session,
        "SELECT * FROM director_turns WHERE session_id = :sid ORDER BY turn_no",
        sid=session_id,
    )
    options = await fetch_all(
        session,
        "SELECT * FROM choice_options WHERE session_id = :sid ORDER BY created_at",
        sid=session_id,
    )
    return {"session": ds, "turns": turns, "options": options}


async def list_filtered_options(
    session: AsyncSession, project_id: str, session_id: str, limit: int = 20
) -> list[dict[str, Any]]:
    """被硬过滤掉的选项（PRD 15.6：不展示，但留「已过滤 N 项」入口可查原因）。"""
    await _session(session, project_id, session_id)
    return await fetch_all(
        session,
        "SELECT id, turn_id, type, title, description, filter_reason, passed_filter, created_at "
        "FROM choice_options WHERE session_id = :sid AND NOT passed_filter "
        "ORDER BY created_at DESC LIMIT :limit",
        sid=session_id,
        limit=limit,
    )


async def get_active_session(
    session: AsyncSession, project_id: str, chapter_id: str
) -> dict[str, Any]:
    """Returns the unfinished session for a chapter so the desk can restore it.

    PRD v1.3 §15.5 requires "切走再回，必须原样恢复": the session id, the round,
    the version the options were generated against and the options themselves are
    all persisted, so the UI does not have to ask the author to open a new
    session — and does not have to guess `state_version` either.
    """
    ds = await fetch_one(
        session,
        """
        SELECT * FROM director_sessions
        WHERE project_id = :pid AND chapter_id = :cid AND status = 'active'
        ORDER BY started_at DESC
        LIMIT 1
        """,
        pid=project_id,
        cid=chapter_id,
    )
    if not ds:
        return {
            "session": None,
            "options": [],
            "options_state_version": None,
            "turn_no": 0,
            "round_no": 0,
            "filtered_count": 0,
            "turn_id": None,
            "needs_options": False,
        }

    last_turn = await fetch_one(
        session,
        "SELECT id, turn_no, round_no, expected_state_version, stage FROM director_turns "
        "WHERE session_id = :sid ORDER BY turn_no DESC LIMIT 1",
        sid=str(ds["id"]),
    )
    goal = await fetch_one(
        session,
        """
        SELECT g.id, g.title, g.description, g.must_happen, g.structural_completion,
               g.completion_detail, g.hook_type, g.promised_payoff
        FROM chapters c
        JOIN goals g ON g.id = c.goal_id
        WHERE c.project_id = :pid AND c.id = :cid
        """,
        pid=project_id,
        cid=chapter_id,
    )
    if not last_turn:
        return {
            "session": ds,
            "options": [],
            "options_state_version": None,
            "turn_no": 0,
            "round_no": 1,
            "filtered_count": 0,
            "turn_id": None,
            "needs_options": True,
            "goal": goal,
        }

    project = await fetch_one(
        session, "SELECT state_version FROM projects WHERE id = :pid", pid=project_id
    )
    current_version = int((project or {}).get("state_version") or 0)

    if last_turn["stage"] in {"committed", "rejected"}:
        # 上一轮已经落库，它那批选项对新状态来说是过期证据，不能再拿来点选。
        # 直接告诉前端「该生成下一轮了」，并把乐观锁基准对齐到当前版本——
        # 旧实现回吐 `expected_state_version`（提交前的版本），一进页面就红条。
        return {
            "session": ds,
            "options": [],
            "options_state_version": current_version,
            "turn_no": int(last_turn["turn_no"]),
            "round_no": int(last_turn.get("round_no") or 1) + 1,
            "filtered_count": 0,
            "turn_id": None,
            "needs_options": True,
            "goal": goal,
        }

    bundle = await _bundle(session, project_id, str(ds["id"]), last_turn)
    return {
        "session": ds,
        "options": bundle["options"],
        "options_state_version": bundle["state_version"],
        "turn_no": bundle["turn_no"],
        "round_no": bundle["round_no"],
        "filtered_count": bundle["filtered_count"],
        "turn_id": bundle["turn_id"],
        "needs_options": not bundle["options"],
        # 刷新页面也要说清「为什么这批不是模型给的」：原因存在 turn 上，
        # 只落 analytics_events 的话过了保留期横幅就成了一句话也没有的警告。
        "degraded": bool(last_turn.get("degrade_reason")),
        "degrade_reason": last_turn.get("degrade_reason"),
        "degrade_reason_text": DROP_REASONS.get(last_turn.get("degrade_reason") or ""),
        "goal": goal,
    }


async def conclude_session(
    session: AsyncSession,
    project_id: str,
    session_id: str,
    user_id: str | None = None,
) -> dict[str, Any]:
    """手动收束：解锁渲染，但**不伪造完成度**。

    旧实现无条件写 `structural_completion = 1.0, progress = 100`，于是
    「开章 → 零提交 → 收束 → 渲染」全通，指标本身也被写脏（评审 P0-5）。
    现在只记一条显式越权痕迹 `completion_detail.manual_conclude`，真实完成度
    保持原值，渲染闸门把它当作「作者已确认」的放行条件。
    """
    async with transaction(session):
        ds = await _session(session, project_id, session_id)
        chapter_id = str(ds["chapter_id"])
        chapter = await fetch_one(
            session,
            "SELECT id, goal_id FROM chapters WHERE project_id = :pid AND id = :cid",
            pid=project_id,
            cid=chapter_id,
        )
        goal = None
        if chapter and chapter.get("goal_id"):
            goal = await fetch_one(
                session,
                "SELECT id, structural_completion, completion_detail FROM goals "
                "WHERE project_id = :pid AND id = :gid",
                pid=project_id,
                gid=str(chapter["goal_id"]),
            )
        detail = dict((goal or {}).get("completion_detail") or {})
        detail["manual_conclude"] = {
            "at": None,
            "by": user_id,
            "completion_at_time": float((goal or {}).get("structural_completion") or 0),
            "coverage_at_time": detail.get("must_happen_coverage"),
            "reason": "author_concluded_session",
        }

        await session.execute(
            text(
                "UPDATE director_sessions SET status = 'closed', closed_at = now() "
                "WHERE project_id = :pid AND chapter_id = :cid AND status = 'active'"
            ),
            {"pid": project_id, "cid": chapter_id},
        )
        await session.execute(
            text(
                "UPDATE chapters SET status = 'goal_reached', "
                "goal_reached_at = COALESCE(goal_reached_at, now()), updated_at = now() "
                "WHERE project_id = :pid AND id = :cid"
            ),
            {"pid": project_id, "cid": chapter_id},
        )
        if goal:
            await session.execute(
                text(
                    "UPDATE goals SET completion_detail = CAST(:detail AS JSONB), "
                    "updated_at = now() WHERE project_id = :pid AND id = :gid"
                ),
                {
                    "detail": json_dumps(detail),
                    "pid": project_id,
                    "gid": str(goal["id"]),
                },
            )
        return {
            "status": "goal_reached",
            "session_id": session_id,
            "chapter_id": chapter_id,
            "chapter_status": "goal_reached",
            "structural_completion": float((goal or {}).get("structural_completion") or 0),
            # 回传整条痕迹而不是 True：界面要显示「何时、由谁、当时完成度多少」。
            "manual_conclude": detail["manual_conclude"],
        }
