"""Architecture v2：Canon / Delta Draft / Chapter Spec / Provenance / Unknown

Revision ID: 0027
Revises: 0026
Create Date: 2026-11-12

对应《AI 商业网文共创平台：核心架构与完整工作流设计方案》的第一层落地：
把方案里的九个对象补成真实表，并给 Bible 一个一级文档归宿。

不做数据迁移：方案要求「定义与事实分离」，但既有数据仍按旧列读取；
新流程只通过新表写入，避免同一份内容出现两个写入口。
"""

from __future__ import annotations

from pathlib import Path

from alembic import op

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None


def _sql(name: str) -> str:
    return (Path(__file__).resolve().parents[2] / "app" / "db" / name).read_text()


def upgrade() -> None:
    # `ALTER TYPE ... ADD VALUE` 不能与使用该值的语句同事务，因此单独走
    # autocommit block：先补 planned 状态，再建依赖它的表。
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE foreshadow_state ADD VALUE IF NOT EXISTS 'planned'")

    bind = op.get_bind()
    raw = bind.connection.driver_connection
    with raw.cursor() as cur:
        cur.execute(_sql("architecture_v2_0027.sql"))


def downgrade() -> None:
    # 与 0013~0026 一致：这些表存的是作者确认过的事实与证据链，
    # 自动 drop 等于静默删除历史。需要回退时先导出再手工执行。
    pass
