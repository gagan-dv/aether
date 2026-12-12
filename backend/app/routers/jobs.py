import asyncio
from uuid import UUID

from fastapi import APIRouter, Depends, Query, WebSocket, WebSocketDisconnect, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_db
from app.core.security import TokenClaims
from app.models.job import Job
from app.models.job_approval import JobApproval
from app.models.job_event import JobEvent
from app.models.user import User
from app.routers.auth import require_auth
from app.schemas.jobs import (
    ArtifactPresignRequest,
    ArtifactPresignResponse,
    JobCompleteRequest,
    JobCreateRequest,
    JobCreateResponse,
    JobDetailResponse,
    JobEventsBatchRequest,
    JobEventsBatchResponse,
    JobEventsFeedResponse,
    JobRespondRequest,
    JobsListResponse,
)
from app.services.auth_service import AuthServiceError, authenticate_token
from app.services.job_service import (
    TERMINAL_JOB_STATUSES,
    append_worker_events,
    complete_worker_job,
    create_job,
    get_job_detail,
    list_job_events_feed,
    list_jobs_for_user,
    presign_job_output_artifact,
    respond_to_job_approval,
    stop_job,
    verify_job_input_upload,
)
from app.services.storage_service import StorageService, get_storage_service

router = APIRouter(prefix="/api/v1/jobs", tags=["jobs"])


@router.post("", response_model=JobCreateResponse, status_code=status.HTTP_201_CREATED)
async def submit_job(
    payload: JobCreateRequest,
    auth: tuple[User, TokenClaims] = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
    storage: StorageService = Depends(get_storage_service),
) -> JobCreateResponse:
    """Queue a pending single-GPU job on an accepted friend's online worker."""
    user, _claims = auth
    timeout = get_settings().worker_heartbeat_timeout_seconds
    return await create_job(db, user, payload, timeout_seconds=timeout, storage=storage)


@router.post("/{job_id}/upload-complete", response_model=JobDetailResponse)
async def confirm_job_upload(
    job_id: UUID,
    auth: tuple[User, TokenClaims] = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
    storage: StorageService = Depends(get_storage_service),
) -> JobDetailResponse:
    """Verify the uploaded input archive exists in RustFS and matches archive_sha256."""
    user, _claims = auth
    return await verify_job_input_upload(db, user, job_id, storage=storage)


@router.get("", response_model=JobsListResponse)
async def get_jobs(
    auth: tuple[User, TokenClaims] = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
) -> JobsListResponse:
    """List sent and received jobs for the authenticated user, newest first."""
    user, _claims = auth
    return await list_jobs_for_user(db, user)


@router.get("/{job_id}", response_model=JobDetailResponse)
async def get_job(
    job_id: UUID,
    include_download_urls: bool = Query(default=True),
    auth: tuple[User, TokenClaims] = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
    storage: StorageService = Depends(get_storage_service),
) -> JobDetailResponse:
    """Fetch full job details, phase timings, and presigned output download URLs."""
    user, _claims = auth
    return await get_job_detail(
        db,
        user,
        job_id,
        storage=storage,
        include_download_urls=include_download_urls,
    )


@router.post("/{job_id}/respond", response_model=JobDetailResponse)
async def respond_job(
    job_id: UUID,
    payload: JobRespondRequest,
    auth: tuple[User, TokenClaims] = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
) -> JobDetailResponse:
    """Approve or reject a pending job on behalf of the target worker owner."""
    user, _claims = auth
    return await respond_to_job_approval(db, user, job_id, payload.decision)


@router.post("/{job_id}/stop", response_model=JobDetailResponse)
async def stop_training_job(
    job_id: UUID,
    auth: tuple[User, TokenClaims] = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
) -> JobDetailResponse:
    """Stop a pending, approved, or running job from either sender or approver."""
    user, _claims = auth
    return await stop_job(db, user, job_id)


@router.post("/{job_id}/events", response_model=JobEventsBatchResponse)
async def post_worker_events(
    job_id: UUID,
    payload: JobEventsBatchRequest,
    auth: tuple[User, TokenClaims] = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
) -> JobEventsBatchResponse:
    """Ingest batched log/status events from the executing worker and return stop signal."""
    user, _claims = auth
    return await append_worker_events(db, user, job_id, payload)


