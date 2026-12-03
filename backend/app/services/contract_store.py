"""契约条款存储（`contract_clauses`）。

契约是「本书必须遵守的条款」的唯一权威。v3 之后条款不再塞进某一行的 JSONB 列，
而是按 `(project_id, contract_version)` 落行：

* 可查询/可索引的字段单列（clause_id / layer / judge / status / …），
  闸门与前端列表直接走 SQL；
* 其余字段整块进 `payload`，保证 `normalize_rule` 的字典**一个字段都不丢**
  ——params、exceptions、effective、source_refs 各有一层含义，拆表时丢掉任何
  一个都会让闸门对某条规则失去判定依据。

版本语义沿用 `projects.contract_version`：0 表示尚未确认过。确认时把
`contract_version` 前移，并把条款整批复制到新版本号下——旧版本的引用快照
仍然指向它当时看到的文本。
"""

from __future__ import annotations

from typing import Any, Iterable

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import fetch_all, fetch_one
from app.services.common import json_dumps, transaction

__all__ = [
    "contract_version",
    "read_clauses",
    "write_clauses",
]

#: 单列的字段；其余进 payload。
_COLUMNS = (
    "clause_id",
    "name",
    "content",
    "layer",
    "judge",
    "hard",
    "category",
    "scope",
    "status",
    "source",
)


async def contract_version(session: AsyncSession, project_id: str) -> int:
    row = await fetch_one(
        session, "SELECT contract_version FROM projects WHERE id = :pid", pid=project_id
    )
    return int((row or {}).get("contract_version") or 0)


#: `contract_clauses.scope` 是 `VARCHAR(40)`：单列只放粗粒度作用域，完整值进 payload。
_SCOPE_MAX = 40


def _scope_column(rule: dict[str, Any]) -> tuple[str, Any]:
    """作用域 → (单列值, 需要进 payload 的完整值)。

    条款里的 `scope` 有两种形状：`normalize_rule` 出来的字符串，和契约宪法文档
    里的结构化 `{object_types, entity_ids, plan_node_ids}`。后者直接 `str()`
    塞进 VARCHAR(40) 会 `value too long`（一次建书 500），所以这里折成短串，
    完整结构转进 payload——拆表可以，丢字段不行。
    """
    raw = rule.get("scope")
    if raw is None or raw == "" or raw == {} or raw == []:
        return "global", None
    text_value = (raw if isinstance(raw, str) else json_dumps(raw)).strip()
    if not text_value:
        return "global", None
    if len(text_value) <= _SCOPE_MAX:
        return text_value, None
    return text_value[:_SCOPE_MAX], raw


def _to_row(version: int, rule: dict[str, Any]) -> dict[str, Any]:
    payload = {key: value for key, value in rule.items() if key not in _COLUMNS}
    scope, scope_overflow = _scope_column(rule)
    if scope_overflow is not None:
        payload["scope"] = scope_overflow
    return {
        "clause_id": str(rule.get("id") or ""),
        "name": str(rule.get("name") or ""),
        "content": str(rule.get("content") or ""),
        "layer": str(rule.get("layer") or "structural"),
        "judge": str(rule.get("judge") or "llm"),
        "hard": bool(rule.get("hard", rule.get("layer") == "structural")),
        "category": str(rule.get("category") or "world"),
        "scope": scope,
        "status": str(rule.get("status") or "proposed"),
        "source": str(rule.get("source") or "derived"),
        "payload": payload,
        "contract_version": version,
    }


async def read_clauses(
    session: AsyncSession, project_id: str, version: int | None = None
) -> list[dict[str, Any]]:
    """读最新版本（或指定版本）的条款，还原成 `normalize_rule` 的字典形状。"""
    if version is None:
        version = await contract_version(session, project_id)
    rows = await fetch_all(
        session,
        """
        SELECT clause_id, name, content, layer, judge, hard, category, scope,
               status, source, payload
          FROM contract_clauses
         WHERE project_id = :pid AND contract_version = :ver
         ORDER BY clause_id
        """,
        pid=project_id,
        ver=int(version),
    )
    out: list[dict[str, Any]] = []
    for row in rows:
        payload = dict(row.get("payload") or {})
        rule = {
            "id": row["clause_id"],
            "name": row["name"],
            "content": row["content"],
            "layer": row["layer"],
            "judge": row["judge"],
            "hard": row["hard"],
            "category": row["category"],
            # 单列放不下的作用域在 payload 里留了全量值，读回时以它为准。
            "scope": payload.pop("scope", row["scope"]),
            "status": row["status"],
            "source": row["source"],
        }
        rule.update(payload)
        out.append(rule)
    return out


async def write_clauses(
    session: AsyncSession,
    project_id: str,
    rules: Iterable[dict[str, Any]],
    *,
    version: int | None = None,
) -> int:
    """整批替换某个版本的条款（调用方负责先算好合并结果）。"""
    if version is None:
        version = await contract_version(session, project_id)
    rows = [_to_row(int(version), rule) for rule in rules if str(rule.get("id") or "").strip()]
    async with transaction(session):
        await session.execute(
            text("DELETE FROM contract_clauses WHERE project_id = :pid AND contract_version = :ver"),
            {"pid": project_id, "ver": int(version)},
        )
        for row in rows:
            await session.execute(
                text(
                    """
                    INSERT INTO contract_clauses
                        (project_id, contract_version, clause_id, name, content,
                         layer, judge, hard, category, scope, status, source, payload)
                    VALUES
                        (:pid, :ver, :clause_id, :name, :content,
                         :layer, :judge, :hard, :category, :scope, :status, :source,
                         CAST(:payload AS jsonb))
                    """
                ),
                {
                    **row,
                    "pid": project_id,
                    "ver": int(version),
                    "payload": json_dumps(row["payload"]),
                },
            )
    return len(rows)


