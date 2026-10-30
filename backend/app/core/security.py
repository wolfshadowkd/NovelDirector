from __future__ import annotations

from fastapi import Depends, Header, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.session import fetch_one, get_session


async def get_current_user(
    session: AsyncSession = Depends(get_session),  # noqa: B008 - FastAPI dependency idiom
    x_user_id: str | None = Header(default=None, alias="X-User-Id"),
) -> dict:
    """dev: inject seed user; prod: require a real token (not implemented in V0).

    The PRD explicitly forbids bypassing AuthGuard in business code. This
    dependency is the only place that resolves identity.
    """
    if settings.auth_mode == "prod":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "UNAUTHORIZED", "message": "prod auth is not implemented yet"},
        )
    user_id = x_user_id or settings.dev_user_id
    user = await fetch_one(
        session,
        "SELECT id, email, nickname, plan FROM users WHERE id = :id",
        id=user_id,
    )
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "UNAUTHORIZED", "message": "unknown dev user"},
        )
    return user
