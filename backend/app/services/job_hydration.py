"""Hydration and serialization helpers for single-GPU and distributed DDP jobs."""

from __future__ import annotations

from typing import Any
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
    DdpBackend,
    JobApprovalResponse,
    JobDetailResponse,
    JobEventItemResponse,
    JobEventsFeedResponse,
    JobListItemResponse,
    JobsListResponse,
    JobWorkerResponse,
    PhaseTimingsPayload,
)
from app.services.job_validation import JobServiceError
from app.services.storage_service import StorageService


def get_job_ddp_context(job: Job) -> tuple[DdpBackend, str | None, int | None]:
    """Read ddp_backend, master_addr, and master_port from job configuration/runtime metadata."""
    config = dict(job.configuration or {})
    meta = dict(job.runtime_metadata or {})
    ddp_meta = meta.get("ddp") if isinstance(meta.get("ddp"), dict) else {}

    raw_backend = (ddp_meta.get("ddp_backend") if ddp_meta else None) or config.get(
        "ddp_backend", "auto"
    )
    ddp_backend: DdpBackend = (
        raw_backend if raw_backend in {"auto", "nccl", "gloo"} else "auto"  # type: ignore[assignment]
    )
    master_addr = ddp_meta.get("master_addr") or config.get("master_addr")
    raw_port = ddp_meta.get("master_port")
    if raw_port is None:
        raw_port = config.get("master_port")
    master_port = int(raw_port) if isinstance(raw_port, int) else None
    return ddp_backend, str(master_addr) if master_addr else None, master_port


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


async def hydrate_jobs_map(
    db: AsyncSession,
    jobs: list[Job],
    *,
    viewer_user_id: UUID | None = None,
    viewer_worker_id: UUID | None = None,
) -> dict[UUID, dict[str, Any]]:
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

    hydrated: dict[UUID, dict[str, Any]] = {}
    for job in jobs:
        job_approvals = approvals_by_job.get(job.job_id, [])
        job_assignments = assignments_by_job.get(job.job_id, [])

        primary_assignment: JobWorker | None = None
        primary_approval: JobApproval | None = None
        if viewer_worker_id is not None:
            primary_assignment = next(
                (a for a in job_assignments if a.worker_id == viewer_worker_id), None
            )
            primary_approval = next(
                (a for a in job_approvals if a.worker_id == viewer_worker_id), None
            )
        elif viewer_user_id is not None and viewer_user_id != job.sender_user_id:
            primary_approval = next(
                (a for a in job_approvals if a.approver_user_id == viewer_user_id), None
            )
            if primary_approval is not None:
                primary_assignment = next(
                    (a for a in job_assignments if a.worker_id == primary_approval.worker_id),
                    None,
                )

        if primary_assignment is None and job_assignments:
            primary_assignment = job_assignments[0]
        if primary_approval is None and job_approvals:
            if primary_assignment is not None:
                primary_approval = next(
                    (a for a in job_approvals if a.worker_id == primary_assignment.worker_id),
                    job_approvals[0],
                )
            else:
                primary_approval = job_approvals[0]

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

        is_approver_view = viewer_worker_id is not None or (
            viewer_user_id is not None
            and viewer_user_id != job.sender_user_id
            and primary_approval is not None
        )
        summary_decision = (
            primary_approval.decision
            if (is_approver_view and primary_approval is not None)
            else _aggregate_approval_decision(job_approvals)
        )

        hydrated[job.job_id] = {
            "approval": primary_approval,
            "approvals": job_approvals,
            "summary_decision": summary_decision,
            "assignment": primary_assignment,
            "assignments": job_assignments,
            "worker": worker,
            "gpu_name": gpu_name_by_worker.get(target_worker_id) if target_worker_id else None,
            "sender": sender,
            "approver": approver,
            "worker_by_id": worker_by_id,
            "user_by_id": user_by_id,
            "viewer_worker_id": viewer_worker_id,
        }
    return hydrated


def to_job_list_item(job: Job, ctx: dict[str, Any]) -> JobListItemResponse:
    """Serialize hydrated job context into a summary list item."""
    sender: User = ctx["sender"]
    approver: User | None = ctx["approver"]
    worker: Worker | None = ctx["worker"]
    ddp_backend, master_addr, master_port = get_job_ddp_context(job)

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
        sender_user_id=str(sender.user_id),
        sender_name=sender.name,
        sender_aether_id=sender.aether_id,
        approver_user_id=str(approver.user_id) if approver is not None else None,
        approver_name=approver.name if approver is not None else None,
        approver_aether_id=approver.aether_id if approver is not None else None,
        target_worker_id=str(worker.worker_id) if worker is not None else None,
        target_worker_name=worker.worker_name if worker is not None else None,
        target_gpu_name=ctx["gpu_name"],
        approval_decision=ctx["summary_decision"],
        upload_verified=bool((job.runtime_metadata or {}).get("upload_verified", False)),
        created_at=job.created_at,
        completed_at=job.completed_at,
    )


