from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings

engine = create_async_engine(
    settings.async_database_url,
    pool_pre_ping=True,
    pool_size=5,
    max_overflow=10,
)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


async def get_session() -> AsyncIterator[AsyncSession]:
    async with SessionLocal() as session:
        yield session


async def fetch_one(session: AsyncSession, sql: str, **params: Any) -> dict[str, Any] | None:
    result = await session.execute(text(sql), params)
    row = result.mappings().first()
    return dict(row) if row else None


async def fetch_all(session: AsyncSession, sql: str, **params: Any) -> list[dict[str, Any]]:
    result = await session.execute(text(sql), params)
    return [dict(row) for row in result.mappings().all()]


async def scalar(session: AsyncSession, sql: str, **params: Any) -> Any:
    result = await session.execute(text(sql), params)
    return result.scalar()


async def execute(session: AsyncSession, sql: str, **params: Any) -> None:
    await session.execute(text(sql), params)


async def close_engine() -> None:
    await engine.dispose()
