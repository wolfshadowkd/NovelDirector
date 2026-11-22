"""拓宽创作配置字段以支持定稿版枚举

Revision ID: 0033
Revises: 0032
Create Date: 2026-11-21

将 projects 表中的 pov_mode, story_scale, opening_style 字段拓宽至 VARCHAR(50)，
支持 chronological_from_zero, short_1_5w 等长枚举值。
"""

from __future__ import annotations

from pathlib import Path

from alembic import op

revision = "0033"
down_revision = "0032"
branch_labels = None
depends_on = None


def _sql(name: str) -> str:
    return (Path(__file__).resolve().parents[2] / "app" / "db" / name).read_text()


def upgrade() -> None:
    bind = op.get_bind()
    raw = bind.connection.driver_connection
    with raw.cursor() as cur:
        cur.execute(_sql("project_creation_config_0033.sql"))


def downgrade() -> None:
    pass
