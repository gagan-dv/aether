from __future__ import annotations

from datetime import UTC, datetime, timedelta
import hashlib
import io
import zipfile
from uuid import UUID, uuid4

import httpx
import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.core.database import get_db
from app.main import create_app
from app.models.job import Job
from app.models.worker import Worker
from app.services.job_lifecycle import sweep_stale_jobs_and_workers
from app.services.storage_service import StorageService, StorageServiceError
from tests.conftest import TEST_DATABASE_URL, auth_headers, register_user
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool
from sqlalchemy import text


def _build_zip_bytes(files: dict[str, str]) -> tuple[bytes, str]:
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
) -> str:
    reg = await client.post(
        "/api/v1/workers/register",
        json={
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
        },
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
        assert detail_after["error_message"] == "First cleanup report"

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
