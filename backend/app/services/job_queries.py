"""Validation helpers and participant read/event-feed query functions for jobs."""

from __future__ import annotations

from pathlib import PurePosixPath
import re
from uuid import UUID

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppServiceError
from app.models.friendship import Friendship
from app.models.job import Job
from app.models.job_approval import JobApproval
from app.models.job_event import JobEvent
from app.models.job_worker import JobWorker
from app.models.user import User
from app.schemas.jobs import (
    JobDetailResponse,
    JobEventItemResponse,
    JobEventsFeedResponse,
    JobsListResponse,
)
from app.services.job_hydration import (
    get_job_ddp_context,
    hydrate_jobs_map,
    load_job_detail,
    to_job_list_item,
)
from app.services.storage_service import StorageService

TERMINAL_JOB_STATUSES: frozenset[str] = frozenset(
    {"completed", "failed", "rejected", "stopped"}
)
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_ARCHIVE_SUFFIXES = (".zip", ".tar.gz", ".tgz", ".tar.bz2", ".tar.xz", ".tar")

__all__ = [
    "TERMINAL_JOB_STATUSES",
    "JobServiceError",
    "find_accepted_friendship",
    "get_job_ddp_context",
    "get_job_detail",
    "get_job_for_participant",
    "list_job_events_feed",
    "list_jobs_for_user",
    "load_job_detail",
    "validate_archive_filename",
    "validate_relative_path",
    "validate_sha256",
]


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


async def get_job_for_participant(
    db: AsyncSession,
    job_id: UUID,
    user_id: UUID,
    *,
    for_update: bool = False,
) -> tuple[Job, JobApproval | None]:
    """Load a Job and verify caller is either sender or one of the target approvers."""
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

    approval_stmt = (
        select(JobApproval)
        .where(JobApproval.job_id == job.job_id)
        .order_by(JobApproval.approval_id.asc())
    )
    if for_update:
        approval_stmt = approval_stmt.with_for_update()
    approvals = list((await db.scalars(approval_stmt)).all())

    caller_approval = next((a for a in approvals if a.approver_user_id == user_id), None)
    is_sender = job.sender_user_id == user_id
    if not is_sender and caller_approval is None:
        raise JobServiceError(
            status_code=403,
            message="You are not authorized to access this job.",
            code="FORBIDDEN",
        )
    return job, caller_approval or (approvals[0] if approvals else None)


async def list_jobs_for_user(
    db: AsyncSession,
    current_user: User,
) -> JobsListResponse:
    """List sent and received jobs for the authenticated user, newest first."""
    viewer_id = current_user.user_id
    sent_rows = list(
        (
            await db.scalars(
                select(Job)
                .where(Job.sender_user_id == viewer_id)
                .order_by(Job.created_at.desc())
            )
        ).all()
    )
    raw_received = list(
        (
            await db.scalars(
                select(Job)
                .join(JobApproval, JobApproval.job_id == Job.job_id)
                .where(JobApproval.approver_user_id == viewer_id)
                .order_by(Job.created_at.desc())
            )
        ).all()
    )
    received_rows: list[Job] = []
    seen_received: set[UUID] = set()
    for row in raw_received:
        if row.job_id not in seen_received:
            seen_received.add(row.job_id)
            received_rows.append(row)

    combined = {j.job_id: j for j in [*sent_rows, *received_rows]}
    ctx_map = await hydrate_jobs_map(
        db,
        list(combined.values()),
        viewer_user_id=viewer_id,
    )

    return JobsListResponse(
        sent_jobs=[to_job_list_item(job, ctx_map[job.job_id]) for job in sent_rows],
        received_jobs=[to_job_list_item(job, ctx_map[job.job_id]) for job in received_rows],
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
    viewer_id = current_user.user_id
    job, _approval = await get_job_for_participant(db, job_id, viewer_id)
    return await load_job_detail(
        db,
        job,
        storage=storage,
        include_download_urls=include_download_urls,
        viewer_user_id=viewer_id,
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

    rank_rows = (
        await db.execute(
            select(JobWorker.worker_id, JobWorker.worker_rank).where(
                JobWorker.job_id == job.job_id
            )
        )
    ).all()
    rank_by_worker_id = {wid: int(rank) for wid, rank in rank_rows}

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
            worker_rank=(
                rank_by_worker_id.get(ev.worker_id) if ev.worker_id is not None else None
            ),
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
