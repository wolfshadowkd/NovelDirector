"""Story Runtime：一个容器，两个状态模型。

    Story Runtime
      ├─ baseline（T=0，版本化、不可变）
      ├─ World State（角色能据此行动的事实：位置/伤势/持有物/认知/时间）
      └─ Narrative State（读者体验与作品结构：剧情线/弧光/伏笔/揭示/节奏）

边界只有一句话：**角色能据此行动 → World；读者体验 → Narrative。**

两条硬规则：
1. 基线写入后不再重新生成。之后任何时刻的状态都是 `project(baseline + Canon)`；
   循环重置、回退 24 小时都是同一个函数的不同参数，不是再写一份状态。
2. 快照只是缓存：带校验和、可由日志重建、永不手改。判定对不对永远回到
   基线 + 事件，不回到快照。

P0 只做「投影」：World State 读现有投影表（它们由 Canon 归约而来），
Narrative State 只吸收确定性事实与已记录的评审测量；Beat 依赖图、循环
携带策略、插件归约器在 P1/P2 接入同一个 `REDUCER_VERSION` 槽位。
"""

from __future__ import annotations

import json
import logging
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import Conflict, HardValidationFailed, NotFound
from app.db.session import fetch_all, fetch_one
from app.services.common import checksum, json_dumps, transaction
from app.services.state.state_view import load_state, snapshot_state

logger = logging.getLogger("noveldirector.runtime")

SCHEMA_VERSION = 1
REDUCER_VERSION = 1
#: 叙事归约器版本。改动 `build_narrative_projection` 的输出形状或取数窗口必须
#: 递增——否则老快照会被当成「同一套算法算出来的」，校验和失去意义。
#: 2：pacing 改为按章取最新一轮、不再截断到 12 条。
NARRATIVE_REDUCER_VERSION = 2

WORLD_KEYS = (
    "characters",
    "relationships",
    "knowledge",
    "holdings",
    "world",
    "timeline",
)
NARRATIVE_KEYS = (
    "threads",
    "foreshadows",
    "truth_fragments",
    "arcs",
    "revelations",
    "pacing",
)


def _as_int(value: Any, default: int = 0) -> int:
    try:
        if value is None:
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


def _iso(value: Any) -> Any:
    return value.isoformat() if hasattr(value, "isoformat") else value


# ---------------------------------------------------------------------------
# 投影：World / Narrative
# ---------------------------------------------------------------------------
def build_world_projection(state: dict[str, Any]) -> dict[str, Any]:
    """世界状态：只保留「角色能据此行动」的切片。"""
    world = {key: state.get(key) or ({} if key == "world" else []) for key in WORLD_KEYS}
    world["meta"] = {
        "state_version": _as_int(state.get("state_version")),
        "branch_no": _as_int(state.get("branch_no"), 1),
    }
    return world


