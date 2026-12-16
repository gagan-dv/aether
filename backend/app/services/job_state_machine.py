"""Canonical job state machine: locking, transitions, DDP quorum, and deferred S3 reclamation."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
import logging
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.artifact import Artifact
from app.models.friendship import Friendship
from app.models.gpu_device import GpuDevice
from app.models.job import Job
from app.models.job_approval import JobApproval
from app.models.job_event import JobEvent
from app.models.job_worker import JobWorker
from app.models.user import User
from app.models.worker import Worker
from app.schemas.jobs import (
    JobCreateRequest,
    JobCreateResponse,
    JobDetailResponse,
    RespondDecision,
)
from app.services.job_hydration import get_job_ddp_context, get_job_for_participant, load_job_detail
from app.services.job_validation import (
    ACTIVE_JOB_STATUSES,
    ACTIVE_WORKER_STATUSES,
    DDP_MASTER_PORT_MAX,
    DDP_MASTER_PORT_MIN,
    MAX_DDP_WORKERS,
    PRE_APPROVAL_JOB_STATUSES,
    STOPPABLE_JOB_STATUSES,
    TERMINAL_JOB_STATUSES,
    TERMINAL_WORKER_STATUSES,
    JobServiceError,
    extract_min_vram_mb,
    finalized_workers_map,
    is_worker_online,
    mark_worker_finalized,
    mutate_runtime_metadata,
    read_runtime_metadata,
    resolve_target_worker_ids,
    validate_archive_filename,
    validate_relative_path,
    validate_sha256,
)
from app.services.storage_service import StorageService, StorageServiceError

logger = logging.getLogger("aether.job_state_machine")

__all__ = [
    "ACTIVE_JOB_STATUSES",
    "DDP_MASTER_PORT_MAX",
    "DDP_MASTER_PORT_MIN",
    "MAX_DDP_WORKERS",
    "PRE_APPROVAL_JOB_STATUSES",
    "STOPPABLE_JOB_STATUSES",
    "TERMINAL_JOB_STATUSES",
    "TERMINAL_WORKER_STATUSES",
    "JobServiceError",
    "JobTransitionContext",
    "cancel_sibling_workers",
    "create_job",
    "find_accepted_friendship",
    "job_transaction",
    "lock_job_children",
    "reclaim_job_prefixes",
    "reconcile_job_for_lost_worker",
    "respond_to_job_approval",
    "stop_job",
    "terminate_unclaimed_job",
    "verify_job_input_upload",
]


# ---------------------------------------------------------------------------
# Storage reclamation seam
# ---------------------------------------------------------------------------


async def reclaim_job_prefixes(storage: StorageService | None, prefixes: Iterable[str]) -> None:
    """Best-effort post-commit cleanup of orphaned S3 prefixes inside RustFS."""
    if storage is None:
        return
    unique_prefixes = list(
        dict.fromkeys(cleaned for raw in prefixes if (cleaned := raw.strip().lstrip("/")))
    )
    for prefix in unique_prefixes:
        try:
            await asyncio.to_thread(storage.delete_prefix, prefix)
        except (StorageServiceError, OSError) as exc:
            logger.warning("Orphan RustFS cleanup failed for prefix '%s': %s", prefix, exc)


# ---------------------------------------------------------------------------
# Canonical locking helpers:
#   Friendship (sorted) -> Worker (sorted) -> Job -> JobApproval -> JobWorker
# ---------------------------------------------------------------------------


async def find_accepted_friendship(db: AsyncSession, user_a: UUID, user_b: UUID) -> Friendship | None:
    return await db.scalar(
        select(Friendship).where(
            Friendship.status == "accepted",
            or_(
                and_(Friendship.requester_id == user_a, Friendship.receiver_id == user_b),
                and_(Friendship.requester_id == user_b, Friendship.receiver_id == user_a),
            ),
        )
    )


async def _lock_friendships_sorted(
    db: AsyncSession,
    sender_user_id: UUID,
    peer_user_ids: list[UUID],
    *,
    field_name: str = "target_worker_ids",
) -> dict[UUID, Friendship]:
    unique_peers = sorted(set(peer_user_ids))
    if not unique_peers:
        return {}
    rows = list(
        (
            await db.scalars(
                select(Friendship)
                .where(
                    Friendship.status == "accepted",
                    or_(
                        and_(Friendship.requester_id == sender_user_id, Friendship.receiver_id.in_(unique_peers)),
                        and_(Friendship.receiver_id == sender_user_id, Friendship.requester_id.in_(unique_peers)),
                    ),
                )
                .order_by(Friendship.friendship_id.asc())
                .with_for_update()
            )
        ).all()
    )
    by_peer = {
        (row.receiver_id if row.requester_id == sender_user_id else row.requester_id): row
        for row in rows
    }
    for peer_id in unique_peers:
        if peer_id not in by_peer:
            raise JobServiceError(
                status_code=403,
                message="All target workers must belong to accepted friends.",
                code="TARGET_NOT_FRIEND",
                field=field_name,
            )
    return by_peer


async def _lock_workers_sorted(db: AsyncSession, worker_ids: Iterable[UUID]) -> dict[UUID, Worker]:
    sorted_ids = sorted(set(worker_ids))
    if not sorted_ids:
        return {}
    locked = list(
        (
            await db.scalars(
                select(Worker)
                .where(Worker.worker_id.in_(sorted_ids))
                .order_by(Worker.worker_id.asc())
                .with_for_update()
            )
        ).all()
    )
    return {w.worker_id: w for w in locked}


async def lock_job_children(
    db: AsyncSession,
    job_id: UUID,
) -> tuple[list[JobApproval], list[JobWorker]]:
    approvals = list(
        (
            await db.scalars(
                select(JobApproval)
                .where(JobApproval.job_id == job_id)
                .order_by(JobApproval.approval_id.asc())
                .with_for_update()
            )
        ).all()
    )
    job_workers = list(
        (
            await db.scalars(
                select(JobWorker)
                .where(JobWorker.job_id == job_id)
                .order_by(JobWorker.worker_rank.asc())
                .with_for_update()
            )
        ).all()
    )
    return approvals, job_workers


async def _lock_and_validate_job_targets(
    db: AsyncSession,
    sender_user_id: UUID,
    target_worker_ids: list[UUID],
    *,
    field_name: str,
    min_vram_mb: int,
    now: datetime,
    timeout_seconds: int,
) -> dict[UUID, Worker]:
    peek_workers = list(
        (await db.scalars(select(Worker).where(Worker.worker_id.in_(target_worker_ids)))).all()
    )
    peek_by_id = {w.worker_id: w for w in peek_workers}
    for wid in target_worker_ids:
        worker = peek_by_id.get(wid)
        if worker is None:
            raise JobServiceError(status_code=404, message="Target worker not found.", code="WORKER_NOT_FOUND", field=field_name)
        if worker.owner_user_id == sender_user_id:
            raise JobServiceError(
                status_code=403,
                message="Cannot submit a peer training job to your own worker.",
                code="SELF_TARGET_FORBIDDEN",
                field=field_name,
            )

    await _lock_friendships_sorted(db, sender_user_id, [w.owner_user_id for w in peek_workers], field_name=field_name)
    worker_by_id = await _lock_workers_sorted(db, target_worker_ids)

    for wid in target_worker_ids:
        worker = worker_by_id.get(wid)
        if worker is None:
            raise JobServiceError(status_code=404, message="Target worker not found.", code="WORKER_NOT_FOUND", field=field_name)
        if not is_worker_online(worker, now, timeout_seconds) or not worker.sharing_enabled:
            raise JobServiceError(
                status_code=409,
                message=f"Target worker '{worker.worker_name}' is currently offline or has GPU sharing disabled.",
                code="WORKER_UNAVAILABLE",
                field=field_name,
            )

    if min_vram_mb > 0:
        gpus = list((await db.scalars(select(GpuDevice).where(GpuDevice.worker_id.in_(target_worker_ids)))).all())
        gpus_by_worker: dict[UUID, list[GpuDevice]] = {}
        for gpu in gpus:
            gpus_by_worker.setdefault(gpu.worker_id, []).append(gpu)
        for wid in target_worker_ids:
            worker_gpus = [g for g in gpus_by_worker.get(wid, []) if g.status != "offline"]
            if not any(g.available_vram_mb >= min_vram_mb for g in worker_gpus):
                raise JobServiceError(
                    status_code=409,
                    message=f"Worker '{worker_by_id[wid].worker_name}' does not have a GPU meeting min_vram_mb={min_vram_mb}.",
                    code="INSUFFICIENT_VRAM",
                    field=field_name,
                )
    return worker_by_id


async def _allocate_ddp_rendezvous(db: AsyncSession, job: Job, rank0_worker: Worker) -> tuple[str, int]:
    await db.execute(select(func.pg_advisory_xact_lock(DDP_MASTER_PORT_MIN)))
    active_distributed = list(
        (
            await db.scalars(
                select(Job).where(
                    Job.job_id != job.job_id,
                    Job.training_mode == "distributed",
                    or_(
                        Job.status.in_(("approved", "running")),
                        and_(
                            Job.status == "stopped",
                            Job.job_id.in_(select(JobWorker.job_id).where(JobWorker.finished_at.is_(None))),
                        ),
                    ),
                )
            )
        ).all()
    )
    used_ports = {
        port
        for active in active_distributed
        if (port := get_job_ddp_context(active)[2]) is not None
    }
    chosen_port = next((p for p in range(DDP_MASTER_PORT_MIN, DDP_MASTER_PORT_MAX + 1) if p not in used_ports), None)
    if chosen_port is None:
        raise JobServiceError(
            status_code=409,
            message="No free DDP rendezvous port available in range 29500-29699.",
            code="NO_FREE_DDP_PORT",
        )

    master_addr = (rank0_worker.advertised_host or "").strip() or "127.0.0.1"
    ddp_backend, _, _ = get_job_ddp_context(job)
    mutate_runtime_metadata(
        job,
        lambda meta: meta.__setitem__(
            "ddp",
            {
                "master_addr": master_addr,
                "master_port": chosen_port,
                "world_size": job.world_size,
                "ddp_backend": ddp_backend,
            },
        ),
    )
    return master_addr, chosen_port


# ---------------------------------------------------------------------------
# Transition primitives (single owner of flags, siblings & cleanup)
# ---------------------------------------------------------------------------


def terminate_unclaimed_job(
    db: AsyncSession,
    job: Job,
    approvals: list[JobApproval],
    job_workers: list[JobWorker],
    *,
    terminal_status: str,
    reason: str,
    event_type: str,
    now: datetime,
    error_message: str | None = None,
    preserve_existing_error: bool = False,
    reject_all_approvals: bool = False,
    preserve_approval_decided_at: bool = True,
    event_worker_id: UUID | None = None,
) -> str:
    """Finalize a pre-execution job, its approvals, and its JobWorker rows atomically."""
    job.status = terminal_status
    job.completed_at = now
    err_text = error_message if error_message is not None else reason

    def _apply(meta: dict[str, Any]) -> None:
        meta["execution_finalized"] = True
        if preserve_existing_error:
            meta.setdefault("error_message", err_text)
        else:
            meta["error_message"] = err_text

    mutate_runtime_metadata(job, _apply)

    for item in approvals:
        should_reject = item.decision != "rejected" if reject_all_approvals else item.decision == "pending"
        if should_reject:
            item.decision = "rejected"
            item.decided_at = (item.decided_at or now) if preserve_approval_decided_at else now

    for jw in job_workers:
        if jw.finished_at is None:
            jw.status = terminal_status
            jw.finished_at = now

    db.add(JobEvent(job_id=job.job_id, worker_id=event_worker_id, event_type=event_type, message=reason))
    return f"jobs/{job.job_id}/"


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
    """Propagate failure/stop across a job's workers while preserving canonical lock order."""
    approvals, job_workers = await lock_job_children(db, job.job_id)

    for approval in approvals:
        if approval.decision == "pending":
            approval.decision = "rejected"
            approval.decided_at = approval.decided_at or now

    meta = read_runtime_metadata(job)
    job.status = terminal_job_status
    if job.completed_at is None or terminal_job_status == "failed":
        job.completed_at = now
    if set_error_message and not (preserve_existing_error and meta.get("error_message")):
        meta["error_message"] = reason

    for jw in job_workers:
        if jw.finished_at is not None or jw.status in TERMINAL_WORKER_STATUSES:
            continue
        is_trigger = trigger_worker_id is not None and jw.worker_id == trigger_worker_id
        if is_trigger and mark_trigger_status is not None:
            jw.status = mark_trigger_status
            if mark_trigger_status != "cancelling":
                jw.finished_at = now
                mark_worker_finalized(meta, jw.worker_id)
            continue
        if jw.status in {"assigned", "running", "cancelling"} and (
            jw.started_at is not None or jw.status in ACTIVE_WORKER_STATUSES
        ):
            jw.status = "cancelling"
        else:
            jw.status = "stopped"
            jw.finished_at = now
            mark_worker_finalized(meta, jw.worker_id)

    all_finished = all(jw.finished_at is not None for jw in job_workers)
    if all_finished:
        meta["execution_finalized"] = True
    job.runtime_metadata = meta

    db.add(JobEvent(job_id=job.job_id, worker_id=trigger_worker_id, event_type=event_type, message=reason))
    return [f"jobs/{job.job_id}/"] if (terminal_job_status in {"failed", "rejected"} or all_finished) else []


