"""Bible 实体生命周期阶段（active / inactive）

Revision ID: 0040
Revises: 0039
Create Date: 2026-12-09

见 `app/db/bible_entity_stage_0040.sql`。骨架期要同时落「已登台」与「已声明但
未登台」的实体，后者不做完整性审计、也不进 Genesis / 契约实例化，靠 stage 区分。
"""

from __future__ import annotations

from pathlib import Path

from alembic import op

revision = "0040"
down_revision = "0039"
branch_labels = None
depends_on = None

_COLUMNS = (
    "bible_worlds",
    "bible_rules",
    "bible_power_systems",
    "bible_characters",
    "bible_relationships",
    "bible_factions",
    "bible_locations",
    "bible_items",
    "bible_mysteries",
)


def _sql(name: str) -> str:
    return (Path(__file__).resolve().parents[2] / "app" / "db" / name).read_text()


def upgrade() -> None:
    bind = op.get_bind()
    raw = bind.connection.driver_connection
    with raw.cursor() as cur:
        cur.execute(_sql("bible_entity_stage_0040.sql"))


def downgrade() -> None:
    bind = op.get_bind()
    raw = bind.connection.driver_connection
    with raw.cursor() as cur:
        cur.execute("DROP INDEX IF EXISTS idx_bible_characters_stage")
        cur.execute("DROP INDEX IF EXISTS idx_bible_factions_stage")
        cur.execute("DROP INDEX IF EXISTS idx_bible_locations_stage")
        cur.execute("DROP INDEX IF EXISTS idx_bible_items_stage")
        for table in _COLUMNS:
            cur.execute(f"ALTER TABLE {table} DROP COLUMN IF EXISTS stage")
