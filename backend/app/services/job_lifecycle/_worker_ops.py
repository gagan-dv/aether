"""Worker-side job execution lifecycle: SKIP LOCKED claiming, events, artifacts, completion."""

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
from app.services.job_lifecycle._hydration import load_job_detail
from app.services.job_lifecycle._locks import (
    find_friendship_between,
    get_owned_worker,
    lock_job_children,
)
from app.services.job_lifecycle._metadata import (
    JobRuntimeMetadata,
    get_job_ddp_context,
    read_metadata,
    write_metadata,
)
from app.services.job_lifecycle._quorum import (
    SiblingCancelSpec,
    cancel_sibling_workers,
    reclaim_prefixes_for_finished_job,
)
from app.services.job_lifecycle._storage_keys import (
    ARTIFACT_TYPE_CHECKPOINT,
    ARTIFACT_TYPE_INPUT,
    CHECKPOINT_LATEST_NAME,
    job_input_prefix,
    job_output_key,
    reclaim_job_prefixes,
)
from app.services.job_lifecycle._validation import (
    ACTIVE_WORKER_STATUSES,
    JobServiceError,
    assert_worker_completable,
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


async def _lock_job_for_assigned_worker(
    db: AsyncSession,
    job_id: UUID,
    owner_user_id: UUID,
    *,
    worker_id: UUID | None = None,
) -> tuple[Job, JobWorker, Worker, list[JobWorker]]:
    """Resolve and lock Worker -> Job -> JobApproval -> JobWorker in canonical order."""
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
        raise JobServiceError(
            status_code=404,
            message="Worker assignment not found for this job.",
            code="WORKER_ASSIGNMENT_NOT_FOUND",
        )

    if worker_id is not None:
        matched = next(((jw, w) for jw, w in rows if w.worker_id == worker_id), None)
        if matched is None:
            raise JobServiceError(
                status_code=404,
                message="Worker assignment not found for this job.",
                code="WORKER_ASSIGNMENT_NOT_FOUND",
            )
        if matched[1].owner_user_id != owner_user_id:
            raise JobServiceError(
                status_code=403,
                message="Only the assigned worker owner may update execution state.",
                code="FORBIDDEN",
            )
        target_worker_id = matched[1].worker_id
    else:
        owned = [(jw, w) for jw, w in rows if w.owner_user_id == owner_user_id]
        if not owned:
            raise JobServiceError(
                status_code=403,
                message="Only the assigned worker owner may update execution state.",
                code="FORBIDDEN",
            )
        active = next(
            ((jw, w) for jw, w in owned if jw.finished_at is None and jw.status in {"running", "cancelling", "assigned"}),
            owned[0],
        )
        target_worker_id = active[1].worker_id

    # Canonical lock order: Worker -> Job -> JobApproval -> JobWorker
    worker = await db.scalar(select(Worker).where(Worker.worker_id == target_worker_id).with_for_update())
    job = await db.scalar(select(Job).where(Job.job_id == job_id).with_for_update())
    if worker is None or job is None:
        raise JobServiceError(status_code=404, message="Training job or worker assignment not found.", code="JOB_NOT_FOUND")
    _approvals, all_job_workers = await lock_job_children(db, job_id)
    job_worker = next((jw for jw in all_job_workers if jw.worker_id == target_worker_id), None)
    if job_worker is None:
        raise JobServiceError(status_code=404, message="Worker assignment not found for this job.", code="WORKER_ASSIGNMENT_NOT_FOUND")
    return job, job_worker, worker, all_job_workers


async def claim_next_worker_job(
    db: AsyncSession,
    current_user: User,
    worker_id: UUID,
    *,
    storage: StorageService,
) -> WorkerJobClaimResponse:
    """Atomically claim the oldest valid approved/running rank assignment for a worker."""
    worker = await get_owned_worker(db, worker_id, current_user.user_id, for_update=True)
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
    excluded_job_ids: set[UUID] = set()

    while True:
        # Lock only Job during skip_locked selection so cancel_sibling_workers -> lock_job_children
        # always acquires JobApproval -> JobWorker in canonical order without lock inversion.
        clauses = [
            JobWorker.worker_id == target_worker_id,
            Job.status.in_(("approved", "running")),
            JobWorker.status.in_(("assigned", "pending")),
            JobWorker.finished_at.is_(None),
        ]
        if excluded_job_ids:
            clauses.append(Job.job_id.not_in(excluded_job_ids))
        row = (
            await db.execute(
                select(Job, JobWorker.job_worker_id)
                .join(JobWorker, JobWorker.job_id == Job.job_id)
                .where(*clauses)
                .order_by(Job.created_at.asc(), JobWorker.worker_rank.asc())
                .limit(1)
                .with_for_update(of=(Job,), skip_locked=True)
            )
        ).first()
        if row is None:
            break

        job, candidate_jw_id = row
        excluded_job_ids.add(job.job_id)
        if (
            await find_friendship_between(
                db, job.sender_user_id, worker.owner_user_id, accepted_only=True
            )
            is None
        ):
            # Reserve "rejected" strictly for unclaimed pre-execution jobs; running DDP jobs
            # fail cleanly so sibling ranks finish and S3 cleanup waits for all_finished.
            is_running = job.status == "running"
            unfriend_status = "failed" if is_running else "rejected"
            prefixes_to_clean.extend(
                await cancel_sibling_workers(
                    db,
                    job,
                    SiblingCancelSpec(
                        terminal_status=unfriend_status,
                        reason="Friendship ended before worker claimed the job.",
                        event_type=f"job_{unfriend_status}",
                        trigger_worker_id=target_worker_id,
                        mark_trigger_status=unfriend_status,
                    ),
                    now=now,
                )
            )
            continue

        input_artifact = await db.scalar(
            select(Artifact).where(
                Artifact.job_id == job.job_id,
                Artifact.artifact_type == ARTIFACT_TYPE_INPUT,
            )
        )
        if input_artifact is None:
            prefixes_to_clean.extend(
                await cancel_sibling_workers(
                    db,
                    job,
                    SiblingCancelSpec(
                        terminal_status="failed",
                        reason="Claimed job is missing its input archive artifact.",
                        event_type="job_failed",
                        trigger_worker_id=target_worker_id,
                        mark_trigger_status="failed",
                    ),
                    now=now,
                )
            )
            continue

        _approvals, job_workers = await lock_job_children(db, job.job_id)
        job_worker = next((jw for jw in job_workers if jw.job_worker_id == candidate_jw_id), None)
        if (
            job_worker is None
            or job_worker.finished_at is not None
            or job_worker.status not in {"assigned", "pending"}
        ):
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
    meta = read_metadata(claimed_job)
    ddp_backend, master_addr, master_port = get_job_ddp_context(claimed_job, meta=meta)
    input_storage_key, input_sha256, archive_filename = (
        claimed_input.storage_key,
        claimed_input.file_hash,
        claimed_input.artifact_name,
    )
    resume_meta = meta.resume

    await db.commit()
    await reclaim_job_prefixes(storage, prefixes_to_clean)
    await db.refresh(claimed_job)

    input_download_url: str | None = None
    resume_download_url: str | None = None
    resume_sha256: str | None = None
    resume_filename: str | None = None
    if meta.is_p2p_transfer and meta.transfer_base_url is not None:
        input_download_url = f"{meta.transfer_base_url.rstrip('/')}/transfer/{claimed_job.job_id}/bundle"
    else:
        input_download_url = await asyncio.to_thread(
            storage.generate_presigned_get_url, input_storage_key, expires_in=900
        )
        if resume_meta is not None:
            resume_download_url = await asyncio.to_thread(
                storage.generate_presigned_get_url,
                resume_meta.storage_key,
                expires_in=900,
            )
    if resume_meta is not None:
        resume_sha256 = resume_meta.file_hash
        resume_filename = resume_meta.artifact_name.split("/")[-1] or CHECKPOINT_LATEST_NAME
    detail = await load_job_detail(db, claimed_job, viewer_worker_id=target_worker_id)
    return WorkerJobClaimResponse(
        job=detail,
        training_mode=claimed_mode,  # type: ignore[arg-type]
        worker_rank=claimed_rank,
        world_size=claimed_world_size,
        master_addr=master_addr if claimed_mode == "distributed" else None,
        master_port=master_port if claimed_mode == "distributed" else None,
        ddp_backend=ddp_backend,
        transfer_base_url=meta.transfer_base_url,
        transfer_token=meta.transfer_token,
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
    job, job_worker, worker, _all = await _lock_job_for_assigned_worker(
        db, job_id, current_user.user_id, worker_id=payload.worker_id
    )
    if (
        job_worker.started_at is None
        or job.status not in {"running", "stopped", "failed"}
        or read_metadata(job).is_worker_finalized(job, job_worker)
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
    job, job_worker, worker, _all = await _lock_job_for_assigned_worker(
        db, job_id, current_user.user_id, worker_id=payload.worker_id
    )
    if (
        job_worker.started_at is None
        or job.status != "running"
        or read_metadata(job).is_worker_finalized(job, job_worker)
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
    storage_key = job_output_key(job.job_id, rel_name)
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


def _resolve_completion_plan(
    job: Job,
    job_worker: JobWorker,
    payload: JobCompleteRequest,
    *,
    meta: JobRuntimeMetadata,
) -> tuple[str, list[tuple[str, str, str, str, int]], bool]:
    """Enforce Rank-0 ownership, final rank status, validated artifacts, and checkpoint presence."""
    if job.training_mode == "distributed" and job_worker.worker_rank != 0 and payload.artifacts:
        raise JobServiceError(
            status_code=400,
            message="Only Rank 0 may register output artifacts for distributed jobs.",
            code="RANK0_ARTIFACTS_ONLY",
            field="artifacts",
        )
    assert_worker_completable(job, job_worker, meta=meta)
    rank_final_status = resolve_rank_final_status(job, payload.status)
    declared_items = (
        payload.artifacts
        if rank_final_status == "completed"
        else [item for item in payload.artifacts if item.artifact_type.strip() == ARTIFACT_TYPE_CHECKPOINT]
    )
    validated_artifacts = validate_declared_artifacts(
        job.job_id,
        declared_items,
        is_p2p=meta.is_p2p_transfer,
    )
    has_new_checkpoint = any(
        atype == ARTIFACT_TYPE_CHECKPOINT for _n, atype, _k, _h, _s in validated_artifacts
    )
    return rank_final_status, validated_artifacts, has_new_checkpoint


async def complete_worker_job(
    db: AsyncSession,
    current_user: User,
    job_id: UUID,
    payload: JobCompleteRequest,
    *,
    storage: StorageService,
) -> JobDetailResponse:
    """Finalize one worker rank (409 on duplicate), enforcing Rank-0 artifacts and DDP quorum."""
    caller_user_id = current_user.user_id
    job, job_worker, worker, all_workers = await _lock_job_for_assigned_worker(
        db, job_id, caller_user_id, worker_id=payload.worker_id
    )
    meta = read_metadata(job)
    rank_final_status, validated_artifacts, has_new_checkpoint = _resolve_completion_plan(
        job, job_worker, payload, meta=meta
    )
    target_worker_id = worker.worker_id

    if validated_artifacts and not meta.is_p2p_transfer:
        await db.rollback()
        await _verify_artifacts_in_storage(storage, validated_artifacts)
        job, job_worker, worker, all_workers = await _lock_job_for_assigned_worker(
            db, job_id, caller_user_id, worker_id=target_worker_id
        )
        meta = read_metadata(job)
        rank_final_status, validated_artifacts, has_new_checkpoint = _resolve_completion_plan(
            job, job_worker, payload, meta=meta
        )

    now = datetime.now(UTC)
    meta.mark_worker_finalized(target_worker_id)
    if job.status == "running" or job_worker.worker_rank == 0:
        meta.phase_timings = payload.phase_timings
        meta.cuda_oom_detected = meta.cuda_oom_detected or payload.cuda_oom_detected
    # Only record worker error text while actively running so an already-recorded stop reason stays intact.
    if payload.error_message and job.status == "running":
        meta.error_message = payload.error_message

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
            SiblingCancelSpec(
                terminal_status=rank_final_status,
                reason=summary_msg,
                event_type=f"job_{rank_final_status}",
                trigger_worker_id=target_worker_id,
                mark_trigger_status=rank_final_status,
                preserve_existing_error=bool(payload.error_message),
                has_new_checkpoint=has_new_checkpoint,
            ),
            now=now,
            meta=meta,
        )
    else:
        job_worker.status = rank_final_status
        job_worker.finished_at = now
        if rank_final_status == "completed":
            if all(jw.status == "completed" for jw in all_workers):
                job.status = "completed"
                job.completed_at = now
                meta.execution_finalized = True
                prefixes_to_clean = [job_input_prefix(job.job_id)]
                event_type = "job_completed"
            else:
                event_type = "rank_completed"
        else:
            if all(jw.finished_at is not None for jw in all_workers):
                meta.execution_finalized = True
                prefixes_to_clean = await reclaim_prefixes_for_finished_job(
                    db,
                    job,
                    all_finished=True,
                    terminal_job_status=job.status,
                    has_new_checkpoint=has_new_checkpoint,
                )
            event_type = f"job_{rank_final_status}"

        write_metadata(job, meta)
        db.add(
            JobEvent(
                job_id=job.job_id,
                worker_id=target_worker_id,
                event_type=event_type,
                message=summary_msg,
            )
        )

    final_job_status = job.status
    is_p2p = meta.is_p2p_transfer
    await db.commit()
    if not is_p2p:
        await reclaim_job_prefixes(storage, prefixes_to_clean)
    await db.refresh(job)
    return await load_job_detail(
        db,
        job,
        storage=None if is_p2p else storage,
        include_download_urls=(not is_p2p) and (final_job_status == "completed" or has_new_checkpoint),
        viewer_worker_id=target_worker_id,
    )