def build_narrative_projection(
    state: dict[str, Any],
    *,
    last_finalized_chapter: int | None,
    review_rows: list[dict[str, Any]],
) -> dict[str, Any]:
    """叙事状态：剧情线进度、伏笔生命周期、揭示程度、节奏测量。

    这里**不读 Plan**：计划是意图，叙事状态只记录已交付的事实。
    评审分数只有在不是降级回退时才被吸收，否则一次误评会让后续三章跟着偏。
    """
    threads = [
        {
            "id": str(row.get("id")),
            "name": row.get("name"),
            "type": row.get("type"),
            "state": row.get("state"),
            "progress": float(row.get("progress") or 0.0),
            "promised_payoff_chapter": row.get("promised_payoff_chapter"),
        }
        for row in state.get("threads") or []
    ]
    foreshadows = [
        {
            "id": str(row.get("id")),
            "content": row.get("content"),
            "state": row.get("state"),
            "importance": row.get("importance"),
            "planted_chapter": row.get("planted_chapter"),
            "revealed_chapter": row.get("revealed_chapter"),
            "reveal_window_end": row.get("reveal_window_end"),
        }
        for row in state.get("foreshadows") or []
    ]
    truth = [
        {
            "id": str(row.get("id")),
            "seq": row.get("seq"),
            "revealed_level": row.get("revealed_level"),
            "revealed_chapter": row.get("revealed_chapter"),
        }
        for row in state.get("truth_fragments") or []
    ]
    arcs = [
        {
            "character_id": str(row.get("id")),
            "name": row.get("name"),
            "role": row.get("role"),
            "arc": row.get("arc") or {},
            "status": row.get("status"),
        }
        for row in state.get("characters") or []
    ]

    frontier = last_finalized_chapter or 0
    revelations = sorted(
        {
            str(row.get("fact_key"))
            for row in state.get("knowledge") or []
            if row.get("fact_key") and _as_int(row.get("known_at_chapter")) <= frontier
        }
    )

    pacing = [
        {
            "chapter_no": row.get("chapter_no"),
            "chapter_version_id": str(row.get("chapter_version_id")),
            "round": row.get("round"),
            "dimensions": row.get("dimensions") or {},
            "confirmed": not bool((row.get("hard_checks") or {}).get("model_degraded")),
        }
        for row in review_rows
    ]

    return {
        "threads": threads,
        "foreshadows": foreshadows,
        "truth_fragments": truth,
        "arcs": arcs,
        "revelations": revelations,
        "pacing": pacing,
        "meta": {
            "last_finalized_chapter": last_finalized_chapter,
            "narrative_reducer_version": NARRATIVE_REDUCER_VERSION,
        },
    }


async def _review_rows(session: AsyncSession, project_id: str) -> list[dict[str, Any]]:
    """每章取**最新一轮**评审，不截断。

    早先这里写死 `LIMIT 12`：长篇写到第 13 章，叙事状态的 `pacing` 就被静默
    截断，而校验和是拿这份截断后的投影算的——「状态可由事件重建」在 12 章
    之后悄悄变成了「可由最近 12 条重建」。改成按章去重之后，行数上限是章节数
    而不是一个魔数，且同一章的多轮评审只保留最后一轮（那才是当前判断）。
    """
    return await fetch_all(
        session,
        """
        SELECT DISTINCT ON (c.chapter_no)
               r.chapter_version_id, r.round, r.dimensions, r.hard_checks,
               v.chapter_id, c.chapter_no
        FROM review_reports r
        JOIN chapter_versions v ON v.id = r.chapter_version_id
        JOIN chapters c ON c.id = v.chapter_id
        WHERE c.project_id = :pid
        ORDER BY c.chapter_no ASC, r.round DESC
        """,
        pid=project_id,
    )


async def _in_finalize_post_commit(session: AsyncSession) -> bool:
    """定稿事务内：章节状态已改但还没提交，此刻的投影与提交后的投影不一致。

    校验和必须是**提交后**的取值，否则定稿记录里写下的校验和永远对不上一次
    真实重算——快照就成了没人能验证的第二份真相。
    """
    value = await session.scalar(
        text("SELECT current_setting('noveldirector.in_finalize', true)")
    )
    return value == "on"


async def last_finalized_chapter_no(session: AsyncSession, project_id: str) -> int | None:
    row = await fetch_one(
        session,
        "SELECT max(chapter_no) AS chapter_no FROM chapters "
        "WHERE project_id = :pid AND status IN ('finalized', 'published')",
        pid=project_id,
    )
    value = (row or {}).get("chapter_no")
    return int(value) if value is not None else None


async def last_seq(session: AsyncSession, project_id: str) -> int:
    row = await fetch_one(
        session,
        "SELECT COALESCE(max(seq), 0) AS seq FROM state_deltas WHERE project_id = :pid",
        pid=project_id,
    )
    return _as_int((row or {}).get("seq"))


