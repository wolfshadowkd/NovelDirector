"""项目创作配置 (pov_mode, story_scale, chapter_word_target, opening_style)

Revision ID: 0031
Revises: 0030
Create Date: 2026-11-20

在 projects 表增加人称视角、体量档位、单章建议字数、开局切入偏好等创作配置。
这 4 个参数属于项目级配置，不写入 Story Kernel，精准分派给下游节点。
"""

from __future__ import annotations

from pathlib import Path

from alembic import op

revision = "0031"
down_revision = "0030"
branch_labels = None
depends_on = None


def _sql(name: str) -> str:
    return (Path(__file__).resolve().parents[2] / "app" / "db" / name).read_text()


def upgrade() -> None:
    bind = op.get_bind()
    raw = bind.connection.driver_connection
    with raw.cursor() as cur:
        cur.execute(_sql("project_creation_config_0031.sql"))


def downgrade() -> None:
    pass
