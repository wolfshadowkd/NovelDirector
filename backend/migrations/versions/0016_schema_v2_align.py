"""对齐《产品系统设计文档 v2.0》的 schema

Revision ID: 0016
Revises: 0015
Create Date: 2026-11-04

设计文档 v2.0 与 `docs/schema-v2.sql` 已定稿（49 表）。本次迁移把库对齐到它：

- 4 个新枚举 + 2 个枚举加值
- 6 张新表：project_snapshots / plugin_registry / character_goals /
  narrative_state_entries / beat_performances / actor_proposals
- 29 个新列，含 projects 的 Kernel 当前值 8 列与版本指针 2 列
- 1 个复合外键：projects.protagonist_id 必须指向本项目的人物
- 3 处约束调整：state_snapshots 唯一约束含 kind、uq_one_genesis、idx_deltas_replay

**只做加法，不删表不删列。** 被文档取代的 6 张表（story_kernels /
narrative_contracts / runtime_baselines / narrative_branches /
chapter_finalizations / outbox_events）留到代码改造完成后由 0017 下线——先让新结构
就位、再搬数据、最后拆旧壳，中间态不打断服务。
"""

from __future__ import annotations

from pathlib import Path

from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def _sql(name: str) -> str:
    return (Path(__file__).resolve().parents[2] / "app" / "db" / name).read_text()


def upgrade() -> None:
    bind = op.get_bind()
    raw = bind.connection.driver_connection
    with raw.cursor() as cur:
        cur.execute(_sql("schema_v2_align_0016.sql"))


def downgrade() -> None:
    # 新表一旦写入就是「当时的 Kernel / 豁免 / 表演」的证据，删列删表等于抹掉依据。
    # 与 0013/0014/0015 同一处理：需要回退时先导出数据，再手工执行。
    pass
