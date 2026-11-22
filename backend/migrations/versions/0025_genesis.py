"""Genesis 作为项目列

Revision ID: 0025
Revises: 0024
Create Date: 2026-11-11

Genesis 此前只在建书事务里由 reducer 从（空的）事实表推出来，于是新书的
「初始状态」几乎是空的：人物没有位置、没有物资、认知是空白。

这一版把 Genesis 显式化成一份**由模型按已确认上游生成、由作者确认**的文档，
存在 `projects.genesis`，建书时随快照一起冻结。

存 `projects` 而不是 `state_snapshots`：确认之前它是草案（可以重生成），
而 `state_snapshots` 里的一切都是已提交的历史。
"""

from __future__ import annotations

from pathlib import Path

from alembic import op

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None


def _sql(name: str) -> str:
    return (Path(__file__).resolve().parents[2] / "app" / "db" / name).read_text()


def upgrade() -> None:
    bind = op.get_bind()
    raw = bind.connection.driver_connection
    with raw.cursor() as cur:
        cur.execute(_sql("genesis_0025.sql"))


def downgrade() -> None:
    # Genesis 是作者确认过的初始状态，删列等于把「第一章为什么是这个样子」
    # 的唯一证据丢掉；与 0013~0024 同一处理：需要回退时先导出数据再手工执行。
    pass
