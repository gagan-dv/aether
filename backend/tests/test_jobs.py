from __future__ import annotations

from datetime import UTC, datetime, timedelta
import hashlib
import importlib.util
import io
from pathlib import Path
import sys
import tarfile
import zipfile
from uuid import UUID, uuid4

import httpx
import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.core.database import get_db
from app.main import create_app
from app.models.job import Job
from app.models.job_worker import JobWorker
from app.models.worker import Worker
from app.services import job_preview
from app.services.job_lifecycle import JobServiceError, sweep_stale_jobs_and_workers
from app.services.job_lifecycle import _validation as job_validation
from app.services.storage_service import StorageService, StorageServiceError
from shared import aether_policy
from tests.conftest import TEST_DATABASE_URL, auth_headers, register_user
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool
from sqlalchemy import text


def _build_zip_bytes(files: dict[str, str | bytes]) -> tuple[bytes, str]:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    raw = buf.getvalue()
    return raw, hashlib.sha256(raw).hexdigest()


async def _become_friends(
    client: httpx.AsyncClient,
    requester_h: dict[str, str],
    receiver_aether_id: str,
    receiver_h: dict[str, str],
) -> None:
    req_res = await client.post(
        "/api/v1/friends/requests",
        json={"aether_id": receiver_aether_id},
        headers=requester_h,
    )
    assert req_res.status_code == 201, req_res.text
    friendship_id = req_res.json()["friendship_id"]
    resp_res = await client.post(
        f"/api/v1/friends/requests/{friendship_id}/respond",
        json={"decision": "accepted"},
        headers=receiver_h,
    )
    assert resp_res.status_code == 200, resp_res.text


async def _register_worker(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    *,
    worker_name: str = "provider-gpu-01",
    sharing_enabled: bool = True,
    advertised_host: str | None = None,
) -> str:
    payload: dict[str, object] = {
        "worker_name": worker_name,
        "hostname": "test-node.local",
        "cuda_version": "CUDA 13.2",
        "listen_port": 8765,
        "gpu_devices": [
            {
                "gpu_name": "NVIDIA GeForce RTX 3050 Laptop GPU",
                "total_vram_mb": 4096,
                "available_vram_mb": 3758,
                "utilization_percent": 4,
                "temperature_c": 40,
                "status": "available",
            }
        ],
    }
    if advertised_host is not None:
        payload["advertised_host"] = advertised_host
    reg = await client.post(
        "/api/v1/workers/register",
        json=payload,
        headers=headers,
    )
    assert reg.status_code == 200, reg.text
    worker_id = reg.json()["worker_id"]
    if sharing_enabled:
        toggle = await client.patch(
            f"/api/v1/workers/{worker_id}/sharing",
            json={"sharing_enabled": True},
            headers=headers,
        )
        assert toggle.status_code == 200, toggle.text
    return worker_id


@pytest.mark.asyncio
async def test_jobs_routes_require_valid_non_revoked_jwt(
    client: httpx.AsyncClient,
) -> None:
    fake_id = str(uuid4())
    assert (await client.get("/api/v1/jobs")).status_code == 401
    assert (await client.post("/api/v1/jobs", json={})).status_code == 401
    assert (await client.get(f"/api/v1/jobs/{fake_id}")).status_code == 401
    assert (await client.post(f"/api/v1/jobs/{fake_id}/upload-complete")).status_code == 401
    assert (await client.post(f"/api/v1/jobs/{fake_id}/respond", json={"decision": "approved"})).status_code == 401
    assert (await client.post(f"/api/v1/jobs/{fake_id}/stop")).status_code == 401
    assert (await client.post(f"/api/v1/workers/{fake_id}/jobs/claim")).status_code == 401
    assert (await client.post(f"/api/v1/jobs/{fake_id}/events", json={"events": [{"event_type": "log", "message": "x"}]})).status_code == 401
    assert (await client.post(f"/api/v1/jobs/{fake_id}/artifacts/presign", json={"artifact_name": "m.pt"})).status_code == 401
    assert (
        await client.post(
            f"/api/v1/jobs/{fake_id}/complete",
            json={"status": "completed", "phase_timings": {"t_download": 0, "t_setup": 0, "t_train": 0, "t_upload": 0}},
        )
    ).status_code == 401
    assert (await client.get(f"/api/v1/jobs/{fake_id}/events")).status_code == 401

    alice = await register_user(client, "Alice", "alice@aether.dev")
    headers = auth_headers(alice["token"])
    assert (await client.post("/api/v1/auth/logout", headers=headers)).status_code == 200
    revoked = await client.get("/api/v1/jobs", headers=headers)
    assert revoked.status_code == 401
    assert revoked.json()["code"] == "TOKEN_REVOKED"


@pytest.mark.asyncio
async def test_job_trust_liveness_upload_and_approval_security_gates(
    client: httpx.AsyncClient,
) -> None:
    alice = await register_user(client, "Alice Provider", "alice@aether.dev")
    bob = await register_user(client, "Bob Requester", "bob@aether.dev")
    charlie = await register_user(client, "Charlie Stranger", "charlie@aether.dev")
    alice_h = auth_headers(alice["token"])
    bob_h = auth_headers(bob["token"])
    charlie_h = auth_headers(charlie["token"])

    alice_worker_id = await _register_worker(client, alice_h, sharing_enabled=True)
    zip_bytes, zip_sha256 = _build_zip_bytes({"train.py": "print('hello')\n"})
    base_payload = {
        "job_name": "gate-check-run",
        "target_worker_id": alice_worker_id,
        "entry_file": "train.py",
        "configuration": {"epochs": 1},
        "archive_filename": "bundle.zip",
        "archive_sha256": zip_sha256,
        "archive_size_bytes": len(zip_bytes),
    }

    # Non-friend cannot submit job to Alice's worker
    non_friend = await client.post("/api/v1/jobs", json=base_payload, headers=charlie_h)
    assert non_friend.status_code == 403
    assert non_friend.json()["code"] == "TARGET_NOT_FRIEND"

    # Self-submission rejected
    self_submit = await client.post("/api/v1/jobs", json=base_payload, headers=alice_h)
    assert self_submit.status_code == 403
    assert self_submit.json()["code"] == "SELF_TARGET_FORBIDDEN"

    # Accept friendship Bob <-> Alice
    await _become_friends(client, bob_h, alice["aether_id"], alice_h)

    # Worker with sharing disabled rejects job creation
    await client.patch(
        f"/api/v1/workers/{alice_worker_id}/sharing",
        json={"sharing_enabled": False},
        headers=alice_h,
    )
    paused_submit = await client.post("/api/v1/jobs", json=base_payload, headers=bob_h)
    assert paused_submit.status_code == 409
    assert paused_submit.json()["code"] == "WORKER_UNAVAILABLE"

    # Re-enable sharing and submit job
    await client.patch(
        f"/api/v1/workers/{alice_worker_id}/sharing",
        json={"sharing_enabled": True},
        headers=alice_h,
    )
    created = await client.post("/api/v1/jobs", json=base_payload, headers=bob_h)
    assert created.status_code == 201, created.text
    created_data = created.json()
    job_id = created_data["job"]["job_id"]
    upload_url = created_data["upload_url"]
    storage_key = created_data["storage_key"]

    storage = StorageService.from_settings()
    try:
        # Unuploaded archive fails upload-complete and blocks approval
        missing_check = await client.post(f"/api/v1/jobs/{job_id}/upload-complete", headers=bob_h)
        assert missing_check.status_code == 400
        assert missing_check.json()["code"] == "INPUT_ARCHIVE_NOT_UPLOADED"

        unverified_approve = await client.post(
            f"/api/v1/jobs/{job_id}/respond",
            json={"decision": "approved"},
            headers=alice_h,
        )
        assert unverified_approve.status_code == 409
        assert unverified_approve.json()["code"] == "INPUT_UPLOAD_NOT_VERIFIED"

        # Corrupted upload fails SHA-256 verification
        bad_put = httpx.put(upload_url, content=b"tampered-bytes", timeout=10.0)
        assert bad_put.status_code in {200, 204}
        hash_mismatch = await client.post(f"/api/v1/jobs/{job_id}/upload-complete", headers=bob_h)
        assert hash_mismatch.status_code == 409
        assert hash_mismatch.json()["code"] == "HASH_MISMATCH"

        # Requester cannot self-approve; stranger cannot view or stop
        self_approve = await client.post(
            f"/api/v1/jobs/{job_id}/respond",
            json={"decision": "approved"},
            headers=bob_h,
        )
        assert self_approve.status_code == 403
        assert (await client.get(f"/api/v1/jobs/{job_id}", headers=charlie_h)).status_code == 403
        assert (await client.get(f"/api/v1/jobs/{job_id}/events", headers=charlie_h)).status_code == 403
        assert (await client.post(f"/api/v1/jobs/{job_id}/stop", headers=charlie_h)).status_code == 403

        # Upload real matching bundle -> verify succeeds -> Alice rejects cleanly
        good_put = httpx.put(upload_url, content=zip_bytes, timeout=10.0)
        assert good_put.status_code in {200, 204}
        verified = await client.post(f"/api/v1/jobs/{job_id}/upload-complete", headers=bob_h)
        assert verified.status_code == 200, verified.text
        assert verified.json()["upload_verified"] is True

        rejected = await client.post(
            f"/api/v1/jobs/{job_id}/respond",
            json={"decision": "rejected"},
            headers=alice_h,
        )
        assert rejected.status_code == 200
        assert rejected.json()["status"] == "rejected"
        assert rejected.json()["approval"]["decision"] == "rejected"
        assert rejected.json()["worker_assignment"]["status"] == "rejected"
    finally:
        storage.delete_object(storage_key)