def to_job_detail_response(
    job: Job,
    ctx: dict[str, Any],
    artifacts: list[Artifact],
    *,
    storage: StorageService | None = None,
    include_download_urls: bool = False,
) -> JobDetailResponse:
    """Serialize hydrated job context and artifacts into full JobDetailResponse."""
    base = to_job_list_item(job, ctx)
    approval: JobApproval | None = ctx["approval"]
    assignment: JobWorker | None = ctx["assignment"]
    worker_by_id: dict[UUID, Worker] = ctx["worker_by_id"]
    user_by_id: dict[UUID, User] = ctx["user_by_id"]

    meta = dict(job.runtime_metadata or {})
    raw_timings = meta.get("phase_timings")
    timings = (
        PhaseTimingsPayload(**raw_timings)
        if isinstance(raw_timings, dict)
        and {"t_download", "t_setup", "t_train", "t_upload"}.issubset(raw_timings)
        else None
    )

    serialized_artifacts: list[ArtifactResponse] = []
    artifacts_expired = bool(meta.get("artifacts_expired_at"))
    for item in artifacts:
        download_url: str | None = None
        if (
            include_download_urls
            and storage is not None
            and not artifacts_expired
            and item.artifact_type != "input_archive"
        ):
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

    approvals_list = [
        _serialize_approval(item, worker_by_id, user_by_id) for item in ctx["approvals"]
    ]
    workers_list = [
        _serialize_worker_assignment(item, worker_by_id, user_by_id)
        for item in ctx["assignments"]
    ]
    primary_approval = (
        _serialize_approval(approval, worker_by_id, user_by_id)
        if approval is not None
        else None
    )
    primary_assignment = (
        _serialize_worker_assignment(assignment, worker_by_id, user_by_id)
        if assignment is not None
        else None
    )
    viewer_worker_rank = (
        assignment.worker_rank
        if assignment is not None
        and (ctx["viewer_worker_id"] is not None or job.training_mode == "single")
        else None
    )

    return JobDetailResponse(
        **base.model_dump(),
        requirements_file=job.requirements_file,
        configuration=dict(job.configuration or {}),
        runtime_metadata=meta,
        phase_timings=timings,
        cuda_oom_detected=bool(meta.get("cuda_oom_detected", False)),
        error_message=meta.get("error_message"),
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
    """Hydrate a Job row into a full JobDetailResponse with optional artifact download URLs."""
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
    return to_job_detail_response(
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
    """Load a job verifying the caller is sender or an assigned approver."""
    stmt = select(Job).where(Job.job_id == job_id)
    if for_update:
        stmt = stmt.with_for_update()
    job = await db.scalar(stmt)
    if job is None:
        raise JobServiceError(status_code=404, message="Training job not found.", code="JOB_NOT_FOUND")

    approval_stmt = (
        select(JobApproval)
        .where(JobApproval.job_id == job.job_id)
        .order_by(JobApproval.approval_id.asc())
    )
    if for_update:
        approval_stmt = approval_stmt.with_for_update()
    approvals = list((await db.scalars(approval_stmt)).all())

    caller_approval = next((a for a in approvals if a.approver_user_id == user_id), None)
    if job.sender_user_id != user_id and caller_approval is None:
        raise JobServiceError(
            status_code=403,
            message="You are not authorized to access this job.",
            code="FORBIDDEN",
        )
    return job, caller_approval or (approvals[0] if approvals else None)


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


async def resolve_resume_checkpoint(
    db: AsyncSession,
    caller_user_id: UUID,
    payload: Any,
) -> dict[str, Any] | None:
    """Validate and resolve optional checkpoint metadata from resume_from_artifact_id / resume_from_job_id."""
    artifact_id: UUID | None = getattr(payload, "resume_from_artifact_id", None)
    source_job_id: UUID | None = getattr(payload, "resume_from_job_id", None)
    if artifact_id is None and source_job_id is None:
        return None

    artifact: Artifact | None = None
    if artifact_id is not None:
        artifact = await db.scalar(
            select(Artifact).where(
                Artifact.artifact_id == artifact_id,
                Artifact.artifact_type.in_(("checkpoint", "output_artifact")),
            )
        )
        if artifact is None:
            raise JobServiceError(
                status_code=404,
                message="Resume checkpoint artifact not found.",
                code="CHECKPOINT_NOT_FOUND",
                field="resume_from_artifact_id",
            )
        src_job, _ = await get_job_for_participant(db, artifact.job_id, caller_user_id)
        if source_job_id is not None and src_job.job_id != source_job_id:
            raise JobServiceError(
                status_code=422,
                message="resume_from_artifact_id does not belong to resume_from_job_id.",
                code="VALIDATION_ERROR",
                field="resume_from_artifact_id",
            )
    else:
        assert source_job_id is not None
        src_job, _ = await get_job_for_participant(db, source_job_id, caller_user_id)
        candidates = list(
            (
                await db.scalars(
                    select(Artifact)
                    .where(
                        Artifact.job_id == src_job.job_id,
                        Artifact.artifact_type.in_(("checkpoint", "output_artifact")),
                    )
                    .order_by(Artifact.uploaded_at.desc())
                )
            ).all()
        )
        artifact = next(
            (item for item in candidates if item.artifact_type == "checkpoint" and item.artifact_name.endswith("checkpoint_latest.pt")),
            None,
        ) or next(
            (item for item in candidates if item.artifact_type == "checkpoint"),
            None,
        ) or next(
            (item for item in candidates if item.artifact_name.lower().endswith(".pt")),
            None,
        )
        if artifact is None:
            raise JobServiceError(
                status_code=404,
                message="No checkpoint (.pt) artifact found for the specified source job.",
                code="CHECKPOINT_NOT_FOUND",
                field="resume_from_job_id",
            )

    if (src_job.runtime_metadata or {}).get("artifacts_expired_at"):
        raise JobServiceError(
            status_code=409,
            message="The referenced checkpoint artifact has expired past retention policy.",
            code="CHECKPOINT_EXPIRED",
        )

    return {
        "artifact_id": str(artifact.artifact_id),
        "source_job_id": str(src_job.job_id),
        "artifact_name": artifact.artifact_name,
        "storage_key": artifact.storage_key,
        "file_hash": artifact.file_hash,
        "size_bytes": artifact.size_bytes,
    }
