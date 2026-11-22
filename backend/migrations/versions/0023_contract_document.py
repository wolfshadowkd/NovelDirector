"""Baseline Contract v0 作为文档存进圣经

Revision ID: 0023
Revises: 0022
Create Date: 2026-11-11

契约此前只有一种形态：`world_bibles.rules` 里的条款（clause），每条必须绑一个
判定器键给闸门用。Stage 4 方案把「作者确认的约束」定义成另一份文档
（rules[] / unresolved_constraints[] / change_policy），字段与 clause 并不相同：
它带 source_refs 与 validation.method，但没有 judge。

两者不是新旧关系，是两层：clause 回答「这一章机器能查什么」，rule 回答
「这本书必须遵守什么」。硬压成一份，只会让 semantic 的规则变成 judge=none 的
空壳。因此新增一列 `world_bibles.contract`，与 `rules` 同一行、同一版本号。
"""

from __future__ import annotations

from pathlib import Path

from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None


def _sql(name: str) -> str:
    return (Path(__file__).resolve().parents[2] / "app" / "db" / name).read_text()


def upgrade() -> None:
    bind = op.get_bind()
    raw = bind.connection.driver_connection
    with raw.cursor() as cur:
        cur.execute(_sql("contract_document_0023.sql"))


def downgrade() -> None:
    # 契约文档是这一版唯一的内容载体，删列等于把作者确认过的约束丢掉；
    # 与 0013~0022 同一处理：需要回退时先导出数据，再手工执行。
    pass
