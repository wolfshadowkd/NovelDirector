"""闸门结果制品（NarrativeOS v3.3 P0.5）

Revision ID: 0013
Revises: 0012
Create Date: 2026-11-03

G4-A / G6 的求值结果落库，带规则版本与判定器版本；定稿记录指回自己的制品。
"""

from __future__ import annotations

from pathlib import Path

from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def _sql(name: str) -> str:
    return (Path(__file__).resolve().parents[2] / "app" / "db" / name).read_text()


def upgrade() -> None:
    bind = op.get_bind()
    raw = bind.connection.driver_connection
    with raw.cursor() as cur:
        cur.execute(_sql("gate_results_0013.sql"))


def downgrade() -> None:
    # 闸门结果是审计证据：删表等于删除「当时按什么标准判的」。
    # 需要回退时手工执行（先导出数据）。
    pass
