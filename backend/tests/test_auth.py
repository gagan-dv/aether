from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy.exc import IntegrityError

from app.core.config import get_settings
from app.core.database import Base, get_db
from app.core.security import create_access_token, decode_access_token, hash_password, verify_password
from app.main import create_app
from app.models import (
    Artifact,
    Friendship,
    GpuDevice,
    Job,
    JobApproval,
    JobEvent,
    JobWorker,
    RevokedToken,
    User,
    Worker,
)


class FakeResult:
    def __init__(self, value: Any) -> None:
        self._value = value

    def scalar_one_or_none(self) -> Any:
        return self._value


class InMemoryAuthSession:
    """Minimal async session stub supporting auth unit tests without a live DB."""

    def __init__(self) -> None:
        self.users_by_id: dict[UUID, User] = {}
        self.users_by_email: dict[str, User] = {}
        self.users_by_aether_id: dict[str, User] = {}
        self.revoked_jtis: dict[str, RevokedToken] = {}
        self._pending: list[Any] = []

    def add(self, obj: Any) -> None:
        self._pending.append(obj)

    async def scalar(self, statement: Any) -> Any:
        text_sql = str(statement)
        select_clause, _, where_clause = text_sql.partition("WHERE")
        params = statement.compile().params

        if "FROM users" in text_sql:
            if "users.email" in where_clause:
                email = next(iter(params.values()))
                user = self.users_by_email.get(email)
                if user is None:
                    return None
                return user.user_id if "users.password_hash" not in select_clause else user
            if "users.aether_id" in where_clause:
                aether_id = next(iter(params.values()))
                user = self.users_by_aether_id.get(aether_id)
                return user.user_id if user is not None else None
            if "users.user_id" in where_clause:
                uid = next(iter(params.values()))
                return self.users_by_id.get(uid)

        if "FROM revoked_tokens" in text_sql:
            jti = next(iter(params.values()))
            tok = self.revoked_jtis.get(jti)
            return tok.jti if tok is not None else None

        return None

    async def commit(self) -> None:
        for obj in self._pending:
            if isinstance(obj, User):
                if obj.user_id is None:
                    obj.user_id = uuid4()
                if obj.created_at is None:
                    obj.created_at = datetime.now(UTC)
                if obj.email in self.users_by_email:
                    raise IntegrityError("INSERT", {}, Exception("duplicate email"))
                if obj.aether_id in self.users_by_aether_id:
                    raise IntegrityError("INSERT", {}, Exception("duplicate aether_id"))
                self.users_by_id[obj.user_id] = obj
                self.users_by_email[obj.email] = obj
                self.users_by_aether_id[obj.aether_id] = obj
            elif isinstance(obj, RevokedToken):
                self.revoked_jtis[obj.jti] = obj
        self._pending.clear()

    async def rollback(self) -> None:
        self._pending.clear()

    async def refresh(self, _obj: Any) -> None:
        return None


def test_models_and_cascade_fks_registered() -> None:
    expected = {
        User.__tablename__,
        Friendship.__tablename__,
        Worker.__tablename__,
        GpuDevice.__tablename__,
        Job.__tablename__,
        JobApproval.__tablename__,
        JobWorker.__tablename__,
        JobEvent.__tablename__,
        Artifact.__tablename__,
        RevokedToken.__tablename__,
    }
    assert expected == set(Base.metadata.tables.keys())
    for table_name, table in Base.metadata.tables.items():
        for fk in table.foreign_keys:
            assert fk.ondelete == "CASCADE", f"{table_name} FK {fk} missing ON DELETE CASCADE"


def test_password_and_jwt_primitives() -> None:
    digest = hash_password("super-secret-99")
    assert digest.startswith("$argon2")
    assert verify_password("super-secret-99", digest)
    assert not verify_password("wrong-password", digest)

    uid = uuid4()
    token, jti, _exp = create_access_token(uid)
    claims = decode_access_token(token)
    assert claims.user_id == uid
    assert claims.jti == jti


