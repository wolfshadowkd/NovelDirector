"""Unknown Registry：待定信息的派生索引。

方案第六部分把「未知」提升为一等公民：不允许模型把没定的东西编成已定，作者必须
能看到「这本书现在有哪些问题没回答」。但未知**不是**独立事实——它分散在 Bible 的
`unresolved_items`、Contract 的 `unresolved_constraints`、Genesis 的
`unresolved_items`、Planning 的待定节点里。

因此本模块只做派生：把四个来源扫一遍，按 `dedupe_key` 落进 `unknown_items`。
源文档被作者改掉之后，对应条目自动 `resolved`；**从不反写源文档**。
"""

from __future__ import annotations

import hashlib
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import fetch_all, fetch_one
from app.services.arch_v2 import context as context_service
from app.services.arch_v2 import documents

_IMPORTANCE_TO_PRIORITY = {
    "high": "high",
    "medium": "normal",
    "low": "low",
    # Contract 用 severity 而不是 importance，保持同一套映射。
    "blocking": "high",
    "warning": "normal",
    "advisory": "low",
}


def dedupe_key(source_object_type: str, field_path: str | None, question: str) -> str:
    """同一件事在不同来源里只能有一条未决记录。

    只包含「来源类型 + 字段 + 问题」：版本迭代会让同一条未知反复出现，
    把版本号算进去等于每次升级都新开一条。
    """
    raw = f"{source_object_type}|{field_path or ''}|{question.strip()}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:40]


def _priority(value: Any) -> str:
    key = str(value or "").strip().lower()
    return _IMPORTANCE_TO_PRIORITY.get(key, "normal")


