"""Background staleness sweeper reclaiming orphaned jobs, expired approvals, and silent workers."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
import logging
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.artifact import Artifact
from app.models.job import Job
from app.models.job_worker import JobWorker
from app.models.worker import Worker
from app.services.job_lifecycle._locks import lock_job_children, lock_workers_sorted
from app.services.job_lifecycle._metadata import (
    META_KEY_ARTIFACTS_EXPIRED_AT,
    META_KEY_ARTIFACTS_PURGE_PENDING,
    read_metadata,
    write_metadata,
)
from app.services.job_lifecycle._quorum import (
    SiblingCancelSpec,
    UnclaimedTermination,
    cancel_sibling_workers,
    reconcile_job_for_lost_worker,
    terminate_unclaimed_job,
)
from app.services.job_lifecycle._storage_keys import job_prefix, reclaim_job_prefixes
from app.services.job_lifecycle._validation import (
    PRE_APPROVAL_JOB_STATUSES,
    TERMINAL_JOB_STATUSES,
    draining_job_predicate,
)
from app.services.storage_service import StorageService, StorageServiceError

logger = logging.getLogger("aether.job_lifecycle.sweeper")

_MISSING_OBJECT_CODES: frozenset[str] = frozenset({"ARTIFACT_NOT_FOUND", "NoSuchKey", "NotFound"})


def _is_missing_object_error(exc: StorageServiceError) -> bool:
    return exc.status_code == 404 or exc.code in _MISSING_OBJECT_CODES


async def _delete_expired_job_objects(
    storage: StorageService,
    job_id: UUID,
    storage_keys: list[str],
) -> bool:
    """Delete RustFS input archive and output artifacts for an expired terminal job."""
    prefix = job_prefix(job_id)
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
    """Expire terminal job objects in lock-free-IO phases while keeping DB history."""
    if artifact_retention_days <= 0:
        return 0
    retention_cutoff = ref_now - timedelta(days=artifact_retention_days)

    # Phase 1: Claim up to 10 jobs, stamp expiry + artifacts_purge_pending=True, commit immediately.
    locked_jobs = list(
        (
            await db.scalars(
                select(Job)
                .where(
                    Job.status.in_(TERMINAL_JOB_STATUSES),
                    func.coalesce(Job.completed_at, Job.created_at) < retention_cutoff,
                    or_(
                        func.coalesce(Job.runtime_metadata[META_KEY_ARTIFACTS_EXPIRED_AT].as_string(), "") == "",
                        func.coalesce(Job.runtime_metadata[META_KEY_ARTIFACTS_PURGE_PENDING].as_string(), "") == "true",
                    ),
                )
                .order_by(Job.created_at.asc())
                .limit(10)
                .with_for_update(skip_locked=True)
            )
        ).all()
    )
    candidates: list[Job] = []
    for job in locked_jobs:
        if job.job_id in already_handled:
            continue
        meta = read_metadata(job)
        if meta.artifacts_expired_at and not meta.artifacts_purge_pending:
            continue
        candidates.append(job)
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

    iso_now = ref_now.isoformat()
    for job in candidates:
        meta = read_metadata(job)
        meta.artifacts_expired_at = meta.artifacts_expired_at or iso_now
        meta.artifacts_purge_pending = True
        write_metadata(job, meta)
    await db.commit()

    # Phase 2: Delete S3 objects with zero open DB transaction or row locks.
    succeeded_ids: list[UUID] = []
    for job_id in candidate_ids:
        if await _delete_expired_job_objects(storage, job_id, keys_by_job.get(job_id, [])):
            succeeded_ids.append(job_id)

    if not succeeded_ids:
        return 0

    # Phase 3: Clear artifacts_purge_pending only for jobs whose deletes succeeded.
    jobs_to_clear = list(
        (
            await db.scalars(
                select(Job)
                .where(Job.job_id.in_(sorted(succeeded_ids)))
                .order_by(Job.job_id.asc())
                .with_for_update()
            )
        ).all()
    )
    for job in jobs_to_clear:
        meta = read_metadata(job)
        meta.artifacts_purge_pending = False
        write_metadata(job, meta)
        already_handled.add(job.job_id)
    await db.commit()
    return len(jobs_to_clear)


async def _reclaim_stale_worker_jobs(
    db: AsyncSession,
    candidate_pairs: list[tuple[UUID, UUID]],
    *,
    offline_cutoff: datetime,
    reconcile_fn: Callable[[Worker, Job], Awaitable[list[str]]],
    should_reconcile: Callable[[Job], bool],
    record_job: Callable[[UUID], None],
) -> tuple[list[str], int]:
    """Lock stale (Worker, Job) pairs in canonical UUID order, re-verifying staleness post-lock."""
    deduped_pairs = list(dict.fromkeys(candidate_pairs))
    if not deduped_pairs:
        return [], 0

    worker_by_id = await lock_workers_sorted(db, [wid for wid, _jid in deduped_pairs])
    sorted_job_ids = sorted({jid for _wid, jid in deduped_pairs})
    locked_jobs = list(
        (
            await db.scalars(
                select(Job)
                .where(Job.job_id.in_(sorted_job_ids))
                .order_by(Job.job_id.asc())
                .with_for_update(skip_locked=True)
            )
        ).all()
    )
    job_by_id = {job.job_id: job for job in locked_jobs}

    prefixes_to_clean: list[str] = []
    touched = 0
    for worker_id, job_id in deduped_pairs:
        worker = worker_by_id.get(worker_id)
        job = job_by_id.get(job_id)
        if worker is None or job is None:
            continue
        is_stale = worker.last_seen is None or worker.last_seen < offline_cutoff
        # Worker may have heartbeated between the unlocked scan and acquiring the Worker lock.
        if worker.status == "online" and not is_stale:
            continue
        if worker.status == "online" and is_stale:
            worker.status = "offline"
            touched += 1
        if not should_reconcile(job):
            continue
        prefixes_to_clean.extend(await reconcile_fn(worker, job))
        record_job(job.job_id)
        touched += 1
    return prefixes_to_clean, touched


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
    """Reclaim orphaned jobs/workers in separate commit phases to avoid AB-BA lock inversion."""
    ref_now = now or datetime.now(UTC)
    stale_cutoff = ref_now - timedelta(seconds=max(1, heartbeat_timeout_seconds + worker_lost_grace_seconds))
    approved_cutoff = ref_now - timedelta(seconds=max(1, heartbeat_timeout_seconds + approved_offline_grace_seconds))
    abandoned_cutoff = ref_now - timedelta(seconds=max(1, abandoned_upload_ttl_seconds))
    approval_cutoff = ref_now - timedelta(minutes=max(1, job_approval_ttl_minutes))

    handled_job_ids: set[UUID] = set()
    updated_jobs = 0

    def _record_job(job_id: UUID) -> None:
        nonlocal updated_jobs
        if job_id not in handled_job_ids:
            handled_job_ids.add(job_id)
            updated_jobs += 1

    async def _finish_phase(prefixes: list[str], dirty: bool) -> None:
        if dirty:
            await db.commit()
        else:
            await db.rollback()
        await reclaim_job_prefixes(storage, prefixes)

    # Phase 1: Recover orphaned running jobs and unfinalized stopped/failed workers on silent nodes.
    stale_running_candidates = [
        (wid, jid)
        for wid, jid in (
            await db.execute(
                select(Worker.worker_id, Job.job_id)
                .join(JobWorker, JobWorker.worker_id == Worker.worker_id)
                .join(Job, Job.job_id == JobWorker.job_id)
                .where(
                    draining_job_predicate(),
                    JobWorker.finished_at.is_(None),
                    or_(Worker.status != "online", Worker.last_seen.is_(None), Worker.last_seen < stale_cutoff),
                )
                .order_by(Job.job_id.asc(), JobWorker.worker_rank.asc())
            )
        ).all()
    ]
    step1_prefixes, step1_touched = await _reclaim_stale_worker_jobs(
        db,
        stale_running_candidates,
        offline_cutoff=stale_cutoff,
        should_reconcile=lambda job: job.status in {"running", "stopped", "failed"},
        reconcile_fn=lambda worker, job: reconcile_job_for_lost_worker(
            db,
            job,
            worker_id=worker.worker_id,
            now=ref_now,
            failed_reason="Worker connection lost mid-execution (heartbeat timeout).",
            stopped_reason="Worker disconnected while stopping job.",
        ),
        record_job=_record_job,
    )
    await _finish_phase(step1_prefixes, step1_touched > 0)

    # Phase 2: Fail approved jobs stranded on workers offline beyond the approved grace window.
    stale_approved_candidates = [
        (wid, jid)
        for wid, jid in (
            await db.execute(
                select(Worker.worker_id, Job.job_id)
                .join(JobWorker, JobWorker.worker_id == Worker.worker_id)
                .join(Job, Job.job_id == JobWorker.job_id)
                .where(
                    Job.status == "approved",
                    or_(Worker.status != "online", Worker.last_seen.is_(None), Worker.last_seen < approved_cutoff),
                )
                .order_by(Job.job_id.asc(), JobWorker.worker_rank.asc())
            )
        ).all()
    ]
    step2_prefixes, step2_touched = await _reclaim_stale_worker_jobs(
        db,
        stale_approved_candidates,
        offline_cutoff=approved_cutoff,
        should_reconcile=lambda job: job.status == "approved",
        reconcile_fn=lambda worker, job: cancel_sibling_workers(
            db,
            job,
            SiblingCancelSpec.worker_lost(
                worker.worker_id,
                terminal_status="failed",
                reason="Assigned worker stayed offline before claiming the approved job.",
            ),
            now=ref_now,
        ),
        record_job=_record_job,
    )
    await _finish_phase(step2_prefixes, step2_touched > 0)

    # Phase 3: Expire abandoned unverified uploads and TTL-expired approvals.
    pre_approval_cutoff = max(abandoned_cutoff, approval_cutoff)
    pre_approval_jobs = list(
        (
            await db.scalars(
                select(Job)
                .where(Job.status.in_(PRE_APPROVAL_JOB_STATUSES), Job.created_at < pre_approval_cutoff)
                .order_by(Job.job_id.asc())
                .with_for_update(skip_locked=True)
            )
        ).all()
    )
    approval_ttl_minutes = max(1, job_approval_ttl_minutes)
    step3_prefixes: list[str] = []
    step3_dirty = False
    for job in pre_approval_jobs:
        if job.job_id in handled_job_ids or job.status not in PRE_APPROVAL_JOB_STATUSES:
            continue
        upload_verified = read_metadata(job).upload_verified
        cutoff = approval_cutoff if upload_verified else abandoned_cutoff
        if job.created_at >= cutoff:
            continue
        approvals, job_workers = await lock_job_children(db, job.job_id)
        event_worker_id = job_workers[0].worker_id if job_workers else None
        spec = (
            UnclaimedTermination(
                terminal_status="rejected",
                reason=f"Job approval expired after {approval_ttl_minutes} minute(s) without approval.",
                event_type="approval_expired",
                event_worker_id=event_worker_id,
            )
            if upload_verified
            else UnclaimedTermination(
                terminal_status="failed",
                reason="Input archive upload abandoned before verification.",
                event_type="upload_abandoned",
                event_worker_id=event_worker_id,
            )
        )
        step3_prefixes.append(
            terminate_unclaimed_job(db, job, approvals, job_workers, spec, now=ref_now)
        )
        _record_job(job.job_id)
        step3_dirty = True
    await _finish_phase(step3_prefixes, step3_dirty)

    # Phase 4: Flip remaining stale workers offline so persisted DB status reflects liveness.
    stale_workers = list(
        (
            await db.scalars(
                select(Worker)
                .where(
                    Worker.status == "online",
                    or_(Worker.last_seen.is_(None), Worker.last_seen < stale_cutoff),
                )
                .order_by(Worker.worker_id.asc())
                .with_for_update(skip_locked=True)
            )
        ).all()
    )
    for worker in stale_workers:
        worker.status = "offline"
    await _finish_phase([], bool(stale_workers))

    if storage is not None and artifact_retention_days > 0:
        updated_jobs += await _expire_terminal_job_artifacts(
            db,
            storage,
            artifact_retention_days=artifact_retention_days,
            ref_now=ref_now,
            already_handled=handled_job_ids,
        )
    return updated_jobs
