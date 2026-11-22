"""OpeningConditions 作为项目列

Revision ID: 0024
Revises: 0023
Create Date: 2026-11-11

「故事从哪一刻开始」此前没有落点：建书时 Genesis 直接从圣经与人物推出状态，
时间起点是隐含的（就是「现在」）。Stage 5 方案把这件事显式化成一份文档——
2~3 个候选开局，作者选一个，选中的那个成为 Genesis 的输入。

存 `projects` 而不是 `world_bibles`：开局条件描述的是这本书的**叙述起点**，
不是世界设定；圣经可以有多个版本，而「从哪一刻开始讲」只能有一个答案。
"""

from __future__ import annotations

from pathlib import Path

from alembic import op

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None


def _sql(name: str) -> str:
    return (Path(__file__).resolve().parents[2] / "app" / "db" / name).read_text()


def upgrade() -> None:
    bind = op.get_bind()
    raw = bind.connection.driver_connection
    with raw.cursor() as cur:
        cur.execute(_sql("opening_conditions_0024.sql"))


def downgrade() -> None:
    # 开局条件是作者选过的方案，删列等于把「这本书从哪一刻开始」的判断丢掉；
    # 与 0013~0023 同一处理：需要回退时先导出数据，再手工执行。
    pass
