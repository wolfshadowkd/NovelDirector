"""Single field dictionary for DeltaItem validation and Projector dispatch.

This file is the implementation's contract source. Keep it in sync with
docs/contracts/delta_field_dictionary.yaml and M1 §6.
"""

from __future__ import annotations

FIELD_DICTIONARY: dict[str, set[str]] = {
    "character": {"status", "core_fear", "current_goal", "emotion", "power_state"},
    "relationship": {"affinity", "trust", "stance", "secrets", "relation_type"},
    "knowledge": {"add"},
    "item_holding": {"gain", "lose", "use", "destroy", "transfer"},
    "thread": {"state", "progress"},
    "foreshadow": {"plant", "reinforce", "reveal", "close"},
    "timeline": {"add_event"},
    "truth_fragment": {"reveal"},
    "world": {"danger", "plugin_state"},
    "goal": {"progress"},
}

# entity types whose item entity_id points at an existing row.
# This is the single source of truth: StateService derives its ownership lookup
# from this map, and ActionContract validation resolves target tables through it
# (see state/rules.py). Add an entity type here once and both follow.
ENTITY_TABLE = {
    "character": "characters",
    "relationship": "character_relationships",
    "knowledge": "characters",  # entity_id is the character id
    "item_holding": "item_holdings",
    "thread": "plot_threads",
    "foreshadow": "foreshadows",
    "truth_fragment": "truth_fragments",
    "timeline": "timeline_events",
    "world": "world_bibles",  # singleton per project: keyed by project_id
    "goal": "goals",
}

# entity types addressed by project_id instead of their own primary key
PROJECT_KEYED_ENTITIES = {"world"}

# fields that may be applied without an existing entity_id
CREATION_FIELDS = {
    ("timeline", "add_event"),
    ("knowledge", "add"),
}


def validate_shape(entity_type: str, field: str) -> None:
    allowed = FIELD_DICTIONARY.get(entity_type)
    if allowed is None:
        raise ValueError(f"unknown entity_type: {entity_type}")
    if field not in allowed:
        raise ValueError(f"field {field!r} is not allowed for entity_type {entity_type!r}")
