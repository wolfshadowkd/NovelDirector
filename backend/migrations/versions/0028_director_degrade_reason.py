"""Director 降级归因

Revision ID: 0028
Revises: 0027
Create Date: 2026-11-13

`degraded` 一句话盖住「超时 / 写坏 JSON / 全被规则拦下」三种故障，
作者看到的都是「模型没有返回可用结果」，处置方式却是三回事。
见 `app/db/director_degrade_0028.sql`。
"""

from __future__ import annotations

from pathlib import Path

from alembic import op

revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None


def _sql(name: str) -> str:
    return (Path(__file__).resolve().parents[2] / "app" / "db" / name).read_text()


def upgrade() -> None:
    bind = op.get_bind()
    raw = bind.connection.driver_connection
    with raw.cursor() as cur:
        cur.execute(_sql("director_degrade_0028.sql"))


def downgrade() -> None:
    # 只是归因诊断列，为空不影响任何读写；但回退后上一批的降级原因会
    # 从「说得清」退化成「说不清」，所以与 0013~0027 一致，不自动删。
    pass
