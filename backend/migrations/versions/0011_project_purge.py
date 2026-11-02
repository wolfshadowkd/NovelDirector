"""Purge escape hatch for the append-only guards

Revision ID: 0011
Revises: 0010
Create Date: 2026-10-31

`state_deltas` / `delta_items` / `analytics_events` / `usage_records` 的 guard 是
`BEFORE DELETE OR UPDATE` 直接 RAISE，而删除 projects 会级联删前两张表、并把后两张
表的 project_id 置空——「彻底删除已归档小说」因此被数据库层挡死。这里给 guard 加一个
只在 `set_config('noveldirector.purge','on', true)` 时生效的逃生阀。
"""

from __future__ import annotations

from pathlib import Path

from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def _sql(name: str) -> str:
    return (Path(__file__).resolve().parents[2] / "app" / "db" / name).read_text()


def upgrade() -> None:
    bind = op.get_bind()
    raw = bind.connection.driver_connection
    with raw.cursor() as cur:
        cur.execute(_sql("purge_guard_0011.sql"))


def downgrade() -> None:
    # 函数体只多了一个 IF 分支；降级回旧版本需要手写完整函数体，而旧版本本身就
    # 挡死了合法需求，所以这里不做自动降级。
    pass
