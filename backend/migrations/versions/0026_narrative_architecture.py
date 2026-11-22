"""Narrative Architecture 作为项目列

Revision ID: 0026
Revises: 0025
Create Date: 2026-11-11

这一步排在 Genesis 之后、黄金三章之前：细纲是**局部**产物，没有宏观结构时
模型只能按爽点节奏凑三章——两条主线变成一条的附庸、谜题埋了不填、结局方向
没人定。这三件事在细纲阶段都看不出来，要到第 80 章才炸。

Architecture 是设计文档而不是状态：不进 `state_snapshots`，只存
`projects.narrative_architecture`，建书时把版本与确认时间记进快照的
`source_refs`。
"""

from __future__ import annotations

from pathlib import Path

from alembic import op

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None


def _sql(name: str) -> str:
    return (Path(__file__).resolve().parents[2] / "app" / "db" / name).read_text()


def upgrade() -> None:
    bind = op.get_bind()
    raw = bind.connection.driver_connection
    with raw.cursor() as cur:
        cur.execute(_sql("architecture_0026.sql"))


def downgrade() -> None:
    # 架构是作者确认过的设计，删列等于把「细纲为什么这么写」的证据丢掉；
    # 与 0013~0025 同一处理：需要回退时先导出数据再手工执行。
    pass
