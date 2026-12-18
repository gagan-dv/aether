"""Tests for graceful lifespan shutdown, composite indexes, and checkpoint recovery."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
import hashlib
import io
from uuid import UUID
import zipfile

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.main import _app_lifespan, create_app
from app.services.storage_service import StorageService, StorageServiceError
from tests.conftest import auth_headers, register_user


class _FakeWebSocket:
    def __init__(self) -> None:
        self.closed_code: int | None = None
        self.closed_reason: str | None = None

    async def close(self, code: int = 1000, reason: str | None = None) -> None:
        self.closed_code = code
        self.closed_reason = reason


@pytest.mark.asyncio
async def test_lifespan_shutdown_cancels_sweeper_and_closes_active_websockets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = create_app()

    # Keep lifespan isolated from network/UDP listeners and live DB in unit test.
    from contextlib import asynccontextmanager
    from app.core.config import get_settings
    import app.main as main_mod

    class _DummyStorage:
        def ensure_bucket_exists(self) -> str:
            return "aether-artifacts"

    @asynccontextmanager
    async def _dummy_session():
        yield object()

    async def _noop_sweep(*_args, **_kwargs) -> int:
        return 0

    monkeypatch.setattr(get_settings(), "lan_discovery_enabled", False)
    monkeypatch.setattr(main_mod, "get_storage_service", lambda: _DummyStorage())
    monkeypatch.setattr(main_mod, "get_session_factory", lambda: _dummy_session)
    monkeypatch.setattr(main_mod, "sweep_stale_jobs_and_workers", _noop_sweep)
    monkeypatch.setattr(main_mod, "expire_stale_friend_requests", _noop_sweep)

    fake_ws = _FakeWebSocket()
    async with _app_lifespan(app):
        sweeper_task = app.state.sweeper_task
        assert sweeper_task is not None
        assert not sweeper_task.done()
        app.state.active_websockets.add(fake_ws)
        await asyncio.sleep(0.05)

    assert app.state.shutdown_event.is_set()
    assert sweeper_task.cancelled() or sweeper_task.done()
    assert fake_ws.closed_code == 1001
    assert fake_ws.closed_reason == "Server shutting down"
    assert len(app.state.active_websockets) == 0


@pytest.mark.asyncio
async def test_job_events_created_at_composite_index_exists(
    db_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with db_session_factory() as db:
        rows = (
            await db.execute(
                text(
                    "SELECT indexname FROM pg_indexes "
                    "WHERE tablename IN ('job_events', 'jobs', 'job_workers')"
                )
            )
        ).scalars().all()
    index_names = set(rows)
    assert "ix_job_events_job_id_created_at" in index_names
    assert "ix_jobs_status_created_at" in index_names
    assert "ix_job_workers_worker_status" in index_names


def _zip_bytes(code: str) -> tuple[bytes, str]:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("train.py", code)
    data = buf.getvalue()
    return data, hashlib.sha256(data).hexdigest()


@pytest.mark.asyncio
async def test_failed_job_preserves_checkpoint_and_retry_job_receives_resume_url(
    client: httpx.AsyncClient,
) -> None:
    alice = await register_user(client, "Ckpt Provider", "ckpt-a@aether.dev")
    bob = await register_user(client, "Ckpt Requester", "ckpt-b@aether.dev")
    eve = await register_user(client, "Ckpt Stranger", "ckpt-e@aether.dev")
    alice_h, bob_h, eve_h = auth_headers(alice["token"]), auth_headers(bob["token"]), auth_headers(eve["token"])

    w_res = await client.post(
        "/api/v1/workers/register",
        json={
            "worker_name": "ckpt-gpu",
            "hostname": "ckpt-host",
            "gpu_devices": [
                {
                    "gpu_name": "RTX 3050",
                    "total_vram_mb": 4096,
                    "available_vram_mb": 3800,
                    "utilization_percent": 5,
                    "status": "available",
                }
            ],
        },
        headers=alice_h,
    )
    assert w_res.status_code == 200, w_res.text
    worker_id = w_res.json()["worker_id"]
    await client.patch(f"/api/v1/workers/{worker_id}/sharing", json={"sharing_enabled": True}, headers=alice_h)

    freq = await client.post("/api/v1/friends/requests", json={"aether_id": alice["aether_id"]}, headers=bob_h)
    await client.post(f"/api/v1/friends/requests/{freq.json()['friendship_id']}/respond", json={"decision": "accepted"}, headers=alice_h)

    archive_bytes, archive_sha = _zip_bytes("print('train')\n")
    ckpt_bytes = b"fake-pytorch-checkpoint-epoch-3"
    ckpt_sha = hashlib.sha256(ckpt_bytes).hexdigest()

    storage = StorageService.from_settings()
    cleanup_prefixes: list[str] = []

    try:
        # 1. Submit, upload, approve, and claim initial job.
        j1_resp = await client.post(
            "/api/v1/jobs",
            json={
                "job_name": "ckpt-run-1",
                "target_worker_id": worker_id,
                "entry_file": "train.py",
                "archive_filename": "bundle.zip",
                "archive_sha256": archive_sha,
                "archive_size_bytes": len(archive_bytes),
            },
            headers=bob_h,
        )
        assert j1_resp.status_code == 201, j1_resp.text
        j1 = j1_resp.json()["job"]
        j1_id = j1["job_id"]
        cleanup_prefixes.append(f"jobs/{j1_id}/")
        assert httpx.put(j1_resp.json()["upload_url"], content=archive_bytes, timeout=10.0).status_code in {200, 204}
        assert (await client.post(f"/api/v1/jobs/{j1_id}/upload-complete", headers=bob_h)).status_code == 200
        assert (await client.post(f"/api/v1/jobs/{j1_id}/respond", json={"decision": "approved"}, headers=alice_h)).status_code == 200
        claim1 = await client.post(f"/api/v1/workers/{worker_id}/jobs/claim", headers=alice_h)
        assert claim1.status_code == 200 and claim1.json()["job"]["job_id"] == j1_id

        # 2. Worker uploads checkpoint_latest.pt before reporting failure.
        presign = await client.post(
            f"/api/v1/jobs/{j1_id}/artifacts/presign",
            json={"worker_id": worker_id, "artifact_name": "checkpoints/checkpoint_latest.pt"},
            headers=alice_h,
        )
        assert presign.status_code == 200, presign.text
        ckpt_key = presign.json()["storage_key"]
        assert httpx.put(presign.json()["upload_url"], content=ckpt_bytes, timeout=10.0).status_code in {200, 204}

        complete_failed = await client.post(
            f"/api/v1/jobs/{j1_id}/complete",
            json={
                "worker_id": worker_id,
                "status": "failed",
                "phase_timings": {"t_download": 0.2, "t_setup": 0.5, "t_train": 10.0, "t_upload": 0.3},
                "error_message": "Simulated crash at epoch 4",
                "artifacts": [
                    {
                        "artifact_name": "checkpoints/checkpoint_latest.pt",
                        "artifact_type": "checkpoint",
                        "storage_key": ckpt_key,
                        "file_hash": ckpt_sha,
                        "size_bytes": len(ckpt_bytes),
                    }
                ],
            },
            headers=alice_h,
        )
        assert complete_failed.status_code == 200, complete_failed.text
        failed_body = complete_failed.json()
        assert failed_body["status"] == "failed"
        saved_ckpts = [a for a in failed_body["artifacts"] if a["artifact_type"] == "checkpoint"]
        assert len(saved_ckpts) == 1
        assert saved_ckpts[0]["download_url"] is not None

        # Checkpoint survives in RustFS while input archive was cleaned up.
        assert storage.get_object_metadata(ckpt_key).size_bytes == len(ckpt_bytes)
        with pytest.raises(StorageServiceError) as missing_in:
            storage.get_object_metadata(j1_resp.json()["storage_key"])
        assert missing_in.value.status_code == 404

        # Non-participant cannot resume from someone else's checkpoint.
        bad_resume = await client.post(
            "/api/v1/jobs",
            json={
                "job_name": "unauth-resume",
                "target_worker_id": worker_id,
                "entry_file": "train.py",
                "archive_filename": "bundle.zip",
                "archive_sha256": archive_sha,
                "archive_size_bytes": len(archive_bytes),
                "resume_from_artifact_id": saved_ckpts[0]["artifact_id"],
            },
            headers=eve_h,
        )
        assert bad_resume.status_code == 403

        # 3. Retry job referencing resume_from_job_id receives presigned resume URL on claim.
        j2_resp = await client.post(
            "/api/v1/jobs",
            json={
                "job_name": "ckpt-run-2-resume",
                "target_worker_id": worker_id,
                "entry_file": "train.py",
                "archive_filename": "bundle.zip",
                "archive_sha256": archive_sha,
                "archive_size_bytes": len(archive_bytes),
                "resume_from_job_id": j1_id,
            },
            headers=bob_h,
        )
        assert j2_resp.status_code == 201, j2_resp.text
        j2_id = j2_resp.json()["job"]["job_id"]
        cleanup_prefixes.append(f"jobs/{j2_id}/")
        assert httpx.put(j2_resp.json()["upload_url"], content=archive_bytes, timeout=10.0).status_code in {200, 204}
        assert (await client.post(f"/api/v1/jobs/{j2_id}/upload-complete", headers=bob_h)).status_code == 200
        assert (await client.post(f"/api/v1/jobs/{j2_id}/respond", json={"decision": "approved"}, headers=alice_h)).status_code == 200

        claim2 = await client.post(f"/api/v1/workers/{worker_id}/jobs/claim", headers=alice_h)
        assert claim2.status_code == 200, claim2.text
        c2 = claim2.json()
        assert c2["job"]["job_id"] == j2_id
        assert c2["resume_download_url"] is not None
        assert c2["resume_sha256"] == ckpt_sha
        assert c2["resume_filename"] == "checkpoint_latest.pt"
        dl = httpx.get(c2["resume_download_url"], timeout=10.0)
        assert dl.status_code == 200 and dl.content == ckpt_bytes
    finally:
        for prefix in cleanup_prefixes:
            storage.delete_prefix(prefix)
