"""运行时基线并入 Genesis（state_snapshots kind='initial', frozen=true）

Revision ID: 0019
Revises: 0018
Create Date: 2026-11-05

设计文档 §3.5：Genesis 是「故事开始那一刻的世界状态快照，冻结保存」，存在
`state_snapshots`（kind='initial' + frozen），每项目唯一，禁止 UPDATE / DELETE。
`runtime_baselines` 是同一件事的第二张表，而且可重复写，与「冻结、唯一」冲突。

0019 只做搬运：删掉重复的 kind='baseline' 行，把每本书最新一份基线写成 Genesis，
`projects.baseline_version` 与 Genesis 对齐，最后删表。代码侧同一提交里已切到
`state_snapshots`（`services/runtime.py`）。
"""

from __future__ import annotations

from pathlib import Path

from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


def _sql(name: str) -> str:
    return (Path(__file__).resolve().parents[2] / "app" / "db" / name).read_text()


def upgrade() -> None:
    bind = op.get_bind()
    raw = bind.connection.driver_connection
    with raw.cursor() as cur:
        cur.execute(_sql("baseline_to_genesis_0019.sql"))


def downgrade() -> None:
    # Genesis 是 L0 资产，重建专表只能还原结构、还原不了「哪一份才是原点」。
    # 与 0013~0018 同一处理：需要回退时先导出数据，再手工执行。
    pass
