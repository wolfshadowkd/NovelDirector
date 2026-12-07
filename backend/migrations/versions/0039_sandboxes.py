"""沙盒舞台 + 草稿区检查点

Revision ID: 0039
Revises: 0038
Create Date: 2026-12-07

见 `app/db/sandboxes_0039.sql`。交互式共创的控制物从「每章路标」换成
「沙盒舞台」：边界、出口条件、在场势力、持续时钟、线索池、状态阈值触发器。
时钟与线索必须跨章存活，草稿区的消耗账也必须落库，否则进程一重启就回退。
"""

from __future__ import annotations

from pathlib import Path

from alembic import op

revision = "0039"
down_revision = "0038"
branch_labels = None
depends_on = None


def _sql(name: str) -> str:
    return (Path(__file__).resolve().parents[2] / "app" / "db" / name).read_text()


def upgrade() -> None:
    bind = op.get_bind()
    raw = bind.connection.driver_connection
    with raw.cursor() as cur:
        cur.execute(_sql("sandboxes_0039.sql"))


def downgrade() -> None:
    bind = op.get_bind()
    raw = bind.connection.driver_connection
    with raw.cursor() as cur:
        for statement in (
            "ALTER TABLE chapters DROP COLUMN IF EXISTS annotations",
            "ALTER TABLE chapters DROP COLUMN IF EXISTS sandbox_id",
            "DROP TABLE IF EXISTS sandboxes",
        ):
            cur.execute(statement)
