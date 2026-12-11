"""PostgreSQL lifecycle and read-only inspection helper for verify-aether."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from uuid import UUID

import asyncpg
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

BACKEND_ROOT = Path(__file__).resolve().parents[4] / "backend"
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.core.config import get_settings  # noqa: E402


def _urls(db_name: str) -> tuple[str, str]:
    parsed = make_url(get_settings().database_url)
    verify_sa_url = parsed.set(database=db_name).render_as_string(hide_password=False)
    admin_pg_url = parsed.set(
        drivername="postgresql",
        database=parsed.database or "postgres",
    ).render_as_string(hide_password=False)
    return verify_sa_url, admin_pg_url


def _safe_ident(name: str) -> str:
    if not name.startswith("aether_verify_"):
        raise ValueError(f"Refusing non-verification database name: {name}")
    return name.replace('"', '""')


async def create_and_migrate(db_name: str) -> dict[str, str]:
    verify_sa_url, admin_pg_url = _urls(db_name)
    safe = _safe_ident(db_name)
    conn = await asyncpg.connect(admin_pg_url)
    try:
        await conn.execute(f'DROP DATABASE IF EXISTS "{safe}" WITH (FORCE)')
        await conn.execute(f'CREATE DATABASE "{safe}"')
    finally:
        await conn.close()

    env = os.environ.copy()
    env["DATABASE_URL"] = verify_sa_url
    alembic_exe = str(Path(sys.executable).with_name("alembic"))
    proc = subprocess.run(
        [alembic_exe, "upgrade", "head"],
        cwd=str(BACKEND_ROOT),
        env=env,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"alembic upgrade head failed:\n{proc.stderr or proc.stdout}")

    return {"db_name": db_name, "verify_url": verify_sa_url}


async def drop_database(db_name: str) -> None:
    _verify_sa_url, admin_pg_url = _urls(db_name)
    safe = _safe_ident(db_name)
    conn = await asyncpg.connect(admin_pg_url)
    try:
        await conn.execute(f'DROP DATABASE IF EXISTS "{safe}" WITH (FORCE)')
    finally:
        await conn.close()


async def check_doctor(db_name: str) -> dict[str, object]:
    verify_sa_url, _admin_pg_url = _urls(db_name)
    _safe_ident(db_name)
    engine = create_async_engine(verify_sa_url, poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            alembic_rev = await conn.scalar(text("SELECT version_num FROM alembic_version"))
            users_count = await conn.scalar(text("SELECT COUNT(*) FROM users"))
            friendships_count = await conn.scalar(text("SELECT COUNT(*) FROM friendships"))
            workers_count = await conn.scalar(text("SELECT COUNT(*) FROM workers"))
            gpu_devices_count = await conn.scalar(text("SELECT COUNT(*) FROM gpu_devices"))
        return {
            "db_name": db_name,
            "alembic_revision": alembic_rev,
            "users_count": int(users_count or 0),
            "friendships_count": int(friendships_count or 0),
            "workers_count": int(workers_count or 0),
            "gpu_devices_count": int(gpu_devices_count or 0),
        }
    finally:
        await engine.dispose()


async def run_select(db_name: str, sql: str) -> list[dict[str, object]]:
    cleaned = sql.strip().lstrip("(")
    if not cleaned.lower().startswith("select"):
        raise ValueError("db-query only permits read-only SELECT statements.")
    verify_sa_url, _admin_pg_url = _urls(db_name)
    _safe_ident(db_name)
    engine = create_async_engine(verify_sa_url, poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            result = await conn.execute(text(sql))
            rows = []
            for mapping in result.mappings().all():
                item: dict[str, object] = {}
                for k, v in mapping.items():
                    item[k] = str(v) if isinstance(v, UUID) else v
                rows.append(item)
            return rows
    finally:
        await engine.dispose()


def main() -> int:
    if len(sys.argv) < 3:
        print("Usage: _pg.py <create|drop|doctor|query> <db_name> [sql]", file=sys.stderr)
        return 2

    cmd = sys.argv[1]
    db_name = sys.argv[2]

    if cmd == "create":
        out = asyncio.run(create_and_migrate(db_name))
        print(json.dumps(out))
        return 0
    if cmd == "drop":
        asyncio.run(drop_database(db_name))
        print(json.dumps({"dropped": db_name}))
        return 0
    if cmd == "doctor":
        out = asyncio.run(check_doctor(db_name))
        print(json.dumps(out))
        return 0
    if cmd == "query":
        if len(sys.argv) < 4:
            print("Missing SQL query", file=sys.stderr)
            return 2
        out = asyncio.run(run_select(db_name, sys.argv[3]))
        print(json.dumps(out, default=str, indent=2))
        return 0

    print(f"Unknown command: {cmd}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
