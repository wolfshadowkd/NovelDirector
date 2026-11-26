from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time

from fastapi import Depends, Header, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.session import fetch_one, get_session


def _decode_hs256_jwt(token: str, secret: str) -> dict:
    """Verify an HS256 JWT without external dependencies and return its payload."""
    parts = token.split(".")
    if len(parts) != 3:
        raise ValueError("malformed token")
    header_b64, payload_b64, sig_b64 = parts

    def _b64decode(segment: str) -> bytes:
        padding = "=" * (-len(segment) % 4)
        return base64.urlsafe_b64decode(segment + padding)

    header = json.loads(_b64decode(header_b64))
    if header.get("alg") != "HS256":
        raise ValueError("unsupported alg")

    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    expected_sig = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    actual_sig = _b64decode(sig_b64)
    if not hmac.compare_digest(expected_sig, actual_sig):
        raise ValueError("invalid signature")

    payload = json.loads(_b64decode(payload_b64))
    exp = payload.get("exp")
    if exp is not None and float(exp) < time.time():
        raise ValueError("token expired")
    return payload


async def get_current_user(
    session: AsyncSession = Depends(get_session),  # noqa: B008 - FastAPI dependency idiom
    x_user_id: str | None = Header(default=None, alias="X-User-Id"),
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> dict:
    """Resolve authenticated user; prod verifies HS256 Bearer JWT, dev allows X-User-Id."""
    if settings.auth_mode == "prod":
        if not settings.jwt_secret:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail={"code": "UNAUTHORIZED", "message": "prod JWT secret is not configured"},
            )
        if not authorization or not authorization.lower().startswith("bearer "):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail={"code": "UNAUTHORIZED", "message": "missing bearer token"},
            )
        token = authorization[7:].strip()
        try:
            claims = _decode_hs256_jwt(token, settings.jwt_secret)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail={"code": "UNAUTHORIZED", "message": f"invalid bearer token: {exc}"},
            ) from exc
        user_id = str(claims.get("sub") or claims.get("user_id") or "").strip()
        if not user_id:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail={"code": "UNAUTHORIZED", "message": "token missing subject"},
            )
        user = await fetch_one(
            session,
            "SELECT id, email, nickname, plan FROM users WHERE id = :id",
            id=user_id,
        )
        if not user:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail={"code": "UNAUTHORIZED", "message": "unknown user"},
            )
        return user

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