# ---------------------------------------------------------------------------
# Genesis（基线）
#
# 只有一份：`state_snapshots` 里 kind='initial' 且 frozen 的那一行（§3.5）。
# 它是 L0 资产——`uq_one_genesis` 保证每项目唯一，`trg_guard_frozen_snapshot`
# 禁止 UPDATE / DELETE。想要新的开局就是新书或新分支，不是再写一份基线。
# ---------------------------------------------------------------------------
_GENESIS_SQL = """
    SELECT id, state_version, branch_no, snapshot_schema_version, reducer_version,
           plugin_versions, checksum, snapshot, created_at, plan_version_id
      FROM state_snapshots
     WHERE project_id = :pid AND kind = 'initial' AND frozen
     ORDER BY created_at DESC
     LIMIT 1
"""


def _baseline_from_row(row: dict[str, Any]) -> dict[str, Any]:
    """Genesis 行 -> 调用方熟悉的基线字典。

    `snapshot` 里状态本体在 `state` 键下，旁边是出处与归约器版本（见
    `state_view.snapshot_state`）：Genesis 不只是「一份状态」，还是「这份状态
    由哪一版圣经/契约/规划生成」的证据。
    """
    body = row["snapshot"] if isinstance(row["snapshot"], dict) else {}
    meta = body.get("meta") if isinstance(body.get("meta"), dict) else {}
    state = snapshot_state(body)
    created_at = row["created_at"]
    return {
        "id": str(row["id"]),
        "version": _as_int(meta.get("baseline_version"), 1),
        "branch_no": _as_int(row["branch_no"], 1),
        "status": str(meta.get("status") or "confirmed"),
        "schema_version": _as_int(
            meta.get("schema_version"), _as_int(row["snapshot_schema_version"], 1)
        ),
        "reducer_version": _as_int(
            meta.get("reducer_version"), _as_int(row["reducer_version"], REDUCER_VERSION)
        ),
        "narrative_reducer_version": _as_int(
            meta.get("narrative_reducer_version"), NARRATIVE_REDUCER_VERSION
        ),
        "source_refs": body.get("source_refs") or {},
        # 投影由状态本体算出来，不再单独存一份：Genesis 里两处记同一件事，
        # 迟早对不上。原点没有已定稿章节，所以「最后定稿章 = None、评审 = 空」
        # 与写入时一致，重算结果相同。
        "world_state": build_world_projection(state),
        "narrative_state": build_narrative_projection(
            state, last_finalized_chapter=None, review_rows=[]
        ),
        "checksum": row["checksum"],
        "created_at": created_at,
        "confirmed_at": created_at,
        "plan_version_id": str(row["plan_version_id"]) if row["plan_version_id"] else None,
        "frozen": True,
    }


async def latest_baseline(
    session: AsyncSession, project_id: str, branch_no: int | None = None
) -> dict[str, Any] | None:
    """本书的 Genesis。`branch_no` 保留只为兼容旧调用方——Genesis 是每项目一份。"""
    row = await fetch_one(session, _GENESIS_SQL, pid=project_id)
    return _baseline_from_row(row) if row else None


