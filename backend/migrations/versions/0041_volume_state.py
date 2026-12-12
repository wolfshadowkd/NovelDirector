"""卷的运行时事实：起止章号 + 全书阶梯

Revision ID: 0041
Revises: 0040
Create Date: 2026-12-12

见 `app/db/volume_state_0041.sql`。

卷的「第几章到第几章」是**封卷那一刻**才成立的事实，不是开书前排出来的计划；
全书阶梯存 `projects.volume_ladder`，建书只物化第一阶，之后每封一卷抬一阶。
"""

from __future__ import annotations

from pathlib import Path

from alembic import op

revision = "0041"
down_revision = "0040"
branch_labels = None
depends_on = None


def _sql(name: str) -> str:
    return (Path(__file__).resolve().parents[2] / "app" / "db" / name).read_text()


def upgrade() -> None:
    bind = op.get_bind()
    raw = bind.connection.driver_connection
    with raw.cursor() as cur:
        cur.execute(_sql("volume_state_0041.sql"))


def downgrade() -> None:
    bind = op.get_bind()
    raw = bind.connection.driver_connection
    with raw.cursor() as cur:
        cur.execute("ALTER TABLE projects DROP COLUMN IF EXISTS volume_ladder")
        cur.execute("ALTER TABLE goals DROP COLUMN IF EXISTS end_chapter")
        cur.execute("ALTER TABLE goals DROP COLUMN IF EXISTS start_chapter")
