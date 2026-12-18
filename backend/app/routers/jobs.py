import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from uuid import UUID

from fastapi import APIRouter, Depends, Query, WebSocket, WebSocketDisconnect, status
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_db, get_session_factory
from app.core.security import TokenClaims
from app.models.job import Job
from app.models.job_approval import JobApproval
from app.models.job_event import JobEvent
from app.models.job_worker import JobWorker
from app.models.user import User
from app.routers.auth import require_auth
from app.schemas.jobs import (
    ArtifactPresignRequest,
    ArtifactPresignResponse,
    JobArchivePreviewResponse,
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
from app.services.job_hydration import (
    get_job_detail,
    list_job_events_feed,
    list_jobs_for_user,
)
from app.services.job_preview import preview_job_archive
from app.services.job_state_machine import (
    TERMINAL_JOB_STATUSES,
    create_job,
    respond_to_job_approval,
    stop_job,
    verify_job_input_upload,
)
from app.services.job_worker_ops import (
    append_worker_events,
    complete_worker_job,
    presign_job_output_artifact,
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


@router.get("/{job_id}/preview", response_model=JobArchivePreviewResponse)
async def get_job_preview(
    job_id: UUID,
    auth: tuple[User, TokenClaims] = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
    storage: StorageService = Depends(get_storage_service),
) -> JobArchivePreviewResponse:
    """Return archive file listing, bounded text previews, and AST safety findings before approval."""
    user, _claims = auth
    return await preview_job_archive(db, user, job_id, storage=storage)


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
    storage: StorageService = Depends(get_storage_service),
) -> JobDetailResponse:
    """Approve or reject a pending job on behalf of the target worker owner."""
    user, _claims = auth
    timeout = get_settings().worker_heartbeat_timeout_seconds
    return await respond_to_job_approval(
        db,
        user,
        job_id,
        payload.decision,
        approval_id=payload.approval_id,
        worker_id=payload.worker_id,
        timeout_seconds=timeout,
        storage=storage,
    )


@router.post("/{job_id}/stop", response_model=JobDetailResponse)
async def stop_training_job(
    job_id: UUID,
    auth: tuple[User, TokenClaims] = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
    storage: StorageService = Depends(get_storage_service),
) -> JobDetailResponse:
    """Stop a pending, approved, or running job from either sender or approver."""
    user, _claims = auth
    return await stop_job(db, user, job_id, storage=storage)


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


@asynccontextmanager
async def _scoped_ws_db(websocket: WebSocket) -> AsyncGenerator[AsyncSession, None]:
    """Open a short-lived DB session per query batch without holding pooled connections across sleeps."""
    override = websocket.app.dependency_overrides.get(get_db)
    if override is not None:
        dep_gen = override()
        session = await anext(dep_gen)
        try:
            yield session
        finally:
            await dep_gen.aclose()
        return

    session_factory = get_session_factory()
    async with session_factory() as session:
        yield session


@router.websocket("/{job_id}/ws")
async def stream_job_ws(
    websocket: WebSocket,
    job_id: UUID,
    token: str | None = Query(default=None),
) -> None:
    """Stream existing and live job_events and status updates over an authenticated WebSocket."""
    if not token:
        await websocket.close(code=4401, reason="Missing token")
        return

    async with _scoped_ws_db(websocket) as db:
        try:
            user, _claims = await authenticate_token(db, token)
        except AuthServiceError:
            await websocket.close(code=4401, reason="Invalid or revoked token")
            return

        job = await db.scalar(select(Job).where(Job.job_id == job_id))
        if job is None:
            await websocket.close(code=4404, reason="Job not found")
            return

        approver_match = await db.scalar(
            select(JobApproval.approval_id)
            .where(
                JobApproval.job_id == job_id,
                JobApproval.approver_user_id == user.user_id,
            )
            .limit(1)
        )
        is_participant = job.sender_user_id == user.user_id or approver_match is not None
        if not is_participant:
            await websocket.close(code=4403, reason="Forbidden")
            return

    await websocket.accept()
    active_ws: set[WebSocket] | None = getattr(websocket.app.state, "active_websockets", None)
    shutdown_event: asyncio.Event | None = getattr(websocket.app.state, "shutdown_event", None)
    if active_ws is not None:
        active_ws.add(websocket)
    last_seq = 0
    last_status: str | None = None
    tick_count = 0
    stop_wait_ticks = 0

    try:
        while True:
            if shutdown_event is not None and shutdown_event.is_set():
                return
            tick_count += 1
            job_status: str | None = None
            job_completed_at_iso: str | None = None
            job_worker_finished = True
            event_payloads: list[dict[str, object]] = []
            has_more_events = False

            async with _scoped_ws_db(websocket) as db:
                if tick_count % 20 == 0:
                    try:
                        await authenticate_token(db, token)
                    except AuthServiceError:
                        await websocket.close(code=4401, reason="Token expired or revoked")
                        return

                current_job = await db.scalar(select(Job).where(Job.job_id == job_id))
                if current_job is None:
                    await websocket.close(code=4404, reason="Job removed")
                    return

                job_status = current_job.status
                job_completed_at_iso = (
                    current_job.completed_at.isoformat()
                    if current_job.completed_at is not None
                    else None
                )
                rank_rows = (
                    await db.execute(
                        select(JobWorker.worker_id, JobWorker.worker_rank, JobWorker.finished_at)
                        .where(JobWorker.job_id == job_id)
                    )
                ).all()
                rank_by_worker_id = {wid: int(rank) for wid, rank, _fin in rank_rows}

                rows = list(
                    (
                        await db.scalars(
                            select(JobEvent)
                            .where(JobEvent.job_id == job_id, JobEvent.seq > last_seq)
                            .order_by(JobEvent.seq.asc())
                            .limit(501)
                        )
                    ).all()
                )
                has_more_events = len(rows) > 500
                for ev in rows[:500]:
                    event_payloads.append(
                        {
                            "type": "event",
                            "job_id": str(job_id),
                            "event_id": str(ev.event_id),
                            "seq": ev.seq,
                            "worker_id": str(ev.worker_id) if ev.worker_id is not None else None,
                            "worker_rank": (
                                rank_by_worker_id.get(ev.worker_id)
                                if ev.worker_id is not None
                                else None
                            ),
                            "event_type": ev.event_type,
                            "message": ev.message,
                            "created_at": ev.created_at.isoformat(),
                        }
                    )
                if job_status in {"stopped", "failed"}:
                    job_worker_finished = all(fin is not None for _wid, _rank, fin in rank_rows)

            for payload in event_payloads:
                last_seq = int(payload["seq"])  # type: ignore[arg-type]
                await websocket.send_json(payload)

            if job_status != last_status:
                last_status = job_status
                await websocket.send_json(
                    {
                        "type": "status",
                        "job_id": str(job_id),
                        "status": job_status,
                        "terminal": job_status in TERMINAL_JOB_STATUSES,
                        "completed_at": job_completed_at_iso,
                    }
                )

            if job_status in {"stopped", "failed"} and not job_worker_finished:
                stop_wait_ticks += 1
            else:
                stop_wait_ticks = 0

            ready_to_close = (
                not has_more_events
                and job_status in TERMINAL_JOB_STATUSES
                and (job_worker_finished or stop_wait_ticks >= 20)
            )
            if ready_to_close:
                await websocket.close(code=1000)
                return

            await asyncio.sleep(0.05 if has_more_events else 0.25)
    except (WebSocketDisconnect, asyncio.CancelledError, RuntimeError, OSError):
        return
    except SQLAlchemyError:
        try:
            await websocket.close(code=1011, reason="Database error")
        except (WebSocketDisconnect, RuntimeError, OSError):
            pass
        return
    finally:
        if active_ws is not None:
            active_ws.discard(websocket)
