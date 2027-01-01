"""Backend integration tests for direct P2P mesh job transfer metadata (no S3)."""

from __future__ import annotations

import hashlib

import httpx
import pytest

from tests.conftest import auth_headers, register_user
from tests.test_jobs import _become_friends, _register_worker


@pytest.mark.asyncio
async def test_p2p_job_rejects_unspecified_or_public_transfer_url(
    client: httpx.AsyncClient,
) -> None:
    alice = await register_user(client, "Alice P2P", "p2p-bad-a@aether.dev")
    bob = await register_user(client, "Bob P2P", "p2p-bad-b@aether.dev")
    alice_h = auth_headers(alice["token"])
    bob_h = auth_headers(bob["token"])

    w_id = await _register_worker(client, alice_h, worker_name="p2p-bad-gpu", sharing_enabled=True)
    await _become_friends(client, bob_h, alice["aether_id"], alice_h)

    for bad_url in ("http://0.0.0.0:9000", "http://8.8.8.8:9000", "http://192.168.1.2:9000"):
        res = await client.post(
            "/api/v1/jobs",
            json={
                "job_name": "bad-p2p",
                "target_worker_id": w_id,
                "training_mode": "single",
                "entry_file": "train.py",
                "archive_filename": "job.zip",
                "archive_sha256": "a" * 64,
                "archive_size_bytes": 128,
                "transfer_base_url": bad_url,
            },
            headers=bob_h,
        )
        assert res.status_code == 422, f"expected 422 for {bad_url}, got {res.status_code}: {res.text}"


@pytest.mark.asyncio
async def test_p2p_job_lifecycle_without_s3_presigning(
    client: httpx.AsyncClient,
) -> None:
    alice = await register_user(client, "Alice Provider", "p2p-a@aether.dev")
    bob = await register_user(client, "Bob Requester", "p2p-b@aether.dev")
    alice_h = auth_headers(alice["token"])
    bob_h = auth_headers(bob["token"])

    w_id = await _register_worker(client, alice_h, worker_name="p2p-gpu", sharing_enabled=True)
    await _become_friends(client, bob_h, alice["aether_id"], alice_h)

    bundle_sha = hashlib.sha256(b"fake-zip").hexdigest()
    created_resp = await client.post(
        "/api/v1/jobs",
        json={
            "job_name": "p2p-smoke",
            "target_worker_id": w_id,
            "training_mode": "single",
            "entry_file": "train.py",
            "archive_filename": "p2p.zip",
            "archive_sha256": bundle_sha,
            "archive_size_bytes": 8,
            "transfer_base_url": "http://100.64.0.25:9410",
        },
        headers=bob_h,
    )
    assert created_resp.status_code == 201, created_resp.text
    created = created_resp.json()
    job_id = created["job"]["job_id"]
    transfer_token = created["transfer_token"]

    assert created["upload_url"] is None
    assert created["storage_key"] == f"p2p://{job_id}/input/p2p.zip"
    assert created["transfer_base_url"] == "http://100.64.0.25:9410"
    assert transfer_token and len(transfer_token) >= 32
    assert created["job"]["upload_verified"] is True
    assert "transfer_token" not in created["job"]["runtime_metadata"]

    # Public detail endpoint must never expose transfer_token
    detail_resp = await client.get(f"/api/v1/jobs/{job_id}", headers=bob_h)
    assert detail_resp.status_code == 200
    assert detail_resp.json()["transfer_base_url"] == "http://100.64.0.25:9410"
    assert "transfer_token" not in detail_resp.json()["runtime_metadata"]

    # Provider approves job
    approve_resp = await client.post(
        f"/api/v1/jobs/{job_id}/respond",
        json={"decision": "approved"},
        headers=alice_h,
    )
    assert approve_resp.status_code == 200, approve_resp.text

    # Worker claims job and receives direct P2P bundle URL + token
    claim_resp = await client.post(f"/api/v1/workers/{w_id}/jobs/claim", headers=alice_h)
    assert claim_resp.status_code == 200, claim_resp.text
    claimed = claim_resp.json()
    assert claimed["transfer_base_url"] == "http://100.64.0.25:9410"
    assert claimed["transfer_token"] == transfer_token
    assert claimed["input_download_url"] == f"http://100.64.0.25:9410/transfer/{job_id}/bundle"
    assert claimed["input_sha256"] == bundle_sha

    # Worker completes job reporting logical p2p artifact metadata without S3
    out_sha = hashlib.sha256(b"weights").hexdigest()
    complete_resp = await client.post(
        f"/api/v1/jobs/{job_id}/complete",
        json={
            "worker_id": w_id,
            "status": "completed",
            "phase_timings": {"t_download": 0.1, "t_setup": 0.2, "t_train": 1.0, "t_upload": 0.1},
            "artifacts": [
                {
                    "artifact_name": "model.pt",
                    "artifact_type": "output_artifact",
                    "file_hash": out_sha,
                    "size_bytes": 7,
                }
            ],
        },
        headers=alice_h,
    )
    assert complete_resp.status_code == 200, complete_resp.text
    done = complete_resp.json()
    assert done["status"] == "completed"
    out_arts = [a for a in done["artifacts"] if a["artifact_type"] == "output_artifact"]
    assert len(out_arts) == 1
    assert out_arts[0]["artifact_name"] == "model.pt"
    assert out_arts[0]["file_hash"] == out_sha
    assert out_arts[0]["storage_key"] == f"p2p://{job_id}/output/model.pt"
    assert out_arts[0]["download_url"] is None
