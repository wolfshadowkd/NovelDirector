"""删除已废弃的 director_turns.degrade_reason 列

Revision ID: 0042
Revises: 0041
Create Date: 2026-12-15

降级机制已整体下线：真实模型失败一律报错重试，不再产出「降级选项」，
`degrade_reason` 也没有任何读写方（2026-12-15 清理）。列留着只会让后来者
以为还有降级态，直接删掉。
"""

from __future__ import annotations

from alembic import op

revision = "0042"
down_revision = "0041"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE director_turns DROP COLUMN IF EXISTS degrade_reason")


def downgrade() -> None:
    op.execute(
        "ALTER TABLE director_turns ADD COLUMN IF NOT EXISTS degrade_reason VARCHAR(40)"
    )