async def create_baseline(
    session: AsyncSession,
    project_id: str,
    *,
    user_id: str | None = None,
    status: str = "confirmed",
    source_refs: dict[str, Any] | None = None,
    genesis: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """把「现在」写成 Genesis。只允许在真实原点调用（开书完成时）。

    已经存在 Genesis 时拒绝：它是冻结的原始资产，改它等于改历史。
    换开局 = 开新书。
    """
    async with transaction(session):
        return await insert_baseline(
            session,
            project_id,
            user_id=user_id,
            status=status,
            source_refs=source_refs,
            genesis=genesis,
        )


async def ensure_genesis(
    session: AsyncSession,
    project_id: str,
    *,
    user_id: str | None = None,
    source_refs: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """第 6 步「生成初始状态」的幂等入口（设计文档 §4.1 / §9）。

    已经冻结过的 Genesis 直接返回——它是 L0 资产，重跑不是「再生成一份」，
    而是「读回那一份」。还没有的才写：开书流程本身会在建书事务里写一次，
    这个入口是给「书建好了但原点缺失」的老项目补的。

    立项中的书（`planning`）拒绝：此时圣经/契约/规划还没落库，写出来的
    Genesis 会是一个空世界的快照，之后再也改不了。
    """
    existing = await latest_baseline(session, project_id)
    if existing:
        return existing
    project = await fetch_one(
        session, "SELECT id, status FROM projects WHERE id = :pid", pid=project_id
    )
    if not project:
        raise NotFound("project not found", details={"project_id": project_id})
    if str(project["status"]) == "planning":
        raise HardValidationFailed(
            "开书还没完成，不能生成初始状态",
            details={"project_id": project_id, "status": project["status"]},
        )
    return await create_baseline(
        session,
        project_id,
        user_id=user_id,
        source_refs=source_refs or {"origin": "genesis_endpoint"},
        # 老项目补 Genesis 时，如果它当年走过第 6 步，把那份确认过的初始状态
        # 一起冻进去；没有就只写 reducer 投影（这一列留 NULL）。
        genesis=await _stored_genesis_document(session, project_id),
    )


async def _stored_genesis_document(
    session: AsyncSession, project_id: str
) -> dict[str, Any] | None:
    row = await fetch_one(
        session, "SELECT genesis FROM projects WHERE id = :pid", pid=project_id
    )
    if not row:
        return None
    value = row["genesis"]
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return None
    return value if isinstance(value, dict) else None


async def insert_baseline(
    session: AsyncSession,
    project_id: str,
    *,
    user_id: str | None = None,
    status: str = "confirmed",
    source_refs: dict[str, Any] | None = None,
    genesis: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """在**调用方已有的事务里**写入 Genesis（开书流程用）。

    `genesis` 是作者确认过的初始世界状态文档（提示词 §四）。它和 `state` 不是
    同一件东西：`state` 是 reducer 从事实表推出来的投影，新书没有事实，投影
    几乎是空的；`genesis` 是「开局那一刻客观上是什么样」的显式记录。两者一起
    冻进快照，事后才能回答「第一章为什么是从这个状态开始的」。
    """
    project = await fetch_one(
        session,
        "SELECT id, current_branch, current_plan_version_id, plugin_versions, "
        "genesis, narrative_architecture "
        "FROM projects WHERE id = :pid",
        pid=project_id,
    )
    if not project:
        raise NotFound("project not found", details={"project_id": project_id})
    if await fetch_one(session, _GENESIS_SQL, pid=project_id):
        raise Conflict(
            "本书已经有 Genesis，不能重写开局；要换开局请开新书",
            details={"project_id": project_id},
        )

    branch = _as_int(project["current_branch"], 1)
    state = await load_state(session, project_id)
    reviews = await _review_rows(session, project_id)
    finalized = await last_finalized_chapter_no(session, project_id)
    world = build_world_projection(state)
    narrative = build_narrative_projection(
        state, last_finalized_chapter=finalized, review_rows=reviews
    )

    # T=0 快照与章节快照同构：都存一份完整的 RuntimeStateV2。
    #
    # 以前 kind='initial' 只有 reducer 的旧投影（state）和整份 Genesis 文档，
    # 章节快照却是 snapshot_state。同一个 state_snapshots 表有两种载荷，读取器
    # 只能按 kind 分支，跨章恢复也拿不到 v0。现在 v0 也写 snapshot_state，
    # 「当前状态」「上一章状态」可以共用一条读取路径。
    #
    # Genesis 文档本身仍以 projects.genesis 为唯一权威：快照只记引用与指纹，
    # 不再复制整份文档。两份 20 KB 的副本迟早会在某次迁移里静默分叉。
    snapshot_state: dict[str, Any] | None = None
    try:
        from app.services import bible_store
        from app.services import contract_document as contract_document_service
        from app.services.runtime_state import init_runtime_state_v2

        bible_doc = await bible_store.load_document(session, project_id) or {}
        contract_doc: dict[str, Any] = {}
        contract_view = await contract_document_service.get_contract_document(
            session, project_id
        )
        document = getattr(contract_view, "document", None)
        if hasattr(document, "model_dump"):
            contract_doc = document.model_dump(mode="json")
        elif isinstance(document, dict):
            contract_doc = document
        genesis_doc = genesis if isinstance(genesis, dict) else project.get("genesis")
        t0 = init_runtime_state_v2(
            story_id=project_id,
            genesis=genesis_doc or {},
            bible=bible_doc,
            contract=contract_doc,
            architecture=project.get("narrative_architecture"),
        )
        snapshot_state = t0.model_dump(mode="json")
        # T=0 = 「还没有任何章节定稿」：章号与节拍归零，state_version 固定 0。
        # 第 1 章恢复时会把 chapter_no 改回 1（见 chapter_execution）。
        snapshot_state["chapter_no"] = 0
        snapshot_state["beat_no"] = 0
    except Exception as exc:  # noqa: BLE001
        # 初始化失败不该让建书失败：Genesis 与旧投影仍然可用，实时状态读模型
        # 会在缺少 snapshot_state 时回退到 Genesis 确定性初始化。
        logger.warning("T=0 快照初始化失败，只写 Genesis 投影：%s", exc)

    safe_status = status if status in {"confirmed", "reconstructed"} else "confirmed"
    digest = checksum(
        {
            "project_id": project_id,
            "branch_no": branch,
            "version": 1,
            "schema_version": SCHEMA_VERSION,
            "reducer_version": REDUCER_VERSION,
            "narrative_reducer_version": NARRATIVE_REDUCER_VERSION,
            "world": world,
            "narrative": narrative,
        }
    )
    body = {
        # 状态本体 + 出处。Genesis 是 L0 资产：不只记「当时是什么状态」，还记
        # 「这份状态由哪一版圣经/契约/规划生成」。
        "state": state,
        "source_refs": source_refs or {},
        "meta": {
            "status": safe_status,
            "baseline_version": 1,
            "schema_version": SCHEMA_VERSION,
            "reducer_version": REDUCER_VERSION,
            "narrative_reducer_version": NARRATIVE_REDUCER_VERSION,
        },
    }
    if snapshot_state is not None:
        # T=0 的运行时权威载荷。和章节快照同构，读取器不必再按 kind 分支。
        body["snapshot_state"] = snapshot_state
    if genesis:
        # Genesis 文档不再复制进快照：唯一权威是 projects.genesis。这里只留
        # 引用与指纹，让「这份快照按哪份 Genesis 生成」可追溯，又不会出现
        # 两份内容各自演化。
        body["genesis_ref"] = {
            "source": "projects.genesis",
            "genesis_version": genesis.get("genesis_version"),
            "checksum": checksum(genesis),
        }
    await session.execute(
        text(
            """
            INSERT INTO state_snapshots
                (project_id, chapter_id, state_version, branch_no,
                 snapshot_schema_version, reducer_version, plugin_versions,
                 checksum, snapshot, kind, frozen, plan_version_id)
            VALUES
                (:pid, NULL, 0, :branch, :schema, :reducer, CAST(:plugins AS JSONB),
                 :checksum, CAST(:body AS JSONB), 'initial', TRUE, :plan)
            """
        ),
        {
            "pid": project_id,
            "branch": branch,
            "schema": SCHEMA_VERSION,
            "reducer": str(REDUCER_VERSION),
            "plugins": json_dumps(project.get("plugin_versions") or {}),
            "checksum": digest,
            "body": json_dumps(body),
            "plan": project.get("current_plan_version_id"),
        },
    )
    await session.execute(
        text(
            "UPDATE projects SET baseline_version = 1, updated_at = now() WHERE id = :pid"
        ),
        {"pid": project_id},
    )
    row = await fetch_one(session, _GENESIS_SQL, pid=project_id)
    return _baseline_from_row(row) if row else {}


async def ensure_baseline(
    session: AsyncSession, project_id: str
) -> dict[str, Any] | None:
    """老项目补 Genesis：只在还没有任何 Canon 事件时补，否则宁缺不造。

    没有 Genesis 时闸门不会假装通过，而是把 `baseline_missing` 如实报出来。
    """
    baseline = await latest_baseline(session, project_id)
    if baseline:
        return baseline
    project = await fetch_one(
        session,
        "SELECT state_version FROM projects WHERE id = :pid AND archived_at IS NULL",
        pid=project_id,
    )
    if not project:
        raise NotFound("project not found", details={"project_id": project_id})
    if _as_int(project.get("state_version")) > 0:
        return None
    return await create_baseline(
        session,
        project_id,
        status="reconstructed",
        source_refs={"reason": "lazy genesis for project without Canon events"},
    )


async def list_baselines(session: AsyncSession, project_id: str) -> list[dict[str, Any]]:
    """Genesis 只有一份；返回列表是为了兼容旧接口。"""
    baseline = await latest_baseline(session, project_id)
    return [baseline] if baseline else []


# ---------------------------------------------------------------------------
# 运行时投影
# ---------------------------------------------------------------------------
async def runtime_inputs(
    session: AsyncSession, project_id: str, *, chapter_no_hint: int | None = None
) -> dict[str, Any]:
    """get_runtime 算校验和用的全部入参（校验和 = compute_checksum(这些入参)）。"""
    state = await load_state(session, project_id)
    baseline = await latest_baseline(session, project_id)
    reviews = await _review_rows(session, project_id)
    finalized = await last_finalized_chapter_no(session, project_id)
    if chapter_no_hint is not None and await _in_finalize_post_commit(session):
        finalized = max(finalized or 0, int(chapter_no_hint))
    world = build_world_projection(state)
    narrative = build_narrative_projection(
        state, last_finalized_chapter=finalized, review_rows=reviews
    )
    seq = await last_seq(session, project_id)
    return {
        "state": state,
        "baseline": baseline,
        "reviews": reviews,
        "finalized": finalized,
        "world": world,
        "narrative": narrative,
        "seq": seq,
    }


def compute_checksum(meta: dict[str, Any], world: dict[str, Any], narrative: dict[str, Any]) -> str:
    return checksum(
        {
            "baseline_version": meta["baseline_version"],
            "reducer_version": meta["reducer_version"],
            "narrative_reducer_version": meta["narrative_reducer_version"],
            "branch_no": meta["branch_no"],
            "last_event_seq": meta["last_event_seq"],
            "state_version": meta["state_version"],
            "world": world,
            "narrative": narrative,
        }
    )


async def get_runtime(
    session: AsyncSession,
    project_id: str,
    *,
    ensure: bool = True,
    chapter_no_hint: int | None = None,
) -> dict[str, Any]:
    if ensure:
        await ensure_baseline(session, project_id)

    inputs = await runtime_inputs(session, project_id, chapter_no_hint=chapter_no_hint)
    baseline = inputs["baseline"]
    state = inputs["state"]
    world = inputs["world"]
    narrative = inputs["narrative"]
    seq = inputs["seq"]

    meta = {
        "baseline_version": _as_int((baseline or {}).get("version")),
        "baseline_checksum": (baseline or {}).get("checksum"),
        "reducer_version": REDUCER_VERSION,
        "narrative_reducer_version": NARRATIVE_REDUCER_VERSION,
        "schema_version": SCHEMA_VERSION,
        "state_version": _as_int(state.get("state_version")),
        "branch_no": _as_int(state.get("branch_no"), 1),
        "last_event_seq": seq,
        "baseline_missing": baseline is None,
    }
    meta["checksum"] = compute_checksum(meta, world, narrative)

    return {
        "project_id": project_id,
        "baseline": {
            "version": _as_int((baseline or {}).get("version")),
            "branch_no": _as_int((baseline or {}).get("branch_no"), meta["branch_no"]),
            "status": (baseline or {}).get("status"),
            "checksum": (baseline or {}).get("checksum"),
            "source_refs": (baseline or {}).get("source_refs") or {},
            "created_at": _iso((baseline or {}).get("created_at")),
        },
        "world": world,
        "narrative": narrative,
        "meta": meta,
    }


# ---------------------------------------------------------------------------
# 版本向量（乐观并发 + 定稿一致性）
# ---------------------------------------------------------------------------
async def version_vector(
    session: AsyncSession, project_id: str, chapter_id: str | None = None
) -> dict[str, Any]:
    project = await fetch_one(
        session,
        """
        SELECT state_version, current_branch, current_loop, contract_version,
               baseline_version, current_plan_version_id
        FROM projects WHERE id = :pid
        """,
        pid=project_id,
    )
    if not project:
        raise NotFound("project not found", details={"project_id": project_id})

    baseline = await latest_baseline(session, project_id)
    vector: dict[str, Any] = {
        "state_version": _as_int(project["state_version"]),
        "branch_no": _as_int(project["current_branch"], 1),
        "loop_no": _as_int(project["current_loop"], 1),
        "contract_version": _as_int(project["contract_version"]),
        "baseline_version": _as_int(project["baseline_version"]),
        "plan_version_id": str(project["current_plan_version_id"])
        if project.get("current_plan_version_id")
        else None,
        "reducer_version": _as_int((baseline or {}).get("reducer_version"), REDUCER_VERSION),
        "narrative_reducer_version": _as_int(
            (baseline or {}).get("narrative_reducer_version"), NARRATIVE_REDUCER_VERSION
        ),
        "baseline_checksum": (baseline or {}).get("checksum"),
        "last_event_seq": await last_seq(session, project_id),
    }
    if chapter_id:
        chapter = await fetch_one(
            session,
            """
            SELECT c.chapter_no, v.id AS chapter_version_id, v.version AS chapter_version
            FROM chapters c
            LEFT JOIN chapter_versions v
                ON v.chapter_id = c.id AND v.is_current
            WHERE c.project_id = :pid AND c.id = :cid
            """,
            pid=project_id,
            cid=chapter_id,
        )
        if not chapter:
            raise NotFound("chapter not found", details={"chapter_id": chapter_id})
        vector.update(
            {
                "chapter_no": chapter.get("chapter_no"),
                "chapter_version_id": str(chapter["chapter_version_id"])
                if chapter.get("chapter_version_id")
                else None,
                "chapter_version": chapter.get("chapter_version"),
            }
        )
    return vector


async def assert_version_vector(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    expected: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """定稿前校验版本向量：依赖变了就必须重新验证，不能拿旧状态提交新剧情。"""
    current = await version_vector(session, project_id, chapter_id)
    if expected:
        for key in (
            "state_version",
            "contract_version",
            "baseline_version",
            "chapter_version_id",
            "plan_version_id",
            "branch_no",
        ):
            if key not in expected or expected[key] is None:
                continue
            if str(expected[key]) != str(current.get(key)):
                raise Conflict(
                    "依赖版本已变化，请重新载入后再定稿",
                    details={
                        "field": key,
                        "expected": expected[key],
                        "current": current.get(key),
                        "version_vector": current,
                    },
                )
    if current["baseline_version"] and not current.get("baseline_checksum"):
        raise Conflict(
            "运行时基线缺失，无法证明正文与世界状态同版本",
            details={"version_vector": current},
        )
    return current