@pytest.mark.asyncio
async def test_full_job_lifecycle_claim_cursor_artifacts_and_kill_switch(
    client: httpx.AsyncClient,
) -> None:
    alice = await register_user(client, "Alice Provider", "alice@aether.dev")
    bob = await register_user(client, "Bob Requester", "bob@aether.dev")
    alice_h = auth_headers(alice["token"])
    bob_h = auth_headers(bob["token"])

    alice_worker_id = await _register_worker(client, alice_h, sharing_enabled=True)
    await _become_friends(client, bob_h, alice["aether_id"], alice_h)

    zip_bytes, zip_sha256 = _build_zip_bytes({"train.py": "print('step 1')\n"})
    created = await client.post(
        "/api/v1/jobs",
        json={
            "job_name": "mlp-checkpoint-run",
            "target_worker_id": alice_worker_id,
            "entry_file": "train.py",
            "configuration": {"lr": 0.001},
            "archive_filename": "job.zip",
            "archive_sha256": zip_sha256,
            "archive_size_bytes": len(zip_bytes),
        },
        headers=bob_h,
    )
    assert created.status_code == 201
    job_id = created.json()["job"]["job_id"]
    input_key = created.json()["storage_key"]
    output_key_to_clean: list[str] = [input_key]
    storage = StorageService.from_settings()

    try:
        assert httpx.put(created.json()["upload_url"], content=zip_bytes, timeout=10.0).status_code in {200, 204}
        assert (await client.post(f"/api/v1/jobs/{job_id}/upload-complete", headers=bob_h)).status_code == 200

        approve = await client.post(
            f"/api/v1/jobs/{job_id}/respond",
            json={"decision": "approved"},
            headers=alice_h,
        )
        assert approve.status_code == 200
        assert approve.json()["status"] == "approved"

        # List jobs returns Bob in sent_jobs and Alice in received_jobs
        bob_list = (await client.get("/api/v1/jobs", headers=bob_h)).json()
        alice_list = (await client.get("/api/v1/jobs", headers=alice_h)).json()
        assert len(bob_list["sent_jobs"]) == 1 and bob_list["sent_jobs"][0]["job_id"] == job_id
        assert len(alice_list["received_jobs"]) == 1 and alice_list["received_jobs"][0]["job_id"] == job_id

        # Non-owner cannot claim Alice's worker jobs
        assert (await client.post(f"/api/v1/workers/{alice_worker_id}/jobs/claim", headers=bob_h)).status_code == 403

        # Atomic claim picks up approved job and leaves queue empty on second call
        claim1 = await client.post(f"/api/v1/workers/{alice_worker_id}/jobs/claim", headers=alice_h)
        assert claim1.status_code == 200, claim1.text
        c1 = claim1.json()
        assert c1["job"]["status"] == "running"
        assert c1["input_sha256"] == zip_sha256
        assert httpx.get(c1["input_download_url"], timeout=10.0).content == zip_bytes

        claim2 = await client.post(f"/api/v1/workers/{alice_worker_id}/jobs/claim", headers=alice_h)
        assert claim2.status_code == 200
        assert claim2.json()["job"] is None

        # Worker posts log batch; sender cannot forge worker events
        assert (
            await client.post(
                f"/api/v1/jobs/{job_id}/events",
                json={"events": [{"event_type": "log", "message": "spoof"}]},
                headers=bob_h,
            )
        ).status_code == 403

        ev_batch = await client.post(
            f"/api/v1/jobs/{job_id}/events",
            json={
                "events": [
                    {"event_type": "log", "message": "epoch 1 loss=0.42"},
                    {"event_type": "log", "message": "epoch 2 loss=0.19"},
                    {"event_type": "log", "message": "epoch 3 loss=0.08"},
                ]
            },
            headers=alice_h,
        )
        assert ev_batch.status_code == 200
        assert ev_batch.json() == {"accepted_count": 3, "should_stop": False}

        # Cursor pagination returns monotonic seq without duplicates or skips
        page1 = (await client.get(f"/api/v1/jobs/{job_id}/events?limit=3", headers=bob_h)).json()
        assert len(page1["events"]) == 3
        assert page1["has_more"] is True
        page2 = (
            await client.get(
                f"/api/v1/jobs/{job_id}/events?after_event_id={page1['next_after_event_id']}&limit=10",
                headers=bob_h,
            )
        ).json()
        assert page2["has_more"] is False
        combined_seqs = [e["seq"] for e in page1["events"] + page2["events"]]
        assert combined_seqs == sorted(combined_seqs)
        assert len(set(combined_seqs)) == len(combined_seqs)
        assert [e["message"] for e in page1["events"] + page2["events"]][-3:] == [
            "epoch 1 loss=0.42",
            "epoch 2 loss=0.19",
            "epoch 3 loss=0.08",
        ]

        # Output artifact presign + RustFS upload + completion + Bob download verification
        out_presign = (
            await client.post(
                f"/api/v1/jobs/{job_id}/artifacts/presign",
                json={"artifact_name": "model.pt", "content_type": "application/octet-stream"},
                headers=alice_h,
            )
        ).json()
        output_key_to_clean.append(out_presign["storage_key"])
        model_bytes = b"fake-pt-checkpoint-bytes-for-storage-test"
        model_sha256 = hashlib.sha256(model_bytes).hexdigest()
        assert httpx.put(
            out_presign["upload_url"],
            content=model_bytes,
            headers={"Content-Type": "application/octet-stream"},
            timeout=10.0,
        ).status_code in {200, 204}

        completed = await client.post(
            f"/api/v1/jobs/{job_id}/complete",
            json={
                "status": "completed",
                "phase_timings": {"t_download": 0.2, "t_setup": 0.4, "t_train": 1.1, "t_upload": 0.3},
                "cuda_oom_detected": False,
                "artifacts": [
                    {
                        "artifact_name": "model.pt",
                        "artifact_type": "output_artifact",
                        "storage_key": out_presign["storage_key"],
                        "file_hash": model_sha256,
                        "size_bytes": len(model_bytes),
                    }
                ],
            },
            headers=alice_h,
        )
        assert completed.status_code == 200, completed.text
        detail = (await client.get(f"/api/v1/jobs/{job_id}", headers=bob_h)).json()
        assert detail["status"] == "completed"
        assert detail["phase_timings"]["t_train"] == pytest.approx(1.1)
        out_artifacts = [a for a in detail["artifacts"] if a["artifact_type"] == "output_artifact"]
        assert len(out_artifacts) == 1
        downloaded = httpx.get(out_artifacts[0]["download_url"], timeout=10.0)
        assert downloaded.status_code == 200
        assert hashlib.sha256(downloaded.content).hexdigest() == model_sha256

        # Second job: verify sharing kill-switch stops running job atomically and signals worker
        created2 = await client.post(
            "/api/v1/jobs",
            json={
                "job_name": "kill-switch-run",
                "target_worker_id": alice_worker_id,
                "entry_file": "train.py",
                "configuration": {},
                "archive_filename": "job2.zip",
                "archive_sha256": zip_sha256,
                "archive_size_bytes": len(zip_bytes),
            },
            headers=bob_h,
        )
        assert created2.status_code == 201
        job2_id = created2.json()["job"]["job_id"]
        output_key_to_clean.append(created2.json()["storage_key"])
        assert httpx.put(created2.json()["upload_url"], content=zip_bytes, timeout=10.0).status_code in {200, 204}
        assert (await client.post(f"/api/v1/jobs/{job2_id}/upload-complete", headers=bob_h)).status_code == 200
        assert (await client.post(f"/api/v1/jobs/{job2_id}/respond", json={"decision": "approved"}, headers=alice_h)).status_code == 200
        assert (await client.post(f"/api/v1/workers/{alice_worker_id}/jobs/claim", headers=alice_h)).status_code == 200

        # Toggling sharing off stops the running job in the same transaction
        kill_res = await client.patch(
            f"/api/v1/workers/{alice_worker_id}/sharing",
            json={"sharing_enabled": False},
            headers=alice_h,
        )
        assert kill_res.status_code == 200
        assert kill_res.json()["sharing_enabled"] is False

        stop_signal = await client.post(
            f"/api/v1/jobs/{job2_id}/events",
            json={"events": [{"event_type": "log", "message": "still ticking"}]},
            headers=alice_h,
        )
        assert stop_signal.status_code == 200
        assert stop_signal.json()["should_stop"] is True

        finalized = await client.post(
            f"/api/v1/jobs/{job2_id}/complete",
            json={
                "status": "stopped",
                "phase_timings": {"t_download": 0.1, "t_setup": 0.2, "t_train": 0.5, "t_upload": 0.0},
                "error_message": "Stopped via kill-switch",
            },
            headers=alice_h,
        )
        assert finalized.status_code == 200
        assert finalized.json()["status"] == "stopped"
        assert finalized.json()["worker_assignment"]["status"] == "stopped"
    finally:
        for key in output_key_to_clean:
            storage.delete_object(key)


def test_job_websocket_auth_and_terminal_stream() -> None:
    app = create_app()
    engine = create_async_engine(TEST_DATABASE_URL, poolclass=NullPool)
    session_factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)

    import asyncio

    async def _reset() -> None:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "TRUNCATE TABLE "
                    "artifacts, job_events, job_workers, job_approvals, "
                    "jobs, gpu_devices, workers, friendships, revoked_tokens, users "
                    "CASCADE"
                )
            )

    asyncio.run(_reset())

    async def override_get_db():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    storage = StorageService.from_settings()
    keys_to_clean: list[str] = []

    try:
        with TestClient(app) as tc:
            alice = tc.post("/api/v1/auth/register", json={"name": "Alice", "email": "ws-a@aether.dev", "password": "password123"}).json()
            bob = tc.post("/api/v1/auth/register", json={"name": "Bob", "email": "ws-b@aether.dev", "password": "password123"}).json()
            stranger = tc.post("/api/v1/auth/register", json={"name": "Stranger", "email": "ws-c@aether.dev", "password": "password123"}).json()
            alice_h = {"Authorization": f"Bearer {alice['access_token']}"}
            bob_h = {"Authorization": f"Bearer {bob['access_token']}"}

            freq = tc.post("/api/v1/friends/requests", json={"aether_id": alice["user"]["aether_id"]}, headers=bob_h).json()
            assert tc.post(f"/api/v1/friends/requests/{freq['friendship_id']}/respond", json={"decision": "accepted"}, headers=alice_h).status_code == 200

            worker = tc.post(
                "/api/v1/workers/register",
                json={"worker_name": "ws-worker", "hostname": "ws-host", "gpu_devices": []},
                headers=alice_h,
            ).json()
            worker_id = worker["worker_id"]
            assert tc.patch(f"/api/v1/workers/{worker_id}/sharing", json={"sharing_enabled": True}, headers=alice_h).status_code == 200

            zip_bytes, zip_sha256 = _build_zip_bytes({"train.py": "print('ws ok')\n"})
            created = tc.post(
                "/api/v1/jobs",
                json={
                    "job_name": "ws-stream-job",
                    "target_worker_id": worker_id,
                    "entry_file": "train.py",
                    "configuration": {},
                    "archive_filename": "ws.zip",
                    "archive_sha256": zip_sha256,
                    "archive_size_bytes": len(zip_bytes),
                },
                headers=bob_h,
            ).json()
            job_id = created["job"]["job_id"]
            keys_to_clean.append(created["storage_key"])
            assert httpx.put(created["upload_url"], content=zip_bytes, timeout=10.0).status_code in {200, 204}
            assert tc.post(f"/api/v1/jobs/{job_id}/upload-complete", headers=bob_h).status_code == 200
            assert tc.post(f"/api/v1/jobs/{job_id}/respond", json={"decision": "approved"}, headers=alice_h).status_code == 200
            assert tc.post(f"/api/v1/workers/{worker_id}/jobs/claim", headers=alice_h).status_code == 200
            assert tc.post(
                f"/api/v1/jobs/{job_id}/events",
                json={"events": [{"event_type": "log", "message": "ws live line"}]},
                headers=alice_h,
            ).status_code == 200
            assert tc.post(
                f"/api/v1/jobs/{job_id}/complete",
                json={"status": "completed", "phase_timings": {"t_download": 0.1, "t_setup": 0.1, "t_train": 0.2, "t_upload": 0.1}},
                headers=alice_h,
            ).status_code == 200

            # Stranger gets rejected cleanly before accept (close code 4403)
            with pytest.raises(WebSocketDisconnect) as ws_err:
                with tc.websocket_connect(f"/api/v1/jobs/{job_id}/ws?token={stranger['access_token']}"):
                    pass
            assert ws_err.value.code == 4403

            # Requester receives ordered event frames + terminal completed status
            frames = []
            with tc.websocket_connect(f"/api/v1/jobs/{job_id}/ws?token={bob['access_token']}") as ws:
                try:
                    while True:
                        frames.append(ws.receive_json())
                except WebSocketDisconnect as close_err:
                    assert close_err.code == 1000

            event_msgs = [f["message"] for f in frames if f["type"] == "event"]
            status_frames = [f for f in frames if f["type"] == "status"]
            assert "ws live line" in event_msgs
            assert status_frames[-1]["status"] == "completed"
            assert status_frames[-1]["terminal"] is True
    finally:
        for key in keys_to_clean:
            storage.delete_object(key)
        asyncio.run(engine.dispose())


