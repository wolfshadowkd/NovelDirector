"""bookshelf: projects.setup_state + shelf ordering index

Revision ID: 0007
Revises: 0006
Create Date: 2026-10-26
"""

from __future__ import annotations

from pathlib import Path

from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def _sql(name: str) -> str:
    return (Path(__file__).resolve().parents[2] / "app" / "db" / name).read_text()


def upgrade() -> None:
    bind = op.get_bind()
    raw = bind.connection.driver_connection
    with raw.cursor() as cur:
        cur.execute(_sql("contract_fixes_0007.sql"))


def downgrade() -> None:
    pass
