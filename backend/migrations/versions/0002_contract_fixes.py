"""contract fixes for the v0.1 implementation

Revision ID: 0002
Revises: 0001
Create Date: 2026-10-25
"""

from __future__ import annotations

from pathlib import Path

from alembic import op


revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def _sql(name: str) -> str:
    return (Path(__file__).resolve().parents[2] / "app" / "db" / name).read_text()


def upgrade() -> None:
    bind = op.get_bind()
    raw = bind.connection.driver_connection
    with raw.cursor() as cur:
        cur.execute(_sql("contract_fixes.sql"))


def downgrade() -> None:
    # The baseline downgrade drops the whole schema; this migration is only
    # intended to move forward from the v1.2.1 design baseline.
    pass
