"""Worker-side job execution lifecycle: SKIP LOCKED claiming, events, artifacts, completion."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppServiceError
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
from app.services.job_hydration import get_job_ddp_context, load_job_detail
from app.services.job_state_machine import (
    cancel_sibling_workers,
    find_accepted_friendship,
    reclaim_job_prefixes,
    reclaim_prefixes_for_finished_job,
)
from app.services.job_validation import (
    ACTIVE_WORKER_STATUSES,
    JobServiceError,
    assert_worker_completable,
    is_worker_finalized,
    mark_worker_finalized,
    mutate_runtime_metadata,
    resolve_rank_final_status,
    validate_declared_artifacts,
    validate_relative_path,
)
from app.services.storage_service import StorageService, StorageServiceError


async def _verify_artifacts_in_storage(
    storage: StorageService,
    validated_artifacts: list[tuple[str, str, str, str, int]],
) -> None:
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
                    f"Output artifact '{rel_name}' size mismatch: "
                    f"expected {expected_size} bytes, found {head.size_bytes}."
                ),
                code="OUTPUT_ARTIFACT_SIZE_MISMATCH",
            )


async def _get_owned_worker_for_update(
    db: AsyncSession,
    worker_id: UUID,
    owner_user_id: UUID,
) -> Worker:
    worker = await db.scalar(select(Worker).where(Worker.worker_id == worker_id).with_for_update())
    if worker is None:
        raise AppServiceError(status_code=404, message="Worker not found.", code="WORKER_NOT_FOUND")
    if worker.owner_user_id != owner_user_id:
        raise AppServiceError(status_code=403, message="You do not own this worker.", code="FORBIDDEN")
    return worker


async def _get_job_for_assigned_worker(
    db: AsyncSession,
    job_id: UUID,
    owner_user_id: UUID,
    *,
    worker_id: UUID | None = None,
    for_update: bool = False,
) -> tuple[Job, JobWorker, Worker]:
    if await db.scalar(select(Job.job_id).where(Job.job_id == job_id)) is None:
        raise JobServiceError(status_code=404, message="Training job not found.", code="JOB_NOT_FOUND")

    rows = (
        await db.execute(
            select(JobWorker, Worker)
            .join(Worker, Worker.worker_id == JobWorker.worker_id)
            .where(JobWorker.job_id == job_id)
            .order_by(JobWorker.worker_rank.asc())
        )
    ).all()
    if not rows:
        raise JobServiceError(status_code=404, message="Worker assignment not found for this job.", code="WORKER_ASSIGNMENT_NOT_FOUND")

    if worker_id is not None:
        matched = next(((jw, w) for jw, w in rows if w.worker_id == worker_id), None)
        if matched is None:
            raise JobServiceError(status_code=404, message="Worker assignment not found for this job.", code="WORKER_ASSIGNMENT_NOT_FOUND")
        if matched[1].owner_user_id != owner_user_id:
            raise JobServiceError(status_code=403, message="Only the assigned worker owner may update execution state.", code="FORBIDDEN")
        target_worker_id = matched[1].worker_id
    else:
        owned = [(jw, w) for jw, w in rows if w.owner_user_id == owner_user_id]
        if not owned:
            raise JobServiceError(status_code=403, message="Only the assigned worker owner may update execution state.", code="FORBIDDEN")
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
        raise JobServiceError(status_code=404, message="Training job or worker assignment not found.", code="JOB_NOT_FOUND")
    return job, job_worker, worker


async def claim_next_worker_job(
    db: AsyncSession,
    current_user: User,
    worker_id: UUID,
    *,
    storage: StorageService,
) -> WorkerJobClaimResponse:
    """Atomically claim the oldest valid approved/running rank assignment for a worker."""
    worker = await _get_owned_worker_for_update(db, worker_id, current_user.user_id)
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
            JobWorker.status.in_(ACTIVE_WORKER_STATUSES),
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
        if await find_accepted_friendship(db, job.sender_user_id, worker.owner_user_id) is None:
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
            select(Artifact).where(Artifact.job_id == job.job_id, Artifact.artifact_type == "input_archive")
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
        claimed_job, claimed_job_worker, claimed_input = job, job_worker, input_artifact
        break

    if claimed_job is None or claimed_job_worker is None or claimed_input is None:
        await db.commit()
        await reclaim_job_prefixes(storage, prefixes_to_clean)
        return WorkerJobClaimResponse(job=None)

    claimed_rank = claimed_job_worker.worker_rank
    claimed_mode = claimed_job.training_mode
    claimed_world_size = claimed_job.world_size
    ddp_backend, master_addr, master_port = get_job_ddp_context(claimed_job)
    input_storage_key, input_sha256, archive_filename = (
        claimed_input.storage_key,
        claimed_input.file_hash,
        claimed_input.artifact_name,
    )
    raw_resume = (claimed_job.runtime_metadata or {}).get("resume")
    resume_meta = raw_resume if isinstance(raw_resume, dict) and raw_resume.get("storage_key") else None

    await db.commit()
    await reclaim_job_prefixes(storage, prefixes_to_clean)
    await db.refresh(claimed_job)

    input_download_url = await asyncio.to_thread(storage.generate_presigned_get_url, input_storage_key, expires_in=900)
    resume_download_url: str | None = None
    resume_sha256: str | None = None
    resume_filename: str | None = None
    if resume_meta is not None:
        resume_download_url = await asyncio.to_thread(
            storage.generate_presigned_get_url,
            str(resume_meta["storage_key"]),
            expires_in=900,
        )
        resume_sha256 = str(resume_meta["file_hash"])
        resume_filename = str(resume_meta["artifact_name"]).split("/")[-1] or "checkpoint_latest.pt"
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
        resume_download_url=resume_download_url,
        resume_sha256=resume_sha256,
        resume_filename=resume_filename,
    )


async def append_worker_events(
    db: AsyncSession,
    current_user: User,
    job_id: UUID,
    payload: JobEventsBatchRequest,
) -> JobEventsBatchResponse:
    """Persist worker log/status events while running/cancelling and return stop signal."""
    job, job_worker, worker = await _get_job_for_assigned_worker(
        db, job_id, current_user.user_id, worker_id=payload.worker_id, for_update=True
    )
    if (
        job_worker.started_at is None
        or job.status not in {"running", "stopped", "failed"}
        or is_worker_finalized(job, job_worker)
        or job_worker.status not in ACTIVE_WORKER_STATUSES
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
        db, job_id, current_user.user_id, worker_id=payload.worker_id, for_update=True
    )
    if (
        job_worker.started_at is None
        or job.status != "running"
        or is_worker_finalized(job, job_worker)
        or job_worker.status != "running"
    ):
        raise JobServiceError(
            status_code=409,
            message=f"Cannot upload output artifacts when job status is '{job.status}'.",
            code="JOB_NOT_RUNNING",
        )
    if not worker.sharing_enabled:
        raise JobServiceError(status_code=409, message="Worker GPU sharing is disabled.", code="SHARING_DISABLED")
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
        db, job_id, caller_user_id, worker_id=payload.worker_id, for_update=True
    )
    assert_worker_completable(job, job_worker)
    if job.training_mode == "distributed" and job_worker.worker_rank != 0 and payload.artifacts:
        raise JobServiceError(
            status_code=400,
            message="Only Rank 0 may register output artifacts for distributed jobs.",
            code="RANK0_ARTIFACTS_ONLY",
            field="artifacts",
        )

    rank_final_status = resolve_rank_final_status(job, payload.status)
    declared_items = (
        payload.artifacts
        if rank_final_status == "completed"
        else [item for item in payload.artifacts if item.artifact_type.strip() == "checkpoint"]
    )
    validated_artifacts = validate_declared_artifacts(job.job_id, declared_items)
    has_new_checkpoint = any(atype == "checkpoint" for _n, atype, _k, _h, _s in validated_artifacts)
    target_worker_id = worker.worker_id

    if validated_artifacts:
        await db.rollback()
        await _verify_artifacts_in_storage(storage, validated_artifacts)
        job, job_worker, worker = await _get_job_for_assigned_worker(
            db, job_id, caller_user_id, worker_id=target_worker_id, for_update=True
        )
        assert_worker_completable(job, job_worker)
        rank_final_status = resolve_rank_final_status(job, payload.status)
        declared_items = (
            payload.artifacts
            if rank_final_status == "completed"
            else [item for item in payload.artifacts if item.artifact_type.strip() == "checkpoint"]
        )
        validated_artifacts = validate_declared_artifacts(job.job_id, declared_items)
        has_new_checkpoint = any(atype == "checkpoint" for _n, atype, _k, _h, _s in validated_artifacts)

    now = datetime.now(UTC)

    def _record_rank_meta(meta: dict[str, object]) -> None:
        mark_worker_finalized(meta, target_worker_id)
        if job.status == "running" or job_worker.worker_rank == 0:
            meta["phase_timings"] = payload.phase_timings.model_dump()
            meta["cuda_oom_detected"] = bool(meta.get("cuda_oom_detected", False)) or payload.cuda_oom_detected
        if payload.error_message and job.status != "failed":
            meta["error_message"] = payload.error_message

    mutate_runtime_metadata(job, _record_rank_meta)
    summary_msg = payload.error_message or (
        f"Rank {job_worker.worker_rank} finished with status '{rank_final_status}' "
        f"({len(validated_artifacts)} output artifact(s))."
    )

    if validated_artifacts:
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
            has_new_checkpoint=has_new_checkpoint,
        )
    else:
        all_workers = list(
            (
                await db.scalars(
                    select(JobWorker)
                    .where(JobWorker.job_id == job.job_id)
                    .order_by(JobWorker.worker_rank.asc())
                    .with_for_update()
                )
            ).all()
        )
        job_worker.status = rank_final_status
        job_worker.finished_at = now
        if rank_final_status == "completed":
            if all(jw.status == "completed" for jw in all_workers):
                job.status = "completed"
                job.completed_at = now
                mutate_runtime_metadata(job, lambda meta: meta.__setitem__("execution_finalized", True))
                prefixes_to_clean = [f"jobs/{job.job_id}/input/"]
                event_type = "job_completed"
            else:
                event_type = "rank_completed"
        else:
            all_finished = all(jw.finished_at is not None for jw in all_workers)
            if all_finished:
                mutate_runtime_metadata(job, lambda meta: meta.__setitem__("execution_finalized", True))
                prefixes_to_clean = await reclaim_prefixes_for_finished_job(
                    db,
                    job,
                    all_finished=True,
                    terminal_job_status=job.status,
                    has_new_checkpoint=has_new_checkpoint,
                )
            event_type = f"job_{rank_final_status}"

        db.add(JobEvent(job_id=job.job_id, worker_id=target_worker_id, event_type=event_type, message=summary_msg))

    final_job_status = job.status
    await db.commit()
    await reclaim_job_prefixes(storage, prefixes_to_clean)
    await db.refresh(job)
    return await load_job_detail(
        db,
        job,
        storage=storage,
        include_download_urls=(final_job_status == "completed" or has_new_checkpoint),
        viewer_worker_id=target_worker_id,
    )
