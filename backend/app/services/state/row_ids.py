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
