"""Multi-worker PyTorch DDP target validation, canonical locking, and rendezvous allocation."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.friendship import Friendship
from app.models.gpu_device import GpuDevice
from app.models.job import Job
from app.models.job_worker import JobWorker
from app.models.worker import Worker
from app.schemas.jobs import JobCreateRequest
from app.services.job_hydration import get_job_ddp_context
from app.services.job_queries import JobServiceError
from app.services.worker_service import is_worker_online

MAX_DDP_WORKERS = 8
DDP_MASTER_PORT_MIN = 29500
DDP_MASTER_PORT_MAX = 29699
PENDING_APPROVAL_JOB_STATUSES: frozenset[str] = frozenset({"pending", "pending_approval"})


def extract_min_vram_mb(configuration: dict[str, Any] | None) -> int:
    """Validate and extract optional configuration.min_vram_mb constraint."""
    if not configuration or "min_vram_mb" not in configuration:
        return 0
    raw = configuration.get("min_vram_mb")
    if raw is None:
        return 0
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise JobServiceError(
            status_code=422,
            message="configuration.min_vram_mb must be a non-negative integer.",
            code="VALIDATION_ERROR",
            field="configuration.min_vram_mb",
        )
    if raw < 0:
        raise JobServiceError(
            status_code=422,
            message="configuration.min_vram_mb must be non-negative.",
            code="VALIDATION_ERROR",
            field="configuration.min_vram_mb",
        )
    return raw


def resolve_target_worker_ids(payload: JobCreateRequest) -> tuple[list[UUID], str]:
    """Resolve and validate single-GPU or ordered unique DDP target worker IDs."""
    if payload.training_mode == "single":
        if payload.target_worker_ids is not None:
            if len(payload.target_worker_ids) != 1:
                raise JobServiceError(
                    status_code=422,
                    message="Single-GPU jobs require exactly one target worker.",
                    code="VALIDATION_ERROR",
                    field="target_worker_ids",
                )
            if (
                payload.target_worker_id is not None
                and payload.target_worker_id != payload.target_worker_ids[0]
            ):
                raise JobServiceError(
                    status_code=422,
                    message="target_worker_id and target_worker_ids do not match.",
                    code="VALIDATION_ERROR",
                    field="target_worker_ids",
                )
            return [payload.target_worker_ids[0]], "target_worker_id"
        if payload.target_worker_id is None:
            raise JobServiceError(
                status_code=422,
                message="target_worker_id is required for single-GPU jobs.",
                code="VALIDATION_ERROR",
                field="target_worker_id",
            )
        return [payload.target_worker_id], "target_worker_id"

    worker_ids = list(payload.target_worker_ids or [])
    if len(worker_ids) < 2:
        raise JobServiceError(
            status_code=422,
            message="Distributed training requires at least 2 distinct target workers.",
            code="VALIDATION_ERROR",
            field="target_worker_ids",
        )
    if len(worker_ids) > MAX_DDP_WORKERS:
        raise JobServiceError(
            status_code=422,
            message=f"Distributed training supports at most {MAX_DDP_WORKERS} target workers.",
            code="VALIDATION_ERROR",
            field="target_worker_ids",
        )
    seen: set[UUID] = set()
    for wid in worker_ids:
        if wid in seen:
            raise JobServiceError(
                status_code=422,
                message="Duplicate worker IDs are not permitted in target_worker_ids.",
                code="VALIDATION_ERROR",
                field="target_worker_ids",
            )
        seen.add(wid)
    if payload.target_worker_id is not None and payload.target_worker_id not in seen:
        raise JobServiceError(
            status_code=422,
            message="target_worker_id must be included in target_worker_ids when provided.",
            code="VALIDATION_ERROR",
            field="target_worker_id",
        )
    return worker_ids, "target_worker_ids"


async def lock_friendships_sorted(
    db: AsyncSession,
    sender_user_id: UUID,
    peer_user_ids: list[UUID],
    *,
    field_name: str = "target_worker_ids",
) -> dict[UUID, Friendship]:
    """Lock accepted friendships between sender and all distinct peer owners in sorted order."""
    unique_peers = sorted(set(peer_user_ids))
    if not unique_peers:
        return {}

    friendships = list(
        (
            await db.scalars(
                select(Friendship)
                .where(
                    Friendship.status == "accepted",
                    or_(
                        and_(
                            Friendship.requester_id == sender_user_id,
                            Friendship.receiver_id.in_(unique_peers),
                        ),
                        and_(
                            Friendship.receiver_id == sender_user_id,
                            Friendship.requester_id.in_(unique_peers),
                        ),
                    ),
                )
                .order_by(Friendship.friendship_id.asc())
                .with_for_update()
            )
        ).all()
    )
    by_peer: dict[UUID, Friendship] = {}
    for row in friendships:
        peer_id = row.receiver_id if row.requester_id == sender_user_id else row.requester_id
        by_peer[peer_id] = row

    for peer_id in unique_peers:
        if peer_id not in by_peer:
            raise JobServiceError(
                status_code=403,
                message="All target workers must belong to accepted friends.",
                code="TARGET_NOT_FRIEND",
                field=field_name,
            )
    return by_peer


async def lock_and_validate_job_targets(
    db: AsyncSession,
    sender_user_id: UUID,
    target_worker_ids: list[UUID],
    *,
    field_name: str,
    min_vram_mb: int,
    now: datetime,
    timeout_seconds: int,
) -> dict[UUID, Worker]:
    """Lock friendships then workers in canonical sorted order and validate availability/VRAM."""
    peek_workers = list(
        (await db.scalars(select(Worker).where(Worker.worker_id.in_(target_worker_ids)))).all()
    )
    peek_by_id = {w.worker_id: w for w in peek_workers}
    for wid in target_worker_ids:
        worker = peek_by_id.get(wid)
        if worker is None:
            raise JobServiceError(
                status_code=404,
                message="Target worker not found.",
                code="WORKER_NOT_FOUND",
                field=field_name,
            )
        if worker.owner_user_id == sender_user_id:
            raise JobServiceError(
                status_code=403,
                message="Cannot submit a peer training job to your own worker.",
                code="SELF_TARGET_FORBIDDEN",
                field=field_name,
            )

    # Canonical lock order: Friendship (sorted) -> Worker (sorted)
    await lock_friendships_sorted(
        db,
        sender_user_id,
        [w.owner_user_id for w in peek_workers],
        field_name=field_name,
    )

    locked_workers = list(
        (
            await db.scalars(
                select(Worker)
                .where(Worker.worker_id.in_(sorted(target_worker_ids)))
                .order_by(Worker.worker_id.asc())
                .with_for_update()
            )
        ).all()
    )
    worker_by_id = {w.worker_id: w for w in locked_workers}

    for wid in target_worker_ids:
        worker = worker_by_id.get(wid)
        if worker is None:
            raise JobServiceError(
                status_code=404,
                message="Target worker not found.",
                code="WORKER_NOT_FOUND",
                field=field_name,
            )
        if not is_worker_online(worker, now, timeout_seconds) or not worker.sharing_enabled:
            raise JobServiceError(
                status_code=409,
                message=(
                    f"Target worker '{worker.worker_name}' is currently offline "
                    "or has GPU sharing disabled."
                ),
                code="WORKER_UNAVAILABLE",
                field=field_name,
            )

    if min_vram_mb > 0:
        gpus = list(
            (
                await db.scalars(
                    select(GpuDevice).where(GpuDevice.worker_id.in_(target_worker_ids))
                )
            ).all()
        )
        gpus_by_worker: dict[UUID, list[GpuDevice]] = {}
        for gpu in gpus:
            gpus_by_worker.setdefault(gpu.worker_id, []).append(gpu)

        for wid in target_worker_ids:
            worker_gpus = [g for g in gpus_by_worker.get(wid, []) if g.status != "offline"]
            if not any(g.available_vram_mb >= min_vram_mb for g in worker_gpus):
                worker_name = worker_by_id[wid].worker_name
                raise JobServiceError(
                    status_code=409,
                    message=(
                        f"Worker '{worker_name}' does not have a GPU meeting "
                        f"min_vram_mb={min_vram_mb}."
                    ),
                    code="INSUFFICIENT_VRAM",
                    field=field_name,
                )

    return worker_by_id


async def allocate_ddp_rendezvous(
    db: AsyncSession,
    job: Job,
    rank0_worker: Worker,
) -> tuple[str, int]:
    """Allocate master_addr and an unused DDP master_port in 29500..29699."""
    await db.execute(select(func.pg_advisory_xact_lock(DDP_MASTER_PORT_MIN)))

    active_distributed_jobs = list(
        (
            await db.scalars(
                select(Job).where(
                    Job.job_id != job.job_id,
                    Job.training_mode == "distributed",
                    or_(
                        Job.status.in_(("approved", "running")),
                        and_(
                            Job.status == "stopped",
                            Job.job_id.in_(
                                select(JobWorker.job_id).where(JobWorker.finished_at.is_(None))
                            ),
                        ),
                    ),
                )
            )
        ).all()
    )

    used_ports: set[int] = set()
    for active in active_distributed_jobs:
        _backend, _addr, existing_port = get_job_ddp_context(active)
        if existing_port is not None:
            used_ports.add(existing_port)

    chosen_port: int | None = None
    for port in range(DDP_MASTER_PORT_MIN, DDP_MASTER_PORT_MAX + 1):
        if port not in used_ports:
            chosen_port = port
            break

    if chosen_port is None:
        raise JobServiceError(
            status_code=409,
            message="No free DDP rendezvous port available in range 29500-29699.",
            code="NO_FREE_DDP_PORT",
        )

    master_addr = (rank0_worker.advertised_host or "").strip() or "127.0.0.1"
    ddp_backend, _, _ = get_job_ddp_context(job)

    meta = dict(job.runtime_metadata or {})
    meta["ddp"] = {
        "master_addr": master_addr,
        "master_port": chosen_port,
        "world_size": job.world_size,
        "ddp_backend": ddp_backend,
    }
    job.runtime_metadata = meta
    return master_addr, chosen_port
