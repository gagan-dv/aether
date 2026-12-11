from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from collections.abc import AsyncGenerator
from pathlib import Path

import asyncpg
import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.core.config import get_settings
from app.core.database import get_db
from app.main import create_app

BACKEND_ROOT = Path(__file__).resolve().parents[1]


def build_test_database_urls() -> tuple[str, str, str]:
    configured = os.environ.get("TEST_DATABASE_URL") or get_settings().database_url
    parsed = make_url(configured)
    test_db_name = f"{parsed.database or 'aether'}_test"
    if parsed.database and parsed.database.endswith("_test"):
        test_db_name = parsed.database
    test_sa_url = parsed.set(database=test_db_name).render_as_string(hide_password=False)
    admin_pg_url = (
        parsed.set(drivername="postgresql", database=parsed.database or "postgres")
        .render_as_string(hide_password=False)
    )
    return test_db_name, test_sa_url, admin_pg_url


TEST_DB_NAME, TEST_DATABASE_URL, ADMIN_PG_URL = build_test_database_urls()


async def _ensure_test_database_exists() -> None:
    conn = await asyncpg.connect(ADMIN_PG_URL)
    try:
        exists = await conn.fetchval(
            "SELECT 1 FROM pg_database WHERE datname = $1",
            TEST_DB_NAME,
        )
        if not exists:
            safe_ident = TEST_DB_NAME.replace('"', '""')
            await conn.execute(f'CREATE DATABASE "{safe_ident}"')
    finally:
        await conn.close()


@pytest.fixture(scope="session", autouse=True)
def migrate_test_database() -> None:
    """Create the isolated test PostgreSQL database and migrate it to Alembic head."""
    asyncio.run(_ensure_test_database_exists())
    env = os.environ.copy()
    env["DATABASE_URL"] = TEST_DATABASE_URL
    alembic_exe = str(Path(sys.executable).with_name("alembic"))
    subprocess.run(
        [alembic_exe, "upgrade", "head"],
        cwd=str(BACKEND_ROOT),
        env=env,
        check=True,
    )


@pytest_asyncio.fixture
async def db_session_factory() -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    """Provide a clean live-PostgreSQL session factory truncated per test."""
    engine: AsyncEngine = create_async_engine(TEST_DATABASE_URL, poolclass=NullPool)
    session_factory = async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "TRUNCATE TABLE "
                "artifacts, job_events, job_workers, job_approvals, "
                "jobs, gpu_devices, workers, friendships, revoked_tokens, users "
                "CASCADE"
            )
        )
    try:
        yield session_factory
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def client(
    db_session_factory: async_sessionmaker[AsyncSession],
) -> AsyncGenerator[httpx.AsyncClient, None]:
    """FastAPI ASGI test client wired to the live PostgreSQL test database."""
    app = create_app()

    async def override_get_db() -> AsyncGenerator[AsyncSession, None]:
        async with db_session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://127.0.0.1:8000",
    ) as async_client:
        yield async_client


async def register_user(
    client: httpx.AsyncClient,
    name: str,
    email: str,
) -> dict[str, str]:
    """Register a test operator via the auth API and return IDs + JWT."""
    res = await client.post(
        "/api/v1/auth/register",
        json={"name": name, "email": email, "password": "password123"},
    )
    assert res.status_code == 201, res.text
    payload = res.json()
    return {
        "user_id": payload["user"]["id"],
        "name": payload["user"]["name"],
        "aether_id": payload["user"]["aether_id"],
        "token": payload["access_token"],
    }


def auth_headers(token: str) -> dict[str, str]:
    """Build Bearer authorization headers for a test user token."""
    return {"Authorization": f"Bearer {token}"}
