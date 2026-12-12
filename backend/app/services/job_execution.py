"""Worker-side single-GPU and DDP execution lifecycle: claiming, events, artifacts, completion."""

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
    CompletedArtifactInput,
    JobCompleteRequest,
    JobDetailResponse,
    JobEventsBatchRequest,
    JobEventsBatchResponse,
    WorkerJobClaimResponse,
)
from app.services.job_lifecycle import cancel_sibling_workers, cleanup_job_prefixes
from app.services.job_queries import (
    JobServiceError,
    find_accepted_friendship,
    get_job_ddp_context,
    load_job_detail,
    validate_relative_path,
    validate_sha256,
)
from app.services.storage_service import StorageService, StorageServiceError
from app.services.worker_service import get_owned_worker


def _error(status_code: int, message: str, code: str, field: str | None = None) -> JobServiceError:
    return JobServiceError(status_code=status_code, message=message, code=code, field=field)


def _is_worker_finalized(job: Job, job_worker: JobWorker) -> bool:
    meta = dict(job.runtime_metadata or {})
    finalized = meta.get("finalized_workers") if isinstance(meta.get("finalized_workers"), dict) else {}
    return (
        job_worker.finished_at is not None
        or str(job_worker.worker_id) in finalized
        or (job.training_mode == "single" and bool(meta.get("execution_finalized", False)))
    )


def _assert_worker_completable(job: Job, job_worker: JobWorker) -> None:
    if (
        job_worker.started_at is None
        or _is_worker_finalized(job, job_worker)
        or job.status not in {"running", "stopped", "failed"}
        or job_worker.status not in {"running", "cancelling"}
    ):
        raise _error(409, f"Job in status '{job.status}' is already finalized or unclaimed.", "JOB_ALREADY_TERMINAL")


def _resolve_rank_final_status(job: Job, requested_status: str) -> str:
    if job.status == "stopped":
        return "stopped"
    if job.status == "failed":
        return "failed" if requested_status == "failed" else "stopped"
    return requested_status


def _validate_declared_artifacts(
    job_id: UUID,
    artifacts: list[CompletedArtifactInput],
) -> list[tuple[str, str, str, str, int]]:
    expected_prefix = f"jobs/{job_id}/output/"
    validated: list[tuple[str, str, str, str, int]] = []
    seen_keys: set[str] = set()
    for item in artifacts:
        if not item.storage_key.startswith(expected_prefix):
            raise _error(422, f"Output artifact storage_key must start with '{expected_prefix}'.", "INVALID_STORAGE_KEY")
        if item.storage_key in seen_keys:
            continue
        seen_keys.add(item.storage_key)
        validated.append(
            (
                validate_relative_path(item.artifact_name, "artifact_name"),
                item.artifact_type.strip(),
                item.storage_key,
                validate_sha256(item.file_hash, "file_hash"),
                item.size_bytes,
            )
        )
    return validated


async def _verify_artifacts_in_storage(
    storage: StorageService,
    validated_artifacts: list[tuple[str, str, str, str, int]],
) -> None:
    for rel_name, _atype, storage_key, _file_hash, expected_size in validated_artifacts:
        try:
            head = await asyncio.to_thread(storage.get_object_metadata, storage_key)
        except StorageServiceError as exc:
            if exc.status_code == 404:
                raise _error(409, f"Declared output artifact '{rel_name}' does not exist in storage.", "OUTPUT_ARTIFACT_MISSING") from exc
            raise
        if head.size_bytes != expected_size:
            raise _error(409, f"Output artifact '{rel_name}' size mismatch: expected {expected_size} bytes, found {head.size_bytes}.", "OUTPUT_ARTIFACT_SIZE_MISMATCH")


