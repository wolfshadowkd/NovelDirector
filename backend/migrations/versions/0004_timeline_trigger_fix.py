"""allow timeline add_event to carry a new entity id

Revision ID: 0004
Revises: 0003
Create Date: 2026-10-25
"""

from __future__ import annotations

from pathlib import Path

from alembic import op


revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def _sql(name: str) -> str:
    return (Path(__file__).resolve().parents[2] / "app" / "db" / name).read_text()


def upgrade() -> None:
    bind = op.get_bind()
    raw = bind.connection.driver_connection
    with raw.cursor() as cur:
        cur.execute(_sql("contract_fixes_0004.sql"))


def downgrade() -> None:
    pass
