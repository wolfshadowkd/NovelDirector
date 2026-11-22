"""Story Bible 的一级文档存储。

方案要求 Bible 是「世界、实体、人物、物品、能力和规则」的唯一权威，并且每个
对象独立版本化。此前 Bible 只在建书那一刻以 `world_bible_versions` v1 整份快照
留存，之后任何修改都不会升版——`contract` 里 `bible.*` 的引用因此永远指向建书
那一刻。

本模块补的是这条缺失的写路径：
- 文档写一次 = 新版本，旧版本保留；
- 确认一次 = `status=confirmed` + `projects.bible_version` 前移；
- 确认后把依赖它的下游（Contract / Planning / Chapter Spec）标成 stale。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFound
from app.db.session import fetch_one
from app.services.arch_v2.authority import STORY_BIBLE
from app.services.common import json_dumps, transaction


async def write_bible_document(
    session: AsyncSession,
    project_id: str,
    document: dict[str, Any],
    *,
    status: str = "draft",
    source: str = "ai_inferred",
    change_reason: str | None = None,
    user_id: str | None = None,
) -> dict[str, Any]:
    """写入一版 Bible 文档，返回 `{version, status, document}`。

    每次写入都产生新版本，绝不原地覆盖：Bible 的旧版本是 Contract 里
    `source_refs` 的落点，覆盖它等于让历史约束失去依据。
    """
    if status not in {"draft", "confirmed"}:
        raise ValueError(f"非法的 Bible 状态：{status}")

    async with transaction(session):
        version = int(
            (
                await fetch_one(
                    session,
                    "SELECT COALESCE(MAX(version), 0) AS v FROM story_bibles WHERE project_id = :pid",
                    pid=project_id,
                )
                or {}
            ).get("v")
            or 0
        ) + 1
        row = await fetch_one(
            session,
            """
            INSERT INTO story_bibles
                (project_id, version, document, status, change_reason, source, created_by)
            VALUES (:pid, :version, CAST(:doc AS JSONB), :status, :reason, :source, :uid)
            RETURNING id, version, status, document
            """,
            pid=project_id,
            version=version,
            doc=json_dumps(document),
            status=status,
            reason=change_reason,
            source=source,
            uid=user_id,
        )
    return {
        "id": str(row["id"]),
        "version": int(row["version"]),
        "status": row["status"],
        "document": row["document"],
    }


async def confirm_bible_document(
    session: AsyncSession,
    project_id: str,
    *,
    user_id: str | None = None,
) -> dict[str, Any]:
    """确认当前草案版本；旧确认版转为 superseded，并触发下游 stale。"""
    latest = await fetch_one(
        session,
        """
        SELECT id, version, status, document
        FROM story_bibles WHERE project_id = :pid
        ORDER BY version DESC LIMIT 1
        """,
        pid=project_id,
    )
    if not latest:
        raise NotFound("Bible 尚未生成，无法确认", details={"project_id": project_id})
    if latest["status"] == "confirmed":
        return {
            "id": str(latest["id"]),
            "version": int(latest["version"]),
            "status": "confirmed",
            "document": latest["document"],
        }

    async with transaction(session):
        await session.execute(
            text(
                """
                UPDATE story_bibles
                SET status = 'superseded'
                WHERE project_id = :pid AND status = 'confirmed'
                """
            ),
            {"pid": project_id},
        )
        await session.execute(
            text(
                """
                UPDATE story_bibles
                SET status = 'confirmed', confirmed_at = now()
                WHERE id = :bid
                """
            ),
            {"bid": str(latest["id"])},
        )
        await session.execute(
            text(
                """
                UPDATE projects
                SET bible_version = :version, updated_at = now()
                WHERE id = :pid
                """
            ),
            {"pid": project_id, "version": int(latest["version"])},
        )

    # 确认新版本 = 上游变了：把依赖它的下游标 stale。放在事务外，失败不拖垮确认。
    from app.services.arch_v2 import provenance

    await provenance.mark_downstream_stale(
        session,
        project_id,
        source_object_type=STORY_BIBLE,
        source_object_id=str(latest["id"]),
        source_version=int(latest["version"]),
        reason=f"Bible 升级到 v{latest['version']}",
    )
    return {
        "id": str(latest["id"]),
        "version": int(latest["version"]),
        "status": "confirmed",
        "document": latest["document"],
    }


async def current_bible(
    session: AsyncSession,
    project_id: str,
    *,
    confirmed_only: bool = False,
) -> dict[str, Any] | None:
    """取当前 Bible 文档；`confirmed_only` 时只认已确认版本。"""
    where = "AND status = 'confirmed'" if confirmed_only else ""
    row = await fetch_one(
        session,
        f"""
        SELECT id, version, status, document, source, confirmed_at
        FROM story_bibles
        WHERE project_id = :pid {where}
        ORDER BY version DESC LIMIT 1
        """,
        pid=project_id,
    )
    if not row:
        return None
    return {
        "id": str(row["id"]),
        "version": int(row["version"]),
        "status": row["status"],
        "source": row["source"],
        "confirmed_at": row["confirmed_at"],
        "document": row["document"] or {},
    }


async def bible_for_compile(session: AsyncSession, project_id: str) -> dict[str, Any]:
    """给 Contract 编译器用的 Bible：优先一级文档，退化到建书快照。

    退化路径只为老项目保留；新流程一律写 `story_bibles`。
    """
    current = await current_bible(session, project_id)
    if current:
        return current["document"]
    row = await fetch_one(
        session,
        """
        SELECT snapshot FROM world_bible_versions
        WHERE project_id = :pid ORDER BY version DESC LIMIT 1
        """,
        pid=project_id,
    )
    return (row or {}).get("snapshot") or {}


# ---------------------------------------------------------------------------
# 字段路径：Contract 的 source_refs 必须落得到真实字段
# ---------------------------------------------------------------------------


def flatten_paths(document: Any, prefix: str = "") -> list[str]:
    """把文档摊平成 `bible.characters.identity` 这类路径。

    规则与 `contract_constitution` 一致：数组下标不参与路径（下游会漂移），
    但允许引用到「组」而不是叶子。
    """
    paths: list[str] = []

    def walk(value: Any, path: str) -> None:
        if path:
            paths.append(path)
        if isinstance(value, dict):
            for key, child in value.items():
                if path == "bible" and key == "bible_version":
                    continue
                walk(child, f"{path}.{key}")
        elif isinstance(value, list):
            for child in value:
                walk(child, path)

    walk(document, prefix or "bible")
    return sorted(set(paths))


def value_at(document: Any, path: str) -> Any:
    """按 `bible.xxx.yyy` 取值；数组段取第一条。取不到返回 None。"""
    parts = [p for p in path.split(".") if p and p != "bible"]
    node: Any = document
    for part in parts:
        if isinstance(node, dict):
            node = node.get(part)
        elif isinstance(node, list):
            if not node:
                return None
            node = node[0]
            if isinstance(node, dict):
                node = node.get(part)
            else:
                return None
        else:
            return None
        if node is None:
            return None
    return node


def compact(document: Any, *, limit: int = 6000) -> Any:
    """把 Bible 压到上下文档位内：保留结构，截断长文本。

    上下文装配器需要「同一份文档不同预算下给不同粒度」，但绝不能改变事实，
    所以这里只截断字符串，不删键、不改状态。
    """
    if isinstance(document, str):
        return document if len(document) <= limit else document[:limit] + "…"
    if isinstance(document, dict):
        return {key: compact(value, limit=limit) for key, value in document.items()}
    if isinstance(document, list):
        return [compact(value, limit=limit) for value in document]
    return document
