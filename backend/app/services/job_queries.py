"""Validation helpers, job context hydration, and read/event-feed query functions."""

from __future__ import annotations

from pathlib import PurePosixPath
import re
from typing import Any
from uuid import UUID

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
    ArtifactResponse,
    JobApprovalResponse,
    JobDetailResponse,
    JobEventItemResponse,
    JobEventsFeedResponse,
    JobListItemResponse,
    JobsListResponse,
    JobWorkerResponse,
    PhaseTimingsPayload,
)
from app.services.storage_service import StorageService

TERMINAL_JOB_STATUSES: frozenset[str] = frozenset(
    {"completed", "failed", "rejected", "stopped"}
)
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_ARCHIVE_SUFFIXES = (".zip", ".tar.gz", ".tgz", ".tar.bz2", ".tar.xz", ".tar")


class JobServiceError(AppServiceError):
    """Domain error raised across job submission, approval, claiming, and execution."""


async def find_accepted_friendship(
    db: AsyncSession,
    user_a: UUID,
    user_b: UUID,
    *,
    for_update: bool = False,
) -> Friendship | None:
    """Return an accepted friendship edge between two users if present."""
    stmt = select(Friendship).where(
        Friendship.status == "accepted",
        or_(
            and_(Friendship.requester_id == user_a, Friendship.receiver_id == user_b),
            and_(Friendship.requester_id == user_b, Friendship.receiver_id == user_a),
        ),
    )
    if for_update:
        stmt = stmt.with_for_update()
    return await db.scalar(stmt)


def validate_relative_path(
    raw: str,
    field: str,
    *,
    require_py: bool = False,
) -> str:
    """Validate a workspace-relative POSIX path without traversal segments."""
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


def validate_archive_filename(raw: str) -> str:
    """Validate an uploaded project archive basename and extension."""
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


def validate_sha256(raw: str, field: str = "archive_sha256") -> str:
    """Validate and lowercase-normalize a 64-character SHA-256 hex digest."""
    cleaned = raw.strip().lower()
    if not _SHA256_RE.match(cleaned):
        raise JobServiceError(
            status_code=422,
            message=f"{field} must be a valid 64-character SHA-256 hex digest.",
            code="VALIDATION_ERROR",
            field=field,
        )
    return cleaned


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


async def load_job_detail(
    db: AsyncSession,
    job: Job,
    *,
    storage: StorageService | None = None,
    include_download_urls: bool = False,
) -> JobDetailResponse:
    """Hydrate a Job row into a full JobDetailResponse with optional artifact download URLs."""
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


async def get_job_for_participant(
    db: AsyncSession,
    job_id: UUID,
    user_id: UUID,
    *,
    for_update: bool = False,
) -> tuple[Job, JobApproval | None]:
    """Load a Job and verify caller is either sender or target approver."""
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
    job, _approval = await get_job_for_participant(db, job_id, current_user.user_id)
    return await load_job_detail(
        db,
        job,
        storage=storage,
        include_download_urls=include_download_urls,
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
    job, _approval = await get_job_for_participant(db, job_id, current_user.user_id)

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
