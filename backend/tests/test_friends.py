from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from collections.abc import AsyncGenerator
from pathlib import Path
from uuid import UUID

import asyncpg
import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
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
from app.models import Friendship, Job, JobApproval, User, Worker

BACKEND_ROOT = Path(__file__).resolve().parents[1]


def _build_test_database_urls() -> tuple[str, str, str]:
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


TEST_DB_NAME, TEST_DATABASE_URL, ADMIN_PG_URL = _build_test_database_urls()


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


@pytest.fixture(scope="module", autouse=True)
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


async def _register_user(
    client: httpx.AsyncClient,
    name: str,
    email: str,
) -> dict[str, str]:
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


def _auth_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_friends_routes_require_valid_non_revoked_jwt(
    client: httpx.AsyncClient,
) -> None:
    fake_fid = "00000000-0000-0000-0000-000000000001"

    assert (await client.get("/api/v1/friends/search?aether_id=AETH-2222-3333")).status_code == 401
    assert (await client.post("/api/v1/friends/requests", json={"aether_id": "AETH-2222-3333"})).status_code == 401
    assert (await client.get("/api/v1/friends")).status_code == 401
    assert (
        await client.post(
            f"/api/v1/friends/requests/{fake_fid}/respond",
            json={"decision": "accepted"},
        )
    ).status_code == 401
    assert (await client.delete(f"/api/v1/friends/{fake_fid}")).status_code == 401

    alice = await _register_user(client, "Alice Chen", "alice@aether.dev")
    headers = _auth_headers(alice["token"])
    logout_res = await client.post("/api/v1/auth/logout", headers=headers)
    assert logout_res.status_code == 200

    revoked_search = await client.get(
        "/api/v1/friends/search?aether_id=AETH-2222-3333",
        headers=headers,
    )
    assert revoked_search.status_code == 401
    assert revoked_search.json()["code"] == "TOKEN_REVOKED"


@pytest.mark.asyncio
async def test_exact_search_hides_self_and_partial_queries(
    client: httpx.AsyncClient,
) -> None:
    alice = await _register_user(client, "Alice Chen", "alice@aether.dev")
    bob = await _register_user(client, "Bob Verma", "bob@aether.dev")
    alice_headers = _auth_headers(alice["token"])

    # Self-lookup returns 404 identical to missing peer (no enumeration).
    self_res = await client.get(
        f"/api/v1/friends/search?aether_id={alice['aether_id']}",
        headers=alice_headers,
    )
    missing_res = await client.get(
        "/api/v1/friends/search?aether_id=AETH-ZZZZ-ZZZZ",
        headers=alice_headers,
    )
    partial_res = await client.get(
        f"/api/v1/friends/search?aether_id={bob['aether_id'][:9]}",
        headers=alice_headers,
    )
    assert self_res.status_code == 404
    assert missing_res.status_code == 404
    assert partial_res.status_code == 404
    assert self_res.json()["detail"] == missing_res.json()["detail"]

    # Whitespace + lowercase exact match normalizes and returns relationship_status='none'.
    spaced_lower = f"  {bob['aether_id'].lower()}  "
    found = await client.get(
        "/api/v1/friends/search",
        params={"aether_id": spaced_lower},
        headers=alice_headers,
    )
    assert found.status_code == 200
    assert found.json() == {
        "user_id": bob["user_id"],
        "name": "Bob Verma",
        "aether_id": bob["aether_id"],
        "relationship_status": "none",
        "friendship_id": None,
    }