async def _get_job_for_assigned_worker(
    db: AsyncSession,
    job_id: UUID,
    owner_user_id: UUID,
    *,
    worker_id: UUID | None = None,
    for_update: bool = False,
) -> tuple[Job, JobWorker, Worker]:
    if await db.scalar(select(Job.job_id).where(Job.job_id == job_id)) is None:
        raise _error(404, "Training job not found.", "JOB_NOT_FOUND")

    rows = (
        await db.execute(
            select(JobWorker, Worker)
            .join(Worker, Worker.worker_id == JobWorker.worker_id)
            .where(JobWorker.job_id == job_id)
            .order_by(JobWorker.worker_rank.asc())
        )
    ).all()
    if not rows:
        raise _error(404, "Worker assignment not found for this job.", "WORKER_ASSIGNMENT_NOT_FOUND")

    if worker_id is not None:
        matched = next(((jw, w) for jw, w in rows if w.worker_id == worker_id), None)
        if matched is None:
            raise _error(404, "Worker assignment not found for this job.", "WORKER_ASSIGNMENT_NOT_FOUND")
        if matched[1].owner_user_id != owner_user_id:
            raise _error(403, "Only the assigned worker owner may update execution state.", "FORBIDDEN")
        target_worker_id = matched[1].worker_id
    else:
        owned = [(jw, w) for jw, w in rows if w.owner_user_id == owner_user_id]
        if not owned:
            raise _error(403, "Only the assigned worker owner may update execution state.", "FORBIDDEN")
        active = next(
            ((jw, w) for jw, w in owned if jw.finished_at is None and jw.status in {"running", "cancelling", "assigned"}),
            owned[0],
        )
        target_worker_id = active[1].worker_id

    # Canonical lock order: Worker -> Job -> JobWorker
    worker_stmt = select(Worker).where(Worker.worker_id == target_worker_id)
    job_stmt = select(Job).where(Job.job_id == job_id)
    jw_stmt = select(JobWorker).where(JobWorker.job_id == job_id, JobWorker.worker_id == target_worker_id)
    if for_update:
        worker_stmt = worker_stmt.with_for_update()
        job_stmt = job_stmt.with_for_update()
        jw_stmt = jw_stmt.with_for_update()

    worker, job, job_worker = await db.scalar(worker_stmt), await db.scalar(job_stmt), await db.scalar(jw_stmt)
    if worker is None or job is None or job_worker is None:
        raise _error(404, "Training job or worker assignment not found.", "JOB_NOT_FOUND")
    return job, job_worker, worker


