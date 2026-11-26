"""鉴权：prod 模式必须真的校验 JWT，`/docs` 必须要求登录 + 项目归属。

## 背景

2026-11-25 核对时，`security.py` 在 `auth_mode == "prod"` 时直接抛
「prod auth is not implemented yet」——等于生产环境**没有任何可用登录方式**，
只能一直跑在 dev 模式（谁都能用 `X-User-Id` 冒充任意用户）。

同时 `/api/projects/{project_id}/docs/*` 九个接口全部只挂 `Depends(get_session)`，
没有 `UserDep`、没有归属校验：知道 project_id 就能读改别人的核心文档（IDOR）。

这两处都属于「不修则不能上线」，而它们偏偏是最不容易被功能测试发现的部分——
功能测试永远用 dev 模式跑，永远带默认用户。所以单独写一组。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time

import pytest

from app.core import security
from app.core.config import settings


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _make_jwt(
    payload: dict,
    *,
    secret: str = "test-secret",
    alg: str = "HS256",
    tamper_signature: bool = False,
) -> str:
    header = _b64(json.dumps({"alg": alg, "typ": "JWT"}).encode())
    body = _b64(json.dumps(payload).encode())
    signing_input = f"{header}.{body}".encode("ascii")
    sig = hmac.new(secret.encode(), signing_input, hashlib.sha256).digest()
    if tamper_signature:
        sig = bytes([sig[0] ^ 0xFF]) + sig[1:]
    return f"{header}.{body}.{_b64(sig)}"


class TestJwtDecoding:
    def test_valid_token_round_trips(self):
        token = _make_jwt({"sub": "user-1", "exp": time.time() + 600})
        claims = security._decode_hs256_jwt(token, "test-secret")
        assert claims["sub"] == "user-1"

    def test_wrong_secret_is_rejected(self):
        token = _make_jwt({"sub": "user-1"}, secret="other-secret")
        with pytest.raises(ValueError, match="invalid signature"):
            security._decode_hs256_jwt(token, "test-secret")

    def test_tampered_signature_is_rejected(self):
        token = _make_jwt({"sub": "user-1"}, tamper_signature=True)
        with pytest.raises(ValueError, match="invalid signature"):
            security._decode_hs256_jwt(token, "test-secret")

    def test_expired_token_is_rejected(self):
        token = _make_jwt({"sub": "user-1", "exp": time.time() - 1})
        with pytest.raises(ValueError, match="token expired"):
            security._decode_hs256_jwt(token, "test-secret")

    def test_alg_none_attack_is_rejected(self):
        """`alg: none` 是 JWT 最经典的绕过手法，必须显式拒绝。"""
        token = _make_jwt({"sub": "user-1"}, alg="none")
        with pytest.raises(ValueError, match="unsupported alg"):
            security._decode_hs256_jwt(token, "test-secret")

    def test_malformed_token_is_rejected(self):
        with pytest.raises(ValueError, match="malformed token"):
            security._decode_hs256_jwt("not-a-jwt", "test-secret")


@pytest.fixture
def prod_mode(monkeypatch):
    monkeypatch.setattr(settings, "auth_mode", "prod", raising=False)
    monkeypatch.setattr(settings, "jwt_secret", "test-secret", raising=False)
    yield


class TestGetCurrentUserInProd:
    @pytest.mark.asyncio
    async def test_missing_authorization_header_is_401(self, prod_mode):
        from fastapi import HTTPException

        with pytest.raises(HTTPException) as exc:
            await security.get_current_user(session=None, authorization=None)
        assert exc.value.status_code == 401
        assert "missing bearer token" in str(exc.value.detail)

    @pytest.mark.asyncio
    async def test_non_bearer_scheme_is_401(self, prod_mode):
        from fastapi import HTTPException

        with pytest.raises(HTTPException) as exc:
            await security.get_current_user(session=None, authorization="Basic abc")
        assert exc.value.status_code == 401

    @pytest.mark.asyncio
    async def test_missing_secret_is_401_not_silent_bypass(self, monkeypatch):
        """没配 secret 时必须拒绝，绝不能「配置缺失就放行」。"""
        from fastapi import HTTPException

        monkeypatch.setattr(settings, "auth_mode", "prod", raising=False)
        monkeypatch.setattr(settings, "jwt_secret", "", raising=False)
        with pytest.raises(HTTPException) as exc:
            await security.get_current_user(session=None, authorization="Bearer whatever")
        assert exc.value.status_code == 401
        assert "secret" in str(exc.value.detail)

    @pytest.mark.asyncio
    async def test_valid_token_resolves_user(self, prod_mode, monkeypatch):
        async def fake_fetch_one(session, sql, **params):
            return {"id": params["id"], "email": "a@b.c", "nickname": "n", "plan": "free"}

        monkeypatch.setattr(security, "fetch_one", fake_fetch_one)
        token = _make_jwt({"sub": "11111111-1111-1111-1111-111111111111"})
        user = await security.get_current_user(
            session=None, authorization=f"Bearer {token}"
        )
        assert user["id"] == "11111111-1111-1111-1111-111111111111"

    @pytest.mark.asyncio
    async def test_token_without_subject_is_401(self, prod_mode):
        from fastapi import HTTPException

        token = _make_jwt({"foo": "bar"})
        with pytest.raises(HTTPException) as exc:
            await security.get_current_user(session=None, authorization=f"Bearer {token}")
        assert exc.value.status_code == 401
        assert "subject" in str(exc.value.detail)


class TestDocumentsRequireAuth:
    """`/docs` 九个接口必须挂 UserDep——没挂的话 dev 模式下测不出来。"""

    @pytest.mark.asyncio
    async def test_document_read_is_rejected_without_token_in_prod(
        self, client, project, prod_mode
    ):
        project_id = project["project"]["id"]
        response = await client.get(f"/api/projects/{project_id}/docs/bible")
        assert response.status_code == 401, response.text

    @pytest.mark.asyncio
    async def test_document_write_is_rejected_without_token_in_prod(
        self, client, project, prod_mode
    ):
        project_id = project["project"]["id"]
        response = await client.patch(
            f"/api/projects/{project_id}/docs/bible/field",
            json={
                "field_path": "story_premise",
                "new_value": "被篡改的前提",
                "expected_working_version": 1,
            },
        )
        assert response.status_code == 401, response.text

    @pytest.mark.asyncio
    async def test_decision_propose_is_rejected_without_token_in_prod(
        self, client, project, prod_mode
    ):
        project_id = project["project"]["id"]
        response = await client.post(
            f"/api/projects/{project_id}/decisions/propose",
            json={"question": "要不要开门", "options": []},
        )
        assert response.status_code == 401, response.text


@pytest.fixture
async def other_user(session_factory):
    """第二个用户。dev 模式允许用 `X-User-Id` 指定身份，正好用来测越权。"""
    import uuid

    from sqlalchemy import text

    user_id = str(uuid.uuid4())
    async with session_factory() as session:
        await session.execute(
            text(
                """
                INSERT INTO users (id, email, nickname, plan)
                VALUES (:id, :email, '入侵者', 'free')
                ON CONFLICT DO NOTHING
                """
            ),
            {"id": user_id, "email": f"{user_id}@example.test"},
        )
        await session.commit()
    return user_id


class TestDocumentsOwnership:
    """知道 project_id 不等于有权限——这是 IDOR 的判据。"""

    @pytest.mark.asyncio
    async def test_other_user_cannot_read_someone_elses_document(
        self, client, project, other_user
    ):
        project_id = project["project"]["id"]
        response = await client.get(
            f"/api/projects/{project_id}/docs/bible",
            headers={"X-User-Id": other_user},
        )
        assert response.status_code in (403, 404), response.text

    @pytest.mark.asyncio
    async def test_other_user_cannot_write_someone_elses_document(
        self, client, project, other_user
    ):
        project_id = project["project"]["id"]
        # 先以所有者身份拿到当前 working_version——请求体要过 schema 校验，
        # 才能走到 handler 里的归属检查（否则只会拿到 422，测不到鉴权）。
        pointer_res = await client.get(f"/api/projects/{project_id}/docs/bible")
        assert pointer_res.status_code == 200, pointer_res.text
        version = pointer_res.json()["pointer"]["working_version"]

        response = await client.patch(
            f"/api/projects/{project_id}/docs/bible/field",
            json={
                "field_path": "story_premise",
                "new_value": "被篡改的前提",
                "expected_working_version": version,
            },
            headers={"X-User-Id": other_user},
        )
        assert response.status_code in (403, 404), response.text

    @pytest.mark.asyncio
    async def test_owner_can_still_read_own_document(self, client, project):
        """加了鉴权不能把正常路径也挡住——这是最容易犯的回归。"""
        project_id = project["project"]["id"]
        response = await client.get(f"/api/projects/{project_id}/docs/bible")
        assert response.status_code == 200, response.text
