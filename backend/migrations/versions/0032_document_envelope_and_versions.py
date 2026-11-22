"""文档信封、双版本指针与AI修订预览表

Revision ID: 0032
Revises: 0031
Create Date: 2026-11-21

建立通用的项目文档版本快照表 (project_document_versions)、
文档双版本指针表 (project_doc_pointers) 以及修订预览表 (revision_previews)。
支持字段级来源权限保护 (field_sources)、DAG级联过期与快照追溯。
"""

from __future__ import annotations

from pathlib import Path

from alembic import op

revision = "0032"
down_revision = "0031"
branch_labels = None
depends_on = None


def _sql(name: str) -> str:
    return (Path(__file__).resolve().parents[2] / "app" / "db" / name).read_text()


def upgrade() -> None:
    bind = op.get_bind()
    raw = bind.connection.driver_connection
    with raw.cursor() as cur:
        cur.execute(_sql("document_envelope_0032.sql"))


def downgrade() -> None:
    pass
