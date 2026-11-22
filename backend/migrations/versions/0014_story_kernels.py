"""故事内核（Story Kernel）

Revision ID: 0014
Revises: 0013
Create Date: 2026-11-04

身份层落库：一句话故事、主角欲望、对抗力量、对读者的承诺、不可违背。
契约由它派生（derive_clauses 是纯函数），派生结果一并留档。
"""

from __future__ import annotations

from pathlib import Path

from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def _sql(name: str) -> str:
    return (Path(__file__).resolve().parents[2] / "app" / "db" / name).read_text()


def upgrade() -> None:
    bind = op.get_bind()
    raw = bind.connection.driver_connection
    with raw.cursor() as cur:
        cur.execute(_sql("story_kernels_0014.sql"))


def downgrade() -> None:
    # 内核是「当时为什么这样写」的依据：删表等于把历史章节的身份依据一起删了。
    # 需要回退时手工执行（先导出数据）。
    pass
