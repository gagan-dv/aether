"""Worker-side single-GPU execution lifecycle: claiming, events, artifact presign, and completion."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.artifact import Artifact
from app.models.job import Job
from app.models.job_event import JobEvent
from app.models.job_worker import JobWorker
from app.models.user import User
from app.models.worker import Worker
from app.schemas.jobs import (
    ArtifactPresignRequest,
    ArtifactPresignResponse,
    JobCompleteRequest,
    JobDetailResponse,
    JobEventsBatchRequest,
    JobEventsBatchResponse,
    WorkerJobClaimResponse,
)
from app.services.job_lifecycle import cleanup_job_prefixes
from app.services.job_queries import (
    JobServiceError,
    find_accepted_friendship,
    load_job_detail,
    validate_relative_path,
    validate_sha256,
)
from app.services.storage_service import StorageService, StorageServiceError
from app.services.worker_service import get_owned_worker


async def _get_job_for_assigned_worker(
    db: AsyncSession,
    job_id: UUID,
    owner_user_id: UUID,
    *,
    for_update: bool = False,
) -> tuple[Job, JobWorker, Worker]:
    jw_stmt = (
        select(JobWorker, Worker)
        .join(Worker, Worker.worker_id == JobWorker.worker_id)
        .where(JobWorker.job_id == job_id)
    )
    if for_update:
        jw_stmt = jw_stmt.with_for_update(of=(Worker,))
    peek_row = (await db.execute(jw_stmt)).first()
    if peek_row is None:
        exists = await db.scalar(select(Job.job_id).where(Job.job_id == job_id))
        if exists is None:
            raise JobServiceError(
                status_code=404,
                message="Training job not found.",
                code="JOB_NOT_FOUND",
            )
        raise JobServiceError(
            status_code=404,
            message="Worker assignment not found for this job.",
            code="WORKER_ASSIGNMENT_NOT_FOUND",
        )

    _jw, worker = peek_row
    if worker.owner_user_id != owner_user_id:
        raise JobServiceError(
            status_code=403,
            message="Only the assigned worker owner may update execution state.",
            code="FORBIDDEN",
        )

    job_stmt = select(Job).where(Job.job_id == job_id)
    if for_update:
        job_stmt = job_stmt.with_for_update()
    job = await db.scalar(job_stmt)
    if job is None:
        raise JobServiceError(
            status_code=404,
            message="Training job not found.",
            code="JOB_NOT_FOUND",
        )

    jw_lock_stmt = select(JobWorker).where(
        JobWorker.job_id == job.job_id,
        JobWorker.worker_id == worker.worker_id,
    )
    if for_update:
        jw_lock_stmt = jw_lock_stmt.with_for_update()
    job_worker = await db.scalar(jw_lock_stmt)
    if job_worker is None:
        raise JobServiceError(
            status_code=404,
            message="Worker assignment not found for this job.",
            code="WORKER_ASSIGNMENT_NOT_FOUND",
        )
    return job, job_worker, worker


async def claim_next_worker_job(
    db: AsyncSession,
    current_user: User,
    worker_id: UUID,
    *,
    storage: StorageService,
) -> WorkerJobClaimResponse:
    """Atomically reconcile active orphans and claim the oldest valid approved job."""
    worker = await get_owned_worker(db, worker_id, current_user.user_id, for_update=True)
    now = datetime.now(UTC)
    worker.status = "online"
    worker.last_seen = now

    prefixes_to_clean: list[str] = []

    if not worker.sharing_enabled:
        await db.commit()
        return WorkerJobClaimResponse(job=None)

    active_running_id = await db.scalar(
        select(Job.job_id)
        .join(JobWorker, JobWorker.job_id == Job.job_id)
        .where(
            JobWorker.worker_id == worker.worker_id,
            Job.status == "running",
        )
        .limit(1)
    )
    if active_running_id is not None:
        await db.commit()
        return WorkerJobClaimResponse(job=None)

    claimed_job: Job | None = None
    claimed_input: Artifact | None = None

    while True:
        row = (
            await db.execute(
                select(Job, JobWorker)
                .join(JobWorker, JobWorker.job_id == Job.job_id)
                .where(
                    JobWorker.worker_id == worker.worker_id,
                    Job.status == "approved",
                )
                .order_by(Job.created_at.asc())
                .limit(1)
                .with_for_update(of=(Job, JobWorker), skip_locked=True)
            )
        ).first()
        if row is None:
            break

        job, job_worker = row
        friendship = await find_accepted_friendship(
            db,
            job.sender_user_id,
            worker.owner_user_id,
        )
        if friendship is None:
            job.status = "rejected"
            job.completed_at = now
            meta = dict(job.runtime_metadata or {})
            meta["execution_finalized"] = True
            meta["error_message"] = "Friendship ended before worker claimed the job."
            job.runtime_metadata = meta
            job_worker.status = "rejected"
            job_worker.finished_at = now
            prefixes_to_clean.append(f"jobs/{job.job_id}/")
            db.add(
                JobEvent(
                    job_id=job.job_id,
                    worker_id=worker.worker_id,
                    event_type="job_rejected",
                    message="Job rejected on claim because peer friendship is no longer accepted.",
                )
            )
            continue

        input_artifact = await db.scalar(
            select(Artifact).where(
                Artifact.job_id == job.job_id,
                Artifact.artifact_type == "input_archive",
            )
        )
        if input_artifact is None:
            reason = "Claimed job is missing its input archive artifact."
            job.status = "failed"
            job.completed_at = now
            meta = dict(job.runtime_metadata or {})
            meta["execution_finalized"] = True
            meta["error_message"] = reason
            job.runtime_metadata = meta
            job_worker.status = "failed"
            job_worker.finished_at = now
            prefixes_to_clean.append(f"jobs/{job.job_id}/")
            db.add(
                JobEvent(
                    job_id=job.job_id,
                    worker_id=worker.worker_id,
                    event_type="job_failed",
                    message=reason,
                )
            )
            continue

        job.status = "running"
        job_worker.status = "running"
        job_worker.started_at = now
        db.add(
            JobEvent(
                job_id=job.job_id,
                worker_id=worker.worker_id,
                event_type="job_claimed",
                message=f"Claimed by worker '{worker.worker_name}'.",
            )
        )
        claimed_job = job
        claimed_input = input_artifact
        break

    if claimed_job is None or claimed_input is None:
        await db.commit()
        await cleanup_job_prefixes(storage, prefixes_to_clean)
        return WorkerJobClaimResponse(job=None)

    input_download_url = await asyncio.to_thread(
        storage.generate_presigned_get_url,
        claimed_input.storage_key,
        expires_in=900,
    )
    await db.commit()
    await cleanup_job_prefixes(storage, prefixes_to_clean)
    await db.refresh(claimed_job)

    detail = await load_job_detail(db, claimed_job)
    return WorkerJobClaimResponse(
        job=detail,
        input_download_url=input_download_url,
        input_sha256=claimed_input.file_hash,
        archive_filename=claimed_input.artifact_name,
    )


async def append_worker_events(
    db: AsyncSession,
    current_user: User,
    job_id: UUID,
    payload: JobEventsBatchRequest,
) -> JobEventsBatchResponse:
    """Persist worker log/status events while running/cancelling and return stop signal."""
    job, job_worker, worker = await _get_job_for_assigned_worker(
        db,
        job_id,
        current_user.user_id,
        for_update=True,
    )
    meta = dict(job.runtime_metadata or {})
    if (
        job_worker.started_at is None
        or job.status not in {"running", "stopped"}
        or bool(meta.get("execution_finalized", False))
    ):
        raise JobServiceError(
            status_code=409,
            message=f"Cannot append events for finalized or unstarted job in status '{job.status}'.",
            code="JOB_ALREADY_TERMINAL",
        )

    for entry in payload.events:
        message = entry.message if entry.message != "" else " "
        db.add(
            JobEvent(
                job_id=job.job_id,
                worker_id=job_worker.worker_id,
                event_type=entry.event_type.strip(),
                message=message,
            )
        )

    should_stop = (job.status == "stopped") or (not worker.sharing_enabled)
    await db.commit()
    return JobEventsBatchResponse(
        accepted_count=len(payload.events),
        should_stop=should_stop,
    )


async def presign_job_output_artifact(
    db: AsyncSession,
    current_user: User,
    job_id: UUID,
    payload: ArtifactPresignRequest,
    *,
    storage: StorageService,
) -> ArtifactPresignResponse:
    """Generate a RustFS presigned PUT URL for an output artifact uploaded by a running job."""
    job, job_worker, worker = await _get_job_for_assigned_worker(
        db,
        job_id,
        current_user.user_id,
        for_update=True,
    )
    meta = dict(job.runtime_metadata or {})
    if (
        job_worker.started_at is None
        or job.status != "running"
        or bool(meta.get("execution_finalized", False))
    ):
        raise JobServiceError(
            status_code=409,
            message=f"Cannot upload output artifacts when job status is '{job.status}'.",
            code="JOB_NOT_RUNNING",
        )
    if not worker.sharing_enabled:
        raise JobServiceError(
            status_code=409,
            message="Worker GPU sharing is disabled.",
            code="SHARING_DISABLED",
        )

    rel_name = validate_relative_path(payload.artifact_name, "artifact_name")
    storage_key = f"jobs/{job.job_id}/output/{rel_name}"
    await asyncio.to_thread(storage.ensure_bucket_exists)
    upload_url = await asyncio.to_thread(
        storage.generate_presigned_put_url,
        storage_key,
        expires_in=900,
        content_type=payload.content_type,
    )
    return ArtifactPresignResponse(upload_url=upload_url, storage_key=storage_key)


async def complete_worker_job(
    db: AsyncSession,
    current_user: User,
    job_id: UUID,
    payload: JobCompleteRequest,
    *,
    storage: StorageService,
) -> JobDetailResponse:
    """Finalize job execution status once, verify RustFS outputs, and clean orphan objects."""
    job, job_worker, worker = await _get_job_for_assigned_worker(
        db,
        job_id,
        current_user.user_id,
        for_update=True,
    )
    meta = dict(job.runtime_metadata or {})
    if (
        job_worker.started_at is None
        or bool(meta.get("execution_finalized", False))
        or job.status not in {"running", "stopped"}
    ):
        raise JobServiceError(
            status_code=409,
            message=f"Job in status '{job.status}' is already finalized or unclaimed.",
            code="JOB_ALREADY_TERMINAL",
        )

    final_status = "stopped" if job.status == "stopped" else payload.status

    expected_prefix = f"jobs/{job.job_id}/output/"
    validated_artifacts: list[tuple[str, str, str, str, int]] = []
    if final_status == "completed":
        seen_keys: set[str] = set()
        for item in payload.artifacts:
            if not item.storage_key.startswith(expected_prefix):
                raise JobServiceError(
                    status_code=422,
                    message=f"Output artifact storage_key must start with '{expected_prefix}'.",
                    code="INVALID_STORAGE_KEY",
                )
            if item.storage_key in seen_keys:
                continue
            seen_keys.add(item.storage_key)
            rel_name = validate_relative_path(item.artifact_name, "artifact_name")
            file_hash = validate_sha256(item.file_hash, "file_hash")
            validated_artifacts.append(
                (
                    rel_name,
                    item.artifact_type.strip(),
                    item.storage_key,
                    file_hash,
                    item.size_bytes,
                )
            )

        for rel_name, _atype, storage_key, _file_hash, expected_size in validated_artifacts:
            try:
                head = await asyncio.to_thread(storage.get_object_metadata, storage_key)
            except StorageServiceError as exc:
                if exc.status_code == 404:
                    raise JobServiceError(
                        status_code=409,
                        message=f"Declared output artifact '{rel_name}' does not exist in storage.",
                        code="OUTPUT_ARTIFACT_MISSING",
                    ) from exc
                raise
            if head.size_bytes != expected_size:
                raise JobServiceError(
                    status_code=409,
                    message=(
                        f"Output artifact '{rel_name}' size mismatch: expected {expected_size} "
                        f"bytes, found {head.size_bytes}."
                    ),
                    code="OUTPUT_ARTIFACT_SIZE_MISMATCH",
                )

    now = datetime.now(UTC)
    job.status = final_status
    if job.completed_at is None or final_status != "stopped":
        job.completed_at = now

    meta["execution_finalized"] = True
    meta["phase_timings"] = payload.phase_timings.model_dump()
    meta["cuda_oom_detected"] = payload.cuda_oom_detected
    meta["error_message"] = payload.error_message
    job.runtime_metadata = meta

    job_worker.status = final_status
    job_worker.finished_at = now

    for rel_name, artifact_type, storage_key, file_hash, size_bytes in validated_artifacts:
        db.add(
            Artifact(
                job_id=job.job_id,
                worker_id=worker.worker_id,
                artifact_name=rel_name,
                artifact_type=artifact_type,
                storage_key=storage_key,
                file_hash=file_hash,
                size_bytes=size_bytes,
            )
        )

    summary_msg = (
        payload.error_message
        if payload.error_message
        else f"Job finished with status '{final_status}' ({len(validated_artifacts)} output artifact(s))."
    )
    db.add(
        JobEvent(
            job_id=job.job_id,
            worker_id=worker.worker_id,
            event_type=f"job_{final_status}",
            message=summary_msg,
        )
    )

    prefixes_to_clean = (
        [f"jobs/{job.job_id}/input/"]
        if final_status == "completed"
        else [f"jobs/{job.job_id}/"]
    )

    await db.commit()
    await cleanup_job_prefixes(storage, prefixes_to_clean)
    await db.refresh(job)
    return await load_job_detail(
        db,
        job,
        storage=storage,
        include_download_urls=(final_status == "completed"),
    )