@router.post("/{job_id}/artifacts/presign", response_model=ArtifactPresignResponse)
async def presign_output_artifact(
    job_id: UUID,
    payload: ArtifactPresignRequest,
    auth: tuple[User, TokenClaims] = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
    storage: StorageService = Depends(get_storage_service),
) -> ArtifactPresignResponse:
    """Return a presigned RustFS PUT URL for uploading a training output artifact."""
    user, _claims = auth
    return await presign_job_output_artifact(db, user, job_id, payload, storage=storage)


@router.post("/{job_id}/complete", response_model=JobDetailResponse)
async def complete_job(
    job_id: UUID,
    payload: JobCompleteRequest,
    auth: tuple[User, TokenClaims] = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
    storage: StorageService = Depends(get_storage_service),
) -> JobDetailResponse:
    """Finalize job execution status, timings, OOM status, and output artifact records."""
    user, _claims = auth
    return await complete_worker_job(db, user, job_id, payload, storage=storage)


@router.get("/{job_id}/events", response_model=JobEventsFeedResponse)
async def get_job_events(
    job_id: UUID,
    after_event_id: UUID | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=500),
    auth: tuple[User, TokenClaims] = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
) -> JobEventsFeedResponse:
    """Fetch cursor-paginated log/lifecycle events for sender or approver."""
    user, _claims = auth
    return await list_job_events_feed(
        db,
        user,
        job_id,
        after_event_id=after_event_id,
        limit=limit,
    )


@router.websocket("/{job_id}/ws")
async def stream_job_ws(
    websocket: WebSocket,
    job_id: UUID,
    token: str | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
) -> None:
    """Stream existing and live job_events and status updates over an authenticated WebSocket."""
    if not token:
        await websocket.close(code=4401, reason="Missing token")
        return

    try:
        user, _claims = await authenticate_token(db, token)
    except AuthServiceError:
        await websocket.close(code=4401, reason="Invalid or revoked token")
        return

    job = await db.scalar(select(Job).where(Job.job_id == job_id))
    if job is None:
        await websocket.close(code=4404, reason="Job not found")
        return

    approval = await db.scalar(select(JobApproval).where(JobApproval.job_id == job_id))
    is_participant = job.sender_user_id == user.user_id or (
        approval is not None and approval.approver_user_id == user.user_id
    )
    if not is_participant:
        await websocket.close(code=4403, reason="Forbidden")
        return

    await websocket.accept()
    last_seq = 0
    last_status: str | None = None

    try:
        while True:
            # End any implicit read transaction so PostgreSQL READ COMMITTED sees fresh commits.
            await db.rollback()

            current_job = await db.scalar(select(Job).where(Job.job_id == job_id))
            if current_job is None:
                await websocket.close(code=4404, reason="Job removed")
                return

            events = list(
                (
                    await db.scalars(
                        select(JobEvent)
                        .where(JobEvent.job_id == job_id, JobEvent.seq > last_seq)
                        .order_by(JobEvent.seq.asc())
                        .limit(500)
                    )
                ).all()
            )
            for ev in events:
                last_seq = ev.seq
                await websocket.send_json(
                    {
                        "type": "event",
                        "job_id": str(job_id),
                        "event_id": str(ev.event_id),
                        "seq": ev.seq,
                        "worker_id": str(ev.worker_id) if ev.worker_id is not None else None,
                        "event_type": ev.event_type,
                        "message": ev.message,
                        "created_at": ev.created_at.isoformat(),
                    }
                )

            if current_job.status != last_status:
                last_status = current_job.status
                await websocket.send_json(
                    {
                        "type": "status",
                        "job_id": str(job_id),
                        "status": current_job.status,
                        "terminal": current_job.status in TERMINAL_JOB_STATUSES,
                        "completed_at": (
                            current_job.completed_at.isoformat()
                            if current_job.completed_at is not None
                            else None
                        ),
                    }
                )

            if current_job.status in TERMINAL_JOB_STATUSES and len(events) < 500:
                await websocket.close(code=1000)
                return

            await asyncio.sleep(0.25)
    except WebSocketDisconnect:
        return
    finally:
        await db.rollback()
