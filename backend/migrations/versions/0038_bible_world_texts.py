"""Bible v3 补丁：世界的 background / setting 独立成列

Revision ID: 0038
Revises: 0037
Create Date: 2026-12-04

见 `app/db/bible_world_texts_0038.sql`。0037 建 `bible_worlds` 时只有
`core_premise` 与 `summary`，投影层不得不用同一句话填充 `background` 和
`setting`。本迁移把这两个字段变成真实列，并把老数据里误存在 `summary` 的
世界背景搬回 `background`。
"""

from __future__ import annotations

from pathlib import Path

from alembic import op

revision = "0038"
down_revision = "0037"
branch_labels = None
depends_on = None


def _sql(name: str) -> str:
    return (Path(__file__).resolve().parents[2] / "app" / "db" / name).read_text()


def upgrade() -> None:
    bind = op.get_bind()
    raw = bind.connection.driver_connection
    with raw.cursor() as cur:
        cur.execute(_sql("bible_world_texts_0038.sql"))


def downgrade() -> None:
    bind = op.get_bind()
    raw = bind.connection.driver_connection
    with raw.cursor() as cur:
        cur.execute("ALTER TABLE bible_worlds DROP COLUMN IF EXISTS setting")
        cur.execute("ALTER TABLE bible_worlds DROP COLUMN IF EXISTS background")
