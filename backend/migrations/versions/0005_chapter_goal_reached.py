"""add chapter_status.goal_reached

Revision ID: 0005
Revises: 0004
Create Date: 2026-10-26
"""

from __future__ import annotations

from pathlib import Path

from alembic import op


revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def _sql(name: str) -> str:
    return (Path(__file__).resolve().parents[2] / "app" / "db" / name).read_text()


def upgrade() -> None:
    bind = op.get_bind()
    raw = bind.connection.driver_connection
    with raw.cursor() as cur:
        cur.execute(_sql("contract_fixes_0005.sql"))


def downgrade() -> None:
    # PostgreSQL cannot drop a single enum value; rolling back would require
    # rebuilding the type, which is not worth the risk for a state label.
    pass
