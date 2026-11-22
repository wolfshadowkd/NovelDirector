"""故事内核收敛为一份带状态的分层文档（Stage 1 Kernel）

Revision ID: 0022
Revises: 0021
Create Date: 2026-11-10

旧 Kernel 是 projects 上八个平铺列（premise / core_conflict / narrative_engine /
reader_promise / core_payoffs / core_relationships / story_direction + protagonist_id）。
Stage 1 方案把它定为一份**文档**：每个业务字段是 {value, status, source}，
十项必须存在、其中两项允许 unknown。

拆回八列就等于再次丢掉「哪些是 AI 推的、哪些是作者定的」，所以这里收敛成一列
JSONB（projects.kernel），整份文档原样存取。protagonist_id 保留为独立外键列——
它是引用，不是 Kernel 字段。
"""

from __future__ import annotations

from pathlib import Path

from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def _sql(name: str) -> str:
    return (Path(__file__).resolve().parents[2] / "app" / "db" / name).read_text()


def upgrade() -> None:
    bind = op.get_bind()
    raw = bind.connection.driver_connection
    with raw.cursor() as cur:
        cur.execute(_sql("kernel_document_0022.sql"))


def downgrade() -> None:
    # 旧列已被新文档取代；把一份带 status/source 的文档压回八个 TEXT 列会丢掉
    # 「哪条是确认过的」这一信息，回退等于制造一份看起来更权威、实际更含糊的记录。
    # 与 0013~0021 同一处理：需要回退时先导出数据，再手工执行。
    pass
