"""Canonical job state machine: locking, transitions, DDP quorum, and deferred S3 reclamation."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
import logging
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.artifact import Artifact
from app.models.friendship import Friendship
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
from app.services.job_ddp_quorum import (
    allocate_ddp_rendezvous,
    apply_approval_quorum_or_reject,
    cancel_sibling_workers,
    lock_and_validate_job_targets,
    lock_friendships_sorted,
    lock_job_children,
    lock_workers_sorted,
    reclaim_prefixes_for_finished_job,
    reconcile_job_for_lost_worker,
    scope_pending_approvals,
    terminate_unclaimed_job,
)
from app.services.job_hydration import (
    get_job_for_participant,
    load_job_detail,
    resolve_resume_checkpoint as _resolve_resume_meta,
)
from app.services.job_validation import (
    ACTIVE_JOB_STATUSES,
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
    "allocate_ddp_rendezvous",
    "apply_approval_quorum_or_reject",
    "cancel_sibling_workers",
    "create_job",
    "find_accepted_friendship",
    "job_transaction",
    "lock_job_children",
    "reclaim_job_prefixes",
    "reclaim_prefixes_for_finished_job",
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
    resume_meta = await _resolve_resume_meta(db, sender_user_id, payload)

    job_id = uuid4()
    storage_key = f"jobs/{job_id}/input/{archive_filename}"
    await asyncio.to_thread(storage.ensure_bucket_exists)
    upload_url = await asyncio.to_thread(storage.generate_presigned_put_url, storage_key, expires_in=900)

    worker_by_id = await lock_and_validate_job_targets(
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
    runtime_metadata: dict[str, Any] = {
        "archive_filename": archive_filename,
        "archive_sha256": archive_sha256,
        "archive_size_bytes": payload.archive_size_bytes,
        "upload_verified": False,
    }
    if resume_meta is not None:
        runtime_metadata["resume"] = resume_meta
    job = Job(
        job_id=job_id,
        sender_user_id=sender_user_id,
        job_name=job_name,
        entry_file=entry_file,
        requirements_file=requirements_file,
        configuration=config,
        runtime_metadata=runtime_metadata,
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
        await lock_friendships_sorted(db, peek_job.sender_user_id, [item.approver_user_id for item in peek_approvals])
    worker_by_id = await lock_workers_sorted(db, [item.worker_id for item in peek_approvals])
    job = await db.scalar(select(Job).where(Job.job_id == job_id).with_for_update())
    approvals, job_workers = await lock_job_children(db, job_id)
    if job is None or not approvals:
        raise JobServiceError(status_code=404, message="Training job or approval record not found.", code="JOB_NOT_FOUND")

    scoped_approvals = scope_pending_approvals(
        approvals,
        caller_user_id,
        approval_id=approval_id,
        worker_id=worker_id,
    )

    pending_targets = [a for a in scoped_approvals if a.decision == "pending"]
    if job.status not in PRE_APPROVAL_JOB_STATUSES or not pending_targets:
        raise JobServiceError(status_code=409, message="This job has already been decided or cancelled.", code="JOB_NOT_PENDING")

    now = datetime.now(UTC)
    effective_timeout = (
        timeout_seconds if timeout_seconds is not None else get_settings().worker_heartbeat_timeout_seconds
    )
    prefixes_to_clean = await apply_approval_quorum_or_reject(
        db,
        job,
        approvals,
        job_workers,
        pending_targets,
        worker_by_id,
        decision=decision,
        caller_name=caller_name,
        effective_timeout=effective_timeout,
        now=now,
    )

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
    await lock_workers_sorted(db, assigned_worker_ids)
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
