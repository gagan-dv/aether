"""Tests for automatic artifact & archive expiry in job_sweeper."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.models.artifact import Artifact
from app.models.job import Job
from app.models.job_event import JobEvent
from app.models.job_worker import JobWorker
from app.models.worker import Worker
from app.services.job_lifecycle import sweep_stale_jobs_and_workers
from app.services.job_lifecycle._quorum import (
    SiblingCancelSpec,
    cancel_sibling_workers,
    reclaim_prefixes_for_finished_job,
)
from app.services.storage_service import StorageServiceError
from tests.conftest import auth_headers, register_user


class _FakeStorage:
    """In-memory StorageService stub tracking delete_prefix/delete_object calls and errors."""

    def __init__(
        self,
        *,
        prefix_errors: dict[str, Exception] | None = None,
        object_errors: dict[str, Exception] | None = None,
    ) -> None:
        self.deleted_prefixes: list[str] = []
        self.deleted_objects: list[str] = []
        self.prefix_errors = prefix_errors or {}
        self.object_errors = object_errors or {}

    def delete_prefix(self, prefix: str) -> int:
        self.deleted_prefixes.append(prefix)
        err = self.prefix_errors.get(prefix)
        if err is not None:
            raise err
        return 2

    def delete_object(self, key: str) -> None:
        self.deleted_objects.append(key)
        err = self.object_errors.get(key)
        if err is not None:
            raise err

    def generate_presigned_get_url(self, key: str, *, expires_in: int = 900) -> str:
        return f"https://s3.local/{key}?expires={expires_in}"


def test_artifact_retention_days_config_default_and_env(monkeypatch: pytest.MonkeyPatch) -> None:
    assert Settings().artifact_retention_days == 14
    monkeypatch.setenv("ARTIFACT_RETENTION_DAYS", "7")
    assert Settings().artifact_retention_days == 7


@pytest.mark.asyncio
async def test_sweeper_expires_old_terminal_job_objects_and_preserves_db_history(
    client: httpx.AsyncClient,
    db_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    sender = await register_user(client, "Expiry Sender", "expiry-sender@aether.dev")
    sender_uid = UUID(sender["user_id"])
    sender_h = auth_headers(sender["token"])

    now = datetime.now(UTC)
    old_ts = now - timedelta(days=20)
    recent_ts = now - timedelta(days=3)

    async with db_session_factory() as db:
        old_completed = Job(
            sender_user_id=sender_uid,
            job_name="old-completed",
            entry_file="train.py",
            training_mode="single",
            world_size=1,
            status="completed",
            created_at=old_ts,
            completed_at=old_ts,
            runtime_metadata={"upload_verified": True},
        )
        old_failed_missing_s3 = Job(
            sender_user_id=sender_uid,
            job_name="old-failed-missing",
            entry_file="train.py",
            training_mode="single",
            world_size=1,
            status="failed",
            created_at=old_ts,
            completed_at=old_ts,
            runtime_metadata={"upload_verified": True},
        )
        old_rejected_transient_err = Job(
            sender_user_id=sender_uid,
            job_name="old-rejected-retry",
            entry_file="train.py",
            training_mode="single",
            world_size=1,
            status="rejected",
            created_at=old_ts,
            completed_at=None,
            runtime_metadata={"upload_verified": True},
        )
        recent_completed = Job(
            sender_user_id=sender_uid,
            job_name="recent-completed",
            entry_file="train.py",
            training_mode="single",
            world_size=1,
            status="completed",
            created_at=recent_ts,
            completed_at=recent_ts,
            runtime_metadata={"upload_verified": True},
        )
        old_running = Job(
            sender_user_id=sender_uid,
            job_name="old-running",
            entry_file="train.py",
            training_mode="single",
            world_size=1,
            status="running",
            created_at=old_ts,
            completed_at=None,
            runtime_metadata={"upload_verified": True},
        )
        db.add_all(
            [
                old_completed,
                old_failed_missing_s3,
                old_rejected_transient_err,
                recent_completed,
                old_running,
            ]
        )
        await db.flush()

        db.add_all(
            [
                Artifact(
                    job_id=old_completed.job_id,
                    artifact_name="bundle.zip",
                    artifact_type="input_archive",
                    storage_key=f"jobs/{old_completed.job_id}/input/bundle.zip",
                    file_hash="a" * 64,
                    size_bytes=123,
                ),
                Artifact(
                    job_id=old_completed.job_id,
                    artifact_name="model.pt",
                    artifact_type="output_artifact",
                    storage_key=f"jobs/{old_completed.job_id}/output/model.pt",
                    file_hash="b" * 64,
                    size_bytes=456,
                ),
                Artifact(
                    job_id=old_completed.job_id,
                    artifact_name="legacy.pt",
                    artifact_type="output_artifact",
                    storage_key="legacy/custom/model.pt",
                    file_hash="c" * 64,
                    size_bytes=789,
                ),
                JobEvent(
                    job_id=old_completed.job_id,
                    seq=1,
                    event_type="job_completed",
                    message="Finished training",
                ),
                Artifact(
                    job_id=recent_completed.job_id,
                    artifact_name="recent.pt",
                    artifact_type="output_artifact",
                    storage_key=f"jobs/{recent_completed.job_id}/output/recent.pt",
                    file_hash="d" * 64,
                    size_bytes=100,
                ),
            ]
        )
        await db.commit()

        old_completed_id = old_completed.job_id
        old_failed_id = old_failed_missing_s3.job_id
        old_rejected_id = old_rejected_transient_err.job_id
        recent_completed_id = recent_completed.job_id
        old_running_id = old_running.job_id

    fake_storage = _FakeStorage(
        prefix_errors={
            f"jobs/{old_failed_id}/": StorageServiceError(
                status_code=404,
                message="Not found",
                code="ARTIFACT_NOT_FOUND",
            ),
            f"jobs/{old_rejected_id}/": StorageServiceError(
                status_code=502,
                message="RustFS temporary timeout",
                code="STORAGE_DELETE_FAILED",
            ),
        }
    )

    async with db_session_factory() as db:
        swept = await sweep_stale_jobs_and_workers(
            db,
            fake_storage,  # type: ignore[arg-type]
            heartbeat_timeout_seconds=30,
            artifact_retention_days=14,
            now=now,
        )

    assert swept == 2
    assert f"jobs/{old_completed_id}/" in fake_storage.deleted_prefixes
    assert "legacy/custom/model.pt" in fake_storage.deleted_objects
    assert f"jobs/{old_failed_id}/" in fake_storage.deleted_prefixes
    assert f"jobs/{old_rejected_id}/" in fake_storage.deleted_prefixes
    assert f"jobs/{recent_completed_id}/" not in fake_storage.deleted_prefixes
    assert f"jobs/{old_running_id}/" not in fake_storage.deleted_prefixes

    async with db_session_factory() as db:
        completed_row = await db.scalar(select(Job).where(Job.job_id == old_completed_id))
        failed_row = await db.scalar(select(Job).where(Job.job_id == old_failed_id))
        rejected_row = await db.scalar(select(Job).where(Job.job_id == old_rejected_id))
        recent_row = await db.scalar(select(Job).where(Job.job_id == recent_completed_id))
        running_row = await db.scalar(select(Job).where(Job.job_id == old_running_id))
        artifacts_left = list(
            (await db.scalars(select(Artifact).where(Artifact.job_id == old_completed_id))).all()
        )
        events_left = list(
            (await db.scalars(select(JobEvent).where(JobEvent.job_id == old_completed_id))).all()
        )

    assert completed_row is not None and completed_row.runtime_metadata.get("artifacts_expired_at")
    assert not completed_row.runtime_metadata.get("artifacts_purge_pending")
    assert failed_row is not None and failed_row.runtime_metadata.get("artifacts_expired_at")
    assert not failed_row.runtime_metadata.get("artifacts_purge_pending")
    # Two-phase expiry stamps artifacts_expired_at immediately before S3 IO and retains
    # artifacts_purge_pending=True until a retry succeeds.
    assert rejected_row is not None and rejected_row.runtime_metadata.get("artifacts_expired_at")
    assert rejected_row.runtime_metadata.get("artifacts_purge_pending") is True
    assert recent_row is not None and not recent_row.runtime_metadata.get("artifacts_expired_at")
    assert running_row is not None and not running_row.runtime_metadata.get("artifacts_expired_at")
    assert len(artifacts_left) == 3
    assert len(events_left) == 1

    # Expired job keeps artifact metadata via API without returning dead presigned URLs.
    detail_resp = await client.get(f"/api/v1/jobs/{old_completed_id}", headers=sender_h)
    assert detail_resp.status_code == 200
    detail_artifacts = detail_resp.json()["artifacts"]
    assert len(detail_artifacts) == 3
    assert all(item["download_url"] is None for item in detail_artifacts)

    # Re-running sweep skips already-expired jobs and retries only the transiently failed job.
    retry_storage = _FakeStorage()
    async with db_session_factory() as db:
        swept_retry = await sweep_stale_jobs_and_workers(
            db,
            retry_storage,  # type: ignore[arg-type]
            heartbeat_timeout_seconds=30,
            artifact_retention_days=14,
            now=now + timedelta(minutes=1),
        )
    assert swept_retry == 1
    assert retry_storage.deleted_prefixes == [f"jobs/{old_rejected_id}/"]
    async with db_session_factory() as db:
        rejected_after = await db.scalar(select(Job).where(Job.job_id == old_rejected_id))
    assert rejected_after is not None and rejected_after.runtime_metadata.get("artifacts_expired_at")
    assert not rejected_after.runtime_metadata.get("artifacts_purge_pending")


@pytest.mark.asyncio
async def test_failed_ddp_job_defers_s3_cleanup_until_all_siblings_finish(
    client: httpx.AsyncClient,
    db_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    owner = await register_user(client, "DDP Owner", "ddp-cleanup-owner@aether.dev")
    owner_uid = UUID(owner["user_id"])
    now = datetime.now(UTC)

    async with db_session_factory() as db:
        w0 = Worker(
            owner_user_id=owner_uid,
            worker_name="cleanup-w0",
            hostname="host-0",
            status="online",
            sharing_enabled=True,
            last_seen=now,
        )
        w1 = Worker(
            owner_user_id=owner_uid,
            worker_name="cleanup-w1",
            hostname="host-1",
            status="online",
            sharing_enabled=True,
            last_seen=now,
        )
        db.add_all([w0, w1])
        await db.flush()

        job = Job(
            sender_user_id=owner_uid,
            job_name="ddp-deferred-clean",
            entry_file="train.py",
            training_mode="distributed",
            world_size=2,
            status="running",
            created_at=now,
            runtime_metadata={"upload_verified": True},
        )
        db.add(job)
        await db.flush()

        jw0 = JobWorker(job_id=job.job_id, worker_id=w0.worker_id, worker_rank=0, status="running", started_at=now)
        jw1 = JobWorker(job_id=job.job_id, worker_id=w1.worker_id, worker_rank=1, status="running", started_at=now)
        db.add_all([jw0, jw1])
        await db.flush()

        prefixes_while_sibling_active = await cancel_sibling_workers(
            db,
            job,
            SiblingCancelSpec(
                terminal_status="failed",
                reason="Rank 1 crashed",
                event_type="job_failed",
                trigger_worker_id=w1.worker_id,
                mark_trigger_status="failed",
            ),
            now=now,
        )
        assert prefixes_while_sibling_active == []
        assert jw0.status == "cancelling"
        assert jw1.status == "failed"

        db.add(
            Artifact(
                job_id=job.job_id,
                worker_id=w0.worker_id,
                artifact_name="checkpoints/checkpoint_latest.pt",
                artifact_type="checkpoint",
                storage_key=f"jobs/{job.job_id}/output/checkpoints/checkpoint_latest.pt",
                file_hash="e" * 64,
                size_bytes=512,
            )
        )
        await db.flush()

        prefixes_with_ckpt = await reclaim_prefixes_for_finished_job(
            db,
            job,
            all_finished=True,
            terminal_job_status="failed",
        )
        assert prefixes_with_ckpt == [f"jobs/{job.job_id}/input/"]
        await db.rollback()