def _bible_unknowns(document: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in document.get("unresolved_items") or []:
        if isinstance(item, str):
            item = {"field": item}
        if not isinstance(item, dict):
            continue
        field = str(item.get("field") or "").strip()
        if not field:
            continue
        reason = str(item.get("reason") or "").strip()
        out.append(
            {
                "field_path": field[:200],
                "question": reason or f"{field} 尚未确定，后续创作依赖它",
                "decision_priority": _priority(item.get("importance")),
                "impact_scope": ["bible", field],
            }
        )
    return out


def _contract_unknowns(document: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in document.get("unresolved_constraints") or []:
        if isinstance(item, str):
            item = {"question": item}
        if not isinstance(item, dict):
            continue
        question = str(item.get("question") or "").strip()
        if not question:
            continue
        out.append(
            {
                "field_path": str(item.get("key") or "unresolved_constraints")[:200],
                "question": question,
                "decision_priority": _priority(item.get("severity")),
                "impact_scope": ["contract"],
            }
        )
    return out


def _genesis_unknowns(document: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in document.get("unresolved_items") or []:
        if isinstance(item, str):
            item = {"field": item}
        if not isinstance(item, dict):
            continue
        field = str(item.get("field") or "").strip()
        if not field:
            continue
        reason = str(item.get("reason") or "").strip()
        out.append(
            {
                "field_path": field[:200],
                "question": reason or f"Genesis 的 {field} 未初始化",
                "decision_priority": "high",
                "impact_scope": ["genesis", field],
            }
        )
    return out


def _planning_unknowns(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in snapshot.get("unresolved_items") or []:
        if isinstance(item, str):
            item = {"question": item}
        if not isinstance(item, dict):
            continue
        question = str(item.get("question") or item.get("field") or "").strip()
        if not question:
            continue
        out.append(
            {
                "field_path": str(item.get("node_id") or item.get("field") or "planning")[:200],
                "question": question,
                "decision_priority": _priority(item.get("importance")),
                "impact_scope": ["planning"],
            }
        )
    for volume in snapshot.get("volumes") or []:
        if not isinstance(volume, dict):
            continue
        for chapter in volume.get("chapters") or []:
            if not isinstance(chapter, dict):
                continue
            note = str(chapter.get("unknown_note") or "").strip()
            if not note:
                continue
            out.append(
                {
                    "field_path": f"chapter.{chapter.get('title') or ''}"[:200],
                    "question": note,
                    "decision_priority": "normal",
                    "impact_scope": ["planning", "chapter"],
                }
            )
    return out


async def collect(
    session: AsyncSession, project_id: str
) -> list[dict[str, Any]]:
    """扫四个来源，返回**未落库**的候选条目。"""
    candidates: list[dict[str, Any]] = []

    bible = await documents.current_bible(session, project_id)
    if bible:
        for item in _bible_unknowns(bible.get("document") or {}):
            candidates.append(
                {
                    **item,
                    "source_object_type": "story_bible",
                    "source_object_id": bible["id"],
                    "source_version": bible["version"],
                }
            )

    contract = await context_service.load_contract_document(session, project_id)
    for item in _contract_unknowns(contract):
        candidates.append(
            {
                **item,
                "source_object_type": "story_contract",
                "source_object_id": None,
                "source_version": 0,
            }
        )

    genesis = await context_service.load_genesis(session, project_id)
    for item in _genesis_unknowns(genesis):
        candidates.append(
            {
                **item,
                "source_object_type": "genesis",
                "source_object_id": None,
                "source_version": 0,
            }
        )

    planning = await context_service.load_planning(session, project_id)
    for item in _planning_unknowns(planning.get("snapshot") or {}):
        candidates.append(
            {
                **item,
                "source_object_type": "story_planning",
                "source_object_id": planning.get("id"),
                "source_version": planning.get("version") or 0,
            }
        )
    return candidates


async def refresh(session: AsyncSession, project_id: str) -> dict[str, Any]:
    """重建派生索引：新增未决项、关闭已经不在源里的项。"""
    candidates = await collect(session, project_id)
    seen: set[str] = set()

    for item in candidates:
        key = dedupe_key(
            item["source_object_type"], item.get("field_path"), item["question"]
        )
        if key in seen:
            continue
        seen.add(key)
        await fetch_one(
            session,
            """
            INSERT INTO unknown_items
                (project_id, source_object_type, source_object_id, source_version,
                 field_path, question, impact_scope, decision_priority,
                 resolution_status, last_checked_version, dedupe_key)
            VALUES
                (:pid, :stype, :sid, :sver, :path, :question,
                 CAST(:scope AS JSONB), :priority, 'open', :sver, :key)
            ON CONFLICT (project_id, dedupe_key) DO UPDATE SET
                source_object_id = EXCLUDED.source_object_id,
                source_version = EXCLUDED.source_version,
                question = EXCLUDED.question,
                impact_scope = EXCLUDED.impact_scope,
                decision_priority = EXCLUDED.decision_priority,
                last_checked_version = EXCLUDED.last_checked_version,
                resolution_status = CASE
                    WHEN unknown_items.resolution_status = 'resolved'
                         AND unknown_items.source_version < EXCLUDED.source_version
                    THEN 'open'
                    ELSE unknown_items.resolution_status
                END,
                updated_at = now()
            RETURNING id
            """,
            pid=project_id,
            stype=item["source_object_type"],
            sid=item.get("source_object_id"),
            sver=int(item.get("source_version") or 0),
            path=item.get("field_path"),
            question=item["question"],
            scope=_json(item.get("impact_scope") or []),
            priority=item.get("decision_priority") or "normal",
            key=key,
        )

    # 源文档里已经没有的未知项：标记 resolved，而不是删除（审计要留痕）。
    existing = await fetch_all(
        session,
        """
        SELECT id, dedupe_key FROM unknown_items
        WHERE project_id = :pid AND resolution_status = 'open'
        """,
        pid=project_id,
    )
    closed = 0
    for row in existing:
        if row["dedupe_key"] in seen:
            continue
        await session.execute(
            text(
                """
                UPDATE unknown_items
                SET resolution_status = 'resolved',
                    resolved_by_object_id = NULL,
                    updated_at = now()
                WHERE id = :iid
                """
            ),
            {"iid": str(row["id"])},
        )
        closed += 1
    await session.commit()

    return {"open": len(seen), "resolved": closed, "items": candidates}


def _json(value: Any) -> str:
    import json

    return json.dumps(value, ensure_ascii=False, default=str)


async def list_items(
    session: AsyncSession,
    project_id: str,
    *,
    status: str | None = "open",
    limit: int = 100,
) -> list[dict[str, Any]]:
    clauses = ["project_id = :pid"]
    params: dict[str, Any] = {"pid": project_id, "limit": limit}
    if status:
        clauses.append("resolution_status = :status")
        params["status"] = status
    rows = await fetch_all(
        session,
        f"""
        SELECT id, source_object_type, source_object_id, source_version, field_path,
               question, impact_scope, decision_priority, resolution_status,
               resolved_by_object_id, updated_at
        FROM unknown_items
        WHERE {' AND '.join(clauses)}
        ORDER BY
            CASE decision_priority WHEN 'high' THEN 0 WHEN 'normal' THEN 1 ELSE 2 END,
            updated_at DESC
        LIMIT :limit
        """,
        **params,
    )
    return [
        {
            "id": str(row["id"]),
            "source_object_type": row["source_object_type"],
            "source_object_id": str(row["source_object_id"] or ""),
            "source_version": int(row["source_version"] or 0),
            "field_path": row.get("field_path"),
            "question": row["question"],
            "impact_scope": row.get("impact_scope") or [],
            "decision_priority": row["decision_priority"],
            "resolution_status": row["resolution_status"],
            "resolved_by_object_id": str(row.get("resolved_by_object_id") or ""),
            "updated_at": row["updated_at"],
        }
        for row in rows
    ]


async def resolve(
    session: AsyncSession,
    project_id: str,
    unknown_id: str,
    *,
    resolved_by_object_id: str | None = None,
    status: str = "resolved",
) -> dict[str, Any]:
    """作者手工裁决：把一条未知标成 resolved / deferred / rejected。

    只改索引状态，不改源文档——源里的 `unresolved_items` 仍由作者在 Bible 页面
    编辑；这里只是「我已经决定暂时不管它」。
    """
    if status not in {"open", "resolved", "deferred", "rejected"}:
        raise ValueError(f"非法的未知项状态：{status}")
    row = await fetch_one(
        session,
        """
        UPDATE unknown_items
        SET resolution_status = :status,
            resolved_by_object_id = :by,
            updated_at = now()
        WHERE project_id = :pid AND id = :iid
        RETURNING *
        """,
        pid=project_id,
        iid=unknown_id,
        status=status,
        by=resolved_by_object_id,
    )
    if not row:
        from app.core.errors import NotFound

        raise NotFound("unknown item not found", details={"unknown_id": unknown_id})
    await session.commit()
    return {
        "id": str(row["id"]),
        "question": row["question"],
        "resolution_status": row["resolution_status"],
    }