async def reconcile_job_for_lost_worker(
    db: AsyncSession,
    job: Job,
    *,
    worker_id: UUID,
    now: datetime,
    running_reason: str,
    non_running_failed_reason: str,
    non_running_stopped_reason: str,
) -> list[str]:
    if job.status == "running":
        return await cancel_sibling_workers(
            db,
            job,
            trigger_worker_id=worker_id,
            terminal_job_status="failed",
            reason=running_reason,
            now=now,
            event_type="worker_lost",
            mark_trigger_status="failed",
        )
    terminal_status = "failed" if job.status == "failed" else "stopped"
    return await cancel_sibling_workers(
        db,
        job,
        trigger_worker_id=worker_id,
        terminal_job_status=terminal_status,
        reason=non_running_failed_reason if terminal_status == "failed" else non_running_stopped_reason,
        now=now,
        event_type="worker_lost",
        mark_trigger_status="failed" if terminal_status == "failed" else "stopped",
        preserve_existing_error=True,
    )


async def _find_job_ids_between_users(db: AsyncSession, user_a: UUID, user_b: UUID) -> set[UUID]:
    approval_jobs = (
        await db.scalars(
            select(Job.job_id)
            .join(JobApproval, JobApproval.job_id == Job.job_id)
            .join(Worker, Worker.worker_id == JobApproval.worker_id)
            .where(
                or_(
                    and_(Job.sender_user_id == user_a, or_(JobApproval.approver_user_id == user_b, Worker.owner_user_id == user_b)),
                    and_(Job.sender_user_id == user_b, or_(JobApproval.approver_user_id == user_a, Worker.owner_user_id == user_a)),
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


# ---------------------------------------------------------------------------
# Transaction context for external services (worker_service, friend_service)
# ---------------------------------------------------------------------------


class JobTransitionContext:
    """Collects deferred RustFS reclamation prefixes until the enclosing DB commit succeeds."""

    def __init__(self, db: AsyncSession, storage: StorageService | None) -> None:
        self._db = db
        self._storage = storage
        self._prefixes: list[str] = []

    async def commit_and_reclaim(self) -> None:
        """Commit DB changes first, then best-effort reclaim queued RustFS prefixes."""
        await self._db.commit()
        prefixes, self._prefixes = self._prefixes, []
        await reclaim_job_prefixes(self._storage, prefixes)

    async def stop_active_jobs_for_worker(self, worker: Worker, *, now: datetime) -> None:
        jobs = list(
            (
                await self._db.scalars(
                    select(Job)
                    .join(JobWorker, JobWorker.job_id == Job.job_id)
                    .where(JobWorker.worker_id == worker.worker_id, Job.status.in_(("approved", "running")))
                    .order_by(Job.created_at.asc())
                    .with_for_update(of=(Job,))
                )
            ).all()
        )
        seen_job_ids: set[UUID] = set()
        for job in jobs:
            if job.job_id in seen_job_ids:
                continue
            seen_job_ids.add(job.job_id)
            self._prefixes.extend(
                await cancel_sibling_workers(
                    self._db,
                    job,
                    trigger_worker_id=worker.worker_id,
                    terminal_job_status="stopped",
                    reason=f"Provider disabled sharing on worker '{worker.worker_name}'; job stopped.",
                    now=now,
                    event_type="kill_switch_stopped",
                    mark_trigger_status="cancelling" if job.status == "running" else "stopped",
                )
            )

    async def reconcile_worker_jobs(self, worker: Worker, *, now: datetime, reason: str) -> None:
        rows = (
            await self._db.execute(
                select(Job, JobWorker)
                .join(JobWorker, JobWorker.job_id == Job.job_id)
                .where(
                    JobWorker.worker_id == worker.worker_id,
                    or_(
                        Job.status == "running",
                        and_(Job.status.in_(("stopped", "failed")), JobWorker.finished_at.is_(None)),
                    ),
                )
                .order_by(Job.created_at.asc())
                .with_for_update(of=(Job, JobWorker))
            )
        ).all()
        seen_job_ids: set[UUID] = set()
        for job, job_worker in rows:
            if job.job_id in seen_job_ids:
                continue
            seen_job_ids.add(job.job_id)
            meta = read_runtime_metadata(job)
            if bool(meta.get("execution_finalized", False)) or str(worker.worker_id) in finalized_workers_map(meta):
                if job_worker.finished_at is None:
                    job_worker.status = job.status if job.status in {"completed", "failed", "stopped"} else "failed"
                    job_worker.finished_at = now
                continue
            self._prefixes.extend(
                await reconcile_job_for_lost_worker(
                    self._db,
                    job,
                    worker_id=worker.worker_id,
                    now=now,
                    running_reason=reason,
                    non_running_failed_reason=reason,
                    non_running_stopped_reason=reason,
                )
            )

    async def cancel_unclaimed_jobs_between_users(self, user_a: UUID, user_b: UUID) -> None:
        affected_job_ids = await _find_job_ids_between_users(self._db, user_a, user_b)
        if not affected_job_ids:
            return
        now = datetime.now(UTC)
        jobs = list(
            (
                await self._db.scalars(
                    select(Job)
                    .where(
                        Job.job_id.in_(affected_job_ids),
                        Job.status.in_((*PRE_APPROVAL_JOB_STATUSES, "approved")),
                    )
                    .order_by(Job.job_id.asc())
                    .with_for_update()
                )
            ).all()
        )
        for job in jobs:
            approvals, job_workers = await lock_job_children(self._db, job.job_id)
            self._prefixes.append(
                terminate_unclaimed_job(
                    self._db,
                    job,
                    approvals,
                    job_workers,
                    terminal_status="rejected",
                    reason="Friendship removed; queued job cancelled.",
                    error_message="Friendship removed before execution.",
                    event_type="job_rejected",
                    now=now,
                    preserve_existing_error=True,
                    reject_all_approvals=True,
                    preserve_approval_decided_at=True,
                    event_worker_id=job_workers[0].worker_id if job_workers else None,
                )
            )


@asynccontextmanager
async def job_transaction(
    db: AsyncSession,
    storage: StorageService | None,
) -> AsyncIterator[JobTransitionContext]:
    """Run job transitions atomically: commits DB first, then reclaims RustFS prefixes."""
    ctx = JobTransitionContext(db, storage)
    yield ctx
    await ctx.commit_and_reclaim()


# ---------------------------------------------------------------------------
# Requester & approver lifecycle operations
# ---------------------------------------------------------------------------


async def create_job(
    db: AsyncSession,
    current_user: User,
    payload: JobCreateRequest,
    *,
    timeout_seconds: int,
    storage: StorageService,
    max_archive_size_bytes: int | None = None,
) -> JobCreateResponse:
    """Validate peer trust + worker liveness/VRAM, queue pending job, and return upload URL."""
    sender_user_id, sender_name = current_user.user_id, current_user.name
    job_name = payload.job_name.strip()
    if not job_name:
        raise JobServiceError(status_code=422, message="job_name cannot be blank.", code="VALIDATION_ERROR", field="job_name")
    max_bytes = max_archive_size_bytes or get_settings().max_archive_size_bytes
    if payload.archive_size_bytes > max_bytes:
        raise JobServiceError(
            status_code=422,
            message=f"archive_size_bytes exceeds maximum allowed size ({max_bytes} bytes).",
            code="VALIDATION_ERROR",
            field="archive_size_bytes",
        )

    entry_file = validate_relative_path(payload.entry_file, "entry_file", require_py=True)
    requirements_file = (
        validate_relative_path(payload.requirements_file, "requirements_file")
        if payload.requirements_file and payload.requirements_file.strip()
        else None
    )
    archive_filename = validate_archive_filename(payload.archive_filename)
    archive_sha256 = validate_sha256(payload.archive_sha256, "archive_sha256")
    target_worker_ids, target_field = resolve_target_worker_ids(payload)
    min_vram_mb = extract_min_vram_mb(payload.configuration)

    job_id = uuid4()
    storage_key = f"jobs/{job_id}/input/{archive_filename}"
    await asyncio.to_thread(storage.ensure_bucket_exists)
    upload_url = await asyncio.to_thread(storage.generate_presigned_put_url, storage_key, expires_in=900)

    worker_by_id = await _lock_and_validate_job_targets(
        db,
        sender_user_id,
        target_worker_ids,
        field_name=target_field,
        min_vram_mb=min_vram_mb,
        now=datetime.now(UTC),
        timeout_seconds=timeout_seconds,
    )
    config = dict(payload.configuration or {})
    config["ddp_backend"] = payload.ddp_backend
    job = Job(
        job_id=job_id,
        sender_user_id=sender_user_id,
        job_name=job_name,
        entry_file=entry_file,
        requirements_file=requirements_file,
        configuration=config,
        runtime_metadata={
            "archive_filename": archive_filename,
            "archive_sha256": archive_sha256,
            "archive_size_bytes": payload.archive_size_bytes,
            "upload_verified": False,
        },
        training_mode=payload.training_mode,
        world_size=len(target_worker_ids),
        status="pending" if payload.training_mode == "single" else "pending_approval",
    )
    db.add(job)
    await db.flush()
    db.add_all(
        [
            *[
                JobApproval(job_id=job_id, worker_id=wid, approver_user_id=worker_by_id[wid].owner_user_id, decision="pending")
                for wid in target_worker_ids
            ],
            *[JobWorker(job_id=job_id, worker_id=wid, worker_rank=idx, status="pending") for idx, wid in enumerate(target_worker_ids)],
            Artifact(
                job_id=job_id,
                worker_id=None,
                artifact_name=archive_filename,
                artifact_type="input_archive",
                storage_key=storage_key,
                file_hash=archive_sha256,
                size_bytes=payload.archive_size_bytes,
            ),
            JobEvent(
                job_id=job_id,
                worker_id=target_worker_ids[0],
                event_type="job_created",
                message=(
                    f"Job '{job_name}' ({payload.training_mode}, world_size={len(target_worker_ids)}) "
                    f"created by {sender_name}; awaiting archive upload."
                ),
            ),
        ]
    )
    await db.commit()
    await db.refresh(job)
    detail = await load_job_detail(db, job, viewer_user_id=sender_user_id)
    return JobCreateResponse(job=detail, upload_url=upload_url, storage_key=storage_key)


async def verify_job_input_upload(
    db: AsyncSession,
    current_user: User,
    job_id: UUID,
    *,
    storage: StorageService,
    max_archive_size_bytes: int | None = None,
) -> JobDetailResponse:
    """Verify input archive presence and SHA-256 checksum inside RustFS off the event loop."""
    caller_user_id = current_user.user_id
    peek_job = await db.scalar(select(Job).where(Job.job_id == job_id))
    if peek_job is None:
        raise JobServiceError(status_code=404, message="Training job not found.", code="JOB_NOT_FOUND")
    if peek_job.sender_user_id != caller_user_id:
        raise JobServiceError(status_code=403, message="Only the job sender can confirm upload completion.", code="FORBIDDEN")
    if peek_job.status not in PRE_APPROVAL_JOB_STATUSES:
        raise JobServiceError(status_code=409, message="Upload confirmation is only allowed while the job is pending.", code="JOB_NOT_PENDING")

    input_artifact = await db.scalar(
        select(Artifact).where(Artifact.job_id == peek_job.job_id, Artifact.artifact_type == "input_archive")
    )
    if input_artifact is None:
        raise JobServiceError(status_code=404, message="Input archive metadata missing for this job.", code="INPUT_ARCHIVE_MISSING")

    max_bytes = max_archive_size_bytes or get_settings().max_archive_size_bytes
    artifact_storage_key, artifact_file_hash, artifact_size_bytes = (
        input_artifact.storage_key,
        input_artifact.file_hash,
        input_artifact.size_bytes,
    )
    await db.rollback()

    try:
        verification = await asyncio.to_thread(
            storage.verify_object_sha256,
            artifact_storage_key,
            artifact_file_hash,
            max_size_bytes=max_bytes,
        )
    except StorageServiceError as exc:
        if exc.status_code == 404:
            raise JobServiceError(status_code=400, message="Input archive has not been uploaded to storage yet.", code="INPUT_ARCHIVE_NOT_UPLOADED") from exc
        if exc.status_code == 413:
            await reclaim_job_prefixes(storage, [artifact_storage_key])
        raise

    if not verification.matches:
        await reclaim_job_prefixes(storage, [artifact_storage_key])
        raise JobServiceError(
            status_code=409,
            message=f"Uploaded archive SHA-256 mismatch: expected {verification.expected_sha256}, got {verification.actual_sha256}.",
            code="HASH_MISMATCH",
        )
    if verification.size_bytes != artifact_size_bytes:
        await reclaim_job_prefixes(storage, [artifact_storage_key])
        raise JobServiceError(
            status_code=409,
            message=f"Uploaded archive size mismatch: expected {artifact_size_bytes} bytes, got {verification.size_bytes}.",
            code="SIZE_MISMATCH",
        )

    job = await db.scalar(select(Job).where(Job.job_id == job_id).with_for_update())
    if job is None:
        raise JobServiceError(status_code=404, message="Training job not found.", code="JOB_NOT_FOUND")
    if job.status not in PRE_APPROVAL_JOB_STATUSES:
        raise JobServiceError(status_code=409, message="Upload confirmation is only allowed while the job is pending.", code="JOB_NOT_PENDING")

    now = datetime.now(UTC)

    def _mark_verified(meta: dict[str, Any]) -> None:
        meta["upload_verified"] = True
        meta["upload_verified_at"] = now.isoformat()

    mutate_runtime_metadata(job, _mark_verified)
    db.add(
        JobEvent(
            job_id=job.job_id,
            worker_id=None,
            event_type="upload_verified",
            message=f"Input archive verified ({verification.size_bytes} bytes, sha256={verification.actual_sha256[:12]}...).",
        )
    )
    await db.commit()
    await db.refresh(job)
    return await load_job_detail(db, job, viewer_user_id=caller_user_id)


async def respond_to_job_approval(
    db: AsyncSession,
    current_user: User,
    job_id: UUID,
    decision: RespondDecision,
    *,
    approval_id: UUID | None = None,
    worker_id: UUID | None = None,
    timeout_seconds: int | None = None,
    storage: StorageService | None = None,
) -> JobDetailResponse:
    """Approve or reject pending owned approvals on a job, enforcing all-peer DDP quorum."""
    caller_user_id, caller_name = current_user.user_id, current_user.name

    peek_job = await db.scalar(select(Job).where(Job.job_id == job_id))
    if peek_job is None:
        raise JobServiceError(status_code=404, message="Training job not found.", code="JOB_NOT_FOUND")
    peek_approvals = list(
        (await db.scalars(select(JobApproval).where(JobApproval.job_id == peek_job.job_id).order_by(JobApproval.approval_id.asc()))).all()
    )
    if not peek_approvals:
        raise JobServiceError(status_code=404, message="Approval record not found for this job.", code="APPROVAL_NOT_FOUND")

    if decision == "approved":
        await _lock_friendships_sorted(db, peek_job.sender_user_id, [item.approver_user_id for item in peek_approvals])
    worker_by_id = await _lock_workers_sorted(db, [item.worker_id for item in peek_approvals])
    job = await db.scalar(select(Job).where(Job.job_id == job_id).with_for_update())
    approvals, job_workers = await lock_job_children(db, job_id)
    if job is None or not approvals:
        raise JobServiceError(status_code=404, message="Training job or approval record not found.", code="JOB_NOT_FOUND")

    caller_approvals = [a for a in approvals if a.approver_user_id == caller_user_id]
    if not caller_approvals:
        raise JobServiceError(status_code=403, message="Only the target worker owner may approve or reject this job.", code="FORBIDDEN")

    if approval_id is not None or worker_id is not None:
        matched = next(
            (
                item
                for item in approvals
                if (approval_id is None or item.approval_id == approval_id)
                and (worker_id is None or item.worker_id == worker_id)
            ),
            None,
        )
        if matched is None:
            raise JobServiceError(status_code=404, message="Matching approval record not found for this job.", code="APPROVAL_NOT_FOUND")
        if matched.approver_user_id != caller_user_id:
            raise JobServiceError(status_code=403, message="Only the target worker owner may respond to that approval.", code="FORBIDDEN")
        scoped_approvals = [matched]
    else:
        scoped_approvals = caller_approvals

    pending_targets = [a for a in scoped_approvals if a.decision == "pending"]
    if job.status not in PRE_APPROVAL_JOB_STATUSES or not pending_targets:
        raise JobServiceError(status_code=409, message="This job has already been decided or cancelled.", code="JOB_NOT_PENDING")

    now = datetime.now(UTC)
    prefixes_to_clean: list[str] = []

    if decision == "rejected":
        prefixes_to_clean.append(
            terminate_unclaimed_job(
                db,
                job,
                approvals,
                job_workers,
                terminal_status="rejected",
                reason=f"Rejected by {caller_name}.",
                event_type="job_rejected",
                now=now,
                preserve_approval_decided_at=False,
                event_worker_id=pending_targets[0].worker_id,
            )
        )
    else:
        if not bool(read_runtime_metadata(job).get("upload_verified", False)):
            raise JobServiceError(status_code=409, message="Input archive upload has not been verified yet.", code="INPUT_UPLOAD_NOT_VERIFIED")
        effective_timeout = timeout_seconds if timeout_seconds is not None else get_settings().worker_heartbeat_timeout_seconds
        for target_approval in pending_targets:
            caller_worker = worker_by_id.get(target_approval.worker_id)
            if caller_worker is None or not caller_worker.sharing_enabled:
                raise JobServiceError(status_code=409, message="Worker must have GPU sharing enabled before approving a job.", code="SHARING_DISABLED")
            if not is_worker_online(caller_worker, now, effective_timeout):
                raise JobServiceError(status_code=409, message="Target worker is currently offline.", code="WORKER_UNAVAILABLE")

        for target_approval in pending_targets:
            target_approval.decision = "approved"
            target_approval.decided_at = now

        approved_count = sum(1 for item in approvals if item.decision == "approved")
        total_count = len(approvals)
        if approved_count < total_count:
            job.status = "pending_approval"
            db.add(
                JobEvent(
                    job_id=job.job_id,
                    worker_id=pending_targets[0].worker_id,
                    event_type="peer_approved",
                    message=f"Peer approved ({approved_count}/{total_count}) — waiting for remaining peers.",
                )
            )
        else:
            for jw in job_workers:
                peer_worker = worker_by_id.get(jw.worker_id)
                if peer_worker is None or not peer_worker.sharing_enabled:
                    raise JobServiceError(status_code=409, message="All assigned workers must keep GPU sharing enabled to launch.", code="SHARING_DISABLED")
                if not is_worker_online(peer_worker, now, effective_timeout):
                    raise JobServiceError(
                        status_code=409,
                        message=f"Assigned worker '{peer_worker.worker_name}' went offline before quorum was reached.",
                        code="WORKER_UNAVAILABLE",
                    )
            for jw in job_workers:
                jw.status = "assigned"
            if job.training_mode == "distributed":
                rank0_jw = min(job_workers, key=lambda item: item.worker_rank)
                master_addr, master_port = await _allocate_ddp_rendezvous(db, job, worker_by_id[rank0_jw.worker_id])
                event_msg = f"All {total_count} peers approved; DDP rendezvous assigned at {master_addr}:{master_port}."
            else:
                event_msg = f"Approved by {caller_name}; queued for worker execution."
            job.status = "approved"
            db.add(JobEvent(job_id=job.job_id, worker_id=pending_targets[0].worker_id, event_type="job_approved", message=event_msg))

    await db.commit()
    await reclaim_job_prefixes(storage, prefixes_to_clean)
    await db.refresh(job)
    return await load_job_detail(db, job, viewer_user_id=caller_user_id)


async def stop_job(
    db: AsyncSession,
    current_user: User,
    job_id: UUID,
    *,
    storage: StorageService | None = None,
) -> JobDetailResponse:
    """Stop a pending, approved, or running job cleanly by requester or any approver."""
    caller_user_id, caller_name = current_user.user_id, current_user.name
    assigned_worker_ids = list((await db.scalars(select(JobWorker.worker_id).where(JobWorker.job_id == job_id))).all())
    await _lock_workers_sorted(db, assigned_worker_ids)
    job, _approval = await get_job_for_participant(db, job_id, caller_user_id, for_update=True)
    if job.status not in STOPPABLE_JOB_STATUSES:
        raise JobServiceError(status_code=409, message=f"Job in status '{job.status}' cannot be stopped.", code="JOB_ALREADY_TERMINAL")

    was_running = job.status == "running"
    prefixes_to_clean = await cancel_sibling_workers(
        db,
        job,
        trigger_worker_id=None,
        terminal_job_status="stopped",
        reason=f"Stop requested by {caller_name}.",
        now=datetime.now(UTC),
        event_type="stop_requested",
        set_error_message=not was_running,
    )
    await db.commit()
    await reclaim_job_prefixes(storage, prefixes_to_clean)
    await db.refresh(job)
    return await load_job_detail(db, job, viewer_user_id=caller_user_id)
