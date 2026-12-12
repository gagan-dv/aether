"""Canonical job state cleanup, staleness recovery, and orphan RustFS reclamation."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
import logging
from uuid import UUID

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.job import Job
from app.models.job_approval import JobApproval
from app.models.job_event import JobEvent
from app.models.job_worker import JobWorker
from app.models.worker import Worker
from app.services.storage_service import StorageService, StorageServiceError

logger = logging.getLogger("aether.job_lifecycle")


async def cleanup_job_prefixes(
    storage: StorageService | None,
    prefixes: Iterable[str],
) -> None:
    """Best-effort post-commit cleanup of orphaned S3 prefixes inside RustFS."""
    if storage is None:
        return
    seen: set[str] = set()
    unique_prefixes: list[str] = []
    for raw in prefixes:
        cleaned = raw.strip().lstrip("/")
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            unique_prefixes.append(cleaned)

    for prefix in unique_prefixes:
        try:
            await asyncio.to_thread(storage.delete_prefix, prefix)
        except (StorageServiceError, OSError) as exc:
            logger.warning("Orphan RustFS cleanup failed for prefix '%s': %s", prefix, exc)


async def stop_active_jobs_for_worker(
    db: AsyncSession,
    worker: Worker,
    now: datetime,
) -> list[str]:
    """Stop approved/running jobs on an owned worker when GPU sharing is disabled."""
    rows = (
        await db.execute(
            select(Job, JobWorker)
            .join(JobWorker, JobWorker.job_id == Job.job_id)
            .where(
                JobWorker.worker_id == worker.worker_id,
                Job.status.in_(("approved", "running")),
            )
            .order_by(Job.created_at.asc())
            .with_for_update(of=(Job, JobWorker))
        )
    ).all()

    prefixes_to_clean: list[str] = []
    for job, job_worker in rows:
        was_running = job.status == "running"
        job.status = "stopped"
        if job.completed_at is None:
            job.completed_at = now
        if was_running:
            job_worker.status = "cancelling"
        else:
            meta = dict(job.runtime_metadata or {})
            meta["execution_finalized"] = True
            meta.setdefault(
                "error_message",
                f"Provider disabled sharing on worker '{worker.worker_name}'; job stopped.",
            )
            job.runtime_metadata = meta
            job_worker.status = "stopped"
            if job_worker.finished_at is None:
                job_worker.finished_at = now
            prefixes_to_clean.append(f"jobs/{job.job_id}/")

        db.add(
            JobEvent(
                job_id=job.job_id,
                worker_id=worker.worker_id,
                event_type="kill_switch_stopped",
                message=f"Provider disabled sharing on worker '{worker.worker_name}'; job stopped.",
            )
        )

    return prefixes_to_clean


async def reconcile_worker_jobs_on_lifecycle(
    db: AsyncSession,
    worker: Worker,
    *,
    now: datetime,
    reason: str,
) -> list[str]:
    """Fail orphaned running jobs and finalize unclosed stopped jobs on a worker."""
    rows = (
        await db.execute(
            select(Job, JobWorker)
            .join(JobWorker, JobWorker.job_id == Job.job_id)
            .where(
                JobWorker.worker_id == worker.worker_id,
                or_(
                    Job.status == "running",
                    and_(Job.status == "stopped", JobWorker.finished_at.is_(None)),
                ),
            )
            .order_by(Job.created_at.asc())
            .with_for_update(of=(Job, JobWorker))
        )
    ).all()

    prefixes_to_clean: list[str] = []
    for job, job_worker in rows:
        meta = dict(job.runtime_metadata or {})
        if bool(meta.get("execution_finalized", False)):
            if job_worker.finished_at is None:
                job_worker.status = job.status if job.status in {"completed", "failed", "stopped"} else "failed"
                job_worker.finished_at = now
            continue

        was_running = job.status == "running"
        meta["execution_finalized"] = True
        if was_running:
            job.status = "failed"
            meta["error_message"] = reason
            job_worker.status = "failed"
            event_type = "worker_lost"
        else:
            job_worker.status = "stopped"
            event_type = "worker_lost"
            if not meta.get("error_message"):
                meta["error_message"] = reason

        if job.completed_at is None:
            job.completed_at = now
        job.runtime_metadata = meta
        job_worker.finished_at = now
        prefixes_to_clean.append(f"jobs/{job.job_id}/")
        db.add(
            JobEvent(
                job_id=job.job_id,
                worker_id=worker.worker_id,
                event_type=event_type,
                message=reason,
            )
        )

    return prefixes_to_clean


async def _find_job_ids_between_users(
    db: AsyncSession,
    user_a: UUID,
    user_b: UUID,
) -> set[UUID]:
    approval_jobs = (
        await db.scalars(
            select(Job.job_id)
            .join(JobApproval, JobApproval.job_id == Job.job_id)
            .join(Worker, Worker.worker_id == JobApproval.worker_id)
            .where(
                or_(
                    and_(
                        Job.sender_user_id == user_a,
                        or_(
                            JobApproval.approver_user_id == user_b,
                            Worker.owner_user_id == user_b,
                        ),
                    ),
                    and_(
                        Job.sender_user_id == user_b,
                        or_(
                            JobApproval.approver_user_id == user_a,
                            Worker.owner_user_id == user_a,
                        ),
                    ),
                )
            )
        )
    ).all()

    worker_jobs = (
        await db.scalars(
            select(Job.job_id)
            .join(JobWorker, JobWorker.job_id == Job.job_id)
            .join(Worker, Worker.worker_id == JobWorker.worker_id)
            .where(
                or_(
                    and_(Job.sender_user_id == user_a, Worker.owner_user_id == user_b),
                    and_(Job.sender_user_id == user_b, Worker.owner_user_id == user_a),
                )
            )
        )
    ).all()

    return set(approval_jobs) | set(worker_jobs)


async def cancel_unclaimed_jobs_between_users(
    db: AsyncSession,
    user_a: UUID,
    user_b: UUID,
) -> list[str]:
    """Atomically reject unclaimed pending/approved jobs between unfriended peers."""
    affected_job_ids = await _find_job_ids_between_users(db, user_a, user_b)
    if not affected_job_ids:
        return []

    now = datetime.now(UTC)
    rows = (
        await db.execute(
            select(Job, JobApproval, JobWorker)
            .outerjoin(JobApproval, JobApproval.job_id == Job.job_id)
            .outerjoin(JobWorker, JobWorker.job_id == Job.job_id)
            .where(
                Job.job_id.in_(affected_job_ids),
                Job.status.in_(("pending", "approved")),
            )
            .order_by(Job.job_id.asc())
            .with_for_update(of=(Job,))
        )
    ).all()

    prefixes_to_clean: list[str] = []
    seen_jobs: set[UUID] = set()
    for job, approval, job_worker in rows:
        if job.job_id not in seen_jobs:
            seen_jobs.add(job.job_id)
            job.status = "rejected"
            job.completed_at = now
            meta = dict(job.runtime_metadata or {})
            meta["execution_finalized"] = True
            meta.setdefault("error_message", "Friendship removed before execution.")
            job.runtime_metadata = meta
            prefixes_to_clean.append(f"jobs/{job.job_id}/")
            db.add(
                JobEvent(
                    job_id=job.job_id,
                    worker_id=job_worker.worker_id if job_worker is not None else None,
                    event_type="job_rejected",
                    message="Friendship removed; queued job cancelled.",
                )
            )
        if approval is not None and approval.decision != "rejected":
            approval.decision = "rejected"
            approval.decided_at = approval.decided_at or now
        if job_worker is not None and job_worker.finished_at is None:
            job_worker.status = "rejected"
            job_worker.finished_at = now

    return prefixes_to_clean


async def sweep_stale_jobs_and_workers(
    db: AsyncSession,
    storage: StorageService | None,
    *,
    heartbeat_timeout_seconds: int,
    worker_lost_grace_seconds: int = 15,
    approved_offline_grace_seconds: int = 120,
    abandoned_upload_ttl_seconds: int = 3600,
    now: datetime | None = None,
) -> int:
    """Reclaim orphaned running/approved/unverified jobs and clean orphan S3 objects."""
    ref_now = now or datetime.now(UTC)
    stale_cutoff = ref_now - timedelta(
        seconds=max(1, heartbeat_timeout_seconds + worker_lost_grace_seconds)
    )
    approved_cutoff = ref_now - timedelta(
        seconds=max(1, heartbeat_timeout_seconds + approved_offline_grace_seconds)
    )
    abandoned_cutoff = ref_now - timedelta(seconds=max(1, abandoned_upload_ttl_seconds))

    prefixes_to_clean: list[str] = []
    updated_jobs = 0

    # 1. Recover orphaned running jobs and unfinalized stopped jobs when worker goes silent.
    stale_running_rows = (
        await db.execute(
            select(Worker, Job, JobWorker)
            .join(JobWorker, JobWorker.worker_id == Worker.worker_id)
            .join(Job, Job.job_id == JobWorker.job_id)
            .where(
                or_(
                    Job.status == "running",
                    and_(Job.status == "stopped", JobWorker.finished_at.is_(None)),
                ),
                or_(
                    Worker.status != "online",
                    Worker.last_seen.is_(None),
                    Worker.last_seen < stale_cutoff,
                ),
            )
            .order_by(Job.created_at.asc())
            .with_for_update(of=(Worker, Job, JobWorker), skip_locked=True)
        )
    ).all()

    for worker, job, job_worker in stale_running_rows:
        if worker.status == "online" and (worker.last_seen is None or worker.last_seen < stale_cutoff):
            worker.status = "offline"

        meta = dict(job.runtime_metadata or {})
        meta["execution_finalized"] = True
        if job.status == "running":
            reason = "Worker connection lost mid-execution (heartbeat timeout)."
            job.status = "failed"
            meta["error_message"] = reason
            job_worker.status = "failed"
        else:
            reason = meta.get("error_message") or "Worker disconnected while stopping job."
            meta["error_message"] = reason
            job_worker.status = "stopped"

        if job.completed_at is None:
            job.completed_at = ref_now
        job.runtime_metadata = meta
        job_worker.finished_at = ref_now
        prefixes_to_clean.append(f"jobs/{job.job_id}/")
        db.add(
            JobEvent(
                job_id=job.job_id,
                worker_id=worker.worker_id,
                event_type="worker_lost",
                message=str(reason),
            )
        )
        updated_jobs += 1

    # 2. Fail approved jobs stranded on workers offline beyond the approved grace window.
    stale_approved_rows = (
        await db.execute(
            select(Worker, Job, JobWorker)
            .join(JobWorker, JobWorker.worker_id == Worker.worker_id)
            .join(Job, Job.job_id == JobWorker.job_id)
            .where(
                Job.status == "approved",
                or_(
                    Worker.status != "online",
                    Worker.last_seen.is_(None),
                    Worker.last_seen < approved_cutoff,
                ),
            )
            .order_by(Job.created_at.asc())
            .with_for_update(of=(Worker, Job, JobWorker), skip_locked=True)
        )
    ).all()

    for worker, job, job_worker in stale_approved_rows:
        if worker.status == "online" and (worker.last_seen is None or worker.last_seen < approved_cutoff):
            worker.status = "offline"

        reason = "Assigned worker stayed offline before claiming the approved job."
        meta = dict(job.runtime_metadata or {})
        meta["execution_finalized"] = True
        meta["error_message"] = reason
        job.status = "failed"
        job.completed_at = ref_now
        job.runtime_metadata = meta
        job_worker.status = "failed"
        job_worker.finished_at = ref_now
        prefixes_to_clean.append(f"jobs/{job.job_id}/")
        db.add(
            JobEvent(
                job_id=job.job_id,
                worker_id=worker.worker_id,
                event_type="worker_lost",
                message=reason,
            )
        )
        updated_jobs += 1

    # 3. Expire abandoned unverified pending uploads and remove their RustFS objects.
    abandoned_rows = (
        await db.execute(
            select(Job, JobApproval, JobWorker)
            .outerjoin(JobApproval, JobApproval.job_id == Job.job_id)
            .outerjoin(JobWorker, JobWorker.job_id == Job.job_id)
            .where(
                Job.status == "pending",
                Job.created_at < abandoned_cutoff,
            )
            .order_by(Job.created_at.asc())
            .with_for_update(of=(Job,), skip_locked=True)
        )
    ).all()

    for job, approval, job_worker in abandoned_rows:
        meta = dict(job.runtime_metadata or {})
        if bool(meta.get("upload_verified", False)):
            continue
        reason = "Input archive upload abandoned before verification."
        meta["execution_finalized"] = True
        meta["error_message"] = reason
        job.status = "failed"
        job.completed_at = ref_now
        job.runtime_metadata = meta
        if approval is not None and approval.decision == "pending":
            approval.decision = "rejected"
            approval.decided_at = ref_now
        if job_worker is not None and job_worker.finished_at is None:
            job_worker.status = "failed"
            job_worker.finished_at = ref_now
        prefixes_to_clean.append(f"jobs/{job.job_id}/")
        db.add(
            JobEvent(
                job_id=job.job_id,
                worker_id=job_worker.worker_id if job_worker is not None else None,
                event_type="upload_abandoned",
                message=reason,
            )
        )
        updated_jobs += 1

    # 4. Also flip remaining stale workers offline so persisted DB status reflects liveness.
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
    for w in stale_workers:
        w.status = "offline"

    if updated_jobs > 0 or stale_workers:
        await db.commit()
    else:
        await db.rollback()

    await cleanup_job_prefixes(storage, prefixes_to_clean)
    return updated_jobs
