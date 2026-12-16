"""Background staleness sweeper reclaiming orphaned jobs, expired approvals, and silent workers."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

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
from app.services.job_validation import PRE_APPROVAL_JOB_STATUSES, read_runtime_metadata
from app.services.storage_service import StorageService


async def sweep_stale_jobs_and_workers(
    db: AsyncSession,
    storage: StorageService | None,
    *,
    heartbeat_timeout_seconds: int,
    worker_lost_grace_seconds: int = 15,
    approved_offline_grace_seconds: int = 120,
    abandoned_upload_ttl_seconds: int = 3600,
    job_approval_ttl_minutes: int = 30,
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
    return updated_jobs