@pytest.mark.asyncio
async def test_auth_lifecycle_and_cors() -> None:
    fake_db = InMemoryAuthSession()
    app = create_app()

    async def override_get_db():
        yield fake_db

    app.dependency_overrides[get_db] = override_get_db

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client:
        health = await client.get("/health", headers={"Origin": "http://localhost:5173"})
        assert health.status_code == 200
        assert health.json()["status"] == "ok"
        assert health.headers.get("access-control-allow-origin") == "http://localhost:5173"

        reg = await client.post(
            "/api/v1/auth/register",
            json={
                "name": "Maya Lin",
                "email": "Maya@Aether.dev",
                "password": "securepassword1",
            },
        )
        assert reg.status_code == 201
        reg_body = reg.json()
        assert reg_body["user"]["email"] == "maya@aether.dev"
        assert reg_body["user"]["node_label"] == "maya-lin-node"
        assert re.fullmatch(r"AETH-[2-9A-HJ-NP-Z]{4}-[2-9A-HJ-NP-Z]{4}", reg_body["user"]["aether_id"])
        token = reg_body["access_token"]

        dup = await client.post(
            "/api/v1/auth/register",
            json={
                "name": "Maya Lin",
                "email": "maya@aether.dev",
                "password": "securepassword1",
            },
        )
        assert dup.status_code == 409
        assert dup.json()["field"] == "email"

        bad_login = await client.post(
            "/api/v1/auth/login",
            json={"email": "maya@aether.dev", "password": "wrong"},
        )
        assert bad_login.status_code == 401

        login = await client.post(
            "/api/v1/auth/login",
            json={"email": "maya@aether.dev", "password": "securepassword1"},
        )
        assert login.status_code == 200
        login_token = login.json()["access_token"]

        me_ok = await client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {login_token}"},
        )
        assert me_ok.status_code == 200
        assert me_ok.json()["aether_id"] == reg_body["user"]["aether_id"]

        logout = await client.post(
            "/api/v1/auth/logout",
            headers={"Authorization": f"Bearer {login_token}"},
        )
        assert logout.status_code == 200

        me_revoked = await client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {login_token}"},
        )
        assert me_revoked.status_code == 401
        assert me_revoked.json()["code"] == "TOKEN_REVOKED"

        me_unrevoked = await client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert me_unrevoked.status_code == 200


@pytest.mark.asyncio
async def test_configurable_cors_origins_and_regex(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    try:
        monkeypatch.setenv(
            "CORS_ORIGINS",
            "http://localhost:5173,http://192.168.1.25:5173,file://,null",
        )
        monkeypatch.setenv(
            "CORS_ORIGIN_REGEX",
            r"^https?://100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d+\.\d+(:\d+)?$",
        )
        get_settings.cache_clear()
        app = create_app()
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client:
            for origin in (
                "http://192.168.1.25:5173",
                "http://100.64.0.10:5173",
                "file://",
                "null",
            ):
                res = await client.get("/health", headers={"Origin": origin})
                assert res.status_code == 200
                assert res.headers.get("access-control-allow-origin") == origin

            denied = await client.get("/health", headers={"Origin": "https://evil.example"})
            assert denied.status_code == 200
            assert "access-control-allow-origin" not in denied.headers
    finally:
        monkeypatch.delenv("CORS_ORIGINS", raising=False)
        monkeypatch.delenv("CORS_ORIGIN_REGEX", raising=False)
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_patch_auth_me_updates_display_name() -> None:
    fake_db = InMemoryAuthSession()
    app = create_app()

    async def override_get_db():
        yield fake_db

    app.dependency_overrides[get_db] = override_get_db
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client:
        assert (await client.patch("/api/v1/auth/me", json={"name": "Ada"})).status_code == 401

        reg = await client.post(
            "/api/v1/auth/register",
            json={"name": "Maya Lin", "email": "maya@aether.dev", "password": "securepassword1"},
        )
        assert reg.status_code == 201
        headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}

        assert (await client.patch("/api/v1/auth/me", json={"name": "   "}, headers=headers)).status_code == 422
        assert (await client.patch("/api/v1/auth/me", json={"name": "x" * 121}, headers=headers)).status_code == 422

        updated = await client.patch(
            "/api/v1/auth/me",
            json={"name": "  Ada Lovelace  "},
            headers=headers,
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()["name"] == "Ada Lovelace"
        assert updated.json()["node_label"] == "ada-lovelace-node"

        me_res = await client.get("/api/v1/auth/me", headers=headers)
        assert me_res.status_code == 200
        assert me_res.json()["name"] == "Ada Lovelace"
        assert me_res.json()["node_label"] == "ada-lovelace-node"
