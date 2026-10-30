"""PRD v1.3.2 columns: author intent, chapter length preset, version source

Revision ID: 0008
Revises: 0007
Create Date: 2026-10-27
"""

from __future__ import annotations

from pathlib import Path

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def _sql(name: str) -> str:
    return (Path(__file__).resolve().parents[2] / "app" / "db" / name).read_text()


def upgrade() -> None:
    bind = op.get_bind()
    raw = bind.connection.driver_connection
    with raw.cursor() as cur:
        cur.execute(_sql("contract_fixes_0008.sql"))


def downgrade() -> None:
    pass
