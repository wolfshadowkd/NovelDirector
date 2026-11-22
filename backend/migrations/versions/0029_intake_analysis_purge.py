"""清掉立项档案里的退役「创意解析」产物

Revision ID: 0029
Revises: 0028
Create Date: 2026-11-16

第一步「创意解析」节点已下线：原始创意直接进 Story Kernel Generator。
接口删了，但老书的 `setup_state.intake.analysis` 还留着，那是同一个节点的
第二份入口。见 `app/db/intake_analysis_purge_0029.sql`。

只摘 `analysis`，`idea` / `constraints` / `title` 是作者手写的原文，保留。
"""

from __future__ import annotations

from pathlib import Path

from alembic import op

revision = "0029"
down_revision = "0028"
branch_labels = None
depends_on = None


def _sql(name: str) -> str:
    return (Path(__file__).resolve().parents[2] / "app" / "db" / name).read_text()


def upgrade() -> None:
    bind = op.get_bind()
    raw = bind.connection.driver_connection
    with raw.cursor() as cur:
        cur.execute(_sql("intake_analysis_purge_0029.sql"))
