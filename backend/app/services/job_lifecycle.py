"""Canonical job state cleanup, DDP sibling cancellation, staleness recovery, and RustFS reclamation."""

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

_TERMINAL_WORKER_STATUSES: frozenset[str] = frozenset(
    {"completed", "failed", "rejected", "stopped"}
)
_PRE_APPROVAL_JOB_STATUSES: tuple[str, ...] = ("pending", "pending_approval")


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


def _mark_worker_finalized_meta(meta: dict[str, object], worker_id: UUID) -> None:
    raw = meta.get("finalized_workers")
    finalized = dict(raw) if isinstance(raw, dict) else {}
    finalized[str(worker_id)] = True
    meta["finalized_workers"] = finalized


async def cancel_sibling_workers(
    db: AsyncSession,
    job: Job,
    *,
    trigger_worker_id: UUID | None,
    terminal_job_status: str,
    reason: str,
    now: datetime,
    event_type: str,
    mark_trigger_status: str | None = None,
    preserve_existing_error: bool = False,
    set_error_message: bool = True,
) -> list[str]:
    """Propagate failure or stop across a job's workers while preserving canonical lock order."""
    # Caller already holds locks on Worker (if applicable) and Job; lock JobApproval -> JobWorker.
    approvals = list(
        (
            await db.scalars(
                select(JobApproval)
                .where(JobApproval.job_id == job.job_id)
                .order_by(JobApproval.approval_id.asc())
                .with_for_update()
            )
        ).all()
    )
    job_workers = list(
        (
            await db.scalars(
                select(JobWorker)
                .where(JobWorker.job_id == job.job_id)
                .order_by(JobWorker.worker_rank.asc())
                .with_for_update()
            )
        ).all()
    )

    for approval in approvals:
        if approval.decision == "pending":
            approval.decision = "rejected"
            approval.decided_at = approval.decided_at or now

    meta = dict(job.runtime_metadata or {})
    job.status = terminal_job_status
    if job.completed_at is None or terminal_job_status == "failed":
        job.completed_at = now
    if set_error_message and not (preserve_existing_error and meta.get("error_message")):
        meta["error_message"] = reason

    for jw in job_workers:
        if jw.finished_at is not None or jw.status in _TERMINAL_WORKER_STATUSES:
            continue

        is_trigger = trigger_worker_id is not None and jw.worker_id == trigger_worker_id
        if is_trigger and mark_trigger_status is not None:
            jw.status = mark_trigger_status
            if mark_trigger_status != "cancelling":
                jw.finished_at = now
                _mark_worker_finalized_meta(meta, jw.worker_id)
            continue

        if jw.status in {"assigned", "running", "cancelling"}:
            if jw.started_at is not None or jw.status == "running" or jw.status == "cancelling":
                jw.status = "cancelling"
            else:
                jw.status = "stopped"
                jw.finished_at = now
                _mark_worker_finalized_meta(meta, jw.worker_id)
        else:
            jw.status = "stopped"
            jw.finished_at = now
            _mark_worker_finalized_meta(meta, jw.worker_id)

    all_finished = all(jw.finished_at is not None for jw in job_workers)
    if all_finished:
        meta["execution_finalized"] = True
    job.runtime_metadata = meta

    db.add(
        JobEvent(
            job_id=job.job_id,
            worker_id=trigger_worker_id,
            event_type=event_type,
            message=reason,
        )
    )

    if terminal_job_status in {"failed", "rejected"} or all_finished:
        return [f"jobs/{job.job_id}/"]
    return []


