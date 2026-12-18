"""Background staleness sweeper reclaiming orphaned jobs, expired approvals, and silent workers."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
import logging
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.artifact import Artifact
from app.models.job import Job
from app.models.job_worker import JobWorker
from app.models.worker import Worker
from app.services.job_state_machine import (
    cancel_sibling_workers,
    lock_job_children,
    reclaim_job_prefixes,
    reconcile_job_for_lost_worker,
    terminate_unclaimed_job,
)
from app.services.job_validation import (
    PRE_APPROVAL_JOB_STATUSES,
    TERMINAL_JOB_STATUSES,
    mutate_runtime_metadata,
    read_runtime_metadata,
)
from app.services.storage_service import StorageService, StorageServiceError

logger = logging.getLogger("aether.job_sweeper")

_MISSING_OBJECT_CODES: frozenset[str] = frozenset({"ARTIFACT_NOT_FOUND", "NoSuchKey", "NotFound"})


def _is_missing_object_error(exc: StorageServiceError) -> bool:
    return exc.status_code == 404 or exc.code in _MISSING_OBJECT_CODES


async def _delete_expired_job_objects(
    storage: StorageService,
    job_id: UUID,
    storage_keys: list[str],
) -> bool:
    """Delete RustFS input archive and output artifacts for an expired terminal job.

    Missing/already-deleted objects are treated as success. Transient storage errors
    are logged and return False so the job is retried on a subsequent sweep.
    """
    prefix = f"jobs/{job_id}/"
    try:
        await asyncio.to_thread(storage.delete_prefix, prefix)
    except StorageServiceError as exc:
        if not _is_missing_object_error(exc):
            logger.warning("Artifact expiry failed deleting prefix '%s': %s", prefix, exc)
            return False
    except OSError as exc:
        logger.warning("Artifact expiry I/O failure deleting prefix '%s': %s", prefix, exc)
        return False

    for key in dict.fromkeys(storage_keys):
        cleaned = key.strip().lstrip("/")
        if not cleaned or cleaned.startswith(prefix):
            continue
        try:
            await asyncio.to_thread(storage.delete_object, cleaned)
        except StorageServiceError as exc:
            if not _is_missing_object_error(exc):
                logger.warning("Artifact expiry failed deleting object '%s': %s", cleaned, exc)
                return False
        except OSError as exc:
            logger.warning("Artifact expiry I/O failure deleting object '%s': %s", cleaned, exc)
            return False
    return True


async def _expire_terminal_job_artifacts(
    db: AsyncSession,
    storage: StorageService,
    *,
    artifact_retention_days: int,
    ref_now: datetime,
    already_handled: set[UUID],
) -> int:
    """Delete RustFS objects for terminal jobs older than artifact_retention_days while keeping DB rows."""
    if artifact_retention_days <= 0:
        return 0
    retention_cutoff = ref_now - timedelta(days=artifact_retention_days)
    locked_jobs = list(
        (
            await db.scalars(
                select(Job)
                .where(
                    Job.status.in_(TERMINAL_JOB_STATUSES),
                    func.coalesce(Job.completed_at, Job.created_at) < retention_cutoff,
                    func.coalesce(Job.runtime_metadata["artifacts_expired_at"].as_string(), "") == "",
                )
                .order_by(Job.created_at.asc())
                .limit(10)
                .with_for_update(skip_locked=True)
            )
        ).all()
    )
    candidates = [
        job
        for job in locked_jobs
        if job.job_id not in already_handled
        and not read_runtime_metadata(job).get("artifacts_expired_at")
    ]
    if not candidates:
        await db.rollback()
        return 0

    candidate_ids = [job.job_id for job in candidates]
    artifact_rows = (
        await db.execute(
            select(Artifact.job_id, Artifact.storage_key).where(Artifact.job_id.in_(candidate_ids))
        )
    ).all()
    keys_by_job: dict[UUID, list[str]] = {}
    for jid, storage_key in artifact_rows:
        keys_by_job.setdefault(jid, []).append(storage_key)

    stamped = 0
    iso_now = ref_now.isoformat()
    for job in candidates:
        ok = await _delete_expired_job_objects(storage, job.job_id, keys_by_job.get(job.job_id, []))
        if not ok:
            continue
        mutate_runtime_metadata(job, lambda meta, ts=iso_now: meta.__setitem__("artifacts_expired_at", ts))
        already_handled.add(job.job_id)
        stamped += 1

    if stamped > 0:
        await db.commit()
    else:
        await db.rollback()
    return stamped


async def sweep_stale_jobs_and_workers(
    db: AsyncSession,
    storage: StorageService | None,
    *,
    heartbeat_timeout_seconds: int,
    worker_lost_grace_seconds: int = 15,
    approved_offline_grace_seconds: int = 120,
    abandoned_upload_ttl_seconds: int = 3600,
    job_approval_ttl_minutes: int = 30,
    artifact_retention_days: int = 14,
    now: datetime | None = None,
) -> int:
    """Reclaim orphaned running/approved/unverified/unapproved jobs and clean orphan S3 objects."""
    ref_now = now or datetime.now(UTC)
    stale_cutoff = ref_now - timedelta(seconds=max(1, heartbeat_timeout_seconds + worker_lost_grace_seconds))
    approved_cutoff = ref_now - timedelta(seconds=max(1, heartbeat_timeout_seconds + approved_offline_grace_seconds))
    abandoned_cutoff = ref_now - timedelta(seconds=max(1, abandoned_upload_ttl_seconds))
    approval_cutoff = ref_now - timedelta(minutes=max(1, job_approval_ttl_minutes))

    prefixes_to_clean: list[str] = []
    handled_job_ids: set[UUID] = set()
    updated_jobs = 0

    def _record_job(job_id: UUID) -> None:
        nonlocal updated_jobs
        if job_id not in handled_job_ids:
            handled_job_ids.add(job_id)
            updated_jobs += 1

    # 1. Recover orphaned running jobs and unfinalized stopped/failed workers on silent nodes.
    stale_running_rows = (
        await db.execute(
            select(Worker, Job, JobWorker)
            .join(JobWorker, JobWorker.worker_id == Worker.worker_id)
            .join(Job, Job.job_id == JobWorker.job_id)
            .where(
                Job.status.in_(("running", "stopped", "failed")),
                JobWorker.finished_at.is_(None),
                or_(Worker.status != "online", Worker.last_seen.is_(None), Worker.last_seen < stale_cutoff),
            )
            .order_by(Job.created_at.asc(), JobWorker.worker_rank.asc())
            .with_for_update(of=(Worker, Job, JobWorker), skip_locked=True)
        )
    ).all()
    for worker, job, job_worker in stale_running_rows:
        if worker.status == "online" and (worker.last_seen is None or worker.last_seen < stale_cutoff):
            worker.status = "offline"
        if job_worker.finished_at is not None:
            continue
        prefixes_to_clean.extend(
            await reconcile_job_for_lost_worker(
                db,
                job,
                worker_id=worker.worker_id,
                now=ref_now,
                running_reason="Worker connection lost mid-execution (heartbeat timeout).",
                non_running_failed_reason="Worker connection lost mid-execution (heartbeat timeout).",
                non_running_stopped_reason="Worker disconnected while stopping job.",
            )
        )
        _record_job(job.job_id)

    # 2. Fail approved jobs stranded on workers offline beyond the approved grace window.
    stale_approved_rows = (
        await db.execute(
            select(Worker, Job, JobWorker)
            .join(JobWorker, JobWorker.worker_id == Worker.worker_id)
            .join(Job, Job.job_id == JobWorker.job_id)
            .where(
                Job.status == "approved",
                or_(Worker.status != "online", Worker.last_seen.is_(None), Worker.last_seen < approved_cutoff),
            )
            .order_by(Job.created_at.asc(), JobWorker.worker_rank.asc())
            .with_for_update(of=(Worker, Job, JobWorker), skip_locked=True)
        )
    ).all()
    for worker, job, job_worker in stale_approved_rows:
        if worker.status == "online" and (worker.last_seen is None or worker.last_seen < approved_cutoff):
            worker.status = "offline"
        if job.status != "approved":
            if job_worker.finished_at is None:
                job_worker.status = "failed"
                job_worker.finished_at = ref_now
            continue
        prefixes_to_clean.extend(
            await cancel_sibling_workers(
                db,
                job,
                trigger_worker_id=worker.worker_id,
                terminal_job_status="failed",
                reason="Assigned worker stayed offline before claiming the approved job.",
                now=ref_now,
                event_type="worker_lost",
                mark_trigger_status="failed",
            )
        )
        _record_job(job.job_id)

    # 3. Expire abandoned unverified pending uploads and remove their RustFS objects.
    abandoned_jobs = list(
        (
            await db.scalars(
                select(Job)
                .where(Job.status.in_(PRE_APPROVAL_JOB_STATUSES), Job.created_at < abandoned_cutoff)
                .order_by(Job.created_at.asc())
                .with_for_update(skip_locked=True)
            )
        ).all()
    )
    for job in abandoned_jobs:
        if bool(read_runtime_metadata(job).get("upload_verified", False)):
            continue
        approvals, job_workers = await lock_job_children(db, job.job_id)
        prefixes_to_clean.append(
            terminate_unclaimed_job(
                db,
                job,
                approvals,
                job_workers,
                terminal_status="failed",
                reason="Input archive upload abandoned before verification.",
                event_type="upload_abandoned",
                now=ref_now,
                preserve_approval_decided_at=False,
                event_worker_id=job_workers[0].worker_id if job_workers else None,
            )
        )
        _record_job(job.job_id)

    # 3b. Auto-reject verified pending / pending_approval jobs whose approval TTL expired.
    expired_approval_jobs = list(
        (
            await db.scalars(
                select(Job)
                .where(Job.status.in_(PRE_APPROVAL_JOB_STATUSES), Job.created_at < approval_cutoff)
                .order_by(Job.created_at.asc())
                .with_for_update(skip_locked=True)
            )
        ).all()
    )
    for job in expired_approval_jobs:
        if job.job_id in handled_job_ids or job.status not in PRE_APPROVAL_JOB_STATUSES:
            continue
        if not bool(read_runtime_metadata(job).get("upload_verified", False)):
            continue
        approvals, job_workers = await lock_job_children(db, job.job_id)
        reason = f"Job approval expired after {max(1, job_approval_ttl_minutes)} minute(s) without approval."
        prefixes_to_clean.append(
            terminate_unclaimed_job(
                db,
                job,
                approvals,
                job_workers,
                terminal_status="rejected",
                reason=reason,
                event_type="approval_expired",
                now=ref_now,
                preserve_approval_decided_at=True,
                event_worker_id=job_workers[0].worker_id if job_workers else None,
            )
        )
        _record_job(job.job_id)

    # 4. Flip remaining stale workers offline so persisted DB status reflects liveness.
    stale_workers = list(
        (
            await db.scalars(
                select(Worker)
                .where(
                    Worker.status == "online",
                    or_(Worker.last_seen.is_(None), Worker.last_seen < stale_cutoff),
                )
                .with_for_update(skip_locked=True)
            )
        ).all()
    )
    for worker in stale_workers:
        worker.status = "offline"

    if updated_jobs > 0 or stale_workers:
        await db.commit()
    else:
        await db.rollback()

    await reclaim_job_prefixes(storage, prefixes_to_clean)
    if storage is not None and artifact_retention_days > 0:
        updated_jobs += await _expire_terminal_job_artifacts(
            db,
            storage,
            artifact_retention_days=artifact_retention_days,
            ref_now=ref_now,
            already_handled=handled_job_ids,
        )
    return updated_jobs