async def claim_next_worker_job(
    db: AsyncSession,
    current_user: User,
    worker_id: UUID,
    *,
    storage: StorageService,
) -> WorkerJobClaimResponse:
    """Atomically claim the oldest valid approved/running rank assignment for a worker."""
    caller_user_id = current_user.user_id
    worker = await get_owned_worker(db, worker_id, caller_user_id, for_update=True)
    target_worker_id = worker.worker_id
    now = datetime.now(UTC)
    worker.status = "online"
    worker.last_seen = now

    prefixes_to_clean: list[str] = []
    if not worker.sharing_enabled:
        await db.commit()
        return WorkerJobClaimResponse(job=None)

    active_running_id = await db.scalar(
        select(JobWorker.job_id)
        .join(Job, Job.job_id == JobWorker.job_id)
        .where(
            JobWorker.worker_id == target_worker_id,
            JobWorker.status.in_(("running", "cancelling")),
            JobWorker.finished_at.is_(None),
            Job.status.in_(("approved", "running", "stopped", "failed")),
        )
        .limit(1)
    )
    if active_running_id is not None:
        await db.commit()
        return WorkerJobClaimResponse(job=None)

    claimed_job: Job | None = None
    claimed_job_worker: JobWorker | None = None
    claimed_input: Artifact | None = None

    while True:
        row = (
            await db.execute(
                select(Job, JobWorker)
                .join(JobWorker, JobWorker.job_id == Job.job_id)
                .where(
                    JobWorker.worker_id == target_worker_id,
                    Job.status.in_(("approved", "running")),
                    JobWorker.status.in_(("assigned", "pending")),
                    JobWorker.finished_at.is_(None),
                )
                .order_by(Job.created_at.asc(), JobWorker.worker_rank.asc())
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
            prefixes_to_clean.extend(
                await cancel_sibling_workers(
                    db,
                    job,
                    trigger_worker_id=target_worker_id,
                    terminal_job_status="rejected",
                    reason="Friendship ended before worker claimed the job.",
                    now=now,
                    event_type="job_rejected",
                    mark_trigger_status="rejected",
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
            prefixes_to_clean.extend(
                await cancel_sibling_workers(
                    db,
                    job,
                    trigger_worker_id=target_worker_id,
                    terminal_job_status="failed",
                    reason="Claimed job is missing its input archive artifact.",
                    now=now,
                    event_type="job_failed",
                    mark_trigger_status="failed",
                )
            )
            continue

        if job.status == "approved":
            job.status = "running"
        job_worker.status = "running"
        job_worker.started_at = now
        db.add(
            JobEvent(
                job_id=job.job_id,
                worker_id=target_worker_id,
                event_type="job_claimed",
                message=f"Rank {job_worker.worker_rank} claimed by worker '{worker.worker_name}'.",
            )
        )
        claimed_job = job
        claimed_job_worker = job_worker
        claimed_input = input_artifact
        break

    if claimed_job is None or claimed_job_worker is None or claimed_input is None:
        await db.commit()
        await cleanup_job_prefixes(storage, prefixes_to_clean)
        return WorkerJobClaimResponse(job=None)

    claimed_rank = claimed_job_worker.worker_rank
    claimed_mode = claimed_job.training_mode
    claimed_world_size = claimed_job.world_size
    ddp_backend, master_addr, master_port = get_job_ddp_context(claimed_job)
    input_storage_key = claimed_input.storage_key
    input_sha256 = claimed_input.file_hash
    archive_filename = claimed_input.artifact_name

    await db.commit()
    await cleanup_job_prefixes(storage, prefixes_to_clean)
    await db.refresh(claimed_job)

    input_download_url = await asyncio.to_thread(
        storage.generate_presigned_get_url,
        input_storage_key,
        expires_in=900,
    )
    detail = await load_job_detail(db, claimed_job, viewer_worker_id=target_worker_id)
    return WorkerJobClaimResponse(
        job=detail,
        training_mode=claimed_mode,  # type: ignore[arg-type]
        worker_rank=claimed_rank,
        world_size=claimed_world_size,
        master_addr=master_addr if claimed_mode == "distributed" else None,
        master_port=master_port if claimed_mode == "distributed" else None,
        ddp_backend=ddp_backend,
        input_download_url=input_download_url,
        input_sha256=input_sha256,
        archive_filename=archive_filename,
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
        worker_id=payload.worker_id,
        for_update=True,
    )
    if (
        job_worker.started_at is None
        or job.status not in {"running", "stopped", "failed"}
        or _is_worker_finalized(job, job_worker)
        or job_worker.status not in {"running", "cancelling"}
    ):
        raise JobServiceError(
            status_code=409,
            message=f"Cannot append events for finalized or unstarted job in status '{job.status}'.",
            code="JOB_ALREADY_TERMINAL",
        )

    for entry in payload.events:
        db.add(
            JobEvent(
                job_id=job.job_id,
                worker_id=job_worker.worker_id,
                event_type=entry.event_type.strip(),
                message=entry.message if entry.message != "" else " ",
            )
        )

    should_stop = (
        job.status in {"stopped", "failed"}
        or job_worker.status == "cancelling"
        or (not worker.sharing_enabled)
    )
    await db.commit()
    return JobEventsBatchResponse(accepted_count=len(payload.events), should_stop=should_stop)


async def presign_job_output_artifact(
    db: AsyncSession,
    current_user: User,
    job_id: UUID,
    payload: ArtifactPresignRequest,
    *,
    storage: StorageService,
) -> ArtifactPresignResponse:
    """Generate a RustFS presigned PUT URL for an output artifact uploaded by Rank 0."""
    job, job_worker, worker = await _get_job_for_assigned_worker(
        db,
        job_id,
        current_user.user_id,
        worker_id=payload.worker_id,
        for_update=True,
    )
    if (
        job_worker.started_at is None
        or job.status != "running"
        or _is_worker_finalized(job, job_worker)
        or job_worker.status != "running"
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
    if job.training_mode == "distributed" and job_worker.worker_rank != 0:
        raise JobServiceError(
            status_code=400,
            message="Only Rank 0 may upload output artifacts for distributed jobs.",
            code="RANK0_ARTIFACTS_ONLY",
        )

    rel_name = validate_relative_path(payload.artifact_name, "artifact_name")
    storage_key = f"jobs/{job.job_id}/output/{rel_name}"
    content_type = payload.content_type
    await db.rollback()

    await asyncio.to_thread(storage.ensure_bucket_exists)
    upload_url = await asyncio.to_thread(
        storage.generate_presigned_put_url,
        storage_key,
        expires_in=900,
        content_type=content_type,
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
    """Finalize one worker rank idempotently, enforce Rank-0 artifacts and DDP completion quorum."""
    caller_user_id = current_user.user_id
    job, job_worker, worker = await _get_job_for_assigned_worker(
        db,
        job_id,
        caller_user_id,
        worker_id=payload.worker_id,
        for_update=True,
    )
    _assert_worker_completable(job, job_worker)

    if job.training_mode == "distributed" and job_worker.worker_rank != 0 and payload.artifacts:
        raise JobServiceError(
            status_code=400,
            message="Only Rank 0 may register output artifacts for distributed jobs.",
            code="RANK0_ARTIFACTS_ONLY",
            field="artifacts",
        )

    rank_final_status = _resolve_rank_final_status(job, payload.status)
    validated_artifacts = (
        _validate_declared_artifacts(job.job_id, payload.artifacts)
        if rank_final_status == "completed"
        else []
    )
    target_worker_id = worker.worker_id

    if validated_artifacts:
        await db.rollback()
        await _verify_artifacts_in_storage(storage, validated_artifacts)
        job, job_worker, worker = await _get_job_for_assigned_worker(
            db,
            job_id,
            caller_user_id,
            worker_id=target_worker_id,
            for_update=True,
        )
        _assert_worker_completable(job, job_worker)
        rank_final_status = _resolve_rank_final_status(job, payload.status)

    now = datetime.now(UTC)
    meta = dict(job.runtime_metadata or {})
    finalized_workers = (
        dict(meta.get("finalized_workers"))
        if isinstance(meta.get("finalized_workers"), dict)
        else {}
    )
    finalized_workers[str(target_worker_id)] = True
    meta["finalized_workers"] = finalized_workers

    if job.status == "running" or job_worker.worker_rank == 0:
        meta["phase_timings"] = payload.phase_timings.model_dump()
        meta["cuda_oom_detected"] = (
            bool(meta.get("cuda_oom_detected", False)) or payload.cuda_oom_detected
        )
    if payload.error_message and job.status != "failed":
        meta["error_message"] = payload.error_message
    job.runtime_metadata = meta

    summary_msg = payload.error_message or (
        f"Rank {job_worker.worker_rank} finished with status '{rank_final_status}' "
        f"({len(validated_artifacts)} output artifact(s))."
    )

    prefixes_to_clean: list[str] = []
    if rank_final_status in {"failed", "stopped"} and job.status == "running":
        prefixes_to_clean = await cancel_sibling_workers(
            db,
            job,
            trigger_worker_id=target_worker_id,
            terminal_job_status=rank_final_status,
            reason=summary_msg,
            now=now,
            event_type=f"job_{rank_final_status}",
            mark_trigger_status=rank_final_status,
            preserve_existing_error=bool(payload.error_message),
        )
    else:
        all_workers = list(
            (await db.scalars(select(JobWorker).where(JobWorker.job_id == job.job_id).order_by(JobWorker.worker_rank.asc()).with_for_update())).all()
        )
        job_worker.status = rank_final_status
        job_worker.finished_at = now
        if rank_final_status == "completed":
            db.add_all(
                [
                    Artifact(
                        job_id=job.job_id,
                        worker_id=target_worker_id,
                        artifact_name=rel_name,
                        artifact_type=artifact_type,
                        storage_key=storage_key,
                        file_hash=file_hash,
                        size_bytes=size_bytes,
                    )
                    for rel_name, artifact_type, storage_key, file_hash, size_bytes in validated_artifacts
                ]
            )
            all_completed = all(jw.status == "completed" for jw in all_workers)
            if all_completed:
                job.status = "completed"
                job.completed_at = now
                meta = dict(job.runtime_metadata or {})
                meta["execution_finalized"] = True
                job.runtime_metadata = meta
                prefixes_to_clean = [f"jobs/{job.job_id}/input/"]
                event_type = "job_completed"
            else:
                event_type = "rank_completed"
        else:
            if all(jw.finished_at is not None for jw in all_workers):
                meta = dict(job.runtime_metadata or {})
                meta["execution_finalized"] = True
                job.runtime_metadata = meta
                prefixes_to_clean = [f"jobs/{job.job_id}/"]
            event_type = f"job_{rank_final_status}"

        db.add(JobEvent(job_id=job.job_id, worker_id=target_worker_id, event_type=event_type, message=summary_msg))

    final_job_status = job.status
    await db.commit()
    await cleanup_job_prefixes(storage, prefixes_to_clean)
    await db.refresh(job)
    return await load_job_detail(
        db,
        job,
        storage=storage,
        include_download_urls=(final_job_status == "completed"),
        viewer_worker_id=target_worker_id,
    )
