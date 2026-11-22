"""呈现义务收敛为 delta_items.must_present

Revision ID: 0020
Revises: 0019
Create Date: 2026-11-05

文档 v2.0 §6.7 / §889 第 6 条只有一个布尔：`must_present = true` 的明细有且
仅有一个 enact 主呈现，`false` 的可无主呈现。旧的三态 `presentation_requirement`
与进度列 `presentation_state` 是同一件事的第二、第三份真值，两处必然漂移。

本迁移：
- 以 `presentation_requirement` 为准整体重算 `must_present`（0016 之后写入的
  行都吃的是列默认值，不能直接信）；
- 删除 `presentation_requirement` / `presentation_state` 两列与两个枚举；
- 重建 `guard_delta_items()`，delta_items 回到严格 append-only（只许 entity_id
  回填），并补上 0011 漏比的 project_id / causal_refs / must_present。

`beat_delta_items.mode` 保持不变：它是呈现方式的权威记录（enact / mention /
consequence / offstage），自动分配策略只产生 enact，其余留给作者手工指定。
"""

from __future__ import annotations

from pathlib import Path

from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def _sql(name: str) -> str:
    return (Path(__file__).resolve().parents[2] / "app" / "db" / name).read_text()


def upgrade() -> None:
    bind = op.get_bind()
    raw = bind.connection.driver_connection
    with raw.cursor() as cur:
        cur.execute(_sql("must_present_0020.sql"))


def downgrade() -> None:
    # 两列一旦删除，「哪条明细当时被标成 may_mention」就只剩 beat_delta_items
    # 的 mode 可以反推，而自动分配只写 enact——回退会凭空造出一个更窄的历史。
    # 与 0013~0019 同一处理：需要回退时先导出数据，再手工执行。
    pass
