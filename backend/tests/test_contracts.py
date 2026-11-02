from __future__ import annotations

import os
from pathlib import Path
from typing import get_args

import pytest
import yaml
from sqlalchemy import create_engine, text

from app.schemas.contracts import DeltaSource, EntityType, PresentationRequirement
from app.services.state.field_dictionary import FIELD_DICTIONARY

CONTRACT_PATH = (
    Path(__file__).resolve().parents[2]
    / "docs"
    / "contracts"
    / "delta_field_dictionary.yaml"
)

_ASYNC_URL = os.getenv(
    "TEST_DATABASE_URL",
    "postgresql+asyncpg://sean@127.0.0.1:5433/noveldirector_test",
)
SYNC_URL = os.getenv(
    "TEST_DATABASE_URL_SYNC",
    _ASYNC_URL.replace("+asyncpg", "+psycopg2"),
)


@pytest.fixture(scope="module")
def engine():
    engine = create_engine(SYNC_URL)
    yield engine
    engine.dispose()


def _enum_values(conn, name: str) -> set[str]:
    rows = conn.execute(
        text(
            "SELECT e.enumlabel FROM pg_enum e JOIN pg_type t ON t.oid = e.enumtypid "
            "WHERE t.typname = :name"
        ),
        {"name": name},
    )
    return {row[0] for row in rows}


def test_migration_head_and_table_count(engine):
    with engine.connect() as conn:
        version = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
        assert version == "0011"
        count = conn.execute(
            text("SELECT count(*) FROM pg_tables WHERE schemaname = 'public'")
        ).scalar_one()
        # 41 design tables + narrative_branches + alembic_version
        assert count >= 43


def test_enum_contracts_match_pydantic(engine):
    with engine.connect() as conn:
        assert _enum_values(conn, "delta_source") >= set(get_args(DeltaSource))
        assert _enum_values(conn, "delta_item_entity") == set(get_args(EntityType))
        assert _enum_values(conn, "presentation_requirement") == set(
            get_args(PresentationRequirement)
        )


def test_field_dictionary_matches_contract():
    contract = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))
    entities = contract["entities"]
    assert set(entities) == set(FIELD_DICTIONARY)
    for entity_type, spec in entities.items():
        assert set(spec["fields"]) == FIELD_DICTIONARY[entity_type], entity_type


def test_seed_taxonomy(engine):
    with engine.connect() as conn:
        genres = conn.execute(text("SELECT count(*) FROM genres")).scalar_one()
        platforms = conn.execute(
            text("SELECT count(*) FROM platform_profiles")
        ).scalar_one()
        assert genres >= 15
        assert platforms >= 2
