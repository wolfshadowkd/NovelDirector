"""Story Bible v3：规格驱动骨架 + 分表存储 + 两阶段扩写

Revision ID: 0037
Revises: 0036
Create Date: 2026-12-01

见 `app/db/bible_v3_0037.sql`。DDL 与数据迁移分两步：
1. 建表（本迁移的 SQL）；
2. 把散在 `story_bibles` / `world_bible_versions` / `project_document_versions`
   里的旧 Bible 收敛成一套实体行（`bible_store.migrate_legacy_bibles`，由
   `scripts/migrate_bible_v3.py` 或启动时的自检调用）。
"""

from __future__ import annotations

from pathlib import Path

from alembic import op

revision = "0037"
down_revision = "0036"
branch_labels = None
depends_on = None


def _sql(name: str) -> str:
    return (Path(__file__).resolve().parents[2] / "app" / "db" / name).read_text()


def upgrade() -> None:
    bind = op.get_bind()
    raw = bind.connection.driver_connection
    with raw.cursor() as cur:
        cur.execute(_sql("bible_v3_0037.sql"))


def downgrade() -> None:
    """回滚只去掉本次新增的表。

    旧 Bible 存储（story_bibles / world_bible_versions / world_bibles）本次
    **没有删除**，所以回滚之后老代码还能读回原来的数据。注意这仍是有损回滚：
    `contract_clauses` / `contract_documents` 里已经搬过去的条款与契约文档会
    一起消失，它们没有回写 `world_bibles.rules`。
    """
    bind = op.get_bind()
    raw = bind.connection.driver_connection
    with raw.cursor() as cur:
        for table in (
            "contract_documents",
            "contract_clauses",
            "bible_mysteries",
            "bible_items",
            "bible_locations",
            "bible_factions",
            "bible_relationships",
            "bible_characters",
            "bible_power_systems",
            "bible_rules",
            "bible_worlds",
            "bible_blueprint_specs",
            "bibles",
        ):
            cur.execute(f"DROP TABLE IF EXISTS {table} CASCADE")
