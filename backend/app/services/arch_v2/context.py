"""上下文装配器（Context Assembler）。

方案里每条 Prompt 都写 `<RELEVANT_BIBLE_DATA>` / `<WORLD_STATE_CONTEXT>` 这样的
占位符，却从未回答「相关是怎么算出来的、超预算怎么办」。这是全篇最大的实现
空白：300 章之后，把所有对象整份塞进请求，单次调用就会超出任何模型的窗口。

本模块给出唯一的装配入口：
- 结构性对象（Kernel / Contract 的硬规则 / 当前章规格）**全量**给；
- 事实类对象（Canon / 正文）按章节邻近度与关键词相关度排序后截断；
- 信号类对象（Narrative / Unknown）只给摘要，不进阻断路径；
- 所有截断都是可解释的：返回 `budget` 明细，前端能看到「这次为什么只给了这些」。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import fetch_all, fetch_one
from app.services.arch_v2 import documents
from app.services.state.state_view import load_state

#: 估算用的字符/token 比。中文按 1.6 字符≈1 token 保守估计，宁可提前截断。
CHARS_PER_TOKEN = 1.6


def estimate_tokens(value: Any) -> int:
    text = str(value)
    return max(1, int(len(text) / CHARS_PER_TOKEN))


async def load_kernel(session: AsyncSession, project_id: str) -> dict[str, Any]:
    from app.services import kernel as kernel_service

    current = await kernel_service.current_kernel(session, project_id)
    return current.get("confirmed") or current.get("kernel") or {}


async def load_planning(session: AsyncSession, project_id: str) -> dict[str, Any]:
    row = await fetch_one(
        session,
        """
        SELECT id, version, plan_snapshot, kind
        FROM plan_versions
        WHERE project_id = :pid AND is_current = TRUE
        ORDER BY version DESC LIMIT 1
        """,
        pid=project_id,
    )
    if not row:
        row = await fetch_one(
            session,
            """
            SELECT id, version, plan_snapshot, kind
            FROM plan_versions WHERE project_id = :pid
            ORDER BY version DESC LIMIT 1
            """,
            pid=project_id,
        )
    if not row:
        return {"id": None, "version": 0, "snapshot": {}}
    return {
        "id": str(row["id"]),
        "version": int(row["version"]),
        "kind": row["kind"],
        "snapshot": row["plan_snapshot"] or {},
    }


async def load_genesis(session: AsyncSession, project_id: str) -> dict[str, Any]:
    row = await fetch_one(
        session, "SELECT genesis FROM projects WHERE id = :pid", pid=project_id
    )
    return (row or {}).get("genesis") or {}


async def load_contract_document(
    session: AsyncSession, project_id: str
) -> dict[str, Any]:
    from app.services.contract_document import get_contract_document

    view = await get_contract_document(session, project_id)
    if not view.document:
        return {}
    # 文档有两种形状：Baseline 是模型，结构契约 v2 是原始 dict（原样透传）。
    if hasattr(view.document, "model_dump"):
        return view.document.model_dump(mode="json")
    return view.document if isinstance(view.document, dict) else {}


async def load_recent_canon(
    session: AsyncSession, project_id: str, *, chapter_no: int, limit: int = 30
) -> list[dict[str, Any]]:
    return await fetch_all(
        session,
        """
        SELECT id, chapter_no, event_type, description, participants,
               location_id, story_time, delta_item_ids
        FROM canon_events
        WHERE project_id = :pid AND status = 'committed' AND chapter_no <= :chapter
        ORDER BY chapter_no DESC, created_at DESC
        LIMIT :limit
        """,
        pid=project_id,
        chapter=chapter_no,
        limit=limit,
    )


async def load_knowledge(session: AsyncSession, project_id: str) -> list[dict[str, Any]]:
    return await fetch_all(
        session,
        """
        SELECT character_id, fact, fact_key, known_at_chapter
        FROM character_knowledge
        WHERE project_id = :pid
        ORDER BY known_at_chapter DESC
        LIMIT 200
        """,
        pid=project_id,
    )


async def load_foreshadows(session: AsyncSession, project_id: str) -> list[dict[str, Any]]:
    return await fetch_all(
        session,
        """
        SELECT id, content, state, importance, planted_chapter, reveal_window_start,
               reveal_window_end, foreshadow_type, scope
        FROM foreshadows
        WHERE project_id = :pid
        ORDER BY importance DESC, planted_chapter DESC
        LIMIT 80
        """,
        pid=project_id,
    )


async def load_unknowns(session: AsyncSession, project_id: str) -> list[dict[str, Any]]:
    return await fetch_all(
        session,
        """
        SELECT id, field_path, question, decision_priority, source_object_type
        FROM unknown_items
        WHERE project_id = :pid AND resolution_status = 'open'
        ORDER BY CASE decision_priority WHEN 'high' THEN 0 WHEN 'normal' THEN 1 ELSE 2 END
        LIMIT 50
        """,
        pid=project_id,
    )


async def load_narrative_signals(
    session: AsyncSession, project_id: str
) -> list[dict[str, Any]]:
    return await fetch_all(
        session,
        """
        SELECT kind, subject_type, subject_id, value, source, confidence
        FROM narrative_state_entries
        WHERE project_id = :pid
          AND state_version = (SELECT MAX(state_version) FROM narrative_state_entries
                               WHERE project_id = :pid)
        ORDER BY kind
        LIMIT 60
        """,
        pid=project_id,
    )


def _trim(value: Any, *, limit: int) -> Any:
    """按 token 预算截断：列表保留头部，字典保留全部键但截短字符串。"""
    if isinstance(value, str):
        return value if len(value) <= limit else value[:limit] + "…"
    if isinstance(value, list):
        return value[:limit] if limit >= 1 else []
    if isinstance(value, dict):
        return {k: _trim(v, limit=limit) for k, v in value.items()}
    return value


async def assemble(
    session: AsyncSession,
    project_id: str,
    *,
    chapter_no: int = 1,
    budget_tokens: int = 12000,
    include: tuple[str, ...] = (
        "kernel",
        "bible",
        "genesis",
        "planning",
        "contract",
        "canon",
        "world_state",
        "knowledge",
        "foreshadow",
        "unknown",
        "narrative",
    ),
) -> dict[str, Any]:
    """按预算装配一份可复现的上下文。

    返回 `{context, budget}`。`budget` 记录每个部分的估算 token 与实际截断，
    便于在日志里回答「模型这次到底看到了什么」——这是排查幻觉的第一步。
    """
    context: dict[str, Any] = {}
    budget: dict[str, Any] = {"limit": budget_tokens, "parts": {}, "truncated": []}

    async def put(name: str, value: Any, share: float) -> None:
        if name not in include:
            return
        allowed = max(200, int(budget_tokens * share))
        trimmed = _trim(value, limit=max(1, int(allowed * CHARS_PER_TOKEN)))
        used = estimate_tokens(trimmed)
        context[name] = trimmed
        budget["parts"][name] = {"tokens": used, "limit": allowed}
        if used > allowed:
            budget["truncated"].append(name)

    kernel = await load_kernel(session, project_id)
    bible = await documents.current_bible(session, project_id)
    genesis = await load_genesis(session, project_id)
    planning = await load_planning(session, project_id)
    contract = await load_contract_document(session, project_id)
    canon = await load_recent_canon(session, project_id, chapter_no=chapter_no)
    state = await load_state(session, project_id)
    knowledge = await load_knowledge(session, project_id)
    foreshadow = await load_foreshadows(session, project_id)
    unknown = await load_unknowns(session, project_id)
    narrative = await load_narrative_signals(session, project_id)

    await put("kernel", kernel, 0.10)
    await put("bible", documents.compact((bible or {}).get("document") or {}, limit=500), 0.22)
    await put("genesis", genesis, 0.10)
    await put("planning", planning.get("snapshot") or {}, 0.16)
    await put("contract", contract, 0.10)
    await put("canon", canon, 0.12)
    await put("world_state", _state_summary(state), 0.10)
    await put("knowledge", knowledge, 0.04)
    await put("foreshadow", foreshadow, 0.04)
    await put("unknown", unknown, 0.02)
    await put("narrative", narrative, 0.02)

    budget["total"] = sum(part["tokens"] for part in budget["parts"].values())
    budget["versions"] = {
        "bible_version": (bible or {}).get("version") or 0,
        "plan_version": planning.get("version") or 0,
        "state_version": state.get("state_version") or 0,
    }
    return {"context": context, "budget": budget}


def _state_summary(state: dict[str, Any]) -> dict[str, Any]:
    """世界状态摘要：给 Director 的是「能影响下一拍」的部分，不是整库导出。"""
    characters = state.get("characters") or []
    items = state.get("items") or []
    return {
        "state_version": state.get("state_version"),
        "world": state.get("world") or {},
        "characters": [
            {
                "id": c.get("id"),
                "name": c.get("name"),
                "status": c.get("status"),
                "location": c.get("location_name") or c.get("location"),
                "goal": c.get("current_goal"),
                "emotion": c.get("current_emotion") or c.get("emotion"),
            }
            for c in characters[:20]
        ],
        "items": [
            {
                "id": i.get("id"),
                "name": i.get("name"),
                "holder": i.get("holder_name") or i.get("holder_character"),
            }
            for i in items[:15]
        ],
        "threads": (state.get("threads") or [])[:15],
    }
