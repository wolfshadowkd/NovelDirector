"""质量闸门状态 (chapter_versions.gate_status / chapters.gate_detail)

Revision ID: 0035
Revises: 0034
Create Date: 2026-11-24

v4.0 P0-4：未过闸的稿子要留痕，但不得冒充定稿。
"""

from __future__ import annotations

from pathlib import Path

from alembic import op

revision = "0035"
down_revision = "0034"
branch_labels = None
depends_on = None


def _sql(name: str) -> str:
    return (Path(__file__).resolve().parents[2] / "app" / "db" / name).read_text()


def upgrade() -> None:
    bind = op.get_bind()
    raw = bind.connection.driver_connection
    with raw.cursor() as cur:
        cur.execute(_sql("chapter_gate_status_0035.sql"))


def downgrade() -> None:
    pass