@pytest.mark.asyncio
async def test_friend_request_lifecycle_guards_and_rerequest_after_reject(
    client: httpx.AsyncClient,
) -> None:
    alice = await _register_user(client, "Alice Chen", "alice@aether.dev")
    bob = await _register_user(client, "Bob Verma", "bob@aether.dev")
    charlie = await _register_user(client, "Charlie Rao", "charlie@aether.dev")

    alice_h = _auth_headers(alice["token"])
    bob_h = _auth_headers(bob["token"])
    charlie_h = _auth_headers(charlie["token"])

    # Self-request blocked with 400 (both aether_id and receiver_id).
    self_aether = await client.post(
        "/api/v1/friends/requests",
        json={"aether_id": alice["aether_id"]},
        headers=alice_h,
    )
    self_uuid = await client.post(
        "/api/v1/friends/requests",
        json={"receiver_id": alice["user_id"]},
        headers=alice_h,
    )
    assert self_aether.status_code == 400
    assert self_uuid.status_code == 400

    # Send request using receiver_id.
    create_res = await client.post(
        "/api/v1/friends/requests",
        json={"receiver_id": bob["user_id"]},
        headers=alice_h,
    )
    assert create_res.status_code == 201
    fid = create_res.json()["friendship_id"]
    assert create_res.json()["status"] == "pending"

    # Search status from both sides.
    alice_search = await client.get(
        f"/api/v1/friends/search?aether_id={bob['aether_id']}",
        headers=alice_h,
    )
    bob_search = await client.get(
        f"/api/v1/friends/search?aether_id={alice['aether_id']}",
        headers=bob_h,
    )
    assert alice_search.json()["relationship_status"] == "pending_outgoing"
    assert bob_search.json()["relationship_status"] == "pending_incoming"

    # Duplicate request in either direction returns 409.
    dup_out = await client.post(
        "/api/v1/friends/requests",
        json={"aether_id": bob["aether_id"].lower()},
        headers=alice_h,
    )
    dup_rev = await client.post(
        "/api/v1/friends/requests",
        json={"aether_id": alice["aether_id"]},
        headers=bob_h,
    )
    assert dup_out.status_code == 409
    assert dup_rev.status_code == 409

    # Only receiver_id can respond (requester and unrelated user get 403).
    requester_resp = await client.post(
        f"/api/v1/friends/requests/{fid}/respond",
        json={"decision": "accepted"},
        headers=alice_h,
    )
    outsider_resp = await client.post(
        f"/api/v1/friends/requests/{fid}/respond",
        json={"decision": "accepted"},
        headers=charlie_h,
    )
    assert requester_resp.status_code == 403
    assert outsider_resp.status_code == 403

    # Receiver cannot DELETE an incoming pending request (must respond instead).
    receiver_del = await client.delete(f"/api/v1/friends/{fid}", headers=bob_h)
    assert receiver_del.status_code == 403

    # Bob rejects -> status becomes rejected; repeat respond returns 409.
    reject_res = await client.post(
        f"/api/v1/friends/requests/{fid}/respond",
        json={"decision": "rejected"},
        headers=bob_h,
    )
    assert reject_res.status_code == 200
    assert reject_res.json()["status"] == "rejected"

    repeat_res = await client.post(
        f"/api/v1/friends/requests/{fid}/respond",
        json={"decision": "accepted"},
        headers=bob_h,
    )
    assert repeat_res.status_code == 409

    # After rejection, search reports 'none' and Bob can cleanly send a fresh request in reverse direction.
    post_reject_search = await client.get(
        f"/api/v1/friends/search?aether_id={bob['aether_id']}",
        headers=alice_h,
    )
    assert post_reject_search.status_code == 200
    assert post_reject_search.json()["relationship_status"] == "none"

    rerequest = await client.post(
        "/api/v1/friends/requests",
        json={"aether_id": f"  {alice['aether_id'].lower()}  "},
        headers=bob_h,
    )
    assert rerequest.status_code == 201
    fid2 = rerequest.json()["friendship_id"]

    # Alice cancels? No, Bob (requester of fid2) can cancel via DELETE, then re-send.
    cancel_res = await client.delete(f"/api/v1/friends/{fid2}", headers=bob_h)
    assert cancel_res.status_code == 200

    res3 = await client.post(
        "/api/v1/friends/requests",
        json={"aether_id": bob["aether_id"]},
        headers=alice_h,
    )
    assert res3.status_code == 201
    fid3 = res3.json()["friendship_id"]

    # Concurrent respond calls race safely via atomic UPDATE: exactly one 200 and one 409.
    r1, r2 = await asyncio.gather(
        client.post(
            f"/api/v1/friends/requests/{fid3}/respond",
            json={"decision": "accepted"},
            headers=bob_h,
        ),
        client.post(
            f"/api/v1/friends/requests/{fid3}/respond",
            json={"decision": "rejected"},
            headers=bob_h,
        ),
    )
    assert sorted([r1.status_code, r2.status_code]) == [200, 409]
    winner = r1 if r1.status_code == 200 else r2
    assert winner.json()["status"] in ("accepted", "rejected")

    # Re-create predictable accepted state if winner had been rejected (in case race chose rejected).
    if winner.json()["status"] != "accepted":
        res3 = await client.post(
            "/api/v1/friends/requests",
            json={"aether_id": bob["aether_id"]},
            headers=alice_h,
        )
        fid3 = res3.json()["friendship_id"]
        accept_res = await client.post(
            f"/api/v1/friends/requests/{fid3}/respond",
            json={"decision": "accepted"},
            headers=bob_h,
        )
        assert accept_res.status_code == 200

    accepted_search = await client.get(
        f"/api/v1/friends/search?aether_id={bob['aether_id']}",
        headers=alice_h,
    )
    assert accepted_search.status_code == 200
    assert accepted_search.json()["relationship_status"] == "accepted"

    # Accepted friendship returns 409 on any new request in either direction.
    already_1 = await client.post(
        "/api/v1/friends/requests",
        json={"aether_id": bob["aether_id"]},
        headers=alice_h,
    )
    already_2 = await client.post(
        "/api/v1/friends/requests",
        json={"receiver_id": alice["user_id"]},
        headers=bob_h,
    )
    assert already_1.status_code == 409
    assert already_2.status_code == 409

    # Bidirectional GET /api/v1/friends returns peer user_id, name, aether_id, friendship_id, created_at.
    alice_list = (await client.get("/api/v1/friends", headers=alice_h)).json()
    bob_list = (await client.get("/api/v1/friends", headers=bob_h)).json()
    assert len(alice_list["friends"]) == 1
    assert alice_list["friends"][0]["user_id"] == bob["user_id"]
    assert alice_list["friends"][0]["aether_id"] == bob["aether_id"]
    assert alice_list["friends"][0]["friendship_id"] == fid3
    assert "created_at" in alice_list["friends"][0]
    assert len(bob_list["friends"]) == 1
    assert bob_list["friends"][0]["user_id"] == alice["user_id"]


