"""三层压力体系 L0 (pressure_canon)

Revision ID: 0034
Revises: 0033
Create Date: 2026-11-24

在 projects 表增加 pressure_canon（压力法则，一次/书）与版本号。
L1 ChapterPressure 不建新表：它随 ChapterBlueprint 存在 plan_snapshot 里。
"""

from __future__ import annotations

from pathlib import Path

from alembic import op

revision = "0034"
down_revision = "0033"
branch_labels = None
depends_on = None


def _sql(name: str) -> str:
    return (Path(__file__).resolve().parents[2] / "app" / "db" / name).read_text()


def upgrade() -> None:
    bind = op.get_bind()
    raw = bind.connection.driver_connection
    with raw.cursor() as cur:
        cur.execute(_sql("story_pressure_0034.sql"))


def downgrade() -> None:
    pass
