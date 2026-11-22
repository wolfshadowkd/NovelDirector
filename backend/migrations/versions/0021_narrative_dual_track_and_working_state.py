"""叙事双轨制与工作态沙盒（Narrative Dual-Track & Working State Sandbox）

Revision ID: 0021
Revises: 0020
Create Date: 2026-11-06

引入叙事剧情弧 (narrative_arcs)、工作态会话与明细 (chapter_working_sessions, chapter_working_deltas)、
节拍戏剧计划 (beat_plans) 以及选项戏剧意图 (choice_options.dramatic_intent)。
"""

from __future__ import annotations

from pathlib import Path

from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def _sql(name: str) -> str:
    return (Path(__file__).resolve().parents[2] / "app" / "db" / name).read_text()


def upgrade() -> None:
    bind = op.get_bind()
    raw = bind.connection.driver_connection
    with raw.cursor() as cur:
        cur.execute(_sql("narrative_dual_track_0021.sql"))


def downgrade() -> None:
    pass

