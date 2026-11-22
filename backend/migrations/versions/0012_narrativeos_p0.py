"""NarrativeOS v3.2 P0 backbone

Revision ID: 0012
Revises: 0011
Create Date: 2026-11-03

契约独立、运行时 T=0 基线、豁免、Canon 事件类型、定稿记录与 outbox。
"""

from __future__ import annotations

from pathlib import Path

from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def _sql(name: str) -> str:
    return (Path(__file__).resolve().parents[2] / "app" / "db" / name).read_text()


def upgrade() -> None:
    bind = op.get_bind()
    raw = bind.connection.driver_connection
    with raw.cursor() as cur:
        cur.execute(_sql("contract_fixes_0012.sql"))


def downgrade() -> None:
    # 基线/契约/定稿记录一旦写入就是历史证据，自动降级等于删除证据；
    # 需要回退时手工执行（先导出数据）。
    pass
