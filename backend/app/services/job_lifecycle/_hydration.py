"""Read-only hydration, unified participant authorization, and cursor event paging for jobs."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.artifact import Artifact
from app.models.gpu_device import GpuDevice
from app.models.job import Job
from app.models.job_approval import JobApproval
from app.models.job_event import JobEvent
from app.models.job_worker import JobWorker
from app.models.user import User
from app.models.worker import Worker
from app.schemas.jobs import (
    ApprovalDecision,
    ArtifactResponse,
    JobApprovalResponse,
    JobDetailResponse,
    JobEventItemResponse,
    JobEventsFeedResponse,
    JobListItemResponse,
    JobsListResponse,
    JobWorkerResponse,
)
from app.services.job_lifecycle._locks import assert_job_participant
from app.services.job_lifecycle._metadata import (
    JobRuntimeMetadata,
    get_job_ddp_context,
    read_metadata,
)
from app.services.job_lifecycle._storage_keys import ARTIFACT_TYPE_INPUT
from app.services.job_lifecycle._validation import JobServiceError
from app.services.storage_service import StorageService


@dataclass(frozen=True, slots=True)
class HydratedJobContext:
    """Typed batch-hydrated context shared by job list and detail serializers."""

    approval: JobApproval | None
    approvals: list[JobApproval]
    summary_decision: ApprovalDecision | None
    assignment: JobWorker | None
    assignments: list[JobWorker]
    worker: Worker | None
    gpu_name: str | None
    sender: User
    approver: User | None
    worker_by_id: dict[UUID, Worker]
    user_by_id: dict[UUID, User]
    viewer_worker_id: UUID | None


@dataclass(frozen=True, slots=True)
class JobEventsPage:
    """Unified cursor page of job events and rank completion state for REST and WebSocket."""

    items: list[JobEventItemResponse]
    has_more: bool
    all_workers_finished: bool


def _serialize_approval(
    approval: JobApproval,
    worker_by_id: dict[UUID, Worker],
    user_by_id: dict[UUID, User],
) -> JobApprovalResponse:
    worker = worker_by_id.get(approval.worker_id)
    approver = user_by_id.get(approval.approver_user_id)
    return JobApprovalResponse(
        approval_id=str(approval.approval_id),
        worker_id=str(approval.worker_id),
        worker_name=worker.worker_name if worker is not None else None,
        approver_user_id=str(approval.approver_user_id),
        approver_name=approver.name if approver is not None else None,
        approver_aether_id=approver.aether_id if approver is not None else None,
        decision=approval.decision,  # type: ignore[arg-type]
        decided_at=approval.decided_at,
    )


def _serialize_worker_assignment(
    assignment: JobWorker,
    worker_by_id: dict[UUID, Worker],
    user_by_id: dict[UUID, User],
) -> JobWorkerResponse:
    worker = worker_by_id.get(assignment.worker_id)
    owner = user_by_id.get(worker.owner_user_id) if worker is not None else None
    return JobWorkerResponse(
        job_worker_id=str(assignment.job_worker_id),
        worker_id=str(assignment.worker_id),
        worker_name=worker.worker_name if worker is not None else None,
        owner_user_id=(
            str(owner.user_id)
            if owner is not None
            else (str(worker.owner_user_id) if worker is not None else None)
        ),
        owner_name=owner.name if owner is not None else None,
        worker_rank=assignment.worker_rank,
        status=assignment.status,
        started_at=assignment.started_at,
        finished_at=assignment.finished_at,
        advertised_host=worker.advertised_host if worker is not None else None,
    )


def _aggregate_approval_decision(approvals: list[JobApproval]) -> ApprovalDecision | None:
    if not approvals:
        return None
    decisions = {item.decision for item in approvals}
    if "rejected" in decisions:
        return "rejected"
    if "pending" in decisions:
        return "pending"
    return "approved"


async def authorize_job_participant(
    db: AsyncSession,
    job_id: UUID,
    user_id: UUID,
) -> Job:
    """Authorize sender, assigned approver, or assigned worker owner (403 FORBIDDEN on deny)."""
    job = await db.scalar(select(Job).where(Job.job_id == job_id))
    if job is None:
        raise JobServiceError(
            status_code=404,
            message="Training job not found.",
            code="JOB_NOT_FOUND",
        )
    approvals = list(
        (
            await db.scalars(
                select(JobApproval)
                .where(JobApproval.job_id == job.job_id)
                .order_by(JobApproval.approval_id.asc())
            )
        ).all()
    )
    await assert_job_participant(db, job, approvals, user_id)
    return job


async def load_job_events_page(
    db: AsyncSession,
    job_id: UUID,
    *,
    after_seq: int = 0,
    limit: int = 200,
) -> JobEventsPage:
    """Load chronological events after after_seq plus rank metadata and completion state."""
    rank_rows = (
        await db.execute(
            select(JobWorker.worker_id, JobWorker.worker_rank, JobWorker.finished_at).where(
                JobWorker.job_id == job_id
            )
        )
    ).all()
    rank_by_worker_id = {wid: int(rank) for wid, rank, _fin in rank_rows}
    all_workers_finished = all(fin is not None for _wid, _rank, fin in rank_rows)

    rows = list(
        (
            await db.scalars(
                select(JobEvent)
                .where(JobEvent.job_id == job_id, JobEvent.seq > after_seq)
                .order_by(JobEvent.seq.asc())
                .limit(limit + 1)
            )
        ).all()
    )
    has_more = len(rows) > limit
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
        for ev in rows[:limit]
    ]
    return JobEventsPage(
        items=items,
        has_more=has_more,
        all_workers_finished=all_workers_finished,
    )


async def hydrate_jobs_map(
    db: AsyncSession,
    jobs: list[Job],
    *,
    viewer_user_id: UUID | None = None,
    viewer_worker_id: UUID | None = None,
) -> dict[UUID, HydratedJobContext]:
    """Batch-load related approvals, ranked JobWorkers, workers, GPUs, and users for jobs."""
    if not jobs:
        return {}

    job_ids = [j.job_id for j in jobs]
    approvals = list(
        (
            await db.scalars(
                select(JobApproval)
                .where(JobApproval.job_id.in_(job_ids))
                .order_by(JobApproval.approval_id.asc())
            )
        ).all()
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

    assignments_by_job: dict[UUID, list[JobWorker]] = {}
    rank_by_job_worker: dict[tuple[UUID, UUID], int] = {}
    for assignment in assignments:
        assignments_by_job.setdefault(assignment.job_id, []).append(assignment)
        rank_by_job_worker[(assignment.job_id, assignment.worker_id)] = assignment.worker_rank

    approvals_by_job: dict[UUID, list[JobApproval]] = {}
    for approval in approvals:
        approvals_by_job.setdefault(approval.job_id, []).append(approval)
    for jid, items in approvals_by_job.items():
        items.sort(key=lambda item: rank_by_job_worker.get((jid, item.worker_id), 999))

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

    hydrated: dict[UUID, HydratedJobContext] = {}
    for job in jobs:
        job_approvals = approvals_by_job.get(job.job_id, [])
        job_assignments = assignments_by_job.get(job.job_id, [])

        primary_assignment: JobWorker | None = None
        primary_approval: JobApproval | None = None
        caller_approvals: list[JobApproval] = []
        if viewer_worker_id is not None:
            primary_assignment = next(
                (a for a in job_assignments if a.worker_id == viewer_worker_id), None
            )
            primary_approval = next(
                (a for a in job_approvals if a.worker_id == viewer_worker_id), None
            )
            if primary_approval is not None:
                caller_approvals = [primary_approval]
        elif viewer_user_id is not None and viewer_user_id != job.sender_user_id:
            caller_approvals = [
                a for a in job_approvals if a.approver_user_id == viewer_user_id
            ]
            primary_approval = caller_approvals[0] if caller_approvals else None
            if primary_approval is not None:
                primary_assignment = next(
                    (a for a in job_assignments if a.worker_id == primary_approval.worker_id),
                    None,
                )

        if primary_assignment is None and job_assignments:
            primary_assignment = job_assignments[0]
        if primary_approval is None and job_approvals:
            primary_approval = (
                next(
                    (a for a in job_approvals if a.worker_id == primary_assignment.worker_id),
                    job_approvals[0],
                )
                if primary_assignment is not None
                else job_approvals[0]
            )

        target_worker_id = (
            primary_assignment.worker_id
            if primary_assignment is not None
            else (primary_approval.worker_id if primary_approval is not None else None)
        )
        worker = worker_by_id.get(target_worker_id) if target_worker_id else None
        approver_id = (
            primary_approval.approver_user_id
            if primary_approval is not None
            else (worker.owner_user_id if worker is not None else None)
        )
        sender = user_by_id[job.sender_user_id]
        approver = user_by_id.get(approver_id) if approver_id else None

        summary_decision = (
            _aggregate_approval_decision(caller_approvals)
            if caller_approvals
            else _aggregate_approval_decision(job_approvals)
        )

        hydrated[job.job_id] = HydratedJobContext(
            approval=primary_approval,
            approvals=job_approvals,
            summary_decision=summary_decision,
            assignment=primary_assignment,
            assignments=job_assignments,
            worker=worker,
            gpu_name=gpu_name_by_worker.get(target_worker_id) if target_worker_id else None,
            sender=sender,
            approver=approver,
            worker_by_id=worker_by_id,
            user_by_id=user_by_id,
            viewer_worker_id=viewer_worker_id,
        )
    return hydrated


def to_job_list_item(
    job: Job,
    ctx: HydratedJobContext,
    *,
    meta: JobRuntimeMetadata | None = None,
) -> JobListItemResponse:
    """Serialize hydrated job context into a summary list item."""
    resolved_meta = meta if meta is not None else read_metadata(job)
    ddp_backend, master_addr, master_port = get_job_ddp_context(job, meta=resolved_meta)

    return JobListItemResponse(
        job_id=str(job.job_id),
        job_name=job.job_name,
        entry_file=job.entry_file,
        training_mode=job.training_mode,  # type: ignore[arg-type]
        world_size=job.world_size,
        ddp_backend=ddp_backend,
        master_addr=master_addr,
        master_port=master_port,
        status=job.status,  # type: ignore[arg-type]
        sender_user_id=str(ctx.sender.user_id),
        sender_name=ctx.sender.name,
        sender_aether_id=ctx.sender.aether_id,
        approver_user_id=str(ctx.approver.user_id) if ctx.approver is not None else None,
        approver_name=ctx.approver.name if ctx.approver is not None else None,
        approver_aether_id=ctx.approver.aether_id if ctx.approver is not None else None,
        target_worker_id=str(ctx.worker.worker_id) if ctx.worker is not None else None,
        target_worker_name=ctx.worker.worker_name if ctx.worker is not None else None,
        target_gpu_name=ctx.gpu_name,
        approval_decision=ctx.summary_decision,
        upload_verified=resolved_meta.upload_verified,
        created_at=job.created_at,
        completed_at=job.completed_at,
    )


def to_job_detail_response(
    job: Job,
    ctx: HydratedJobContext,
    artifacts: list[Artifact],
    *,
    meta: JobRuntimeMetadata | None = None,
    download_urls: dict[UUID, str] | None = None,
) -> JobDetailResponse:
    """Serialize hydrated job context and artifacts into JobDetailResponse (pure, zero I/O)."""
    resolved_meta = meta if meta is not None else read_metadata(job)
    base = to_job_list_item(job, ctx, meta=resolved_meta)
    url_map = download_urls or {}

    serialized_artifacts = [
        ArtifactResponse(
            artifact_id=str(item.artifact_id),
            artifact_name=item.artifact_name,
            artifact_type=item.artifact_type,
            storage_key=item.storage_key,
            file_hash=item.file_hash,
            size_bytes=item.size_bytes,
            uploaded_at=item.uploaded_at,
            download_url=url_map.get(item.artifact_id),
        )
        for item in artifacts
    ]

    approvals_list = [
        _serialize_approval(item, ctx.worker_by_id, ctx.user_by_id) for item in ctx.approvals
    ]
    workers_list = [
        _serialize_worker_assignment(item, ctx.worker_by_id, ctx.user_by_id)
        for item in ctx.assignments
    ]
    primary_approval = (
        _serialize_approval(ctx.approval, ctx.worker_by_id, ctx.user_by_id)
        if ctx.approval is not None
        else None
    )
    primary_assignment = (
        _serialize_worker_assignment(ctx.assignment, ctx.worker_by_id, ctx.user_by_id)
        if ctx.assignment is not None
        else None
    )
    viewer_worker_rank = (
        ctx.assignment.worker_rank
        if ctx.assignment is not None
        and (ctx.viewer_worker_id is not None or job.training_mode == "single")
        else None
    )

    sanitized_meta = dict(job.runtime_metadata or {})
    sanitized_meta.pop("transfer_token", None)

    return JobDetailResponse(
        **base.model_dump(),
        requirements_file=job.requirements_file,
        configuration=dict(job.configuration or {}),
        runtime_metadata=sanitized_meta,
        transfer_base_url=resolved_meta.transfer_base_url,
        phase_timings=resolved_meta.phase_timings,
        cuda_oom_detected=resolved_meta.cuda_oom_detected,
        error_message=resolved_meta.error_message,
        worker_rank=viewer_worker_rank,
        approval=primary_approval,
        approvals=approvals_list,
        worker_assignment=primary_assignment,
        workers=workers_list,
        artifacts=serialized_artifacts,
    )


async def load_job_detail(
    db: AsyncSession,
    job: Job,
    *,
    storage: StorageService | None = None,
    include_download_urls: bool = False,
    viewer_user_id: UUID | None = None,
    viewer_worker_id: UUID | None = None,
) -> JobDetailResponse:
    """Hydrate a Job row into JobDetailResponse, presigning download URLs off the event loop."""
    ctx_map = await hydrate_jobs_map(
        db,
        [job],
        viewer_user_id=viewer_user_id,
        viewer_worker_id=viewer_worker_id,
    )
    artifacts = list(
        (
            await db.scalars(
                select(Artifact)
                .where(Artifact.job_id == job.job_id)
                .order_by(Artifact.uploaded_at.asc(), Artifact.artifact_name.asc())
            )
        ).all()
    )
    meta = read_metadata(job)
    download_urls: dict[UUID, str] = {}
    if include_download_urls and storage is not None and not meta.artifacts_expired_at and not meta.is_p2p_transfer:
        downloadable = [
            item for item in artifacts if item.artifact_type != ARTIFACT_TYPE_INPUT
        ]
        if downloadable:
            def _presign_all() -> dict[UUID, str]:
                return {
                    item.artifact_id: storage.generate_presigned_get_url(
                        item.storage_key,
                        expires_in=900,
                    )
                    for item in downloadable
                }

            download_urls = await asyncio.to_thread(_presign_all)

    return to_job_detail_response(
        job,
        ctx_map[job.job_id],
        artifacts,
        meta=meta,
        download_urls=download_urls,
    )


async def list_jobs_for_user(db: AsyncSession, current_user: User) -> JobsListResponse:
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
    ctx_map = await hydrate_jobs_map(db, list(combined.values()), viewer_user_id=viewer_id)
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
    """Return full job detail + presigned download URLs for authorized participant."""
    viewer_id = current_user.user_id
    job = await authorize_job_participant(db, job_id, viewer_id)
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
    """Cursor-paginated chronological log and event stream for an authorized participant."""
    job = await authorize_job_participant(db, job_id, current_user.user_id)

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

    page = await load_job_events_page(db, job.job_id, after_seq=after_seq, limit=limit)
    next_cursor = (
        page.items[-1].event_id
        if page.items
        else (str(after_event_id) if after_event_id else None)
    )
    return JobEventsFeedResponse(
        job_id=str(job.job_id),
        job_status=job.status,  # type: ignore[arg-type]
        events=page.items,
        has_more=page.has_more,
        next_after_event_id=next_cursor,
    )