@pytest.mark.asyncio
async def test_unfriend_rejects_pending_jobs_and_approvals_in_same_transaction(
    client: httpx.AsyncClient,
    db_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    alice = await _register_user(client, "Alice Chen", "alice@aether.dev")
    bob = await _register_user(client, "Bob Verma", "bob@aether.dev")
    charlie = await _register_user(client, "Charlie Rao", "charlie@aether.dev")

    alice_h = _auth_headers(alice["token"])
    bob_h = _auth_headers(bob["token"])

    req = await client.post(
        "/api/v1/friends/requests",
        json={"aether_id": bob["aether_id"]},
        headers=alice_h,
    )
    fid = req.json()["friendship_id"]
    assert (
        await client.post(
            f"/api/v1/friends/requests/{fid}/respond",
            json={"decision": "accepted"},
            headers=bob_h,
        )
    ).status_code == 200

    alice_uid = UUID(alice["user_id"])
    bob_uid = UUID(bob["user_id"])
    charlie_uid = UUID(charlie["user_id"])

    async with db_session_factory() as db:
        bob_worker = Worker(
            owner_user_id=bob_uid,
            worker_name="bob-worker",
            hostname="bob.local",
            status="online",
            sharing_enabled=True,
        )
        alice_worker = Worker(
            owner_user_id=alice_uid,
            worker_name="alice-worker",
            hostname="alice.local",
            status="online",
            sharing_enabled=True,
        )
        charlie_worker = Worker(
            owner_user_id=charlie_uid,
            worker_name="charlie-worker",
            hostname="charlie.local",
            status="online",
            sharing_enabled=True,
        )
        db.add_all([bob_worker, alice_worker, charlie_worker])
        await db.flush()

        pending_a_to_b = Job(
            sender_user_id=alice_uid,
            job_name="a-to-b-pending",
            entry_file="train.py",
            training_mode="single",
            world_size=1,
            status="pending",
        )
        pending_b_to_a = Job(
            sender_user_id=bob_uid,
            job_name="b-to-a-pending",
            entry_file="train.py",
            training_mode="single",
            world_size=1,
            status="pending",
        )
        running_a_to_b = Job(
            sender_user_id=alice_uid,
            job_name="a-to-b-running",
            entry_file="train.py",
            training_mode="single",
            world_size=1,
            status="running",
        )
        unrelated_a_to_c = Job(
            sender_user_id=alice_uid,
            job_name="a-to-c-pending",
            entry_file="train.py",
            training_mode="single",
            world_size=1,
            status="pending",
        )
        db.add_all([pending_a_to_b, pending_b_to_a, running_a_to_b, unrelated_a_to_c])
        await db.flush()

        app_a_to_b = JobApproval(
            job_id=pending_a_to_b.job_id,
            worker_id=bob_worker.worker_id,
            approver_user_id=bob_uid,
            decision="pending",
        )
        app_b_to_a = JobApproval(
            job_id=pending_b_to_a.job_id,
            worker_id=alice_worker.worker_id,
            approver_user_id=alice_uid,
            decision="pending",
        )
        app_running = JobApproval(
            job_id=running_a_to_b.job_id,
            worker_id=bob_worker.worker_id,
            approver_user_id=bob_uid,
            decision="approved",
        )
        app_unrelated = JobApproval(
            job_id=unrelated_a_to_c.job_id,
            worker_id=charlie_worker.worker_id,
            approver_user_id=charlie_uid,
            decision="pending",
        )
        db.add_all([app_a_to_b, app_b_to_a, app_running, app_unrelated])
        await db.commit()

        pending_a_to_b_id = pending_a_to_b.job_id
        pending_b_to_a_id = pending_b_to_a.job_id
        running_id = running_a_to_b.job_id
        unrelated_id = unrelated_a_to_c.job_id
        app_a_to_b_id = app_a_to_b.approval_id
        app_b_to_a_id = app_b_to_a.approval_id
        app_running_id = app_running.approval_id
        app_unrelated_id = app_unrelated.approval_id

    # Receiver (Bob) or requester (Alice) can unfriend; Bob triggers unfriend here.
    unfriend_res = await client.delete(f"/api/v1/friends/{fid}", headers=bob_h)
    assert unfriend_res.status_code == 200

    async with db_session_factory() as db:
        assert await db.scalar(select(Friendship).where(Friendship.friendship_id == UUID(fid))) is None

        j_ab = await db.scalar(select(Job).where(Job.job_id == pending_a_to_b_id))
        j_ba = await db.scalar(select(Job).where(Job.job_id == pending_b_to_a_id))
        j_run = await db.scalar(select(Job).where(Job.job_id == running_id))
        j_ac = await db.scalar(select(Job).where(Job.job_id == unrelated_id))

        assert j_ab is not None and j_ab.status == "rejected" and j_ab.completed_at is not None
        assert j_ba is not None and j_ba.status == "rejected" and j_ba.completed_at is not None
        assert j_run is not None and j_run.status == "running"
        assert j_ac is not None and j_ac.status == "pending"

        a_ab = await db.scalar(select(JobApproval).where(JobApproval.approval_id == app_a_to_b_id))
        a_ba = await db.scalar(select(JobApproval).where(JobApproval.approval_id == app_b_to_a_id))
        a_run = await db.scalar(select(JobApproval).where(JobApproval.approval_id == app_running_id))
        a_ac = await db.scalar(select(JobApproval).where(JobApproval.approval_id == app_unrelated_id))

        assert a_ab is not None and a_ab.decision == "rejected" and a_ab.decided_at is not None
        assert a_ba is not None and a_ba.decision == "rejected" and a_ba.decided_at is not None
        assert a_run is not None and a_run.decision == "approved"
        assert a_ac is not None and a_ac.decision == "pending"


@pytest.mark.asyncio
async def test_postgres_friendship_constraints_enforced(
    client: httpx.AsyncClient,
    db_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    alice = await _register_user(client, "Alice Chen", "alice@aether.dev")
    bob = await _register_user(client, "Bob Verma", "bob@aether.dev")
    alice_uid = UUID(alice["user_id"])
    bob_uid = UUID(bob["user_id"])

    # Symmetric unique index prevents reversed duplicate edge (bob -> alice when alice -> bob exists).
    async with db_session_factory() as db:
        db.add(Friendship(requester_id=alice_uid, receiver_id=bob_uid, status="pending"))
        await db.commit()

    async with db_session_factory() as db:
        db.add(Friendship(requester_id=bob_uid, receiver_id=alice_uid, status="pending"))
        with pytest.raises(IntegrityError):
            await db.commit()
        await db.rollback()

    # Check constraint blocks invalid status.
    async with db_session_factory() as db:
        db.add(Friendship(requester_id=bob_uid, receiver_id=alice_uid, status="invalid_status"))
        with pytest.raises(IntegrityError):
            await db.commit()
        await db.rollback()

    # Self-friendship constraint enforced.
    async with db_session_factory() as db:
        db.add(Friendship(requester_id=alice_uid, receiver_id=alice_uid, status="pending"))
        with pytest.raises(IntegrityError):
            await db.commit()
        await db.rollback()
