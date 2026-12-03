"""把老项目的 Bible 从三套旧存储收敛进 v3 实体表。

背景：历史上 Bible 分散在 `story_bibles.document` / `world_bible_versions.snapshot`
/ `project_document_versions[bible].data` 三处，读的人各认一份。0037 之后唯一真相
是 `bibles` + 9 张 `bible_*` 表，本脚本负责把存量数据搬过去。

（更老的 `world_bibles` 只有 rules / power_system / geography / factions 四块碎片，
没有人物与谜题，拼不成一份 Bible，因此不在迁移链上；它的规则已由 0037 的 §4
搬进 `contract_clauses`。）

0037 **不删**这三张旧表，所以本脚本可以在迁移之后随时重跑；等逐项目核对过，
再由独立迁移统一退役旧表。

DDL 与条款/契约文档的搬迁在 Alembic 迁移里（`0037_bible_v3`），本脚本只做
**逐项目**的 Bible 内容迁移，因为它要按字段映射逐条写实体，SQL 做不了。

用法：
    .venv/bin/python scripts/migrate_bible_v3.py             # 全量
    .venv/bin/python scripts/migrate_bible_v3.py --limit 5   # 只迁 5 个
    .venv/bin/python scripts/migrate_bible_v3.py --dry-run   # 只报要迁几个
    .venv/bin/python scripts/migrate_bible_v3.py --no-confirm  # 迁成草稿

幂等：已经有 `bibles` 行的项目直接跳过，重复执行是安全的。
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.db.session import fetch_all
from app.services import bible_store


async def _pending(session: AsyncSession, limit: int | None) -> list[str]:
    sql = """
        SELECT p.id
          FROM projects p
         WHERE NOT EXISTS (SELECT 1 FROM bibles b WHERE b.project_id = p.id)
           AND p.archived_at IS NULL
         ORDER BY p.created_at
    """
    if limit:
        sql += f" LIMIT {int(limit)}"
    rows = await fetch_all(session, sql)
    return [str(row["id"]) for row in rows]


async def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--no-confirm", action="store_true")
    args = parser.parse_args(argv)

    engine = create_async_engine(settings.database_url, echo=False)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        pending = await _pending(session, args.limit)
        print(f"待迁移项目：{len(pending)}")
        if args.dry_run or not pending:
            return 0

        result = await bible_store.migrate_legacy_bibles(
            session,
            limit=args.limit,
            confirm=not args.no_confirm,
        )
        await session.commit()
        print(f"完成：migrated={result['migrated']} skipped={result['skipped']}")

        remaining = await fetch_all(
            session,
            """
            SELECT count(*) AS n FROM projects p
             WHERE NOT EXISTS (SELECT 1 FROM bibles b WHERE b.project_id = p.id)
               AND p.archived_at IS NULL
            """,
        )
        print(f"仍未迁移的项目：{int((remaining[0] if remaining else {}).get('n') or 0)}")
    await engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main(sys.argv[1:])))
