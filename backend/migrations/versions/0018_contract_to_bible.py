"""Contract 从 narrative_contracts 搬到 world_bibles.rules + project_snapshots

Revision ID: 0018
Revises: 0017
Create Date: 2026-11-05

设计文档 §6.2 定了：Contract 不是一张表，是「平台规则包 + 本书规则条目」。规则条目
存在 `world_bibles.rules` 里；版本只是「第几版确认过」，快照只存引用
（`project_snapshots`，kind='contract'），正文只有圣经那一份。

0018 只做搬运，不改表结构：

1. 老形状的圣经规则（`{rule_type, params, hard}`）规整成 ContractRule；
2. 每本书已确认的最新一版契约条款并进 `rules`（同 id 以契约为准）；
3. `contract_version > 0` 的书补一份引用式快照；
4. 删掉 `narrative_contracts`。

代码侧同一提交里已切到新读写路径（`services/contract.py`），所以删表不会留下
悬空读写。
"""

from __future__ import annotations

from pathlib import Path

from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def _sql(name: str) -> str:
    return (Path(__file__).resolve().parents[2] / "app" / "db" / name).read_text()


def upgrade() -> None:
    bind = op.get_bind()
    raw = bind.connection.driver_connection
    with raw.cursor() as cur:
        cur.execute(_sql("contract_to_bible_0018.sql"))


def downgrade() -> None:
    # 快照是「当时确认过哪一版规则」的证据，重建专表只能还原结构、还原不了
    # 被并进圣经的那份条款。与 0013~0017 同一处理：需要回退时先导出数据，再手工执行。
    pass
