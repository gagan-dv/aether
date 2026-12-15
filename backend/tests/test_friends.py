from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import Friendship, Job, JobApproval, JobWorker, Worker
from app.services.friend_service import expire_stale_friend_requests
from tests.conftest import auth_headers, register_user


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

    alice = await register_user(client, "Alice Chen", "alice@aether.dev")
    headers = auth_headers(alice["token"])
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
    alice = await register_user(client, "Alice Chen", "alice@aether.dev")
    bob = await register_user(client, "Bob Verma", "bob@aether.dev")
    alice_headers = auth_headers(alice["token"])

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
    alice = await register_user(client, "Alice Chen", "alice@aether.dev")
    bob = await register_user(client, "Bob Verma", "bob@aether.dev")
    charlie = await register_user(client, "Charlie Rao", "charlie@aether.dev")

    alice_h = auth_headers(alice["token"])
    bob_h = auth_headers(bob["token"])
    charlie_h = auth_headers(charlie["token"])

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
    alice = await register_user(client, "Alice Chen", "alice@aether.dev")
    bob = await register_user(client, "Bob Verma", "bob@aether.dev")
    charlie = await register_user(client, "Charlie Rao", "charlie@aether.dev")

    alice_h = auth_headers(alice["token"])
    bob_h = auth_headers(bob["token"])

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
    alice = await register_user(client, "Alice Chen", "alice@aether.dev")
    bob = await register_user(client, "Bob Verma", "bob@aether.dev")
    alice_uid = UUID(alice["user_id"])
    bob_uid = UUID(bob["user_id"])

    async with db_session_factory() as db:
        db.add(Friendship(requester_id=alice_uid, receiver_id=bob_uid, status="pending"))
        await db.commit()

    async with db_session_factory() as db:
        db.add(Friendship(requester_id=bob_uid, receiver_id=alice_uid, status="pending"))
        with pytest.raises(IntegrityError):
            await db.commit()
        await db.rollback()

    async with db_session_factory() as db:
        db.add(Friendship(requester_id=bob_uid, receiver_id=alice_uid, status="invalid_status"))
        with pytest.raises(IntegrityError):
            await db.commit()
        await db.rollback()

    async with db_session_factory() as db:
        db.add(Friendship(requester_id=alice_uid, receiver_id=alice_uid, status="pending"))
        with pytest.raises(IntegrityError):
            await db.commit()
        await db.rollback()


@pytest.mark.asyncio
async def test_friends_active_jobs_indicator_and_request_expiry(
    client: httpx.AsyncClient,
    db_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    alice = await register_user(client, "Alice Chen", "alice-act@aether.dev")
    bob = await register_user(client, "Bob Verma", "bob-act@aether.dev")
    charlie = await register_user(client, "Charlie Rao", "charlie-act@aether.dev")

    alice_h = auth_headers(alice["token"])
    bob_h = auth_headers(bob["token"])

    # Accept Alice <-> Bob; keep Charlie -> Alice as pending incoming.
    req_ab = (
        await client.post("/api/v1/friends/requests", json={"aether_id": bob["aether_id"]}, headers=alice_h)
    ).json()
    await client.post(
        f"/api/v1/friends/requests/{req_ab['friendship_id']}/respond",
        json={"decision": "accepted"},
        headers=bob_h,
    )
    req_ca = (
        await client.post(
            "/api/v1/friends/requests",
            json={"aether_id": alice["aether_id"]},
            headers=auth_headers(charlie["token"]),
        )
    ).json()
    expired_fid = UUID(req_ca["friendship_id"])

    bob_uid = UUID(bob["user_id"])
    charlie_uid = UUID(charlie["user_id"])

    async with db_session_factory() as db:
        bob_w1 = Worker(
            owner_user_id=bob_uid,
            worker_name="bob-gpu-1",
            hostname="bob.local",
            status="online",
            sharing_enabled=True,
        )
        bob_w2 = Worker(
            owner_user_id=bob_uid,
            worker_name="bob-gpu-2",
            hostname="bob-2.local",
            status="online",
            sharing_enabled=True,
        )
        charlie_w = Worker(
            owner_user_id=charlie_uid,
            worker_name="charlie-gpu",
            hostname="charlie.local",
            status="online",
            sharing_enabled=True,
        )
        db.add_all([bob_w1, bob_w2, charlie_w])
        await db.flush()

        j_hosted = Job(
            sender_user_id=charlie_uid,
            job_name="bob-hosted-ddp",
            entry_file="train.py",
            training_mode="distributed",
            world_size=2,
            status="running",
        )
        j_sent = Job(
            sender_user_id=bob_uid,
            job_name="bob-sent-pending",
            entry_file="train.py",
            training_mode="single",
            world_size=1,
            status="pending_approval",
        )
        j_done = Job(
            sender_user_id=bob_uid,
            job_name="bob-completed",
            entry_file="train.py",
            training_mode="single",
            world_size=1,
            status="completed",
        )
        db.add_all([j_hosted, j_sent, j_done])
        await db.flush()

        # Bob owns both workers in j_hosted (should count once, not twice)
        db.add_all(
            [
                JobWorker(job_id=j_hosted.job_id, worker_id=bob_w1.worker_id, worker_rank=0, status="running"),
                JobWorker(job_id=j_hosted.job_id, worker_id=bob_w2.worker_id, worker_rank=1, status="running"),
                JobWorker(job_id=j_sent.job_id, worker_id=charlie_w.worker_id, worker_rank=0, status="pending"),
                JobWorker(job_id=j_done.job_id, worker_id=charlie_w.worker_id, worker_rank=0, status="completed"),
            ]
        )
        await db.commit()

    roster = (await client.get("/api/v1/friends", headers=alice_h)).json()
    assert len(roster["friends"]) == 1
    assert roster["friends"][0]["active_jobs_count"] == 2
    assert roster["friends"][0]["has_active_job"] is True
    assert len(roster["incoming_requests"]) == 1
    assert roster["incoming_requests"][0]["active_jobs_count"] == 0
    assert roster["incoming_requests"][0]["has_active_job"] is False

    # Backdate pending request from Charlie beyond 72h -> auto-rejected; accepted Bob friendship stays accepted.
    async with db_session_factory() as db:
        edge = await db.scalar(select(Friendship).where(Friendship.friendship_id == expired_fid))
        assert edge is not None
        edge.created_at = datetime.now(UTC) - timedelta(hours=73)
        await db.commit()

    async with db_session_factory() as db:
        expired_count = await expire_stale_friend_requests(db, ttl_hours=72)
        assert expired_count == 1

    after = (await client.get("/api/v1/friends", headers=alice_h)).json()
    assert len(after["friends"]) == 1
    assert after["incoming_requests"] == []
