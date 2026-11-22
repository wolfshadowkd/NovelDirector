"""Kernel 从 story_kernels 专表搬回 projects 的 Kernel 列

Revision ID: 0017
Revises: 0016
Create Date: 2026-11-05

设计文档 §6.1 定了：一本书一行，**当前 Kernel 就存 projects 表的 Kernel 字段列**
（premise / core_conflict / narrative_engine / reader_promise / core_payoffs /
core_relationships / protagonist_id / story_direction），历史版本进
project_snapshots（kind='kernel'）。读当前内核不该聚合任何表。

0016 已经把 8 列和 project_snapshots 建好了，本次只做两件事：

1. 把 story_kernels 里已有的行搬过去——每本书取最新一行写回 projects 列，
   status='confirmed' 的每一版补一份快照；
2. 删掉 story_kernels。

代码侧同一提交里已切到 projects 列（`services/kernel.py`），所以删表不会
留下悬空读写。
"""

from __future__ import annotations

from pathlib import Path

from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def _sql(name: str) -> str:
    return (Path(__file__).resolve().parents[2] / "app" / "db" / name).read_text()


def upgrade() -> None:
    bind = op.get_bind()
    raw = bind.connection.driver_connection
    with raw.cursor() as cur:
        cur.execute(_sql("kernel_to_projects_0017.sql"))


def downgrade() -> None:
    # 快照是「当时的身份」的证据，重建专表只能还原结构、还原不了被覆盖的草稿。
    # 与 0013/0014/0015/0016 同一处理：需要回退时先导出数据，再手工执行。
    pass
