"""Deterministic row ids for projection-only tables.

Some state tables are *derived* rows rather than authored entities. Their ids are
never supplied by the Delta author, so both the projector (writes to the DB) and
the StateView (rebuilds the same row in memory for replay) have to mint one.

Minting `uuid.uuid4()` on each side makes the two copies disagree, which then
shows up as a phantom `only_in_db` / `only_in_replay` pair in `reconcile()`.
Deriving the id from the row's natural key keeps projector and replay in
lock-step while remaining stable across processes and restarts.
"""

from __future__ import annotations

import uuid
from typing import Any

# Fixed namespace for all NovelDirector derived rows. Never change it: doing so
# invalidates every previously minted id and breaks replay of old branches.
_ROWS_NS = uuid.UUID("8f2c1d64-3b47-4f9a-9a1e-6d0c5b7a2e31")


def knowledge_row_id(
    project_id: Any,
    character_id: Any,
    fact_key: Any,
    known_at_loop: Any = 1,
) -> str:
    """Id of a `character_knowledge` row, keyed by its unique constraint."""
    key = f"knowledge:{project_id}:{character_id}:{fact_key}:{int(known_at_loop or 1)}"
    return str(uuid.uuid5(_ROWS_NS, key))


def character_goal_row_id(
    project_id: Any,
    character_id: Any,
    content: Any,
    horizon: Any = "scene",
) -> str:
    """Id of a `character_goals` row created by a Delta.

    `character_goals` 没有业务唯一键（同一个人可以有两个措辞相同的目标），
    所以用「项目 + 人物 + 措辞 + 层级」派生。副作用是同一人物在同一层级重复
    写一条一模一样的措辞会被认成同一条目标——那本来也不是两次不同的意图。
    """
    key = f"character_goal:{project_id}:{character_id}:{horizon}:{content}"
    return str(uuid.uuid5(_ROWS_NS, key))
