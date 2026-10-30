from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Header, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import get_current_user
from app.db.session import get_session

SessionDep = Annotated[AsyncSession, Depends(get_session)]
UserDep = Annotated[dict, Depends(get_current_user)]


def idempotency_key(
    x_idempotency_key: str | None = Header(default=None, alias="X-Idempotency-Key"),
) -> str | None:
    return x_idempotency_key


IdempotencyKeyDep = Annotated[str | None, Depends(idempotency_key)]


def page_limit(limit: int = Query(default=100, ge=1, le=500)) -> int:
    return limit


LimitDep = Annotated[int, Depends(page_limit)]
