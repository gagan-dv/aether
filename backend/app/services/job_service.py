"""Single-GPU job orchestration, approval lifecycle, execution claims, and event feeds."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import PurePosixPath
import re
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppServiceError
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
    ArtifactPresignRequest,
    ArtifactPresignResponse,
    ArtifactResponse,
    JobApprovalResponse,
    JobCompleteRequest,
    JobCreateRequest,
    JobCreateResponse,
    JobDetailResponse,
    JobEventItemResponse,
    JobEventsBatchRequest,
    JobEventsBatchResponse,
    JobEventsFeedResponse,
    JobListItemResponse,
    JobsListResponse,
    JobWorkerResponse,
    PhaseTimingsPayload,
    RespondDecision,
    WorkerJobClaimResponse,
)
from app.services.storage_service import StorageService, StorageServiceError
from app.services.worker_service import _get_owned_worker, is_worker_online

TERMINAL_JOB_STATUSES: frozenset[str] = frozenset(
    {"completed", "failed", "rejected", "stopped"}
)
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_ARCHIVE_SUFFIXES = (".zip", ".tar.gz", ".tgz", ".tar.bz2", ".tar.xz", ".tar")


class JobServiceError(AppServiceError):
    """Domain error raised across job submission, approval, claiming, and execution."""


def _validate_relative_path(
    raw: str,
    field: str,
    *,
    require_py: bool = False,
) -> str:
    cleaned = raw.strip()
    if not cleaned or "\x00" in cleaned or "\\" in cleaned:
        raise JobServiceError(
            status_code=422,
            message=f"Invalid relative path for {field}.",
            code="VALIDATION_ERROR",
            field=field,
        )
    if cleaned.startswith("/") or re.match(r"^[A-Za-z]:", cleaned):
        raise JobServiceError(
            status_code=422,
            message=f"{field} must be a relative path inside the job workspace.",
            code="VALIDATION_ERROR",
            field=field,
        )
    posix = PurePosixPath(cleaned)
    if posix.is_absolute() or any(part in {"..", "", "."} for part in posix.parts):
        raise JobServiceError(
            status_code=422,
            message=f"{field} contains forbidden traversal segments.",
            code="VALIDATION_ERROR",
            field=field,
        )
    normalized = posix.as_posix()
    if require_py and not normalized.lower().endswith(".py"):
        raise JobServiceError(
            status_code=422,
            message="entry_file must point to a .py Python script.",
            code="VALIDATION_ERROR",
            field=field,
        )
    return normalized


def _validate_archive_filename(raw: str) -> str:
    cleaned = raw.strip()
    if (
        not cleaned
        or "/" in cleaned
        or "\\" in cleaned
        or "\x00" in cleaned
        or cleaned in {".", ".."}
        or ".." in cleaned
    ):
        raise JobServiceError(
            status_code=422,
            message="archive_filename must be a plain filename without directories.",
            code="VALIDATION_ERROR",
            field="archive_filename",
        )
    if not cleaned.lower().endswith(_ARCHIVE_SUFFIXES):
        raise JobServiceError(
            status_code=422,
            message="archive_filename must end with .zip, .tar, .tar.gz, .tgz, .tar.bz2, or .tar.xz.",
            code="VALIDATION_ERROR",
            field="archive_filename",
        )
    return cleaned


def _validate_sha256(raw: str, field: str = "archive_sha256") -> str:
    cleaned = raw.strip().lower()
    if not _SHA256_RE.match(cleaned):
        raise JobServiceError(
            status_code=422,
            message=f"{field} must be a valid 64-character SHA-256 hex digest.",
            code="VALIDATION_ERROR",
            field=field,
        )
    return cleaned


async def _is_accepted_friend(
    db: AsyncSession,
    user_a: UUID,
    user_b: UUID,
) -> bool:
    edge_id = await db.scalar(
        select(Friendship.friendship_id).where(
            Friendship.status == "accepted",
            or_(
                and_(Friendship.requester_id == user_a, Friendship.receiver_id == user_b),
                and_(Friendship.requester_id == user_b, Friendship.receiver_id == user_a),
            ),
        )
    )
    return edge_id is not None


async def _hydrate_jobs_map(
    db: AsyncSession,
    jobs: list[Job],
) -> dict[UUID, dict[str, Any]]:
    if not jobs:
        return {}

    job_ids = [j.job_id for j in jobs]
    approvals = list(
        (await db.scalars(select(JobApproval).where(JobApproval.job_id.in_(job_ids)))).all()
    )
    assignments = list(
        (
            await db.scalars(
                select(JobWorker)
                .where(JobWorker.job_id.in_(job_ids))
                .order_by(JobWorker.worker_rank.asc())
            )
        ).all()
    )

    approval_by_job = {a.job_id: a for a in approvals}
    assignment_by_job: dict[UUID, JobWorker] = {}
    for assignment in assignments:
        assignment_by_job.setdefault(assignment.job_id, assignment)

    worker_ids = {
        *(a.worker_id for a in approvals),
        *(w.worker_id for w in assignments),
    }
    workers = (
        list((await db.scalars(select(Worker).where(Worker.worker_id.in_(worker_ids)))).all())
        if worker_ids
        else []
    )
    worker_by_id = {w.worker_id: w for w in workers}

    gpus = (
        list(
            (
                await db.scalars(
                    select(GpuDevice)
                    .where(GpuDevice.worker_id.in_(worker_ids))
                    .order_by(GpuDevice.gpu_id.asc())
                )
            ).all()
        )
        if worker_ids
        else []
    )
    gpu_name_by_worker: dict[UUID, str] = {}
    for gpu in gpus:
        gpu_name_by_worker.setdefault(gpu.worker_id, gpu.gpu_name)

    user_ids = {
        *(j.sender_user_id for j in jobs),
        *(a.approver_user_id for a in approvals),
        *(w.owner_user_id for w in workers),
    }
    users = (
        list((await db.scalars(select(User).where(User.user_id.in_(user_ids)))).all())
        if user_ids
        else []
    )
    user_by_id = {u.user_id: u for u in users}

    hydrated: dict[UUID, dict[str, Any]] = {}
    for job in jobs:
        approval = approval_by_job.get(job.job_id)
        assignment = assignment_by_job.get(job.job_id)
        target_worker_id = (
            assignment.worker_id
            if assignment is not None
            else (approval.worker_id if approval is not None else None)
        )
        worker = worker_by_id.get(target_worker_id) if target_worker_id else None
        approver_id = (
            approval.approver_user_id
            if approval is not None
            else (worker.owner_user_id if worker is not None else None)
        )
        sender = user_by_id[job.sender_user_id]
        approver = user_by_id.get(approver_id) if approver_id else None

        hydrated[job.job_id] = {
            "approval": approval,
            "assignment": assignment,
            "worker": worker,
            "gpu_name": gpu_name_by_worker.get(target_worker_id) if target_worker_id else None,
            "sender": sender,
            "approver": approver,
        }
    return hydrated


def _to_list_item(job: Job, ctx: dict[str, Any]) -> JobListItemResponse:
    sender: User = ctx["sender"]
    approver: User | None = ctx["approver"]
    worker: Worker | None = ctx["worker"]
    approval: JobApproval | None = ctx["approval"]

    return JobListItemResponse(
        job_id=str(job.job_id),
        job_name=job.job_name,
        entry_file=job.entry_file,
        training_mode=job.training_mode,  # type: ignore[arg-type]
        world_size=job.world_size,
        status=job.status,  # type: ignore[arg-type]
        sender_user_id=str(sender.user_id),
        sender_name=sender.name,
        sender_aether_id=sender.aether_id,
        approver_user_id=str(approver.user_id) if approver is not None else None,
        approver_name=approver.name if approver is not None else None,
        approver_aether_id=approver.aether_id if approver is not None else None,
        target_worker_id=str(worker.worker_id) if worker is not None else None,
        target_worker_name=worker.worker_name if worker is not None else None,
        target_gpu_name=ctx["gpu_name"],
        approval_decision=approval.decision if approval is not None else None,  # type: ignore[arg-type]
        upload_verified=bool(job.runtime_metadata.get("upload_verified", False)),
        created_at=job.created_at,
        completed_at=job.completed_at,
    )


def _to_detail_response(
    job: Job,
    ctx: dict[str, Any],
    artifacts: list[Artifact],
    *,
    storage: StorageService | None = None,
    include_download_urls: bool = False,
) -> JobDetailResponse:
    base = _to_list_item(job, ctx)
    approval: JobApproval | None = ctx["approval"]
    assignment: JobWorker | None = ctx["assignment"]
    meta = dict(job.runtime_metadata or {})
    raw_timings = meta.get("phase_timings")
    timings = (
        PhaseTimingsPayload(**raw_timings)
        if isinstance(raw_timings, dict)
        and {"t_download", "t_setup", "t_train", "t_upload"}.issubset(raw_timings)
        else None
    )

    serialized_artifacts: list[ArtifactResponse] = []
    for item in artifacts:
        download_url: str | None = None
        if include_download_urls and storage is not None and item.artifact_type != "input_archive":
            download_url = storage.generate_presigned_get_url(item.storage_key, expires_in=900)
        serialized_artifacts.append(
            ArtifactResponse(
                artifact_id=str(item.artifact_id),
                artifact_name=item.artifact_name,
                artifact_type=item.artifact_type,
                storage_key=item.storage_key,
                file_hash=item.file_hash,
                size_bytes=item.size_bytes,
                uploaded_at=item.uploaded_at,
                download_url=download_url,
            )
        )

    return JobDetailResponse(
        **base.model_dump(),
        requirements_file=job.requirements_file,
        configuration=dict(job.configuration or {}),
        runtime_metadata=meta,
        phase_timings=timings,
        cuda_oom_detected=bool(meta.get("cuda_oom_detected", False)),
        error_message=meta.get("error_message"),
        approval=(
            JobApprovalResponse(
                approval_id=str(approval.approval_id),
                worker_id=str(approval.worker_id),
                approver_user_id=str(approval.approver_user_id),
                decision=approval.decision,  # type: ignore[arg-type]
                decided_at=approval.decided_at,
            )
            if approval is not None
            else None
        ),
        worker_assignment=(
            JobWorkerResponse(
                job_worker_id=str(assignment.job_worker_id),
                worker_id=str(assignment.worker_id),
                worker_rank=assignment.worker_rank,
                status=assignment.status,
                started_at=assignment.started_at,
                finished_at=assignment.finished_at,
            )
            if assignment is not None
            else None
        ),
        artifacts=serialized_artifacts,
    )


async def _load_job_detail(
    db: AsyncSession,
    job: Job,
    *,
    storage: StorageService | None = None,
    include_download_urls: bool = False,
) -> JobDetailResponse:
    ctx_map = await _hydrate_jobs_map(db, [job])
    artifacts = list(
        (
            await db.scalars(
                select(Artifact)
                .where(Artifact.job_id == job.job_id)
                .order_by(Artifact.uploaded_at.asc(), Artifact.artifact_name.asc())
            )
        ).all()
    )
    return _to_detail_response(
        job,
        ctx_map[job.job_id],
        artifacts,
        storage=storage,
        include_download_urls=include_download_urls,
    )


async def _get_job_for_participant(
    db: AsyncSession,
    job_id: UUID,
    user_id: UUID,
    *,
    for_update: bool = False,
) -> tuple[Job, JobApproval | None]:
    stmt = select(Job).where(Job.job_id == job_id)
    if for_update:
        stmt = stmt.with_for_update()
    job = await db.scalar(stmt)
    if job is None:
        raise JobServiceError(
            status_code=404,
            message="Training job not found.",
            code="JOB_NOT_FOUND",
        )

    approval_stmt = select(JobApproval).where(JobApproval.job_id == job.job_id)
    if for_update:
        approval_stmt = approval_stmt.with_for_update()
    approval = await db.scalar(approval_stmt)

    is_sender = job.sender_user_id == user_id
    is_approver = approval is not None and approval.approver_user_id == user_id
    if not is_sender and not is_approver:
        raise JobServiceError(
            status_code=403,
            message="You are not authorized to access this job.",
            code="FORBIDDEN",
        )
    return job, approval


async def _get_job_for_assigned_worker(
    db: AsyncSession,
    job_id: UUID,
    owner_user_id: UUID,
    *,
    for_update: bool = False,
) -> tuple[Job, JobWorker, Worker]:
    stmt = select(Job).where(Job.job_id == job_id)
    if for_update:
        stmt = stmt.with_for_update()
    job = await db.scalar(stmt)
    if job is None:
        raise JobServiceError(
            status_code=404,
            message="Training job not found.",
            code="JOB_NOT_FOUND",
        )

    jw_stmt = (
        select(JobWorker, Worker)
        .join(Worker, Worker.worker_id == JobWorker.worker_id)
        .where(JobWorker.job_id == job.job_id)
    )
    if for_update:
        jw_stmt = jw_stmt.with_for_update(of=JobWorker)
    row = (await db.execute(jw_stmt)).first()
    if row is None:
        raise JobServiceError(
            status_code=404,
            message="Worker assignment not found for this job.",
            code="WORKER_ASSIGNMENT_NOT_FOUND",
        )
    job_worker, worker = row
    if worker.owner_user_id != owner_user_id:
        raise JobServiceError(
            status_code=403,
            message="Only the assigned worker owner may update execution state.",
            code="FORBIDDEN",
        )
    return job, job_worker, worker


async def create_job(
    db: AsyncSession,
    current_user: User,
    payload: JobCreateRequest,
    *,
    timeout_seconds: int,
    storage: StorageService,
) -> JobCreateResponse:
    """Validate friend trust + worker liveness, create pending job, and return upload URL."""
    job_name = payload.job_name.strip()
    if not job_name:
        raise JobServiceError(
            status_code=422,
            message="job_name cannot be blank.",
            code="VALIDATION_ERROR",
            field="job_name",
        )
    entry_file = _validate_relative_path(payload.entry_file, "entry_file", require_py=True)
    requirements_file = (
        _validate_relative_path(payload.requirements_file, "requirements_file")
        if payload.requirements_file and payload.requirements_file.strip()
        else None
    )
    archive_filename = _validate_archive_filename(payload.archive_filename)
    archive_sha256 = _validate_sha256(payload.archive_sha256, "archive_sha256")

    worker = await db.scalar(
        select(Worker).where(Worker.worker_id == payload.target_worker_id)
    )
    if worker is None:
        raise JobServiceError(
            status_code=404,
            message="Target worker not found.",
            code="WORKER_NOT_FOUND",
            field="target_worker_id",
        )
    if worker.owner_user_id == current_user.user_id:
        raise JobServiceError(
            status_code=403,
            message="Cannot submit a peer training job to your own worker.",
            code="SELF_TARGET_FORBIDDEN",
            field="target_worker_id",
        )
    if not await _is_accepted_friend(db, current_user.user_id, worker.owner_user_id):
        raise JobServiceError(
            status_code=403,
            message="Target worker must belong to an accepted friend.",
            code="TARGET_NOT_FRIEND",
            field="target_worker_id",
        )

    now = datetime.now(UTC)
    if not is_worker_online(worker, now, timeout_seconds) or not worker.sharing_enabled:
        raise JobServiceError(
            status_code=409,
            message="Target worker is currently offline or has GPU sharing disabled.",
            code="WORKER_UNAVAILABLE",
            field="target_worker_id",
        )

    job_id = uuid4()
    storage_key = f"jobs/{job_id}/input/{archive_filename}"

    storage.ensure_bucket_exists()
    upload_url = storage.generate_presigned_put_url(storage_key, expires_in=900)

    job = Job(
        job_id=job_id,
        sender_user_id=current_user.user_id,
        job_name=job_name,
        entry_file=entry_file,
        requirements_file=requirements_file,
        configuration=dict(payload.configuration or {}),
        runtime_metadata={
            "archive_filename": archive_filename,
            "archive_sha256": archive_sha256,
            "archive_size_bytes": payload.archive_size_bytes,
            "upload_verified": False,
        },
        training_mode="single",
        world_size=1,
        status="pending",
    )
    approval = JobApproval(
        job_id=job_id,
        worker_id=worker.worker_id,
        approver_user_id=worker.owner_user_id,
        decision="pending",
    )
    job_worker = JobWorker(
        job_id=job_id,
        worker_id=worker.worker_id,
        worker_rank=0,
        status="pending",
    )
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
        worker_id=worker.worker_id,
        event_type="job_created",
        message=f"Job '{job_name}' created by {current_user.name}; awaiting archive upload.",
    )

    db.add(job)
    await db.flush()
    db.add_all([approval, job_worker, input_artifact, created_event])
    await db.commit()
    await db.refresh(job)

    detail = await _load_job_detail(db, job)
    return JobCreateResponse(
        job=detail,
        upload_url=upload_url,
        storage_key=storage_key,
    )


async def verify_job_input_upload(
    db: AsyncSession,
    current_user: User,
    job_id: UUID,
    *,
    storage: StorageService,
) -> JobDetailResponse:
    """Confirm input archive presence and SHA-256 checksum inside RustFS."""
    job = await db.scalar(
        select(Job).where(Job.job_id == job_id).with_for_update()
    )
    if job is None:
        raise JobServiceError(
            status_code=404,
            message="Training job not found.",
            code="JOB_NOT_FOUND",
        )
    if job.sender_user_id != current_user.user_id:
        raise JobServiceError(
            status_code=403,
            message="Only the job sender can confirm upload completion.",
            code="FORBIDDEN",
        )
    if job.status != "pending":
        raise JobServiceError(
            status_code=409,
            message="Upload confirmation is only allowed while the job is pending.",
            code="JOB_NOT_PENDING",
        )

    input_artifact = await db.scalar(
        select(Artifact).where(
            Artifact.job_id == job.job_id,
            Artifact.artifact_type == "input_archive",
        )
    )
    if input_artifact is None:
        raise JobServiceError(
            status_code=404,
            message="Input archive metadata missing for this job.",
            code="INPUT_ARCHIVE_MISSING",
        )

    try:
        verification = storage.verify_object_sha256(
            input_artifact.storage_key,
            input_artifact.file_hash,
        )
    except StorageServiceError as exc:
        if exc.status_code == 404:
            raise JobServiceError(
                status_code=400,
                message="Input archive has not been uploaded to storage yet.",
                code="INPUT_ARCHIVE_NOT_UPLOADED",
            ) from exc
        raise

    if not verification.matches:
        raise JobServiceError(
            status_code=409,
            message=(
                f"Uploaded archive SHA-256 mismatch: expected {verification.expected_sha256}, "
                f"got {verification.actual_sha256}."
            ),
            code="HASH_MISMATCH",
        )
    if verification.size_bytes != input_artifact.size_bytes:
        raise JobServiceError(
            status_code=409,
            message=(
                f"Uploaded archive size mismatch: expected {input_artifact.size_bytes} bytes, "
                f"got {verification.size_bytes}."
            ),
            code="SIZE_MISMATCH",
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
            message=f"Input archive verified ({verification.size_bytes} bytes, sha256={verification.actual_sha256[:12]}...).",
        )
    )
    await db.commit()
    await db.refresh(job)
    return await _load_job_detail(db, job)


async def list_jobs_for_user(
    db: AsyncSession,
    current_user: User,
) -> JobsListResponse:
    """List sent and received jobs for the authenticated user, newest first."""
    sent_rows = list(
        (
            await db.scalars(
                select(Job)
                .where(Job.sender_user_id == current_user.user_id)
                .order_by(Job.created_at.desc())
            )
        ).all()
    )
    received_rows = list(
        (
            await db.scalars(
                select(Job)
                .join(JobApproval, JobApproval.job_id == Job.job_id)
                .where(JobApproval.approver_user_id == current_user.user_id)
                .order_by(Job.created_at.desc())
            )
        ).all()
    )

    combined = {j.job_id: j for j in [*sent_rows, *received_rows]}
    ctx_map = await _hydrate_jobs_map(db, list(combined.values()))

    return JobsListResponse(
        sent_jobs=[_to_list_item(job, ctx_map[job.job_id]) for job in sent_rows],
        received_jobs=[_to_list_item(job, ctx_map[job.job_id]) for job in received_rows],
    )


async def get_job_detail(
    db: AsyncSession,
    current_user: User,
    job_id: UUID,
    *,
    storage: StorageService,
    include_download_urls: bool = True,
) -> JobDetailResponse:
    """Return full job detail + presigned download URLs for authorized sender or approver."""
    job, _approval = await _get_job_for_participant(db, job_id, current_user.user_id)
    return await _load_job_detail(
        db,
        job,
        storage=storage,
        include_download_urls=include_download_urls,
    )


async def respond_to_job_approval(
    db: AsyncSession,
    current_user: User,
    job_id: UUID,
    decision: RespondDecision,
) -> JobDetailResponse:
    """Atomically approve or reject a pending job on behalf of the target worker owner."""
    job = await db.scalar(select(Job).where(Job.job_id == job_id).with_for_update())
    if job is None:
        raise JobServiceError(
            status_code=404,
            message="Training job not found.",
            code="JOB_NOT_FOUND",
        )

    approval = await db.scalar(
        select(JobApproval)
        .where(JobApproval.job_id == job.job_id)
        .with_for_update()
    )
    if approval is None:
        raise JobServiceError(
            status_code=404,
            message="Approval record not found for this job.",
            code="APPROVAL_NOT_FOUND",
        )
    if approval.approver_user_id != current_user.user_id:
        raise JobServiceError(
            status_code=403,
            message="Only the target worker owner may approve or reject this job.",
            code="FORBIDDEN",
        )
    if job.status != "pending" or approval.decision != "pending":
        raise JobServiceError(
            status_code=409,
            message="This job has already been decided or cancelled.",
            code="JOB_NOT_PENDING",
        )

    job_worker = await db.scalar(
        select(JobWorker)
        .where(JobWorker.job_id == job.job_id, JobWorker.worker_id == approval.worker_id)
        .with_for_update()
    )
    now = datetime.now(UTC)

    if decision == "approved":
        if not bool((job.runtime_metadata or {}).get("upload_verified", False)):
            raise JobServiceError(
                status_code=409,
                message="Input archive upload has not been verified yet.",
                code="INPUT_UPLOAD_NOT_VERIFIED",
            )
        worker = await db.scalar(
            select(Worker)
            .where(Worker.worker_id == approval.worker_id)
            .with_for_update()
        )
        if worker is None or not worker.sharing_enabled:
            raise JobServiceError(
                status_code=409,
                message="Worker must have GPU sharing enabled before approving a job.",
                code="SHARING_DISABLED",
            )

        job.status = "approved"
        approval.decision = "approved"
        approval.decided_at = now
        if job_worker is not None:
            job_worker.status = "assigned"
        db.add(
            JobEvent(
                job_id=job.job_id,
                worker_id=approval.worker_id,
                event_type="job_approved",
                message=f"Approved by {current_user.name}; queued for worker execution.",
            )
        )
    else:
        job.status = "rejected"
        job.completed_at = now
        approval.decision = "rejected"
        approval.decided_at = now
        if job_worker is not None:
            job_worker.status = "rejected"
            job_worker.finished_at = now
        db.add(
            JobEvent(
                job_id=job.job_id,
                worker_id=approval.worker_id,
                event_type="job_rejected",
                message=f"Rejected by {current_user.name}.",
            )
        )

    await db.commit()
    await db.refresh(job)
    return await _load_job_detail(db, job)


async def stop_job(
    db: AsyncSession,
    current_user: User,
    job_id: UUID,
) -> JobDetailResponse:
    """Stop a pending, approved, or running job cleanly by either requester or provider."""
    job, _approval = await _get_job_for_participant(
        db,
        job_id,
        current_user.user_id,
        for_update=True,
    )
    if job.status not in {"pending", "approved", "running"}:
        raise JobServiceError(
            status_code=409,
            message=f"Job in status '{job.status}' cannot be stopped.",
            code="JOB_ALREADY_TERMINAL",
        )

    was_status = job.status
    now = datetime.now(UTC)
    job.status = "stopped"
    if was_status != "running":
        job.completed_at = now

    job_worker = await db.scalar(
        select(JobWorker).where(JobWorker.job_id == job.job_id).with_for_update()
    )
    if job_worker is not None and was_status != "running":
        job_worker.status = "stopped"
        job_worker.finished_at = now

    db.add(
        JobEvent(
            job_id=job.job_id,
            worker_id=job_worker.worker_id if job_worker is not None else None,
            event_type="stop_requested",
            message=f"Stop requested by {current_user.name}.",
        )
    )
    await db.commit()
    await db.refresh(job)
    return await _load_job_detail(db, job)


async def claim_next_worker_job(
    db: AsyncSession,
    current_user: User,
    worker_id: UUID,
    *,
    storage: StorageService,
) -> WorkerJobClaimResponse:
    """Atomically claim the oldest approved job for an owned online/sharing worker."""
    worker = await _get_owned_worker(db, worker_id, current_user.user_id)
    now = datetime.now(UTC)
    worker.status = "online"
    worker.last_seen = now

    if not worker.sharing_enabled:
        await db.commit()
        return WorkerJobClaimResponse(job=None)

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
            .with_for_update(of=Job, skip_locked=True)
        )
    ).first()

    if row is None:
        await db.commit()
        return WorkerJobClaimResponse(job=None)

    job, job_worker = row
    input_artifact = await db.scalar(
        select(Artifact).where(
            Artifact.job_id == job.job_id,
            Artifact.artifact_type == "input_archive",
        )
    )
    if input_artifact is None:
        raise JobServiceError(
            status_code=500,
            message="Claimed job is missing its input archive artifact.",
            code="INPUT_ARCHIVE_MISSING",
        )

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

    input_download_url = storage.generate_presigned_get_url(
        input_artifact.storage_key,
        expires_in=900,
    )
    await db.commit()
    await db.refresh(job)

    detail = await _load_job_detail(db, job)
    return WorkerJobClaimResponse(
        job=detail,
        input_download_url=input_download_url,
        input_sha256=input_artifact.file_hash,
        archive_filename=input_artifact.artifact_name,
    )


async def append_worker_events(
    db: AsyncSession,
    current_user: User,
    job_id: UUID,
    payload: JobEventsBatchRequest,
) -> JobEventsBatchResponse:
    """Persist worker log/status events and return whether the worker must stop now."""
    job, job_worker, worker = await _get_job_for_assigned_worker(
        db,
        job_id,
        current_user.user_id,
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
    """Generate a RustFS presigned PUT URL for an output artifact uploaded by the worker."""
    job, _job_worker, _worker = await _get_job_for_assigned_worker(
        db,
        job_id,
        current_user.user_id,
    )
    if job.status not in {"running", "approved"}:
        raise JobServiceError(
            status_code=409,
            message=f"Cannot upload output artifacts when job status is '{job.status}'.",
            code="JOB_NOT_RUNNING",
        )

    rel_name = _validate_relative_path(payload.artifact_name, "artifact_name")
    storage_key = f"jobs/{job.job_id}/output/{rel_name}"
    storage.ensure_bucket_exists()
    upload_url = storage.generate_presigned_put_url(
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
    """Record terminal job status, phase timings, OOM flag, and uploaded output artifacts."""
    job, job_worker, worker = await _get_job_for_assigned_worker(
        db,
        job_id,
        current_user.user_id,
        for_update=True,
    )

    if job.status == "stopped":
        final_status = "stopped"
    elif job.status == "running":
        final_status = payload.status
    else:
        raise JobServiceError(
            status_code=409,
            message=f"Cannot complete job in status '{job.status}'.",
            code="JOB_NOT_RUNNING",
        )

    expected_prefix = f"jobs/{job.job_id}/output/"
    for item in payload.artifacts:
        if not item.storage_key.startswith(expected_prefix):
            raise JobServiceError(
                status_code=422,
                message=f"Output artifact storage_key must start with '{expected_prefix}'.",
                code="INVALID_STORAGE_KEY",
            )
        _validate_sha256(item.file_hash, "file_hash")

    now = datetime.now(UTC)
    job.status = final_status
    if job.completed_at is None or final_status != "stopped":
        job.completed_at = now

    meta = dict(job.runtime_metadata or {})
    meta["phase_timings"] = payload.phase_timings.model_dump()
    meta["cuda_oom_detected"] = payload.cuda_oom_detected
    meta["error_message"] = payload.error_message
    job.runtime_metadata = meta

    job_worker.status = final_status
    job_worker.finished_at = now

    for item in payload.artifacts:
        db.add(
            Artifact(
                job_id=job.job_id,
                worker_id=worker.worker_id,
                artifact_name=_validate_relative_path(item.artifact_name, "artifact_name"),
                artifact_type=item.artifact_type.strip(),
                storage_key=item.storage_key,
                file_hash=item.file_hash.strip().lower(),
                size_bytes=item.size_bytes,
            )
        )

    summary_msg = (
        payload.error_message
        if payload.error_message
        else f"Job finished with status '{final_status}' ({len(payload.artifacts)} output artifact(s))."
    )
    db.add(
        JobEvent(
            job_id=job.job_id,
            worker_id=worker.worker_id,
            event_type=f"job_{final_status}",
            message=summary_msg,
        )
    )

    await db.commit()
    await db.refresh(job)
    return await _load_job_detail(
        db,
        job,
        storage=storage,
        include_download_urls=True,
    )


async def list_job_events_feed(
    db: AsyncSession,
    current_user: User,
    job_id: UUID,
    *,
    after_event_id: UUID | None = None,
    limit: int = 200,
) -> JobEventsFeedResponse:
    """Cursor-paginated chronological log and event stream for job sender or approver."""
    job, _approval = await _get_job_for_participant(db, job_id, current_user.user_id)

    after_seq = 0
    if after_event_id is not None:
        cursor_seq = await db.scalar(
            select(JobEvent.seq).where(
                JobEvent.job_id == job.job_id,
                JobEvent.event_id == after_event_id,
            )
        )
        if cursor_seq is None:
            raise JobServiceError(
                status_code=404,
                message="Cursor after_event_id not found for this job.",
                code="CURSOR_NOT_FOUND",
            )
        after_seq = int(cursor_seq)

    rows = list(
        (
            await db.scalars(
                select(JobEvent)
                .where(JobEvent.job_id == job.job_id, JobEvent.seq > after_seq)
                .order_by(JobEvent.seq.asc())
                .limit(limit + 1)
            )
        ).all()
    )
    has_more = len(rows) > limit
    page_rows = rows[:limit]

    items = [
        JobEventItemResponse(
            event_id=str(ev.event_id),
            seq=ev.seq,
            worker_id=str(ev.worker_id) if ev.worker_id is not None else None,
            event_type=ev.event_type,
            message=ev.message,
            created_at=ev.created_at,
        )
        for ev in page_rows
    ]
    next_cursor = items[-1].event_id if items else (str(after_event_id) if after_event_id else None)
    return JobEventsFeedResponse(
        job_id=str(job.job_id),
        job_status=job.status,  # type: ignore[arg-type]
        events=items,
        has_more=has_more,
        next_after_event_id=next_cursor,
    )
