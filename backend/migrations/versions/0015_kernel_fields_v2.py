"""故事内核字段对齐方案 v2.0 §4.1

Revision ID: 0015
Revises: 0014
Create Date: 2026-11-04

0014 的字段是按 v3.x 语境起的；方案 v2.0 的 StoryKernel 是另一套字段名。
这里换成方案那一套（premise / core_conflict / narrative_engine /
reader_promise / core_payoffs / protagonist_ref / core_relationships /
direction）。
"""

from __future__ import annotations

from pathlib import Path

from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def _sql(name: str) -> str:
    return (Path(__file__).resolve().parents[2] / "app" / "db" / name).read_text()


def upgrade() -> None:
    bind = op.get_bind()
    raw = bind.connection.driver_connection
    with raw.cursor() as cur:
        cur.execute(_sql("story_kernels_0015.sql"))


def downgrade() -> None:
    # 改列名会把「当时按哪一版身份写的」一起抹掉，和 0013/0014 同一处理：手工回退。
    pass