@pytest.mark.asyncio
async def test_stale_running_approved_and_abandoned_job_sweeper(
    client: httpx.AsyncClient,
    db_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    alice = await register_user(client, "Alice Sweeper", "sweep-a@aether.dev")
    bob = await register_user(client, "Bob Sweeper", "sweep-b@aether.dev")
    alice_h = auth_headers(alice["token"])
    bob_h = auth_headers(bob["token"])

    alice_worker_id = await _register_worker(client, alice_h, sharing_enabled=True)
    await _become_friends(client, bob_h, alice["aether_id"], alice_h)
    zip_bytes, zip_sha256 = _build_zip_bytes({"train.py": "print('sweeper')\n"})
    storage = StorageService.from_settings()
    s3_keys: list[str] = []

    try:
        # 1. Running job whose worker silently crashes (last_seen older than timeout + grace)
        j_run = (
            await client.post(
                "/api/v1/jobs",
                json={
                    "job_name": "stale-running-job",
                    "target_worker_id": alice_worker_id,
                    "entry_file": "train.py",
                    "configuration": {},
                    "archive_filename": "run.zip",
                    "archive_sha256": zip_sha256,
                    "archive_size_bytes": len(zip_bytes),
                },
                headers=bob_h,
            )
        ).json()
        run_job_id = j_run["job"]["job_id"]
        s3_keys.append(j_run["storage_key"])
        assert httpx.put(j_run["upload_url"], content=zip_bytes, timeout=10.0).status_code in {200, 204}
        assert (await client.post(f"/api/v1/jobs/{run_job_id}/upload-complete", headers=bob_h)).status_code == 200
        assert (await client.post(f"/api/v1/jobs/{run_job_id}/respond", json={"decision": "approved"}, headers=alice_h)).status_code == 200
        assert (await client.post(f"/api/v1/workers/{alice_worker_id}/jobs/claim", headers=alice_h)).status_code == 200

        # Also stage a partial output object that should be wiped when worker_lost triggers
        out_presign = (
            await client.post(
                f"/api/v1/jobs/{run_job_id}/artifacts/presign",
                json={"artifact_name": "partial.pt", "content_type": "application/octet-stream"},
                headers=alice_h,
            )
        ).json()
        s3_keys.append(out_presign["storage_key"])
        assert (
            httpx.put(
                out_presign["upload_url"],
                content=b"partial-bytes",
                headers={"Content-Type": "application/octet-stream"},
                timeout=10.0,
            ).status_code
            in {200, 204}
        )

        # 2. Approved job waiting on worker + 3. Abandoned unverified pending upload
        j_app = (
            await client.post(
                "/api/v1/jobs",
                json={
                    "job_name": "stale-approved-job",
                    "target_worker_id": alice_worker_id,
                    "entry_file": "train.py",
                    "configuration": {},
                    "archive_filename": "app.zip",
                    "archive_sha256": zip_sha256,
                    "archive_size_bytes": len(zip_bytes),
                },
                headers=bob_h,
            )
        ).json()
        app_job_id = j_app["job"]["job_id"]
        s3_keys.append(j_app["storage_key"])
        assert httpx.put(j_app["upload_url"], content=zip_bytes, timeout=10.0).status_code in {200, 204}
        assert (await client.post(f"/api/v1/jobs/{app_job_id}/upload-complete", headers=bob_h)).status_code == 200
        assert (await client.post(f"/api/v1/jobs/{app_job_id}/respond", json={"decision": "approved"}, headers=alice_h)).status_code == 200

        j_abandoned = (
            await client.post(
                "/api/v1/jobs",
                json={
                    "job_name": "abandoned-upload-job",
                    "target_worker_id": alice_worker_id,
                    "entry_file": "train.py",
                    "configuration": {},
                    "archive_filename": "ghost.zip",
                    "archive_sha256": zip_sha256,
                    "archive_size_bytes": len(zip_bytes),
                },
                headers=bob_h,
            )
        ).json()
        abandoned_job_id = j_abandoned["job"]["job_id"]
        s3_keys.append(j_abandoned["storage_key"])
        assert httpx.put(j_abandoned["upload_url"], content=zip_bytes, timeout=10.0).status_code in {200, 204}

        past = datetime.now(UTC) - timedelta(hours=2)
        async with db_session_factory() as db:
            from sqlalchemy import select
            w = await db.scalar(select(Worker).where(Worker.worker_id == UUID(alice_worker_id)))
            assert w is not None
            w.last_seen = past
            ab_job = await db.scalar(select(Job).where(Job.job_id == UUID(abandoned_job_id)))
            assert ab_job is not None
            ab_job.created_at = past
            await db.commit()

        async with db_session_factory() as db:
            swept = await sweep_stale_jobs_and_workers(
                db,
                storage,
                heartbeat_timeout_seconds=30,
                worker_lost_grace_seconds=15,
                approved_offline_grace_seconds=120,
                abandoned_upload_ttl_seconds=3600,
            )
            assert swept == 3

        run_detail = (await client.get(f"/api/v1/jobs/{run_job_id}", headers=bob_h)).json()
        assert run_detail["status"] == "failed"
        assert run_detail["completed_at"] is not None
        assert "heartbeat timeout" in (run_detail["error_message"] or "").lower()
        assert run_detail["worker_assignment"]["status"] == "failed"
        assert run_detail["worker_assignment"]["finished_at"] is not None
        run_events = (await client.get(f"/api/v1/jobs/{run_job_id}/events", headers=bob_h)).json()["events"]
        assert any(ev["event_type"] == "worker_lost" for ev in run_events)

        app_detail = (await client.get(f"/api/v1/jobs/{app_job_id}", headers=bob_h)).json()
        assert app_detail["status"] == "failed"
        assert app_detail["worker_assignment"]["status"] == "failed"

        ab_detail = (await client.get(f"/api/v1/jobs/{abandoned_job_id}", headers=bob_h)).json()
        assert ab_detail["status"] == "failed"
        assert ab_detail["approval"]["decision"] == "rejected"

        # Orphan input & partial output RustFS objects are gone
        for key in s3_keys:
            with pytest.raises(StorageServiceError) as err:
                storage.get_object_metadata(key)
            assert err.value.status_code == 404
    finally:
        for key in s3_keys:
            storage.delete_object(key)

@pytest.mark.asyncio
async def test_concurrency_guards_s3_cleanup_and_output_verification(
    client: httpx.AsyncClient,
    db_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    alice = await register_user(client, "Alice Concur", "concur-a@aether.dev")
    bob = await register_user(client, "Bob Concur", "concur-b@aether.dev")
    alice_h = auth_headers(alice["token"])
    bob_h = auth_headers(bob["token"])

    alice_worker_id = await _register_worker(client, alice_h, sharing_enabled=True)
    await _become_friends(client, bob_h, alice["aether_id"], alice_h)
    zip_bytes, zip_sha256 = _build_zip_bytes({"train.py": "print('race')\n"})
    storage = StorageService.from_settings()
    s3_keys: list[str] = []

    try:
        # 1. Rejection deletes uploaded input archive from RustFS
        c_rej = (
            await client.post(
                "/api/v1/jobs",
                json={
                    "job_name": "reject-clean",
                    "target_worker_id": alice_worker_id,
                    "entry_file": "train.py",
                    "configuration": {},
                    "archive_filename": "rej.zip",
                    "archive_sha256": zip_sha256,
                    "archive_size_bytes": len(zip_bytes),
                },
                headers=bob_h,
            )
        ).json()
        s3_keys.append(c_rej["storage_key"])
        assert httpx.put(c_rej["upload_url"], content=zip_bytes, timeout=10.0).status_code in {200, 204}
        assert (await client.post(f"/api/v1/jobs/{c_rej['job']['job_id']}/upload-complete", headers=bob_h)).status_code == 200
        assert (await client.post(f"/api/v1/jobs/{c_rej['job']['job_id']}/respond", json={"decision": "rejected"}, headers=alice_h)).status_code == 200
        with pytest.raises(StorageServiceError) as err:
            storage.get_object_metadata(c_rej["storage_key"])
        assert err.value.status_code == 404

        # 2. Stopping a pending job cleans S3 object & pre-claim /complete is rejected with 409
        c_stop = (
            await client.post(
                "/api/v1/jobs",
                json={
                    "job_name": "stop-before-claim",
                    "target_worker_id": alice_worker_id,
                    "entry_file": "train.py",
                    "configuration": {},
                    "archive_filename": "stop.zip",
                    "archive_sha256": zip_sha256,
                    "archive_size_bytes": len(zip_bytes),
                },
                headers=bob_h,
            )
        ).json()
        stop_jid = c_stop["job"]["job_id"]
        s3_keys.append(c_stop["storage_key"])
        assert httpx.put(c_stop["upload_url"], content=zip_bytes, timeout=10.0).status_code in {200, 204}
        assert (await client.post(f"/api/v1/jobs/{stop_jid}/stop", headers=bob_h)).status_code == 200
        with pytest.raises(StorageServiceError) as err2:
            storage.get_object_metadata(c_stop["storage_key"])
        assert err2.value.status_code == 404
        pre_claim_complete = await client.post(
            f"/api/v1/jobs/{stop_jid}/complete",
            json={"status": "stopped", "phase_timings": {"t_download": 0, "t_setup": 0, "t_train": 0, "t_upload": 0}},
            headers=alice_h,
        )
        assert pre_claim_complete.status_code == 409
        assert pre_claim_complete.json()["code"] == "JOB_ALREADY_TERMINAL"

        # 3. Missing declared output artifact on /complete rejected (409); duplicate /complete rejected (409)
        c_run = (
            await client.post(
                "/api/v1/jobs",
                json={
                    "job_name": "duplicate-complete-guard",
                    "target_worker_id": alice_worker_id,
                    "entry_file": "train.py",
                    "configuration": {},
                    "archive_filename": "dup.zip",
                    "archive_sha256": zip_sha256,
                    "archive_size_bytes": len(zip_bytes),
                },
                headers=bob_h,
            )
        ).json()
        run_jid = c_run["job"]["job_id"]
        s3_keys.append(c_run["storage_key"])
        assert httpx.put(c_run["upload_url"], content=zip_bytes, timeout=10.0).status_code in {200, 204}
        assert (await client.post(f"/api/v1/jobs/{run_jid}/upload-complete", headers=bob_h)).status_code == 200
        assert (await client.post(f"/api/v1/jobs/{run_jid}/respond", json={"decision": "approved"}, headers=alice_h)).status_code == 200
        assert (await client.post(f"/api/v1/workers/{alice_worker_id}/jobs/claim", headers=alice_h)).status_code == 200

        fake_complete = await client.post(
            f"/api/v1/jobs/{run_jid}/complete",
            json={
                "status": "completed",
                "phase_timings": {"t_download": 0.1, "t_setup": 0.1, "t_train": 0.1, "t_upload": 0.1},
                "artifacts": [
                    {
                        "artifact_name": "missing.pt",
                        "artifact_type": "output_artifact",
                        "storage_key": f"jobs/{run_jid}/output/missing.pt",
                        "file_hash": "a" * 64,
                        "size_bytes": 123,
                    }
                ],
            },
            headers=alice_h,
        )
        assert fake_complete.status_code == 409
        assert fake_complete.json()["code"] == "OUTPUT_ARTIFACT_MISSING"

        # Now stop mid-run -> first /complete succeeds, duplicate /complete fails with 409
        assert (await client.post(f"/api/v1/jobs/{run_jid}/stop", headers=bob_h)).status_code == 200
        first_comp = await client.post(
            f"/api/v1/jobs/{run_jid}/complete",
            json={
                "status": "stopped",
                "phase_timings": {"t_download": 0.1, "t_setup": 0.1, "t_train": 0.5, "t_upload": 0.0},
                "error_message": "First cleanup report",
            },
            headers=alice_h,
        )
        assert first_comp.status_code == 200
        dup_comp = await client.post(
            f"/api/v1/jobs/{run_jid}/complete",
            json={
                "status": "stopped",
                "phase_timings": {"t_download": 9.9, "t_setup": 9.9, "t_train": 9.9, "t_upload": 9.9},
                "error_message": "Duplicate overwrite",
            },
            headers=alice_h,
        )
        assert dup_comp.status_code == 409
        assert dup_comp.json()["code"] == "JOB_ALREADY_TERMINAL"
        detail_after = (await client.get(f"/api/v1/jobs/{run_jid}", headers=bob_h)).json()
        assert detail_after["phase_timings"]["t_train"] == pytest.approx(0.5)
        assert detail_after["error_message"] == "Stop requested by Bob Concur."

        # 4. Worker offline approval check + re-register reconciles running orphan job
        c_live = (
            await client.post(
                "/api/v1/jobs",
                json={
                    "job_name": "reconcile-on-register",
                    "target_worker_id": alice_worker_id,
                    "entry_file": "train.py",
                    "configuration": {},
                    "archive_filename": "live.zip",
                    "archive_sha256": zip_sha256,
                    "archive_size_bytes": len(zip_bytes),
                },
                headers=bob_h,
            )
        ).json()
        live_jid = c_live["job"]["job_id"]
        s3_keys.append(c_live["storage_key"])
        assert httpx.put(c_live["upload_url"], content=zip_bytes, timeout=10.0).status_code in {200, 204}
        assert (await client.post(f"/api/v1/jobs/{live_jid}/upload-complete", headers=bob_h)).status_code == 200
        assert (await client.post(f"/api/v1/jobs/{live_jid}/respond", json={"decision": "approved"}, headers=alice_h)).status_code == 200
        assert (await client.post(f"/api/v1/workers/{alice_worker_id}/jobs/claim", headers=alice_h)).status_code == 200

        # Worker process restarts cleanly -> re-register marks crashed running job as worker_lost
        re_reg = await client.post(
            "/api/v1/workers/register",
            json={
                "worker_name": "provider-gpu-01",
                "hostname": "test-node.local",
                "gpu_devices": [],
            },
            headers=alice_h,
        )
        assert re_reg.status_code == 200
        reconciled = (await client.get(f"/api/v1/jobs/{live_jid}", headers=bob_h)).json()
        assert reconciled["status"] == "failed"
        assert reconciled["worker_assignment"]["status"] == "failed"
    finally:
        for key in s3_keys:
            storage.delete_object(key)


@pytest.mark.asyncio
async def test_distributed_two_worker_quorum_claim_and_rank0_completion(
    client: httpx.AsyncClient,
) -> None:
    alice = await register_user(client, "Alice DDP", "ddp-a@aether.dev")
    charlie = await register_user(client, "Charlie DDP", "ddp-c@aether.dev")
    bob = await register_user(client, "Bob Requester", "ddp-b@aether.dev")
    alice_h = auth_headers(alice["token"])
    charlie_h = auth_headers(charlie["token"])
    bob_h = auth_headers(bob["token"])

    w0_id = await _register_worker(
        client,
        alice_h,
        worker_name="alice-node-0",
        sharing_enabled=True,
        advertised_host="100.64.0.10",
    )
    w1_id = await _register_worker(
        client,
        charlie_h,
        worker_name="charlie-node-1",
        sharing_enabled=True,
        advertised_host="100.64.0.11",
    )
    await _become_friends(client, bob_h, alice["aether_id"], alice_h)
    await _become_friends(client, bob_h, charlie["aether_id"], charlie_h)

    zip_bytes, zip_sha256 = _build_zip_bytes({"train_ddp.py": "print('ddp rank ok')\n"})
    storage = StorageService.from_settings()
    s3_keys: list[str] = []

    try:
        created = await client.post(
            "/api/v1/jobs",
            json={
                "job_name": "two-node-resnet-ddp",
                "target_worker_ids": [w0_id, w1_id],
                "training_mode": "distributed",
                "ddp_backend": "nccl",
                "entry_file": "train_ddp.py",
                "configuration": {"epochs": 2, "min_vram_mb": 2048},
                "archive_filename": "ddp_bundle.zip",
                "archive_sha256": zip_sha256,
                "archive_size_bytes": len(zip_bytes),
            },
            headers=bob_h,
        )
        assert created.status_code == 201, created.text
        created_data = created.json()
        job = created_data["job"]
        job_id = job["job_id"]
        input_key = created_data["storage_key"]
        s3_keys.append(input_key)

        assert job["training_mode"] == "distributed"
        assert job["world_size"] == 2
        assert job["ddp_backend"] == "nccl"
        assert job["status"] == "pending_approval"
        assert len(job["approvals"]) == 2
        assert len(job["workers"]) == 2
        assert [w["worker_rank"] for w in job["workers"]] == [0, 1]
        assert job["workers"][0]["advertised_host"] == "100.64.0.10"
        assert job["workers"][1]["advertised_host"] == "100.64.0.11"

        assert httpx.put(created_data["upload_url"], content=zip_bytes, timeout=10.0).status_code in {200, 204}
        verified = await client.post(f"/api/v1/jobs/{job_id}/upload-complete", headers=bob_h)
        assert verified.status_code == 200, verified.text
        assert verified.json()["upload_verified"] is True

        # Peer 1 approves -> stays pending_approval until quorum reached
        p1_resp = await client.post(
            f"/api/v1/jobs/{job_id}/respond",
            json={"decision": "approved"},
            headers=alice_h,
        )
        assert p1_resp.status_code == 200, p1_resp.text
        assert p1_resp.json()["status"] == "pending_approval"

        dup_p1 = await client.post(
            f"/api/v1/jobs/{job_id}/respond",
            json={"decision": "approved"},
            headers=alice_h,
        )
        assert dup_p1.status_code == 409

        # Peer 2 approves -> quorum complete -> approved with rendezvous coordinates
        p2_resp = await client.post(
            f"/api/v1/jobs/{job_id}/respond",
            json={"decision": "approved"},
            headers=charlie_h,
        )
        assert p2_resp.status_code == 200, p2_resp.text
        p2_json = p2_resp.json()
        assert p2_json["status"] == "approved"
        assert p2_json["master_addr"] == "100.64.0.10"
        assert 29500 <= p2_json["master_port"] <= 29699
        master_port = p2_json["master_port"]

        # Both peers can view the job in received_jobs without duplicates
        c_jobs = (await client.get("/api/v1/jobs", headers=charlie_h)).json()["received_jobs"]
        assert [item["job_id"] for item in c_jobs] == [job_id]

        # Both workers claim distinct ranks; first claim transitions job -> running
        claim0 = await client.post(f"/api/v1/workers/{w0_id}/jobs/claim", headers=alice_h)
        assert claim0.status_code == 200, claim0.text
        c0 = claim0.json()
        assert c0["worker_rank"] == 0
        assert c0["world_size"] == 2
        assert c0["training_mode"] == "distributed"
        assert c0["master_addr"] == "100.64.0.10"
        assert c0["master_port"] == master_port
        assert c0["ddp_backend"] == "nccl"
        assert c0["job"]["status"] == "running"

        claim1 = await client.post(f"/api/v1/workers/{w1_id}/jobs/claim", headers=charlie_h)
        assert claim1.status_code == 200, claim1.text
        c1 = claim1.json()
        assert c1["worker_rank"] == 1
        assert c1["world_size"] == 2
        assert c1["master_addr"] == "100.64.0.10"
        assert c1["master_port"] == master_port
        assert c1["job"]["status"] == "running"

        # Log events carry per-rank worker_rank
        assert (
            await client.post(
                f"/api/v1/jobs/{job_id}/events",
                json={"worker_id": w0_id, "events": [{"event_type": "log", "message": "rank0 warmup"}]},
                headers=alice_h,
            )
        ).status_code == 200
        assert (
            await client.post(
                f"/api/v1/jobs/{job_id}/events",
                json={"worker_id": w1_id, "events": [{"event_type": "log", "message": "rank1 synced"}]},
                headers=charlie_h,
            )
        ).status_code == 200

        # Non-zero rank cannot presign or register output artifacts
        rank1_presign = await client.post(
            f"/api/v1/jobs/{job_id}/artifacts/presign",
            json={"worker_id": w1_id, "artifact_name": "bad.pt"},
            headers=charlie_h,
        )
        assert rank1_presign.status_code == 400
        assert rank1_presign.json()["code"] == "RANK0_ARTIFACTS_ONLY"

        rank1_bad_comp = await client.post(
            f"/api/v1/jobs/{job_id}/complete",
            json={
                "worker_id": w1_id,
                "status": "completed",
                "phase_timings": {"t_download": 0.1, "t_setup": 0.1, "t_train": 0.2, "t_upload": 0.0},
                "artifacts": [
                    {
                        "artifact_name": "bad.pt",
                        "artifact_type": "output_artifact",
                        "storage_key": f"jobs/{job_id}/output/bad.pt",
                        "file_hash": "b" * 64,
                        "size_bytes": 10,
                    }
                ],
            },
            headers=charlie_h,
        )
        assert rank1_bad_comp.status_code == 400
        assert rank1_bad_comp.json()["code"] == "RANK0_ARTIFACTS_ONLY"

        # Rank 1 finishes cleanly with no artifacts -> job remains running until Rank 0 finishes
        comp1 = await client.post(
            f"/api/v1/jobs/{job_id}/complete",
            json={
                "worker_id": w1_id,
                "status": "completed",
                "phase_timings": {"t_download": 0.1, "t_setup": 0.1, "t_train": 0.4, "t_upload": 0.0},
                "artifacts": [],
            },
            headers=charlie_h,
        )
        assert comp1.status_code == 200, comp1.text
        assert comp1.json()["status"] == "running"
        assert comp1.json()["completed_at"] is None
        assert storage.get_object_metadata(input_key).size_bytes == len(zip_bytes)

        # Rank 0 uploads verified output artifact and completes quorum -> job completed
        presign0 = await client.post(
            f"/api/v1/jobs/{job_id}/artifacts/presign",
            json={"worker_id": w0_id, "artifact_name": "checkpoint.pt", "content_type": "application/octet-stream"},
            headers=alice_h,
        )
        assert presign0.status_code == 200, presign0.text
        out_bytes = b"ddp-weights-v1"
        out_sha = hashlib.sha256(out_bytes).hexdigest()
        out_key = presign0.json()["storage_key"]
        s3_keys.append(out_key)
        assert (
            httpx.put(
                presign0.json()["upload_url"],
                content=out_bytes,
                headers={"Content-Type": "application/octet-stream"},
                timeout=10.0,
            ).status_code
            in {200, 204}
        )

        comp0 = await client.post(
            f"/api/v1/jobs/{job_id}/complete",
            json={
                "worker_id": w0_id,
                "status": "completed",
                "phase_timings": {"t_download": 0.1, "t_setup": 0.2, "t_train": 0.6, "t_upload": 0.1},
                "artifacts": [
                    {
                        "artifact_name": "checkpoint.pt",
                        "artifact_type": "output_artifact",
                        "storage_key": out_key,
                        "file_hash": out_sha,
                        "size_bytes": len(out_bytes),
                    }
                ],
            },
            headers=alice_h,
        )
        assert comp0.status_code == 200, comp0.text
        comp0_json = comp0.json()
        assert comp0_json["status"] == "completed"
        assert comp0_json["completed_at"] is not None
        assert len([a for a in comp0_json["artifacts"] if a["artifact_name"] == "checkpoint.pt"]) == 1

        # Duplicate /complete from Rank 0 rejected with 409
        dup0 = await client.post(
            f"/api/v1/jobs/{job_id}/complete",
            json={
                "worker_id": w0_id,
                "status": "completed",
                "phase_timings": {"t_download": 0.0, "t_setup": 0.0, "t_train": 0.0, "t_upload": 0.0},
            },
            headers=alice_h,
        )
        assert dup0.status_code == 409
        assert dup0.json()["code"] == "JOB_ALREADY_TERMINAL"

        # Input archive cleaned up once all ranks completed; output preserved
        with pytest.raises(StorageServiceError) as gone:
            storage.get_object_metadata(input_key)
        assert gone.value.status_code == 404
        assert storage.get_object_metadata(out_key).size_bytes == len(out_bytes)

        detail = (await client.get(f"/api/v1/jobs/{job_id}", headers=bob_h)).json()
        assert [w["status"] for w in detail["workers"]] == ["completed", "completed"]
        events = (await client.get(f"/api/v1/jobs/{job_id}/events", headers=bob_h)).json()["events"]
        assert any(ev["message"] == "rank0 warmup" and ev["worker_rank"] == 0 for ev in events)
        assert any(ev["message"] == "rank1 synced" and ev["worker_rank"] == 1 for ev in events)
    finally:
        for key in s3_keys:
            storage.delete_object(key)


@pytest.mark.asyncio
async def test_distributed_single_peer_rejection_cancels_all_and_cleans_s3(
    client: httpx.AsyncClient,
) -> None:
    alice = await register_user(client, "Alice Rej", "ddp-rej-a@aether.dev")
    charlie = await register_user(client, "Charlie Rej", "ddp-rej-c@aether.dev")
    bob = await register_user(client, "Bob Rej", "ddp-rej-b@aether.dev")
    alice_h = auth_headers(alice["token"])
    charlie_h = auth_headers(charlie["token"])
    bob_h = auth_headers(bob["token"])

    w0_id = await _register_worker(client, alice_h, worker_name="rej-0", advertised_host="100.64.1.10")
    w1_id = await _register_worker(client, charlie_h, worker_name="rej-1", advertised_host="100.64.1.11")
    await _become_friends(client, bob_h, alice["aether_id"], alice_h)
    await _become_friends(client, bob_h, charlie["aether_id"], charlie_h)

    zip_bytes, zip_sha256 = _build_zip_bytes({"train.py": "print('reject')\n"})
    storage = StorageService.from_settings()
    s3_keys: list[str] = []

    try:
        created = (
            await client.post(
                "/api/v1/jobs",
                json={
                    "job_name": "ddp-reject-quorum",
                    "target_worker_ids": [w0_id, w1_id],
                    "training_mode": "distributed",
                    "ddp_backend": "auto",
                    "entry_file": "train.py",
                    "configuration": {},
                    "archive_filename": "rej_ddp.zip",
                    "archive_sha256": zip_sha256,
                    "archive_size_bytes": len(zip_bytes),
                },
                headers=bob_h,
            )
        ).json()
        job_id = created["job"]["job_id"]
        s3_keys.append(created["storage_key"])
        assert httpx.put(created["upload_url"], content=zip_bytes, timeout=10.0).status_code in {200, 204}
        assert (await client.post(f"/api/v1/jobs/{job_id}/upload-complete", headers=bob_h)).status_code == 200

        # Peer 1 approves -> Peer 2 rejects -> immediate fail-fast + S3 purge
        assert (
            await client.post(f"/api/v1/jobs/{job_id}/respond", json={"decision": "approved"}, headers=alice_h)
        ).json()["status"] == "pending_approval"

        rej = await client.post(
            f"/api/v1/jobs/{job_id}/respond",
            json={"decision": "rejected"},
            headers=charlie_h,
        )
        assert rej.status_code == 200, rej.text
        detail = (await client.get(f"/api/v1/jobs/{job_id}", headers=bob_h)).json()
        assert detail["status"] == "rejected"
        assert detail["completed_at"] is not None
        assert detail["approvals"][1]["decision"] == "rejected"
        assert [w["status"] for w in detail["workers"]] == ["rejected", "rejected"]

        with pytest.raises(StorageServiceError) as err:
            storage.get_object_metadata(created["storage_key"])
        assert err.value.status_code == 404
    finally:
        for key in s3_keys:
            storage.delete_object(key)


@pytest.mark.asyncio
async def test_distributed_rank_failure_and_worker_lost_cancels_sibling(
    client: httpx.AsyncClient,
    db_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    alice = await register_user(client, "Alice Fail", "ddp-fail-a@aether.dev")
    charlie = await register_user(client, "Charlie Fail", "ddp-fail-c@aether.dev")
    bob = await register_user(client, "Bob Fail", "ddp-fail-b@aether.dev")
    alice_h = auth_headers(alice["token"])
    charlie_h = auth_headers(charlie["token"])
    bob_h = auth_headers(bob["token"])

    w0_id = await _register_worker(client, alice_h, worker_name="fail-0", advertised_host="100.64.2.10")
    w1_id = await _register_worker(client, charlie_h, worker_name="fail-1", advertised_host="100.64.2.11")
    await _become_friends(client, bob_h, alice["aether_id"], alice_h)
    await _become_friends(client, bob_h, charlie["aether_id"], charlie_h)

    zip_bytes, zip_sha256 = _build_zip_bytes({"train.py": "print('fail propagation')\n"})
    storage = StorageService.from_settings()
    s3_keys: list[str] = []

    try:
        # (a) Rank 1 fails mid-run -> Rank 0 marked cancelling + signals stop via heartbeat and /events
        c1 = (
            await client.post(
                "/api/v1/jobs",
                json={
                    "job_name": "ddp-rank1-fail",
                    "target_worker_ids": [w0_id, w1_id],
                    "training_mode": "distributed",
                    "ddp_backend": "gloo",
                    "entry_file": "train.py",
                    "configuration": {},
                    "archive_filename": "fail1.zip",
                    "archive_sha256": zip_sha256,
                    "archive_size_bytes": len(zip_bytes),
                },
                headers=bob_h,
            )
        ).json()
        jid1 = c1["job"]["job_id"]
        s3_keys.append(c1["storage_key"])
        assert httpx.put(c1["upload_url"], content=zip_bytes, timeout=10.0).status_code in {200, 204}
        assert (await client.post(f"/api/v1/jobs/{jid1}/upload-complete", headers=bob_h)).status_code == 200
        assert (await client.post(f"/api/v1/jobs/{jid1}/respond", json={"decision": "approved"}, headers=alice_h)).status_code == 200
        assert (await client.post(f"/api/v1/jobs/{jid1}/respond", json={"decision": "approved"}, headers=charlie_h)).status_code == 200
        assert (await client.post(f"/api/v1/workers/{w0_id}/jobs/claim", headers=alice_h)).status_code == 200
        assert (await client.post(f"/api/v1/workers/{w1_id}/jobs/claim", headers=charlie_h)).status_code == 200

        fail1 = await client.post(
            f"/api/v1/jobs/{jid1}/complete",
            json={
                "worker_id": w1_id,
                "status": "failed",
                "phase_timings": {"t_download": 0.1, "t_setup": 0.1, "t_train": 0.3, "t_upload": 0.0},
                "cuda_oom_detected": True,
                "error_message": "Rank 1 CUDA OOM",
            },
            headers=charlie_h,
        )
        assert fail1.status_code == 200, fail1.text

        detail1 = (await client.get(f"/api/v1/jobs/{jid1}", headers=bob_h)).json()
        assert detail1["status"] == "failed"
        assert detail1["workers"][0]["status"] == "cancelling"
        assert detail1["workers"][1]["status"] == "failed"

        hb0 = await client.post(
            f"/api/v1/workers/{w0_id}/heartbeat",
            json={"gpu_devices": [], "status": "online"},
            headers=alice_h,
        )
        assert hb0.status_code == 200
        assert jid1 in hb0.json()["cancelling_job_ids"]

        ev0 = await client.post(
            f"/api/v1/jobs/{jid1}/events",
            json={"worker_id": w0_id, "events": [{"event_type": "log", "message": "aborting"}]},
            headers=alice_h,
        )
        assert ev0.status_code == 200
        assert ev0.json()["should_stop"] is True

        comp0_stop = await client.post(
            f"/api/v1/jobs/{jid1}/complete",
            json={
                "worker_id": w0_id,
                "status": "stopped",
                "phase_timings": {"t_download": 0.1, "t_setup": 0.1, "t_train": 0.3, "t_upload": 0.0},
                "error_message": "Sibling aborted cleanly",
            },
            headers=alice_h,
        )
        assert comp0_stop.status_code == 200
        after1 = (await client.get(f"/api/v1/jobs/{jid1}", headers=bob_h)).json()
        assert after1["error_message"] == "Rank 1 CUDA OOM"
        assert [w["status"] for w in after1["workers"]] == ["stopped", "failed"]

        # (b) Rank 0 goes stale in sweep_stale_jobs_and_workers -> Rank 1 marked cancelling
        c2 = (
            await client.post(
                "/api/v1/jobs",
                json={
                    "job_name": "ddp-rank0-stale",
                    "target_worker_ids": [w0_id, w1_id],
                    "training_mode": "distributed",
                    "ddp_backend": "nccl",
                    "entry_file": "train.py",
                    "configuration": {},
                    "archive_filename": "fail2.zip",
                    "archive_sha256": zip_sha256,
                    "archive_size_bytes": len(zip_bytes),
                },
                headers=bob_h,
            )
        ).json()
        jid2 = c2["job"]["job_id"]
        s3_keys.append(c2["storage_key"])
        assert httpx.put(c2["upload_url"], content=zip_bytes, timeout=10.0).status_code in {200, 204}
        assert (await client.post(f"/api/v1/jobs/{jid2}/upload-complete", headers=bob_h)).status_code == 200
        assert (await client.post(f"/api/v1/jobs/{jid2}/respond", json={"decision": "approved"}, headers=alice_h)).status_code == 200
        assert (await client.post(f"/api/v1/jobs/{jid2}/respond", json={"decision": "approved"}, headers=charlie_h)).status_code == 200
        assert (await client.post(f"/api/v1/workers/{w0_id}/jobs/claim", headers=alice_h)).status_code == 200
        assert (await client.post(f"/api/v1/workers/{w1_id}/jobs/claim", headers=charlie_h)).status_code == 200

        async with db_session_factory() as db:
            from sqlalchemy import select
            w0 = await db.scalar(select(Worker).where(Worker.worker_id == UUID(w0_id)))
            assert w0 is not None
            w0.last_seen = datetime.now(UTC) - timedelta(hours=2)
            await db.commit()

        async with db_session_factory() as db:
            swept = await sweep_stale_jobs_and_workers(
                db,
                storage,
                heartbeat_timeout_seconds=30,
                worker_lost_grace_seconds=15,
            )
            assert swept == 1

        after2 = (await client.get(f"/api/v1/jobs/{jid2}", headers=bob_h)).json()
        assert after2["status"] == "failed"
        assert after2["workers"][0]["status"] == "failed"
        assert after2["workers"][1]["status"] == "cancelling"

        ev1 = await client.post(
            f"/api/v1/jobs/{jid2}/events",
            json={"worker_id": w1_id, "events": [{"event_type": "log", "message": "peer lost"}]},
            headers=charlie_h,
        )
        assert ev1.status_code == 200
        assert ev1.json()["should_stop"] is True
    finally:
        for key in s3_keys:
            storage.delete_object(key)


@pytest.mark.asyncio
async def test_distributed_validation_and_port_collision_avoidance(
    client: httpx.AsyncClient,
) -> None:
    alice = await register_user(client, "Alice Port", "ddp-port-a@aether.dev")
    charlie = await register_user(client, "Charlie Port", "ddp-port-c@aether.dev")
    bob = await register_user(client, "Bob Port", "ddp-port-b@aether.dev")
    alice_h = auth_headers(alice["token"])
    charlie_h = auth_headers(charlie["token"])
    bob_h = auth_headers(bob["token"])

    w0_id = await _register_worker(client, alice_h, worker_name="port-0", advertised_host="100.64.3.10")
    w1_id = await _register_worker(client, charlie_h, worker_name="port-1", advertised_host="100.64.3.11")
    await _become_friends(client, bob_h, alice["aether_id"], alice_h)
    await _become_friends(client, bob_h, charlie["aether_id"], charlie_h)

    zip_bytes, zip_sha256 = _build_zip_bytes({"train.py": "print('validation')\n"})
    storage = StorageService.from_settings()
    s3_keys: list[str] = []

    try:
        # < 2 workers rejected
        too_few = await client.post(
            "/api/v1/jobs",
            json={
                "job_name": "too-few",
                "target_worker_ids": [w0_id],
                "training_mode": "distributed",
                "entry_file": "train.py",
                "archive_filename": "v1.zip",
                "archive_sha256": zip_sha256,
                "archive_size_bytes": len(zip_bytes),
            },
            headers=bob_h,
        )
        assert too_few.status_code == 422

        # Duplicate worker IDs rejected
        dup_workers = await client.post(
            "/api/v1/jobs",
            json={
                "job_name": "dup-workers",
                "target_worker_ids": [w0_id, w0_id],
                "training_mode": "distributed",
                "entry_file": "train.py",
                "archive_filename": "v2.zip",
                "archive_sha256": zip_sha256,
                "archive_size_bytes": len(zip_bytes),
            },
            headers=bob_h,
        )
        assert dup_workers.status_code == 422

        # Single mode rejects multiple target_worker_ids
        bad_single = await client.post(
            "/api/v1/jobs",
            json={
                "job_name": "bad-single",
                "target_worker_ids": [w0_id, w1_id],
                "training_mode": "single",
                "entry_file": "train.py",
                "archive_filename": "v3.zip",
                "archive_sha256": zip_sha256,
                "archive_size_bytes": len(zip_bytes),
            },
            headers=bob_h,
        )
        assert bad_single.status_code == 422

        # min_vram_mb exceeding worker VRAM (3758 MB) rejected with 409 INSUFFICIENT_VRAM
        low_vram = await client.post(
            "/api/v1/jobs",
            json={
                "job_name": "high-vram",
                "target_worker_ids": [w0_id, w1_id],
                "training_mode": "distributed",
                "entry_file": "train.py",
                "configuration": {"min_vram_mb": 16000},
                "archive_filename": "v4.zip",
                "archive_sha256": zip_sha256,
                "archive_size_bytes": len(zip_bytes),
            },
            headers=bob_h,
        )
        assert low_vram.status_code == 409
        assert low_vram.json()["code"] == "INSUFFICIENT_VRAM"

        # Two concurrent approved distributed jobs get distinct master_port values
        ports: list[int] = []
        for idx in range(2):
            created = (
                await client.post(
                    "/api/v1/jobs",
                    json={
                        "job_name": f"concurrent-ddp-{idx}",
                        "target_worker_ids": [w0_id, w1_id],
                        "training_mode": "distributed",
                        "ddp_backend": "auto",
                        "entry_file": "train.py",
                        "configuration": {},
                        "archive_filename": f"conc_{idx}.zip",
                        "archive_sha256": zip_sha256,
                        "archive_size_bytes": len(zip_bytes),
                    },
                    headers=bob_h,
                )
            ).json()
            jid = created["job"]["job_id"]
            s3_keys.append(created["storage_key"])
            assert httpx.put(created["upload_url"], content=zip_bytes, timeout=10.0).status_code in {200, 204}
            assert (await client.post(f"/api/v1/jobs/{jid}/upload-complete", headers=bob_h)).status_code == 200
            assert (await client.post(f"/api/v1/jobs/{jid}/respond", json={"decision": "approved"}, headers=alice_h)).status_code == 200
            resp2 = await client.post(f"/api/v1/jobs/{jid}/respond", json={"decision": "approved"}, headers=charlie_h)
            assert resp2.status_code == 200, resp2.text
            port = resp2.json()["master_port"]
            assert 29500 <= port <= 29699
            ports.append(port)

        assert len(set(ports)) == 2
    finally:
        for key in s3_keys:
            storage.delete_object(key)


@pytest.mark.asyncio
async def test_same_owner_multi_gpu_ddp_approval_and_approval_ttl_expiry(
    client: httpx.AsyncClient,
    db_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    alice = await register_user(client, "Alice MultiGPU", "ddp-same-owner-a@aether.dev")
    bob = await register_user(client, "Bob Requester", "ddp-same-owner-b@aether.dev")
    alice_h = auth_headers(alice["token"])
    bob_h = auth_headers(bob["token"])

    w0_id = await _register_worker(client, alice_h, worker_name="alice-gpu-0", advertised_host="100.64.5.10")
    w1_id = await _register_worker(client, alice_h, worker_name="alice-gpu-1", advertised_host="100.64.5.11")
    await _become_friends(client, bob_h, alice["aether_id"], alice_h)

    zip_bytes, zip_sha256 = _build_zip_bytes({"train.py": "print('same owner multi gpu')\n"})
    storage = StorageService.from_settings()
    s3_keys: list[str] = []

    try:
        # 1. Single respond call from Alice approves all owned workers on a 2-rank DDP job without deadlock.
        created1 = (
            await client.post(
                "/api/v1/jobs",
                json={
                    "job_name": "same-owner-bulk-approve",
                    "target_worker_ids": [w0_id, w1_id],
                    "training_mode": "distributed",
                    "ddp_backend": "nccl",
                    "entry_file": "train.py",
                    "archive_filename": "same1.zip",
                    "archive_sha256": zip_sha256,
                    "archive_size_bytes": len(zip_bytes),
                },
                headers=bob_h,
            )
        ).json()
        jid1 = created1["job"]["job_id"]
        s3_keys.append(created1["storage_key"])
        assert httpx.put(created1["upload_url"], content=zip_bytes, timeout=10.0).status_code in {200, 204}
        assert (await client.post(f"/api/v1/jobs/{jid1}/upload-complete", headers=bob_h)).status_code == 200

        bulk_approve = await client.post(
            f"/api/v1/jobs/{jid1}/respond",
            json={"decision": "approved"},
            headers=alice_h,
        )
        assert bulk_approve.status_code == 200, bulk_approve.text
        bulk_body = bulk_approve.json()
        assert bulk_body["status"] == "approved"
        assert bulk_body["master_addr"] == "100.64.5.10"
        assert isinstance(bulk_body["master_port"], int)
        assert [a["decision"] for a in bulk_body["approvals"]] == ["approved", "approved"]
        assert [w["status"] for w in bulk_body["workers"]] == ["assigned", "assigned"]

        # 2. Scoped approval by worker_id -> pending_approval -> approval TTL expiry auto-rejects job + S3.
        created2 = (
            await client.post(
                "/api/v1/jobs",
                json={
                    "job_name": "same-owner-partial-expire",
                    "target_worker_ids": [w0_id, w1_id],
                    "training_mode": "distributed",
                    "ddp_backend": "gloo",
                    "entry_file": "train.py",
                    "archive_filename": "same2.zip",
                    "archive_sha256": zip_sha256,
                    "archive_size_bytes": len(zip_bytes),
                },
                headers=bob_h,
            )
        ).json()
        jid2 = created2["job"]["job_id"]
        s3_keys.append(created2["storage_key"])
        assert httpx.put(created2["upload_url"], content=zip_bytes, timeout=10.0).status_code in {200, 204}
        assert (await client.post(f"/api/v1/jobs/{jid2}/upload-complete", headers=bob_h)).status_code == 200

        partial_approve = await client.post(
            f"/api/v1/jobs/{jid2}/respond",
            json={"decision": "approved", "worker_id": w0_id},
            headers=alice_h,
        )
        assert partial_approve.status_code == 200, partial_approve.text
        assert partial_approve.json()["status"] == "pending_approval"
        assert [a["decision"] for a in partial_approve.json()["approvals"]] == ["approved", "pending"]

        # Fresh job within TTL stays pending_approval during sweep
        async with db_session_factory() as db:
            swept_fresh = await sweep_stale_jobs_and_workers(
                db,
                storage,
                heartbeat_timeout_seconds=30,
                job_approval_ttl_minutes=30,
            )
            assert swept_fresh == 0

        # Backdate jid2 past 30-min approval TTL -> sweep auto-rejects job, remaining approval, and JobWorkers + wipes S3
        async with db_session_factory() as db:
            from sqlalchemy import select
            job2_row = await db.scalar(select(Job).where(Job.job_id == UUID(jid2)))
            assert job2_row is not None
            job2_row.created_at = datetime.now(UTC) - timedelta(minutes=35)
            await db.commit()

        async with db_session_factory() as db:
            swept_expired = await sweep_stale_jobs_and_workers(
                db,
                storage,
                heartbeat_timeout_seconds=30,
                job_approval_ttl_minutes=30,
            )
            assert swept_expired == 1

        expired_detail = (await client.get(f"/api/v1/jobs/{jid2}", headers=bob_h)).json()
        assert expired_detail["status"] == "rejected"
        assert [a["decision"] for a in expired_detail["approvals"]] == ["approved", "rejected"]
        assert [w["status"] for w in expired_detail["workers"]] == ["rejected", "rejected"]
        ev_types = [
            ev["event_type"]
            for ev in (await client.get(f"/api/v1/jobs/{jid2}/events", headers=bob_h)).json()["events"]
        ]
        assert "approval_expired" in ev_types
        with pytest.raises(StorageServiceError) as s3_err:
            storage.get_object_metadata(created2["storage_key"])
        assert s3_err.value.status_code == 404
    finally:
        for key in s3_keys:
            storage.delete_object(key)


@pytest.mark.asyncio
async def test_pre_approval_code_preview_safety_and_binary_guards(
    client: httpx.AsyncClient,
) -> None:
    alice = await register_user(client, "Alice Provider", "prev-a@aether.dev")
    bob = await register_user(client, "Bob Requester", "prev-b@aether.dev")
    stranger = await register_user(client, "Eve Outsider", "prev-e@aether.dev")
    alice_h = auth_headers(alice["token"])
    bob_h = auth_headers(bob["token"])
    stranger_h = auth_headers(stranger["token"])

    w_id = await _register_worker(client, alice_h, worker_name="prev-gpu", sharing_enabled=True)
    await _become_friends(client, bob_h, alice["aether_id"], alice_h)

    huge_py = ("# padded training line\n" * 2000) + "print('done')\n"
    zip_bytes, zip_sha256 = _build_zip_bytes(
        {
            "src/train.py": "import subprocess\nprint('hi')\neval('1+1')\n",
            "requirements.txt": "torch==2.6.0\nhttps://evil.invalid/pkg.whl\n",
            "README.md": "# Experiment\n",
            "big_notes.txt": huge_py,
            "weights.pt": b"\x80\x04\x95\x00\xff\xfe\x00\x01binary-weights",
            "corrupt.txt": b"\xff\xfe\x00\xfa\xfb\xfc",
        }
    )
    storage = StorageService.from_settings()
    s3_keys: list[str] = []

    try:
        created = (
            await client.post(
                "/api/v1/jobs",
                json={
                    "job_name": "inspect-before-approve",
                    "target_worker_id": w_id,
                    "entry_file": "src/train.py",
                    "requirements_file": "requirements.txt",
                    "configuration": {"epochs": 1},
                    "archive_filename": "inspect.zip",
                    "archive_sha256": zip_sha256,
                    "archive_size_bytes": len(zip_bytes),
                },
                headers=bob_h,
            )
        ).json()
        job_id = created["job"]["job_id"]
        s3_keys.append(created["storage_key"])

        # Preview before archive upload returns 409 INPUT_ARCHIVE_NOT_READY
        not_ready = await client.get(f"/api/v1/jobs/{job_id}/preview", headers=alice_h)
        assert not_ready.status_code == 409
        assert not_ready.json()["code"] == "INPUT_ARCHIVE_NOT_READY"

        # Upload & verify
        assert (
            httpx.put(created["upload_url"], content=zip_bytes, timeout=10.0).status_code
            in {200, 204}
        )
        assert (
            await client.post(f"/api/v1/jobs/{job_id}/upload-complete", headers=bob_h)
        ).status_code == 200

        # Non-participant receives 403 FORBIDDEN (consistent with REST and WS 4403)
        outsider_resp = await client.get(f"/api/v1/jobs/{job_id}/preview", headers=stranger_h)
        assert outsider_resp.status_code == 403

        # Approver inspects file tree, entry/requirements ordering, code, binary summary, and AST warnings
        preview_resp = await client.get(f"/api/v1/jobs/{job_id}/preview", headers=alice_h)
        assert preview_resp.status_code == 200, preview_resp.text
        preview = preview_resp.json()
        assert preview["job_id"] == job_id
        assert preview["archive_filename"] == "inspect.zip"
        assert preview["total_files"] == 6

        paths = [entry["path"] for entry in preview["files"]]
        assert paths[:2] == ["src/train.py", "requirements.txt"]
        by_path = {entry["path"]: entry for entry in preview["files"]}
        assert by_path["src/train.py"]["is_entry_file"] is True
        assert by_path["src/train.py"]["is_text"] is True
        assert by_path["weights.pt"]["is_text"] is False
        assert by_path["corrupt.txt"]["is_text"] is False

        assert "import subprocess" in preview["previews"]["src/train.py"]
        assert "torch==2.6.0" in preview["previews"]["requirements.txt"]
        assert "weights.pt" not in preview["previews"]
        assert "corrupt.txt" not in preview["previews"]
        assert "big_notes.txt" in preview["truncated_files"]
        assert "[truncated" in preview["previews"]["big_notes.txt"]

        warnings_joined = "\n".join(preview["safety_warnings"])
        assert "subprocess" in warnings_joined
        assert "eval()" in warnings_joined
        assert "Non-PyPI URL" in warnings_joined

        # Sender can inspect too; path traversal archive is rejected with 422
        sender_resp = await client.get(f"/api/v1/jobs/{job_id}/preview", headers=bob_h)
        assert sender_resp.status_code == 200

        evil_bytes, evil_sha = _build_zip_bytes({"../evil.py": "print('escape')\n"})
        evil_job = (
            await client.post(
                "/api/v1/jobs",
                json={
                    "job_name": "traversal-check",
                    "target_worker_id": w_id,
                    "entry_file": "train.py",
                    "configuration": {},
                    "archive_filename": "evil.zip",
                    "archive_sha256": evil_sha,
                    "archive_size_bytes": len(evil_bytes),
                },
                headers=bob_h,
            )
        ).json()
        evil_jid = evil_job["job"]["job_id"]
        s3_keys.append(evil_job["storage_key"])
        assert httpx.put(evil_job["upload_url"], content=evil_bytes, timeout=10.0).status_code in {200, 204}
        evil_prev = await client.get(f"/api/v1/jobs/{evil_jid}/preview", headers=alice_h)
        assert evil_prev.status_code == 422
        assert evil_prev.json()["code"] == "INVALID_ARCHIVE_PATH"
    finally:
        for key in s3_keys:
            storage.delete_object(key)


def test_job_preview_ast_policy_matches_worker_safety() -> None:
    safety_path = Path(__file__).resolve().parents[2] / "worker" / "safety.py"
    spec = importlib.util.spec_from_file_location("worker_safety_parity", safety_path)
    assert spec is not None and spec.loader is not None
    worker_safety = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = worker_safety
    try:
        spec.loader.exec_module(worker_safety)
    finally:
        sys.modules.pop(spec.name, None)

    assert worker_safety.BLOCKED_MODULES is aether_policy.BLOCKED_MODULES
    assert worker_safety.BLOCKED_BUILTINS is aether_policy.BLOCKED_BUILTINS
    assert worker_safety.BLOCKED_OS_ATTRS is aether_policy.BLOCKED_OS_ATTRS
    assert worker_safety.SafetyViolation is aether_policy.PolicyViolation
    assert worker_safety.scan_python_source is aether_policy.scan_python_source
    assert worker_safety.scan_requirements_text is aether_policy.scan_requirements_text
    assert job_preview.scan_python_source is aether_policy.scan_python_source
    assert job_preview.scan_requirements_text is aether_policy.scan_requirements_text

    # AST scanning parity across safe and dangerous snippets
    py_samples = [
        "import torch\nprint('ok')\n",
        "import subprocess\nimport os as operating_sys\noperating_sys.system('id')\n",
        "from posix import fork as f\nf()\n",
        "import importlib\nimportlib.import_module('socket')\neval('1+1')\nexec('x=1')\n__import__('ctypes')\n",
        "def broken(:\n    pass\n",
    ]
    for sample in py_samples:
        preview_hits = [v.format_line() for v in job_preview.scan_python_source(sample, "train.py")]
        worker_hits = [v.format_line() for v in worker_safety.scan_python_source(sample, "train.py")]
        assert preview_hits == worker_hits

    # Requirements PEP 508 parity across accepted and rejected lines
    req_text = "\n".join(
        [
            "torch==2.6.0+cu124 # cuda wheel",
            "einops[extra]>=0.8.0,<1.0",
            "--trusted-host evil.example",
            "--no-binary :all:",
            "-r other.txt",
            "git+https://github.com/evil/repo.git",
            "https://evil.example/pkg.whl",
            "file:///etc/passwd",
            "evil @ https://evil.example/pkg.whl",
            "../local_pkg",
            "./local_pkg",
            "~/home_pkg",
            "invalid package spec !!!",
            "a" * 201,
        ]
    )
    preview_req_hits = job_preview.scan_requirements_text(req_text, "requirements.txt")
    worker_req_hits = worker_safety.scan_requirements_text(req_text, "requirements.txt")
    assert preview_req_hits == worker_req_hits
    assert {v.line for v in preview_req_hits} == set(range(3, 15))

    # Archive path validation parity on job_validation + job_preview (including zip symlinks & tar FIFO)
    for bad_path in ["", ".", "./", "../evil.py", "/etc/passwd", "C:/evil.py", r"src\train.py", "a\x00b.py"]:
        with pytest.raises(JobServiceError) as val_err:
            job_validation.validate_relative_path(bad_path, "entry_file")
        assert val_err.value.status_code == 422
        with pytest.raises(ValueError):
            aether_policy.validate_relative_posix_path(bad_path, allow_root=False)
    assert job_validation.validate_relative_path("src/train.py", "entry_file", require_py=True) == "src/train.py"

    # Zip symlink rejected by job_preview (closing previous gap vs worker/archive_utils)
    sym_zip_buf = io.BytesIO()
    with zipfile.ZipFile(sym_zip_buf, "w") as zf:
        zinfo = zipfile.ZipInfo("link.py")
        zinfo.external_attr = (0o120777) << 16
        zf.writestr(zinfo, "/etc/passwd")
    with pytest.raises(JobServiceError) as zip_err:
        job_preview._inspect_archive_bytes(
            sym_zip_buf.getvalue(),
            archive_filename="sym.zip",
            entry_file="link.py",
            requirements_file=None,
        )
    assert zip_err.value.status_code == 422
    assert zip_err.value.code == "INVALID_ARCHIVE_PATH"

    # Tar FIFO rejected by job_preview
    fifo_tar_buf = io.BytesIO()
    with tarfile.open(fileobj=fifo_tar_buf, mode="w:gz") as tf:
        tinfo = tarfile.TarInfo("pipe")
        tinfo.type = tarfile.FIFOTYPE
        tf.addfile(tinfo)
    with pytest.raises(JobServiceError) as tar_err:
        job_preview._inspect_archive_bytes(
            fifo_tar_buf.getvalue(),
            archive_filename="pipe.tar.gz",
            entry_file="train.py",
            requirements_file=None,
        )
    assert tar_err.value.status_code == 422
    assert tar_err.value.code == "INVALID_ARCHIVE_PATH"

    # Shared format detection treats valid zip bytes consistently even if misnamed .tar.gz.
    misnamed_zip, _ = _build_zip_bytes({"train.py": "print('ok')\n"})
    assert aether_policy.detect_archive_format("bundle.tar.gz", source=misnamed_zip) == "zip"
    total_files, listed_files, _previews, _truncated, _warnings = job_preview._inspect_archive_bytes(
        misnamed_zip,
        archive_filename="bundle.tar.gz",
        entry_file="train.py",
        requirements_file=None,
    )
    assert total_files == 1
    assert listed_files[0].path == "train.py"


def test_participant_authorization_consistent_across_rest_ws_and_preview(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sender, approver, and worker-owner-without-approval share one rule across REST, WS, and preview."""
    import asyncio

    test_app = create_app()
    engine = create_async_engine(TEST_DATABASE_URL, poolclass=NullPool)
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr("app.main.get_session_factory", lambda: session_factory)

    async def _reset() -> None:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "TRUNCATE TABLE "
                    "artifacts, job_events, job_workers, job_approvals, "
                    "jobs, gpu_devices, workers, friendships, revoked_tokens, users "
                    "CASCADE"
                )
            )

    asyncio.run(_reset())

    async def _override_db():
        async with session_factory() as session:
            yield session

    test_app.dependency_overrides[get_db] = _override_db
    try:
        with TestClient(test_app) as tc:
            sender = tc.post(
                "/api/v1/auth/register",
                json={"name": "Auth Sender", "email": "authp-s@aether.dev", "password": "password123"},
            ).json()
            approver = tc.post(
                "/api/v1/auth/register",
                json={"name": "Auth Approver", "email": "authp-a@aether.dev", "password": "password123"},
            ).json()
            worker_owner = tc.post(
                "/api/v1/auth/register",
                json={"name": "Auth Worker Owner", "email": "authp-w@aether.dev", "password": "password123"},
            ).json()
            outsider = tc.post(
                "/api/v1/auth/register",
                json={"name": "Auth Outsider", "email": "authp-o@aether.dev", "password": "password123"},
            ).json()

            sender_h = auth_headers(sender["access_token"])
            approver_h = auth_headers(approver["access_token"])
            owner_h = auth_headers(worker_owner["access_token"])
            outsider_h = auth_headers(outsider["access_token"])

            freq = tc.post(
                "/api/v1/friends/requests",
                json={"aether_id": approver["user"]["aether_id"]},
                headers=sender_h,
            ).json()
            assert (
                tc.post(
                    f"/api/v1/friends/requests/{freq['friendship_id']}/respond",
                    json={"decision": "accepted"},
                    headers=approver_h,
                ).status_code
                == 200
            )

            approver_wid = tc.post(
                "/api/v1/workers/register",
                json={"worker_name": "authp-w0", "hostname": "h0", "gpu_devices": []},
                headers=approver_h,
            ).json()["worker_id"]
            assert (
                tc.patch(
                    f"/api/v1/workers/{approver_wid}/sharing",
                    json={"sharing_enabled": True},
                    headers=approver_h,
                ).status_code
                == 200
            )
            owner_wid = tc.post(
                "/api/v1/workers/register",
                json={"worker_name": "authp-w1", "hostname": "h1", "gpu_devices": []},
                headers=owner_h,
            ).json()["worker_id"]

            zip_bytes, zip_sha = _build_zip_bytes({"train.py": "print('ok')\n"})
            created = tc.post(
                "/api/v1/jobs",
                json={
                    "job_name": "auth-parity-job",
                    "target_worker_id": approver_wid,
                    "entry_file": "train.py",
                    "configuration": {},
                    "archive_filename": "parity.zip",
                    "archive_sha256": zip_sha,
                    "archive_size_bytes": len(zip_bytes),
                },
                headers=sender_h,
            ).json()
            job_id = created["job"]["job_id"]

            # Attach worker_owner solely via JobWorker (no JobApproval row) to verify the reconciled rule.
            async def _attach_worker() -> None:
                async with session_factory() as session:
                    session.add(
                        JobWorker(
                            job_id=UUID(job_id),
                            worker_id=UUID(owner_wid),
                            worker_rank=1,
                            status="pending",
                        )
                    )
                    await session.commit()

            asyncio.run(_attach_worker())

            # Sender, approver, and worker_owner are all allowed on REST events and preview (409 = auth passed).
            for hdrs in (sender_h, approver_h, owner_h):
                ev_resp = tc.get(f"/api/v1/jobs/{job_id}/events", headers=hdrs)
                assert ev_resp.status_code == 200, ev_resp.text
                prev_resp = tc.get(f"/api/v1/jobs/{job_id}/preview", headers=hdrs)
                assert prev_resp.status_code == 409
                assert prev_resp.json()["code"] == "INPUT_ARCHIVE_NOT_READY"

            # Outsider is consistently denied across REST (403), preview (403), and WebSocket (4403).
            assert tc.get(f"/api/v1/jobs/{job_id}/events", headers=outsider_h).status_code == 403
            assert tc.get(f"/api/v1/jobs/{job_id}/preview", headers=outsider_h).status_code == 403

            for allowed_tok in (sender["access_token"], approver["access_token"], worker_owner["access_token"]):
                with tc.websocket_connect(f"/api/v1/jobs/{job_id}/ws?token={allowed_tok}") as ws:
                    frame = ws.receive_json()
                    assert frame["type"] in {"event", "status"}

            with pytest.raises(WebSocketDisconnect) as ws_err:
                with tc.websocket_connect(f"/api/v1/jobs/{job_id}/ws?token={outsider['access_token']}") as ws:
                    ws.receive_json()
            assert ws_err.value.code == 4403
    finally:
        asyncio.run(engine.dispose())


@pytest.mark.asyncio
async def test_late_rank_unfriend_fails_without_wiping_running_ddp_s3_prefix(
    client: httpx.AsyncClient,
    db_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """When Rank 0 is running and Rank 1's owner is unfriended before claim, S3 is preserved."""
    from sqlalchemy import delete as sa_delete
    from app.models.friendship import Friendship
    from app.services.storage_service import StorageService

    sender = await register_user(client, "LR Sender", "lr-s@aether.dev")
    peer0 = await register_user(client, "LR Peer0", "lr-p0@aether.dev")
    peer1 = await register_user(client, "LR Peer1", "lr-p1@aether.dev")
    sender_h = auth_headers(sender["token"])
    p0_h = auth_headers(peer0["token"])
    p1_h = auth_headers(peer1["token"])

    w0_id = await _register_worker(client, p0_h, worker_name="lr-w0")
    w1_id = await _register_worker(client, p1_h, worker_name="lr-w1")
    await _become_friends(client, sender_h, peer0["aether_id"], p0_h)
    await _become_friends(client, sender_h, peer1["aether_id"], p1_h)

    storage = StorageService.from_settings()
    storage.ensure_bucket_exists()
    zip_bytes, zip_sha = _build_zip_bytes({"train.py": "print('ddp')\n"})
    created = (
        await client.post(
            "/api/v1/jobs",
            json={
                "job_name": "lr-unfriend-ddp",
                "training_mode": "distributed",
                "target_worker_ids": [w0_id, w1_id],
                "entry_file": "train.py",
                "configuration": {},
                "archive_filename": "lr.zip",
                "archive_sha256": zip_sha,
                "archive_size_bytes": len(zip_bytes),
            },
            headers=sender_h,
        )
    ).json()
    job_id = created["job"]["job_id"]
    storage_key = created["storage_key"]
    try:
        assert httpx.put(created["upload_url"], content=zip_bytes, timeout=10.0).status_code in {200, 204}
        assert (await client.post(f"/api/v1/jobs/{job_id}/upload-complete", headers=sender_h)).status_code == 200
        assert (await client.post(f"/api/v1/jobs/{job_id}/respond", json={"decision": "approved"}, headers=p0_h)).status_code == 200
        assert (await client.post(f"/api/v1/jobs/{job_id}/respond", json={"decision": "approved"}, headers=p1_h)).status_code == 200

        # Rank 0 claims first -> job is now running.
        c0 = (await client.post(f"/api/v1/workers/{w0_id}/jobs/claim", headers=p0_h)).json()
        assert c0["job"]["status"] == "running"

        # Remove friendship with Rank 1 owner directly (simulating race before Rank 1 claims).
        async with db_session_factory() as db:
            await db.execute(
                sa_delete(Friendship).where(
                    (Friendship.requester_id == UUID(peer1["user_id"]))
                    | (Friendship.receiver_id == UUID(peer1["user_id"]))
                )
            )
            await db.commit()

        # Rank 1 poll sees missing friendship, fails the job (NOT rejected), cancels Rank 0,
        # and MUST keep the input archive in RustFS while Rank 0 is still executing.
        c1 = (await client.post(f"/api/v1/workers/{w1_id}/jobs/claim", headers=p1_h)).json()
        assert c1["job"] is None
        detail = (await client.get(f"/api/v1/jobs/{job_id}", headers=sender_h)).json()
        assert detail["status"] == "failed"
        statuses_by_rank = {w["worker_rank"]: w["status"] for w in detail["workers"]}
        assert statuses_by_rank == {0: "cancelling", 1: "failed"}
        assert storage.get_object_metadata(storage_key).size_bytes == len(zip_bytes)
    finally:
        storage.delete_prefix(f"jobs/{job_id}/")


@pytest.mark.asyncio
async def test_sweeper_rechecks_staleness_and_kill_switch_finalizes_unstarted_sibling(
    client: httpx.AsyncClient,
    db_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    from app.services.job_lifecycle._sweeper import _reclaim_stale_worker_jobs

    sender = await register_user(client, "SW Sender", "sw-s@aether.dev")
    peer0 = await register_user(client, "SW Peer0", "sw-p0@aether.dev")
    peer1 = await register_user(client, "SW Peer1", "sw-p1@aether.dev")
    sender_h = auth_headers(sender["token"])
    p0_h = auth_headers(peer0["token"])
    p1_h = auth_headers(peer1["token"])

    w0_id = await _register_worker(client, p0_h, worker_name="sw-w0")
    w1_id = await _register_worker(client, p1_h, worker_name="sw-w1")
    await _become_friends(client, sender_h, peer0["aether_id"], p0_h)
    await _become_friends(client, sender_h, peer1["aether_id"], p1_h)

    zip_bytes, zip_sha = _build_zip_bytes({"train.py": "print('sw')\n"})
    created = (
        await client.post(
            "/api/v1/jobs",
            json={
                "job_name": "sw-ddp-job",
                "training_mode": "distributed",
                "target_worker_ids": [w0_id, w1_id],
                "entry_file": "train.py",
                "configuration": {},
                "archive_filename": "sw.zip",
                "archive_sha256": zip_sha,
                "archive_size_bytes": len(zip_bytes),
            },
            headers=sender_h,
        )
    ).json()
    job_id = created["job"]["job_id"]
    try:
        assert httpx.put(created["upload_url"], content=zip_bytes, timeout=10.0).status_code in {200, 204}
        assert (await client.post(f"/api/v1/jobs/{job_id}/upload-complete", headers=sender_h)).status_code == 200

        # Non-participant gets 403 FORBIDDEN (not TARGET_NOT_FRIEND oracle).
        outsider = await register_user(client, "SW Out", "sw-o@aether.dev")
        out_resp = await client.post(
            f"/api/v1/jobs/{job_id}/respond",
            json={"decision": "approved"},
            headers=auth_headers(outsider["token"]),
        )
        assert out_resp.status_code == 403
        assert out_resp.json()["code"] == "FORBIDDEN"

        assert (await client.post(f"/api/v1/jobs/{job_id}/respond", json={"decision": "approved"}, headers=p0_h)).status_code == 200
        assert (await client.post(f"/api/v1/jobs/{job_id}/respond", json={"decision": "approved"}, headers=p1_h)).status_code == 200

        # Retry on already-approved job returns 409 JOB_NOT_PENDING even before friendship lock.
        retry_resp = await client.post(
            f"/api/v1/jobs/{job_id}/respond",
            json={"decision": "approved"},
            headers=p0_h,
        )
        assert retry_resp.status_code == 409
        assert retry_resp.json()["code"] == "JOB_NOT_PENDING"

        # Rank 0 claims; Rank 1 remains assigned (unstarted).
        assert (await client.post(f"/api/v1/workers/{w0_id}/jobs/claim", headers=p0_h)).json()["job"]["status"] == "running"

        # Freshly heartbeated worker passed as a stale candidate MUST be skipped post-lock.
        reconciled: list[UUID] = []
        async with db_session_factory() as db:
            async def _fake_reconcile(_w, j):
                reconciled.append(j.job_id)
                return []

            _prefixes, touched = await _reclaim_stale_worker_jobs(
                db,
                [(UUID(w0_id), UUID(job_id))],
                offline_cutoff=datetime.now(UTC) - timedelta(seconds=60),
                should_reconcile=lambda _j: True,
                reconcile_fn=_fake_reconcile,
                record_job=lambda _jid: None,
            )
            await db.rollback()
        assert touched == 0
        assert reconciled == []

        # Kill switch on Rank 0 marks Rank 0 cancelling while Rank 1 (unstarted) finishes as stopped immediately.
        ks = await client.patch(f"/api/v1/workers/{w0_id}/sharing", json={"sharing_enabled": False}, headers=p0_h)
        assert ks.status_code == 200
        detail = (await client.get(f"/api/v1/jobs/{job_id}", headers=sender_h)).json()
        assert detail["status"] == "stopped"
        by_rank = {w["worker_rank"]: w for w in detail["workers"]}
        assert by_rank[0]["status"] == "cancelling"
        assert by_rank[1]["status"] == "stopped"
        assert by_rank[1]["finished_at"] is not None
    finally:
        from app.services.storage_service import StorageService

        StorageService.from_settings().delete_prefix(f"jobs/{job_id}/")


@pytest.mark.asyncio
async def test_timeout_seconds_validation_and_heartbeat_orphan_claim_grace(
    client: httpx.AsyncClient,
    db_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    import json
    from sqlalchemy import select
    from app.models.job_worker import JobWorker
    from app.services.storage_service import StorageService

    sender = await register_user(client, "Sender Timeout", "sender-to@aether.dev")
    provider = await register_user(client, "Provider Timeout", "prov-to@aether.dev")
    sender_h = auth_headers(sender["token"])
    prov_h = auth_headers(provider["token"])
    wid = await _register_worker(client, prov_h, worker_name="prov-to-gpu")
    await _become_friends(client, sender_h, provider["aether_id"], prov_h)

    zip_bytes, zip_sha = _build_zip_bytes({"train.py": "print('ok')\n"})
    base_payload = {
        "job_name": "timeout-check",
        "target_worker_id": wid,
        "training_mode": "single",
        "entry_file": "train.py",
        "archive_filename": "to.zip",
        "archive_sha256": zip_sha,
        "archive_size_bytes": len(zip_bytes),
    }

    for bad_timeout in ("60", True, 0, -1):
        resp = await client.post(
            "/api/v1/jobs",
            json={**base_payload, "configuration": {"timeout_seconds": bad_timeout}},
            headers=sender_h,
        )
        assert resp.status_code == 422, f"Expected 422 for {bad_timeout!r}, got {resp.status_code}: {resp.text}"

    for raw_token in ("NaN", "Infinity"):
        raw_body = json.dumps(base_payload)[:-1] + f', "configuration": {{"timeout_seconds": {raw_token}}}}}'
        resp = await client.post(
            "/api/v1/jobs",
            content=raw_body,
            headers={**sender_h, "Content-Type": "application/json"},
        )
        assert resp.status_code == 422, f"Expected 422 for {raw_token}, got {resp.status_code}: {resp.text}"

    created = (
        await client.post(
            "/api/v1/jobs",
            json={**base_payload, "configuration": {"timeout_seconds": 30}},
            headers=sender_h,
        )
    ).json()
    job_id = created["job"]["job_id"]
    try:
        assert httpx.put(created["upload_url"], content=zip_bytes, timeout=10.0).status_code in {200, 204}
        assert (await client.post(f"/api/v1/jobs/{job_id}/upload-complete", headers=sender_h)).status_code == 200
        assert (await client.post(f"/api/v1/jobs/{job_id}/respond", json={"decision": "approved"}, headers=prov_h)).status_code == 200
        assert (await client.post(f"/api/v1/workers/{wid}/jobs/claim", headers=prov_h)).json()["job"]["status"] == "running"

        # Inside 30s grace window: heartbeat reporting active_job_id=None MUST NOT reconcile freshly claimed job.
        hb_fresh = await client.post(
            f"/api/v1/workers/{wid}/heartbeat",
            json={"gpu_devices": [], "status": "online", "active_job_id": None},
            headers=prov_h,
        )
        assert hb_fresh.status_code == 200
        assert (await client.get(f"/api/v1/jobs/{job_id}", headers=sender_h)).json()["status"] == "running"

        # Past 30s grace window: heartbeat reporting active_job_id=None reconciles orphaned running claim.
        async with db_session_factory() as db:
            jw = await db.scalar(
                select(JobWorker).where(
                    JobWorker.job_id == UUID(job_id),
                    JobWorker.worker_id == UUID(wid),
                )
            )
            assert jw is not None
            jw.started_at = datetime.now(UTC) - timedelta(seconds=60)
            await db.commit()

        hb_stale = await client.post(
            f"/api/v1/workers/{wid}/heartbeat",
            json={"gpu_devices": [], "status": "online", "active_job_id": None},
            headers=prov_h,
        )
        assert hb_stale.status_code == 200
        assert (await client.get(f"/api/v1/jobs/{job_id}", headers=sender_h)).json()["status"] == "failed"
    finally:
        StorageService.from_settings().delete_prefix(f"jobs/{job_id}/")


@pytest.mark.asyncio
async def test_distributed_job_allows_self_worker_with_peer_and_auto_approves_self(
    client: AsyncClient,
) -> None:
    alice = await register_user(client, "Alice DDP", "alice-ddp-self@aether.dev")
    bob = await register_user(client, "Bob Peer", "bob-ddp-self@aether.dev")
    alice_h = auth_headers(alice["token"])
    bob_h = auth_headers(bob["token"])

    alice_w1 = await _register_worker(client, alice_h, worker_name="alice-gpu-1", sharing_enabled=True)
    alice_w2 = await _register_worker(client, alice_h, worker_name="alice-gpu-2", sharing_enabled=True)
    bob_w1 = await _register_worker(client, bob_h, worker_name="bob-gpu-1", sharing_enabled=True)
    await _become_friends(client, alice_h, bob["aether_id"], bob_h)

    zip_bytes, zip_sha256 = _build_zip_bytes({"train.py": "print('ddp')\n"})

    # All-self distributed job is still rejected.
    self_only = await client.post(
        "/api/v1/jobs",
        json={
            "job_name": "self-only-ddp",
            "training_mode": "distributed",
            "target_worker_ids": [alice_w1, alice_w2],
            "entry_file": "train.py",
            "archive_filename": "bundle.zip",
            "archive_sha256": zip_sha256,
            "archive_size_bytes": len(zip_bytes),
        },
        headers=alice_h,
    )
    assert self_only.status_code == 403
    assert self_only.json()["code"] == "SELF_TARGET_FORBIDDEN"

    # Self + friend distributed job succeeds and auto-approves Alice's own rank.
    created = await client.post(
        "/api/v1/jobs",
        json={
            "job_name": "hybrid-ddp",
            "training_mode": "distributed",
            "target_worker_ids": [alice_w1, bob_w1],
            "entry_file": "train.py",
            "archive_filename": "bundle.zip",
            "archive_sha256": zip_sha256,
            "archive_size_bytes": len(zip_bytes),
        },
        headers=alice_h,
    )
    assert created.status_code == 201, created.text
    created_data = created.json()
    job_id = created_data["job"]["job_id"]
    try:
        assert created_data["job"]["status"] == "pending_approval"
        approvals = {a["worker_id"]: a for a in created_data["job"]["approvals"]}
        assert approvals[alice_w1]["decision"] == "approved"
        assert approvals[alice_w1]["decided_at"] is not None
        assert approvals[bob_w1]["decision"] == "pending"

        # Upload and verify archive, then Bob approves -> job becomes approved immediately.
        async with httpx.AsyncClient() as s3_client:
            up = await s3_client.put(created_data["upload_url"], content=zip_bytes)
            assert up.status_code == 200
        verified = await client.post(f"/api/v1/jobs/{job_id}/upload-complete", headers=alice_h)
        assert verified.status_code == 200, verified.text

        bob_resp = await client.post(
            f"/api/v1/jobs/{job_id}/respond",
            json={"decision": "approved"},
            headers=bob_h,
        )
        assert bob_resp.status_code == 200, bob_resp.text
        assert bob_resp.json()["status"] == "approved"

        # Both Alice's self-owned rank 0 and Bob's peer rank 1 can claim without friendship failure.
        claim_self = await client.post(f"/api/v1/workers/{alice_w1}/jobs/claim", headers=alice_h)
        assert claim_self.status_code == 200, claim_self.text
        assert claim_self.json()["job"]["job_id"] == job_id
        assert claim_self.json()["worker_rank"] == 0

        claim_peer = await client.post(f"/api/v1/workers/{bob_w1}/jobs/claim", headers=bob_h)
        assert claim_peer.status_code == 200, claim_peer.text
        assert claim_peer.json()["job"]["job_id"] == job_id
        assert claim_peer.json()["worker_rank"] == 1
    finally:
        StorageService.from_settings().delete_prefix(f"jobs/{job_id}/")
