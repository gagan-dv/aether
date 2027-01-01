"""Requester, approver, and cross-service job lifecycle transitions."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.artifact import Artifact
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
from app.services.job_lifecycle._hydration import authorize_job_participant, load_job_detail
from app.services.job_lifecycle._locks import (
    lock_and_validate_job_targets,
    lock_friendships_sorted,
    lock_job_children,
    lock_job_for_participant,
    lock_workers_sorted,
)
from app.services.job_lifecycle._metadata import (
    JobRuntimeMetadata,
    ResumeCheckpoint,
    read_metadata,
    write_metadata,
)
from app.services.job_lifecycle._quorum import (
    SiblingCancelSpec,
    UnclaimedTermination,
    apply_approval_quorum_or_reject,
    cancel_sibling_workers,
    reconcile_job_for_lost_worker,
    scope_pending_approvals,
    terminate_unclaimed_job,
)
from app.services.job_lifecycle._storage_keys import (
    ARTIFACT_TYPE_CHECKPOINT,
    ARTIFACT_TYPE_INPUT,
    ARTIFACT_TYPE_OUTPUT,
    CHECKPOINT_LATEST_NAME,
    job_input_key,
    reclaim_job_object,
    reclaim_job_prefixes,
)
from app.services.job_lifecycle._validation import (
    PRE_APPROVAL_JOB_STATUSES,
    STOPPABLE_JOB_STATUSES,
    JobServiceError,
    draining_job_predicate,
    extract_min_vram_mb,
    extract_timeout_seconds,
    resolve_target_worker_ids,
    validate_archive_filename,
    validate_relative_path,
    validate_sha256,
    validate_transfer_base_url,
)
from app.services.storage_service import StorageService, StorageServiceError


async def resolve_resume_checkpoint(
    db: AsyncSession,
    caller_user_id: UUID,
    *,
    resume_from_artifact_id: UUID | None = None,
    resume_from_job_id: UUID | None = None,
) -> ResumeCheckpoint | None:
    """Validate and resolve optional checkpoint metadata from explicit artifact/job UUIDs."""
    if resume_from_artifact_id is None and resume_from_job_id is None:
        return None

    artifact: Artifact | None = None
    if resume_from_artifact_id is not None:
        artifact = await db.scalar(
            select(Artifact).where(
                Artifact.artifact_id == resume_from_artifact_id,
                Artifact.artifact_type.in_((ARTIFACT_TYPE_CHECKPOINT, ARTIFACT_TYPE_OUTPUT)),
            )
        )
        if artifact is None:
            raise JobServiceError(
                status_code=404,
                message="Resume checkpoint artifact not found.",
                code="CHECKPOINT_NOT_FOUND",
                field="resume_from_artifact_id",
            )
        src_job = await authorize_job_participant(db, artifact.job_id, caller_user_id)
        if resume_from_job_id is not None and src_job.job_id != resume_from_job_id:
            raise JobServiceError(
                status_code=422,
                message="resume_from_artifact_id does not belong to resume_from_job_id.",
                code="VALIDATION_ERROR",
                field="resume_from_artifact_id",
            )
    else:
        assert resume_from_job_id is not None
        src_job = await authorize_job_participant(db, resume_from_job_id, caller_user_id)
        candidates = list(
            (
                await db.scalars(
                    select(Artifact)
                    .where(
                        Artifact.job_id == src_job.job_id,
                        Artifact.artifact_type.in_((ARTIFACT_TYPE_CHECKPOINT, ARTIFACT_TYPE_OUTPUT)),
                    )
                    .order_by(Artifact.uploaded_at.desc())
                )
            ).all()
        )
        artifact = (
            next((i for i in candidates if i.artifact_type == ARTIFACT_TYPE_CHECKPOINT and i.artifact_name.endswith(CHECKPOINT_LATEST_NAME)), None)
            or next((i for i in candidates if i.artifact_type == ARTIFACT_TYPE_CHECKPOINT), None)
            or next((i for i in candidates if i.artifact_name.lower().endswith(".pt")), None)
        )
        if artifact is None:
            raise JobServiceError(
                status_code=404,
                message="No checkpoint (.pt) artifact found for the specified source job.",
                code="CHECKPOINT_NOT_FOUND",
                field="resume_from_job_id",
            )

    if read_metadata(src_job).artifacts_expired_at:
        raise JobServiceError(
            status_code=409,
            message="The referenced checkpoint artifact has expired past retention policy.",
            code="CHECKPOINT_EXPIRED",
        )

    return ResumeCheckpoint(
        artifact_id=str(artifact.artifact_id),
        source_job_id=str(src_job.job_id),
        artifact_name=artifact.artifact_name,
        storage_key=artifact.storage_key,
        file_hash=artifact.file_hash,
        size_bytes=artifact.size_bytes,
    )


async def _find_job_ids_between_users(db: AsyncSession, user_a: UUID, user_b: UUID) -> set[UUID]:
    approval_jobs = (
        await db.scalars(
            select(Job.job_id)
            .join(JobApproval, JobApproval.job_id == Job.job_id)
            .join(Worker, Worker.worker_id == JobApproval.worker_id)
            .where(
                or_(
                    and_(
                        Job.sender_user_id == user_a,
                        or_(JobApproval.approver_user_id == user_b, Worker.owner_user_id == user_b),
                    ),
                    and_(
                        Job.sender_user_id == user_b,
                        or_(JobApproval.approver_user_id == user_a, Worker.owner_user_id == user_a),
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
        # UniqueConstraint(job_id, worker_id) guarantees distinct Job rows; lock in job_id order.
        jobs = list(
            (
                await self._db.scalars(
                    select(Job)
                    .join(JobWorker, JobWorker.job_id == Job.job_id)
                    .where(
                        JobWorker.worker_id == worker.worker_id,
                        Job.status.in_(("approved", "running")),
                    )
                    .order_by(Job.job_id.asc())
                    .with_for_update(of=(Job,))
                )
            ).all()
        )
        for job in jobs:
            self._prefixes.extend(
                await cancel_sibling_workers(
                    self._db,
                    job,
                    SiblingCancelSpec.sharing_disabled(worker),
                    now=now,
                )
            )

    async def reconcile_worker_jobs(self, worker: Worker, *, now: datetime, reason: str) -> None:
        # Lock Job rows only in canonical job_id order so lock_job_children always acquires JobApproval -> JobWorker.
        jobs = list(
            (
                await self._db.scalars(
                    select(Job)
                    .join(JobWorker, JobWorker.job_id == Job.job_id)
                    .where(
                        JobWorker.worker_id == worker.worker_id,
                        JobWorker.finished_at.is_(None),
                        draining_job_predicate(),
                    )
                    .order_by(Job.job_id.asc())
                    .with_for_update(of=(Job,))
                )
            ).all()
        )
        for job in jobs:
            meta = read_metadata(job)
            if meta.execution_finalized or meta.finalized_workers.get(str(worker.worker_id)):
                _approvals, job_workers = await lock_job_children(self._db, job.job_id)
                for jw in job_workers:
                    if jw.worker_id == worker.worker_id and jw.finished_at is None:
                        jw.status = (
                            job.status
                            if job.status in {"completed", "failed", "stopped"}
                            else "failed"
                        )
                        jw.finished_at = now
                continue
            self._prefixes.extend(
                await reconcile_job_for_lost_worker(
                    self._db,
                    job,
                    worker_id=worker.worker_id,
                    now=now,
                    failed_reason=reason,
                )
            )

    async def reconcile_orphaned_claims(
        self,
        worker: Worker,
        *,
        active_job_id: UUID | None,
        now: datetime,
        grace_seconds: int = 30,
    ) -> None:
        cutoff = now - timedelta(seconds=grace_seconds)
        conditions = [
            JobWorker.worker_id == worker.worker_id,
            JobWorker.status == "running",
            JobWorker.finished_at.is_(None),
            JobWorker.started_at.is_not(None),
            JobWorker.started_at <= cutoff,
            Job.status == "running",
        ]
        if active_job_id is not None:
            conditions.append(Job.job_id != active_job_id)
        orphan_jobs = list(
            (
                await self._db.scalars(
                    select(Job)
                    .join(JobWorker, JobWorker.job_id == Job.job_id)
                    .where(*conditions)
                    .order_by(Job.job_id.asc())
                    .with_for_update(of=(Job,))
                )
            ).all()
        )
        for job in orphan_jobs:
            self._prefixes.extend(
                await reconcile_job_for_lost_worker(
                    self._db,
                    job,
                    worker_id=worker.worker_id,
                    now=now,
                    failed_reason="Worker heartbeat reported no matching active job past claim grace window.",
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
                    UnclaimedTermination(
                        terminal_status="rejected",
                        reason="Friendship removed; queued job cancelled.",
                        error_message="Friendship removed before execution.",
                        event_type="job_rejected",
                        preserve_existing_error=True,
                        reject_all_approvals=True,
                        event_worker_id=job_workers[0].worker_id if job_workers else None,
                    ),
                    now=now,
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
    extract_timeout_seconds(payload.configuration)
    resume_meta = await resolve_resume_checkpoint(
        db,
        sender_user_id,
        resume_from_artifact_id=payload.resume_from_artifact_id,
        resume_from_job_id=payload.resume_from_job_id,
    )
    # Release any implicit DB transaction before performing network I/O.
    await db.rollback()

    import secrets

    job_id = uuid4()
    transfer_base_url = validate_transfer_base_url(payload.transfer_base_url)
    transfer_token: str | None = None
    upload_url: str | None = None
    if transfer_base_url is not None:
        transfer_token = secrets.token_urlsafe(32)
        storage_key = f"p2p://{job_id}/input/{archive_filename}"
    else:
        storage_key = job_input_key(job_id, archive_filename)
        await asyncio.to_thread(storage.ensure_bucket_exists)
        upload_url = await asyncio.to_thread(storage.generate_presigned_put_url, storage_key, expires_in=900)

    worker_by_id = await lock_and_validate_job_targets(
        db, sender_user_id, target_worker_ids,
        field_name=target_field, min_vram_mb=min_vram_mb,
        now=datetime.now(UTC), timeout_seconds=timeout_seconds,
    )
    config = dict(payload.configuration or {})
    config["ddp_backend"] = payload.ddp_backend
    now_iso = datetime.now(UTC).isoformat() if transfer_base_url is not None else None
    meta = JobRuntimeMetadata(
        upload_verified=(transfer_base_url is not None),
        upload_verified_at=now_iso,
        archive_filename=archive_filename,
        archive_sha256=archive_sha256,
        archive_size_bytes=payload.archive_size_bytes,
        transfer_base_url=transfer_base_url,
        transfer_token=transfer_token,
        resume=resume_meta,
    )
    job = Job(
        job_id=job_id,
        sender_user_id=sender_user_id,
        job_name=job_name,
        entry_file=entry_file,
        requirements_file=requirements_file,
        configuration=config,
        runtime_metadata=meta.to_dict(),
        training_mode=payload.training_mode,
        world_size=len(target_worker_ids),
        status="pending" if payload.training_mode == "single" else "pending_approval",
    )
    db.add(job)
    await db.flush()
    created_msg = (
        f"Job '{job_name}' ({payload.training_mode}, world_size={len(target_worker_ids)}) created by {sender_name}; ready for peer approval (P2P mesh transfer)."
        if transfer_base_url is not None
        else f"Job '{job_name}' ({payload.training_mode}, world_size={len(target_worker_ids)}) created by {sender_name}; awaiting archive upload."
    )
    db.add_all(
        [
            *[JobApproval(job_id=job_id, worker_id=wid, approver_user_id=worker_by_id[wid].owner_user_id, decision="pending") for wid in target_worker_ids],
            *[JobWorker(job_id=job_id, worker_id=wid, worker_rank=idx, status="pending") for idx, wid in enumerate(target_worker_ids)],
            Artifact(job_id=job_id, worker_id=None, artifact_name=archive_filename, artifact_type=ARTIFACT_TYPE_INPUT, storage_key=storage_key, file_hash=archive_sha256, size_bytes=payload.archive_size_bytes),
            JobEvent(job_id=job_id, worker_id=target_worker_ids[0], event_type="job_created", message=created_msg),
        ]
    )
    await db.commit()
    await db.refresh(job)
    detail = await load_job_detail(db, job, viewer_user_id=sender_user_id)
    return JobCreateResponse(
        job=detail,
        upload_url=upload_url,
        storage_key=storage_key,
        transfer_base_url=transfer_base_url,
        transfer_token=transfer_token,
    )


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
    if read_metadata(peek_job).upload_verified:
        return await load_job_detail(db, peek_job, viewer_user_id=caller_user_id)

    input_artifact = await db.scalar(
        select(Artifact).where(
            Artifact.job_id == peek_job.job_id,
            Artifact.artifact_type == ARTIFACT_TYPE_INPUT,
        )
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
            await reclaim_job_object(storage, artifact_storage_key)
        raise

    if not verification.matches:
        await reclaim_job_object(storage, artifact_storage_key)
        raise JobServiceError(
            status_code=409,
            message=f"Uploaded archive SHA-256 mismatch: expected {verification.expected_sha256}, got {verification.actual_sha256}.",
            code="HASH_MISMATCH",
        )
    if verification.size_bytes != artifact_size_bytes:
        await reclaim_job_object(storage, artifact_storage_key)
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

    meta = read_metadata(job)
    if meta.upload_verified:
        await db.commit()
        return await load_job_detail(db, job, viewer_user_id=caller_user_id)
    meta.upload_verified = True
    meta.upload_verified_at = datetime.now(UTC).isoformat()
    write_metadata(job, meta)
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
    peek_approvals = list((await db.scalars(select(JobApproval).where(JobApproval.job_id == peek_job.job_id).order_by(JobApproval.approval_id.asc()))).all())
    if not peek_approvals:
        raise JobServiceError(status_code=404, message="Approval record not found for this job.", code="APPROVAL_NOT_FOUND")

    # Pre-check caller authorization and job state BEFORE locking friendships so non-participants
    # cannot probe third-party friendships and retries on decided jobs return 409 JOB_NOT_PENDING.
    peek_scoped = scope_pending_approvals(
        peek_approvals,
        caller_user_id,
        approval_id=approval_id,
        worker_id=worker_id,
    )
    if peek_job.status not in PRE_APPROVAL_JOB_STATUSES or not any(
        a.decision == "pending" for a in peek_scoped
    ):
        raise JobServiceError(
            status_code=409,
            message="This job has already been decided or cancelled.",
            code="JOB_NOT_PENDING",
        )

    if decision == "approved":
        await lock_friendships_sorted(
            db, peek_job.sender_user_id, [item.approver_user_id for item in peek_approvals]
        )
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
        now=datetime.now(UTC),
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
    # Invariant: JobWorker membership is immutable after job creation, so pre-locking assigned workers stays complete.
    assigned_worker_ids = list((await db.scalars(select(JobWorker.worker_id).where(JobWorker.job_id == job_id))).all())
    await lock_workers_sorted(db, assigned_worker_ids)
    job, _approvals, _job_workers = await lock_job_for_participant(db, job_id, caller_user_id)
    if job.status not in STOPPABLE_JOB_STATUSES:
        raise JobServiceError(status_code=409, message=f"Job in status '{job.status}' cannot be stopped.", code="JOB_ALREADY_TERMINAL")

    prefixes_to_clean = await cancel_sibling_workers(
        db,
        job,
        SiblingCancelSpec.stop_requested(caller_name),
        now=datetime.now(UTC),
    )
    await db.commit()
    await reclaim_job_prefixes(storage, prefixes_to_clean)
    await db.refresh(job)
    return await load_job_detail(db, job, viewer_user_id=caller_user_id)
