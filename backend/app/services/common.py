from __future__ import annotations

import hashlib
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


def json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def count_words(text_value: str | None) -> int:
    """Character count of prose, ignoring whitespace.

    Every caller must use this: mixing `len(text)` with "strip whitespace then
    len" made the same chapter report two different word counts (and the length
    hard check in FR-ONB-08 reads this number).
    """
    if not text_value:
        return 0
    return len("".join(text_value.split()))


def payload_hash(value: Any) -> str:
    return hashlib.sha256(json_dumps(value).encode("utf-8")).hexdigest()


def checksum(value: Any) -> str:
    return hashlib.sha256(json_dumps(value).encode("utf-8")).hexdigest()


@asynccontextmanager
async def transaction(session: AsyncSession) -> AsyncIterator[None]:
    """Run a write workflow in one transaction.

    Request-scoped sessions may already hold an implicit read transaction
    (auth lookup, ownership check). Commit that read before opening the
    write transaction so PostgreSQL advisory xact locks behave predictably.
    """
    if session.in_transaction():
        await session.commit()
    async with session.begin():
        yield


async def touch_project(session: AsyncSession, project_id: str) -> None:
    """Recompute `projects.total_words` and bump `updated_at`.

    `total_words` was never maintained (the bookshelf would have shown 0 for
    every book); deriving it from chapters keeps the column honest without a
    second source of truth. `updated_at` drives the shelf's "last edited" sort.
    """
    await session.execute(
        text(
            """
            UPDATE projects p
            SET total_words = COALESCE(
                    (SELECT SUM(c.word_count) FROM chapters c WHERE c.project_id = p.id), 0
                ),
                updated_at = now()
            WHERE p.id = :pid
            """
        ),
        {"pid": project_id},
    )
