"""回合级执行断点 (chapter_execution_checkpoints)

Revision ID: 0036
Revises: 0035
Create Date: 2026-11-24

进程重启不再让整章从 Turn 1 重来。内存缓存降级为 L1，DB 为 L2。
"""

from __future__ import annotations

from pathlib import Path

from alembic import op

revision = "0036"
down_revision = "0035"
branch_labels = None
depends_on = None


def _sql(name: str) -> str:
    return (Path(__file__).resolve().parents[2] / "app" / "db" / name).read_text()


def upgrade() -> None:
    bind = op.get_bind()
    raw = bind.connection.driver_connection
    with raw.cursor() as cur:
        cur.execute(_sql("execution_checkpoints_0036.sql"))


def downgrade() -> None:
    pass