async def stop_active_jobs_for_worker(
    db: AsyncSession,
    worker: Worker,
    now: datetime,
) -> list[str]:
    """Stop approved/running jobs on an owned worker (and DDP siblings) when sharing is disabled."""
    jobs = list(
        (
            await db.scalars(
                select(Job)
                .join(JobWorker, JobWorker.job_id == Job.job_id)
                .where(
                    JobWorker.worker_id == worker.worker_id,
                    Job.status.in_(("approved", "running")),
                )
                .order_by(Job.created_at.asc())
                .with_for_update(of=(Job,))
            )
        ).all()
    )

    prefixes_to_clean: list[str] = []
    seen_job_ids: set[UUID] = set()
    for job in jobs:
        if job.job_id in seen_job_ids:
            continue
        seen_job_ids.add(job.job_id)
        was_running = job.status == "running"
        prefixes_to_clean.extend(
            await cancel_sibling_workers(
                db,
                job,
                trigger_worker_id=worker.worker_id,
                terminal_job_status="stopped",
                reason=f"Provider disabled sharing on worker '{worker.worker_name}'; job stopped.",
                now=now,
                event_type="kill_switch_stopped",
                mark_trigger_status="cancelling" if was_running else "stopped",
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
    """Fail orphaned running jobs and finalize unclosed stopped/cancelling jobs on a worker."""
    rows = (
        await db.execute(
            select(Job, JobWorker)
            .join(JobWorker, JobWorker.job_id == Job.job_id)
            .where(
                JobWorker.worker_id == worker.worker_id,
                or_(
                    Job.status == "running",
                    and_(
                        Job.status.in_(("stopped", "failed")),
                        JobWorker.finished_at.is_(None),
                    ),
                ),
            )
            .order_by(Job.created_at.asc())
            .with_for_update(of=(Job, JobWorker))
        )
    ).all()

    prefixes_to_clean: list[str] = []
    seen_job_ids: set[UUID] = set()
    for job, job_worker in rows:
        if job.job_id in seen_job_ids:
            continue
        seen_job_ids.add(job.job_id)

        meta = dict(job.runtime_metadata or {})
        finalized_workers = (
            dict(meta.get("finalized_workers"))
            if isinstance(meta.get("finalized_workers"), dict)
            else {}
        )
        if bool(meta.get("execution_finalized", False)) or str(worker.worker_id) in finalized_workers:
            if job_worker.finished_at is None:
                job_worker.status = (
                    job.status if job.status in {"completed", "failed", "stopped"} else "failed"
                )
                job_worker.finished_at = now
            continue

        was_running = job.status == "running"
        if was_running:
            prefixes_to_clean.extend(
                await cancel_sibling_workers(
                    db,
                    job,
                    trigger_worker_id=worker.worker_id,
                    terminal_job_status="failed",
                    reason=reason,
                    now=now,
                    event_type="worker_lost",
                    mark_trigger_status="failed",
                )
            )
        else:
            terminal_status = "failed" if job.status == "failed" else "stopped"
            prefixes_to_clean.extend(
                await cancel_sibling_workers(
                    db,
                    job,
                    trigger_worker_id=worker.worker_id,
                    terminal_job_status=terminal_status,
                    reason=reason,
                    now=now,
                    event_type="worker_lost",
                    mark_trigger_status="failed" if terminal_status == "failed" else "stopped",
                    preserve_existing_error=True,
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
    """Atomically reject unclaimed pending/pending_approval/approved jobs between unfriended peers."""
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
                Job.status.in_((*_PRE_APPROVAL_JOB_STATUSES, "approved")),
            )
            .order_by(Job.job_id.asc(), JobWorker.worker_rank.asc())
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
    job_approval_ttl_minutes: int = 30,
    now: datetime | None = None,
) -> int:
    """Reclaim orphaned running/approved/unverified/unapproved jobs and clean orphan S3 objects."""
    ref_now = now or datetime.now(UTC)
    stale_cutoff = ref_now - timedelta(
        seconds=max(1, heartbeat_timeout_seconds + worker_lost_grace_seconds)
    )
    approved_cutoff = ref_now - timedelta(
        seconds=max(1, heartbeat_timeout_seconds + approved_offline_grace_seconds)
    )
    abandoned_cutoff = ref_now - timedelta(seconds=max(1, abandoned_upload_ttl_seconds))
    approval_cutoff = ref_now - timedelta(minutes=max(1, job_approval_ttl_minutes))

    prefixes_to_clean: list[str] = []
    handled_job_ids: set[UUID] = set()
    updated_jobs = 0

    # 1. Recover orphaned running jobs and unfinalized stopped/cancelling workers on silent nodes.
    stale_running_rows = (
        await db.execute(
            select(Worker, Job, JobWorker)
            .join(JobWorker, JobWorker.worker_id == Worker.worker_id)
            .join(Job, Job.job_id == JobWorker.job_id)
            .where(
                or_(
                    and_(
                        Job.status == "running",
                        JobWorker.finished_at.is_(None),
                    ),
                    and_(
                        Job.status.in_(("stopped", "failed")),
                        JobWorker.finished_at.is_(None),
                    ),
                ),
                or_(
                    Worker.status != "online",
                    Worker.last_seen.is_(None),
                    Worker.last_seen < stale_cutoff,
                ),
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

        was_running = job.status == "running"
        if was_running:
            reason = "Worker connection lost mid-execution (heartbeat timeout)."
            prefixes_to_clean.extend(
                await cancel_sibling_workers(
                    db,
                    job,
                    trigger_worker_id=worker.worker_id,
                    terminal_job_status="failed",
                    reason=reason,
                    now=ref_now,
                    event_type="worker_lost",
                    mark_trigger_status="failed",
                )
            )
        else:
            terminal_status = "failed" if job.status == "failed" else "stopped"
            fallback_reason = (
                "Worker connection lost mid-execution (heartbeat timeout)."
                if terminal_status == "failed"
                else "Worker disconnected while stopping job."
            )
            prefixes_to_clean.extend(
                await cancel_sibling_workers(
                    db,
                    job,
                    trigger_worker_id=worker.worker_id,
                    terminal_job_status=terminal_status,
                    reason=fallback_reason,
                    now=ref_now,
                    event_type="worker_lost",
                    mark_trigger_status="failed" if terminal_status == "failed" else "stopped",
                    preserve_existing_error=True,
                )
            )

        if job.job_id not in handled_job_ids:
            handled_job_ids.add(job.job_id)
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
        if job.job_id not in handled_job_ids:
            handled_job_ids.add(job.job_id)
            updated_jobs += 1

    # 3. Expire abandoned unverified pending uploads and remove their RustFS objects.
    abandoned_rows = (
        await db.execute(
            select(Job, JobApproval, JobWorker)
            .outerjoin(JobApproval, JobApproval.job_id == Job.job_id)
            .outerjoin(JobWorker, JobWorker.job_id == Job.job_id)
            .where(
                Job.status.in_(_PRE_APPROVAL_JOB_STATUSES),
                Job.created_at < abandoned_cutoff,
            )
            .order_by(Job.created_at.asc(), JobWorker.worker_rank.asc())
            .with_for_update(of=(Job,), skip_locked=True)
        )
    ).all()

    seen_abandoned: set[UUID] = set()
    for job, approval, job_worker in abandoned_rows:
        meta = dict(job.runtime_metadata or {})
        if bool(meta.get("upload_verified", False)):
            continue
        if job.job_id not in seen_abandoned:
            seen_abandoned.add(job.job_id)
            reason = "Input archive upload abandoned before verification."
            meta["execution_finalized"] = True
            meta["error_message"] = reason
            job.status = "failed"
            job.completed_at = ref_now
            job.runtime_metadata = meta
            prefixes_to_clean.append(f"jobs/{job.job_id}/")
            db.add(
                JobEvent(
                    job_id=job.job_id,
                    worker_id=job_worker.worker_id if job_worker is not None else None,
                    event_type="upload_abandoned",
                    message=reason,
                )
            )
            if job.job_id not in handled_job_ids:
                handled_job_ids.add(job.job_id)
                updated_jobs += 1
        if approval is not None and approval.decision == "pending":
            approval.decision = "rejected"
            approval.decided_at = ref_now
        if job_worker is not None and job_worker.finished_at is None:
            job_worker.status = "failed"
            job_worker.finished_at = ref_now

    # 3b. Auto-reject verified pending / pending_approval jobs whose approval TTL expired.
    expired_approval_rows = (
        await db.execute(
            select(Job, JobApproval, JobWorker)
            .outerjoin(JobApproval, JobApproval.job_id == Job.job_id)
            .outerjoin(JobWorker, JobWorker.job_id == Job.job_id)
            .where(
                Job.status.in_(_PRE_APPROVAL_JOB_STATUSES),
                Job.created_at < approval_cutoff,
            )
            .order_by(Job.created_at.asc(), JobWorker.worker_rank.asc())
            .with_for_update(of=(Job,), skip_locked=True)
        )
    ).all()

    seen_expired_approvals: set[UUID] = set()
    for job, approval, job_worker in expired_approval_rows:
        if job.job_id in handled_job_ids and job.job_id not in seen_expired_approvals:
            continue
        meta = dict(job.runtime_metadata or {})
        if not bool(meta.get("upload_verified", False)):
            continue
        if job.job_id not in seen_expired_approvals:
            if job.status not in _PRE_APPROVAL_JOB_STATUSES:
                continue
            seen_expired_approvals.add(job.job_id)
            reason = f"Job approval expired after {max(1, job_approval_ttl_minutes)} minute(s) without approval."
            meta["execution_finalized"] = True
            meta["error_message"] = reason
            job.status = "rejected"
            job.completed_at = ref_now
            job.runtime_metadata = meta
            prefixes_to_clean.append(f"jobs/{job.job_id}/")
            db.add(
                JobEvent(
                    job_id=job.job_id,
                    worker_id=job_worker.worker_id if job_worker is not None else None,
                    event_type="approval_expired",
                    message=reason,
                )
            )
            handled_job_ids.add(job.job_id)
            updated_jobs += 1
        if approval is not None and approval.decision == "pending":
            approval.decision = "rejected"
            approval.decided_at = approval.decided_at or ref_now
        if job_worker is not None and job_worker.finished_at is None:
            job_worker.status = "rejected"
            job_worker.finished_at = ref_now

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
