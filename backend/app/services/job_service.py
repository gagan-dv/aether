"""Job orchestration: submission, upload verification, DDP quorum approvals, and cancellation."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import select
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
from app.services.job_ddp import (
    PENDING_APPROVAL_JOB_STATUSES,
    allocate_ddp_rendezvous,
    extract_min_vram_mb,
    lock_and_validate_job_targets,
    lock_friendships_sorted,
    resolve_target_worker_ids,
)
from app.services.job_execution import (
    append_worker_events,
    claim_next_worker_job,
    complete_worker_job,
    presign_job_output_artifact,
)
from app.services.job_lifecycle import cancel_sibling_workers, cleanup_job_prefixes
from app.services.job_queries import (
    TERMINAL_JOB_STATUSES,
    JobServiceError,
    get_job_detail,
    get_job_for_participant,
    list_job_events_feed,
    list_jobs_for_user,
    load_job_detail,
    validate_archive_filename,
    validate_relative_path,
    validate_sha256,
)
from app.services.storage_service import StorageService, StorageServiceError
from app.services.worker_service import is_worker_online

__all__ = [
    "TERMINAL_JOB_STATUSES",
    "JobServiceError",
    "append_worker_events",
    "claim_next_worker_job",
    "complete_worker_job",
    "create_job",
    "get_job_detail",
    "list_job_events_feed",
    "list_jobs_for_user",
    "presign_job_output_artifact",
    "respond_to_job_approval",
    "stop_job",
    "verify_job_input_upload",
]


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
    sender_user_id = current_user.user_id
    sender_name = current_user.name

    job_name = payload.job_name.strip()
    if not job_name:
        raise JobServiceError(
            status_code=422,
            message="job_name cannot be blank.",
            code="VALIDATION_ERROR",
            field="job_name",
        )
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
    upload_url = await asyncio.to_thread(
        storage.generate_presigned_put_url,
        storage_key,
        expires_in=900,
    )

    now = datetime.now(UTC)
    worker_by_id = await lock_and_validate_job_targets(
        db,
        sender_user_id,
        target_worker_ids,
        field_name=target_field,
        min_vram_mb=min_vram_mb,
        now=now,
        timeout_seconds=timeout_seconds,
    )

    config = dict(payload.configuration or {})
    config["ddp_backend"] = payload.ddp_backend
    initial_status = "pending" if payload.training_mode == "single" else "pending_approval"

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
        status=initial_status,
    )

    approvals = [
        JobApproval(
            job_id=job_id,
            worker_id=wid,
            approver_user_id=worker_by_id[wid].owner_user_id,
            decision="pending",
        )
        for wid in target_worker_ids
    ]
    job_workers = [
        JobWorker(job_id=job_id, worker_id=wid, worker_rank=idx, status="pending")
        for idx, wid in enumerate(target_worker_ids)
    ]
    input_artifact = Artifact(
        job_id=job_id,
        worker_id=None,
        artifact_name=archive_filename,
        artifact_type="input_archive",
        storage_key=storage_key,
        file_hash=archive_sha256,
        size_bytes=payload.archive_size_bytes,
    )
    created_event = JobEvent(
        job_id=job_id,
        worker_id=target_worker_ids[0],
        event_type="job_created",
        message=(
            f"Job '{job_name}' ({payload.training_mode}, world_size={len(target_worker_ids)}) "
            f"created by {sender_name}; awaiting archive upload."
        ),
    )

    db.add(job)
    await db.flush()
    db.add_all([*approvals, *job_workers, input_artifact, created_event])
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
        raise JobServiceError(
            status_code=403,
            message="Only the job sender can confirm upload completion.",
            code="FORBIDDEN",
        )
    if peek_job.status not in PENDING_APPROVAL_JOB_STATUSES:
        raise JobServiceError(
            status_code=409,
            message="Upload confirmation is only allowed while the job is pending.",
            code="JOB_NOT_PENDING",
        )

    input_artifact = await db.scalar(
        select(Artifact).where(
            Artifact.job_id == peek_job.job_id,
            Artifact.artifact_type == "input_archive",
        )
    )
    if input_artifact is None:
        raise JobServiceError(
            status_code=404,
            message="Input archive metadata missing for this job.",
            code="INPUT_ARCHIVE_MISSING",
        )

    max_bytes = max_archive_size_bytes or get_settings().max_archive_size_bytes
    artifact_storage_key = input_artifact.storage_key
    artifact_file_hash = input_artifact.file_hash
    artifact_size_bytes = input_artifact.size_bytes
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
            raise JobServiceError(
                status_code=400,
                message="Input archive has not been uploaded to storage yet.",
                code="INPUT_ARCHIVE_NOT_UPLOADED",
            ) from exc
        if exc.status_code == 413:
            await cleanup_job_prefixes(storage, [artifact_storage_key])
        raise

    if not verification.matches:
        await cleanup_job_prefixes(storage, [artifact_storage_key])
        raise JobServiceError(
            status_code=409,
            message=(
                f"Uploaded archive SHA-256 mismatch: expected {verification.expected_sha256}, "
                f"got {verification.actual_sha256}."
            ),
            code="HASH_MISMATCH",
        )
    if verification.size_bytes != artifact_size_bytes:
        await cleanup_job_prefixes(storage, [artifact_storage_key])
        raise JobServiceError(
            status_code=409,
            message=(
                f"Uploaded archive size mismatch: expected {artifact_size_bytes} bytes, "
                f"got {verification.size_bytes}."
            ),
            code="SIZE_MISMATCH",
        )

    job = await db.scalar(select(Job).where(Job.job_id == job_id).with_for_update())
    if job is None:
        raise JobServiceError(status_code=404, message="Training job not found.", code="JOB_NOT_FOUND")
    if job.status not in PENDING_APPROVAL_JOB_STATUSES:
        raise JobServiceError(
            status_code=409,
            message="Upload confirmation is only allowed while the job is pending.",
            code="JOB_NOT_PENDING",
        )

    now = datetime.now(UTC)
    meta = dict(job.runtime_metadata or {})
    meta["upload_verified"] = True
    meta["upload_verified_at"] = now.isoformat()
    job.runtime_metadata = meta

    db.add(
        JobEvent(
            job_id=job.job_id,
            worker_id=None,
            event_type="upload_verified",
            message=(
                f"Input archive verified ({verification.size_bytes} bytes, "
                f"sha256={verification.actual_sha256[:12]}...)."
            ),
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
    caller_user_id = current_user.user_id
    caller_name = current_user.name

    peek_job = await db.scalar(select(Job).where(Job.job_id == job_id))
    if peek_job is None:
        raise JobServiceError(status_code=404, message="Training job not found.", code="JOB_NOT_FOUND")
    peek_approvals = list(
        (
            await db.scalars(
                select(JobApproval)
                .where(JobApproval.job_id == peek_job.job_id)
                .order_by(JobApproval.approval_id.asc())
            )
        ).all()
    )
    if not peek_approvals:
        raise JobServiceError(
            status_code=404,
            message="Approval record not found for this job.",
            code="APPROVAL_NOT_FOUND",
        )

    # Canonical lock order: Friendship (sorted) -> Worker (sorted) -> Job -> JobApproval -> JobWorker
    if decision == "approved":
        await lock_friendships_sorted(
            db,
            peek_job.sender_user_id,
            [item.approver_user_id for item in peek_approvals],
        )

    worker_ids = sorted({item.worker_id for item in peek_approvals})
    locked_workers = list(
        (
            await db.scalars(
                select(Worker)
                .where(Worker.worker_id.in_(worker_ids))
                .order_by(Worker.worker_id.asc())
                .with_for_update()
            )
        ).all()
    )
    worker_by_id = {w.worker_id: w for w in locked_workers}

    job = await db.scalar(select(Job).where(Job.job_id == job_id).with_for_update())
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

    if job is None or not approvals:
        raise JobServiceError(
            status_code=404,
            message="Training job or approval record not found.",
            code="JOB_NOT_FOUND",
        )

    caller_approvals = [a for a in approvals if a.approver_user_id == caller_user_id]
    if not caller_approvals:
        raise JobServiceError(
            status_code=403,
            message="Only the target worker owner may approve or reject this job.",
            code="FORBIDDEN",
        )

    if approval_id is not None or worker_id is not None:
        matched: JobApproval | None = None
        for item in approvals:
            if approval_id is not None and item.approval_id != approval_id:
                continue
            if worker_id is not None and item.worker_id != worker_id:
                continue
            matched = item
            break
        if matched is None:
            raise JobServiceError(
                status_code=404,
                message="Matching approval record not found for this job.",
                code="APPROVAL_NOT_FOUND",
            )
        if matched.approver_user_id != caller_user_id:
            raise JobServiceError(
                status_code=403,
                message="Only the target worker owner may respond to that approval.",
                code="FORBIDDEN",
            )
        scoped_approvals = [matched]
    else:
        scoped_approvals = caller_approvals

    pending_targets = [a for a in scoped_approvals if a.decision == "pending"]
    if job.status not in PENDING_APPROVAL_JOB_STATUSES or not pending_targets:
        raise JobServiceError(
            status_code=409,
            message="This job has already been decided or cancelled.",
            code="JOB_NOT_PENDING",
        )

    now = datetime.now(UTC)
    prefixes_to_clean: list[str] = []

    if decision == "rejected":
        reason = f"Rejected by {caller_name}."
        job.status = "rejected"
        job.completed_at = now
        meta = dict(job.runtime_metadata or {})
        meta["execution_finalized"] = True
        meta["error_message"] = reason
        job.runtime_metadata = meta

        for item in approvals:
            if item.decision == "pending":
                item.decision = "rejected"
                item.decided_at = now
        for jw in job_workers:
            if jw.finished_at is None:
                jw.status = "rejected"
                jw.finished_at = now

        prefixes_to_clean.append(f"jobs/{job.job_id}/")
        db.add(
            JobEvent(
                job_id=job.job_id,
                worker_id=pending_targets[0].worker_id,
                event_type="job_rejected",
                message=reason,
            )
        )
    else:
        if not bool((job.runtime_metadata or {}).get("upload_verified", False)):
            raise JobServiceError(
                status_code=409,
                message="Input archive upload has not been verified yet.",
                code="INPUT_UPLOAD_NOT_VERIFIED",
            )
        effective_timeout = (
            timeout_seconds
            if timeout_seconds is not None
            else get_settings().worker_heartbeat_timeout_seconds
        )
        for target_approval in pending_targets:
            caller_worker = worker_by_id.get(target_approval.worker_id)
            if caller_worker is None or not caller_worker.sharing_enabled:
                raise JobServiceError(
                    status_code=409,
                    message="Worker must have GPU sharing enabled before approving a job.",
                    code="SHARING_DISABLED",
                )
            if not is_worker_online(caller_worker, now, effective_timeout):
                raise JobServiceError(
                    status_code=409,
                    message="Target worker is currently offline.",
                    code="WORKER_UNAVAILABLE",
                )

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
                    message=(
                        f"Peer approved ({approved_count}/{total_count}) — "
                        "waiting for remaining peers."
                    ),
                )
            )
        else:
            for jw in job_workers:
                peer_worker = worker_by_id.get(jw.worker_id)
                if peer_worker is None or not peer_worker.sharing_enabled:
                    raise JobServiceError(
                        status_code=409,
                        message="All assigned workers must keep GPU sharing enabled to launch.",
                        code="SHARING_DISABLED",
                    )
                if not is_worker_online(peer_worker, now, effective_timeout):
                    raise JobServiceError(
                        status_code=409,
                        message=(
                            f"Assigned worker '{peer_worker.worker_name}' went offline "
                            "before quorum was reached."
                        ),
                        code="WORKER_UNAVAILABLE",
                    )

            for jw in job_workers:
                jw.status = "assigned"

            if job.training_mode == "distributed":
                rank0_jw = min(job_workers, key=lambda item: item.worker_rank)
                rank0_worker = worker_by_id[rank0_jw.worker_id]
                master_addr, master_port = await allocate_ddp_rendezvous(db, job, rank0_worker)
                event_msg = (
                    f"All {total_count} peers approved; DDP rendezvous assigned at "
                    f"{master_addr}:{master_port}."
                )
            else:
                event_msg = f"Approved by {caller_name}; queued for worker execution."

            job.status = "approved"
            db.add(
                JobEvent(
                    job_id=job.job_id,
                    worker_id=pending_targets[0].worker_id,
                    event_type="job_approved",
                    message=event_msg,
                )
            )

    await db.commit()
    await cleanup_job_prefixes(storage, prefixes_to_clean)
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
    caller_user_id = current_user.user_id
    caller_name = current_user.name

    assigned_worker_ids = sorted(
        set((await db.scalars(select(JobWorker.worker_id).where(JobWorker.job_id == job_id))).all())
    )
    if assigned_worker_ids:
        (
            await db.scalars(
                select(Worker.worker_id)
                .where(Worker.worker_id.in_(assigned_worker_ids))
                .order_by(Worker.worker_id.asc())
                .with_for_update()
            )
        ).all()

    job, _approval = await get_job_for_participant(db, job_id, caller_user_id, for_update=True)
    if job.status not in (*PENDING_APPROVAL_JOB_STATUSES, "approved", "running"):
        raise JobServiceError(
            status_code=409,
            message=f"Job in status '{job.status}' cannot be stopped.",
            code="JOB_ALREADY_TERMINAL",
        )

    was_running = job.status == "running"
    now = datetime.now(UTC)
    prefixes_to_clean = await cancel_sibling_workers(
        db,
        job,
        trigger_worker_id=None,
        terminal_job_status="stopped",
        reason=f"Stop requested by {caller_name}.",
        now=now,
        event_type="stop_requested",
        set_error_message=not was_running,
    )

    await db.commit()
    await cleanup_job_prefixes(storage, prefixes_to_clean)
    await db.refresh(job)
    return await load_job_detail(db, job, viewer_user_id=caller_user_id)
