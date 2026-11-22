"""Provenance：依赖边与过期传播。

方案第十二部分要解决的问题是：上游改一次，下游哪些东西「必须重新检查」。
这件事不能靠模型判断，也不能靠每次全量重生成——只能靠一条一条显式记录的
依赖边。本模块只写索引，不改业务对象（方案 §12.4 规则 7）。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import fetch_all, fetch_one
from app.services.arch_v2.authority import STORY_BIBLE


async def upsert_edge(
    session: AsyncSession,
    project_id: str,
    *,
    source_object_type: str,
    source_object_id: str | None,
    source_version: int,
    target_object_type: str,
    target_object_id: str | None,
    target_version: int = 1,
    dependency_type: str = "hard",
    reason: str | None = None,
) -> dict[str, Any] | None:
    """登记一条依赖边。重复登记只更新版本与理由，不产生重复边。"""
    if dependency_type not in {"hard", "soft", "reference"}:
        raise ValueError(f"非法的依赖类型：{dependency_type}")
    return await fetch_one(
        session,
        """
        INSERT INTO dependency_edges
            (project_id, source_object_type, source_object_id, source_version,
             target_object_type, target_object_id, target_version,
             dependency_type, validity_status, reason)
        VALUES
            (:pid, :stype, :sid, :sver, :ttype, :tid, :tver, :dtype, 'valid', :reason)
        ON CONFLICT (project_id, source_object_type, source_object_id,
                     target_object_type, target_object_id)
        DO UPDATE SET
            source_version = EXCLUDED.source_version,
            target_version = EXCLUDED.target_version,
            dependency_type = EXCLUDED.dependency_type,
            validity_status = 'valid',
            reason = EXCLUDED.reason,
            updated_at = now()
        RETURNING *
        """,
        pid=project_id,
        stype=source_object_type,
        sid=source_object_id,
        sver=source_version,
        ttype=target_object_type,
        tid=target_object_id,
        tver=target_version,
        dtype=dependency_type,
        reason=reason,
    )


async def mark_downstream_stale(
    session: AsyncSession,
    project_id: str,
    *,
    source_object_type: str,
    source_object_id: str | None,
    source_version: int,
    reason: str,
) -> list[dict[str, Any]]:
    """上游升版后，把版本落后的下游边标成 stale。

    只标 `hard` 边：`soft` 是「有关联但不一定需要改」，`reference` 只影响展示。
    """
    rows = await fetch_all(
        session,
        """
        UPDATE dependency_edges
        SET validity_status = 'stale',
            reason = :reason,
            updated_at = now()
        WHERE project_id = :pid
          AND source_object_type = :stype
          AND (CAST(:sid AS UUID) IS NULL OR source_object_id = CAST(:sid AS UUID))
          AND source_version < :sver
          AND dependency_type = 'hard'
          AND validity_status = 'valid'
        RETURNING target_object_type, target_object_id, target_version
        """,
        pid=project_id,
        stype=source_object_type,
        sid=source_object_id,
        sver=source_version,
        reason=reason,
    )
    return rows


async def revalidate(
    session: AsyncSession,
    project_id: str,
    *,
    target_object_type: str,
    target_object_id: str | None,
    target_version: int,
    reason: str | None = None,
) -> int:
    """下游重新生成/重新确认后，把它的依赖边恢复为 valid。"""
    rows = await fetch_all(
        session,
        """
        UPDATE dependency_edges
        SET validity_status = 'valid',
            target_version = :tver,
            reason = :reason,
            updated_at = now()
        WHERE project_id = :pid
          AND target_object_type = :ttype
          AND (CAST(:tid AS UUID) IS NULL OR target_object_id = CAST(:tid AS UUID))
          AND validity_status IN ('stale', 'invalidated')
        RETURNING id
        """,
        pid=project_id,
        ttype=target_object_type,
        tid=target_object_id,
        tver=target_version,
        reason=reason,
    )
    return len(rows)


async def affected(
    session: AsyncSession,
    project_id: str,
    *,
    target_object_type: str | None = None,
    status: str | None = "stale",
) -> list[dict[str, Any]]:
    """列出受影响的（或全部）依赖边，供「上游改了，哪些要重做」页面使用。"""
    clauses = ["project_id = :pid"]
    params: dict[str, Any] = {"pid": project_id}
    if target_object_type:
        clauses.append("target_object_type = :ttype")
        params["ttype"] = target_object_type
    if status:
        clauses.append("validity_status = :status")
        params["status"] = status
    return await fetch_all(
        session,
        f"""
        SELECT * FROM dependency_edges
        WHERE {' AND '.join(clauses)}
        ORDER BY updated_at DESC
        """,
        **params,
    )


async def stale_targets(session: AsyncSession, project_id: str) -> list[dict[str, Any]]:
    """stale 边的聚合视图：一个目标一行，附带全部上游原因。"""
    rows = await affected(session, project_id, status="stale")
    grouped: dict[tuple[str, str | None], dict[str, Any]] = {}
    for row in rows:
        key = (str(row["target_object_type"]), str(row["target_object_id"] or ""))
        item = grouped.setdefault(
            key,
            {
                "target_object_type": key[0],
                "target_object_id": key[1] or None,
                "target_version": row["target_version"],
                "affected_by": [],
            },
        )
        item["affected_by"].append(
            {
                "object_type": row["source_object_type"],
                "object_id": str(row["source_object_id"] or ""),
                "version": row["source_version"],
                "reason": row.get("reason"),
            }
        )
    return list(grouped.values())


async def record_bible_edges(
    session: AsyncSession,
    project_id: str,
    *,
    bible_id: str,
    bible_version: int,
    targets: list[tuple[str, str | None, int]],
) -> None:
    """Bible 确认后登记它对下游的依赖边。

    `targets` 是 `(object_type, object_id, version)`。Contract 与 Planning 的
    id 可能还没生成，允许 object_id 为 None（表示「这本书的该对象」）。
    """
    for object_type, object_id, version in targets:
        await upsert_edge(
            session,
            project_id,
            source_object_type=STORY_BIBLE,
            source_object_id=bible_id,
            source_version=bible_version,
            target_object_type=object_type,
            target_object_id=object_id,
            target_version=version,
            dependency_type="hard",
            reason="Contract / Planning / Spec 依赖 Bible 定义",
        )
