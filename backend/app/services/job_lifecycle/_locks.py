"""Canonical row-locking primitives and shared friendship / worker / participant checks.

Always acquire locks in canonical order to guarantee deadlock freedom:
    Friendship (sorted) -> Worker (sorted) -> Job -> JobApproval -> JobWorker
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from uuid import UUID

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppServiceError
from app.models.friendship import Friendship
from app.models.gpu_device import GpuDevice
from app.models.job import Job
from app.models.job_approval import JobApproval
from app.models.job_worker import JobWorker
from app.models.worker import Worker
from app.services.job_lifecycle._validation import JobServiceError, is_worker_online


async def get_owned_worker(
    db: AsyncSession,
    worker_id: UUID,
    owner_user_id: UUID,
    *,
    for_update: bool = True,
) -> Worker:
    """Load an owned worker row, optionally locking it FOR UPDATE."""
    stmt = select(Worker).where(Worker.worker_id == worker_id)
    if for_update:
        stmt = stmt.with_for_update()
    worker = await db.scalar(stmt)
    if worker is None:
        raise AppServiceError(
            status_code=404,
            message="Worker not found.",
            code="WORKER_NOT_FOUND",
        )
    if worker.owner_user_id != owner_user_id:
        raise AppServiceError(
            status_code=403,
            message="You do not own this worker.",
            code="FORBIDDEN",
        )
    return worker


async def assert_job_participant(
    db: AsyncSession,
    job: Job,
    approvals: list[JobApproval],
    user_id: UUID,
) -> None:
    """Enforce the single canonical participant rule: sender, approver, or worker owner."""
    if job.sender_user_id == user_id or any(a.approver_user_id == user_id for a in approvals):
        return
    has_owned_worker = (
        await db.scalar(
            select(JobWorker.job_worker_id)
            .join(Worker, Worker.worker_id == JobWorker.worker_id)
            .where(JobWorker.job_id == job.job_id, Worker.owner_user_id == user_id)
            .limit(1)
        )
    ) is not None
    if not has_owned_worker:
        raise JobServiceError(
            status_code=403,
            message="You are not authorized to access this job.",
            code="FORBIDDEN",
        )


async def find_friendship_between(
    db: AsyncSession,
    user_a: UUID,
    user_b: UUID,
    *,
    accepted_only: bool = False,
    for_update: bool = False,
) -> Friendship | None:
    """Return the bidirectional friendship row connecting user_a and user_b, if any."""
    clauses = [
        or_(
            and_(Friendship.requester_id == user_a, Friendship.receiver_id == user_b),
            and_(Friendship.requester_id == user_b, Friendship.receiver_id == user_a),
        )
    ]
    if accepted_only:
        clauses.append(Friendship.status == "accepted")
    stmt = select(Friendship).where(*clauses)
    if for_update:
        stmt = stmt.with_for_update()
    return await db.scalar(stmt)


async def accepted_friend_ids(db: AsyncSession, user_id: UUID) -> set[UUID]:
    """Return all user UUIDs connected to user_id via an accepted friendship."""
    edges = (
        await db.scalars(
            select(Friendship).where(
                and_(
                    Friendship.status == "accepted",
                    or_(
                        Friendship.requester_id == user_id,
                        Friendship.receiver_id == user_id,
                    ),
                )
            )
        )
    ).all()
    return {
        edge.receiver_id if edge.requester_id == user_id else edge.requester_id
        for edge in edges
    }


async def lock_friendships_sorted(
    db: AsyncSession,
    sender_user_id: UUID,
    peer_user_ids: list[UUID],
    *,
    field_name: str = "target_worker_ids",
) -> dict[UUID, Friendship]:
    """Lock accepted Friendship rows sorted by UUID, ignoring self."""
    unique_peers = sorted({pid for pid in peer_user_ids if pid != sender_user_id})
    if not unique_peers:
        return {}
    rows = list(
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
    by_peer = {
        (row.receiver_id if row.requester_id == sender_user_id else row.requester_id): row
        for row in rows
    }
    for peer_id in unique_peers:
        if peer_id not in by_peer:
            raise JobServiceError(
                status_code=403,
                message="All target workers must belong to accepted friends.",
                code="TARGET_NOT_FRIEND",
                field=field_name,
            )
    return by_peer


async def lock_workers_sorted(
    db: AsyncSession,
    worker_ids: Iterable[UUID],
) -> dict[UUID, Worker]:
    """Lock Worker rows sorted by UUID to preserve canonical lock ordering."""
    sorted_ids = sorted(set(worker_ids))
    if not sorted_ids:
        return {}
    locked = list(
        (
            await db.scalars(
                select(Worker)
                .where(Worker.worker_id.in_(sorted_ids))
                .order_by(Worker.worker_id.asc())
                .with_for_update()
            )
        ).all()
    )
    return {w.worker_id: w for w in locked}


async def lock_job_children(
    db: AsyncSession,
    job_id: UUID,
) -> tuple[list[JobApproval], list[JobWorker]]:
    """Lock JobApproval and JobWorker rows for a job in canonical deterministic order."""
    approvals = list(
        (
            await db.scalars(
                select(JobApproval)
                .where(JobApproval.job_id == job_id)
                .order_by(JobApproval.approval_id.asc())
                .with_for_update()
            )
        ).all()
    )
    job_workers = list(
        (
            await db.scalars(
                select(JobWorker)
                .where(JobWorker.job_id == job_id)
                .order_by(JobWorker.worker_rank.asc())
                .with_for_update()
            )
        ).all()
    )
    return approvals, job_workers


async def lock_job_for_participant(
    db: AsyncSession,
    job_id: UUID,
    user_id: UUID,
) -> tuple[Job, list[JobApproval], list[JobWorker]]:
    """Lock Job -> JobApproval -> JobWorker verifying sender, approver, or worker owner."""
    job = await db.scalar(select(Job).where(Job.job_id == job_id).with_for_update())
    if job is None:
        raise JobServiceError(status_code=404, message="Training job not found.", code="JOB_NOT_FOUND")
    approvals, job_workers = await lock_job_children(db, job.job_id)
    await assert_job_participant(db, job, approvals, user_id)
    return job, approvals, job_workers


async def lock_and_validate_job_targets(
    db: AsyncSession,
    sender_user_id: UUID,
    target_worker_ids: list[UUID],
    *,
    field_name: str,
    min_vram_mb: int,
    now: datetime,
    timeout_seconds: int,
    allow_self_with_peers: bool = False,
) -> dict[UUID, Worker]:
    """Lock accepted friendships + target workers and verify liveness, sharing, and VRAM."""
    peek_workers = list(
        (await db.scalars(select(Worker).where(Worker.worker_id.in_(target_worker_ids)))).all()
    )
    peek_by_id = {w.worker_id: w for w in peek_workers}
    has_peer_worker = False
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
            if not allow_self_with_peers:
                raise JobServiceError(
                    status_code=403,
                    message="Cannot submit a peer training job to your own worker.",
                    code="SELF_TARGET_FORBIDDEN",
                    field=field_name,
                )
        else:
            has_peer_worker = True

    if allow_self_with_peers and not has_peer_worker:
        raise JobServiceError(
            status_code=403,
            message="Distributed job must include at least one accepted friend's worker alongside your own.",
            code="SELF_TARGET_FORBIDDEN",
            field=field_name,
        )

    # Invariant: Worker.owner_user_id is immutable after creation; lock_friendships_sorted ignores self.
    await lock_friendships_sorted(
        db,
        sender_user_id,
        [w.owner_user_id for w in peek_workers],
        field_name=field_name,
    )
    worker_by_id = await lock_workers_sorted(db, target_worker_ids)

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
                message=f"Target worker '{worker.worker_name}' is currently offline or has GPU sharing disabled.",
                code="WORKER_UNAVAILABLE",
                field=field_name,
            )

    if min_vram_mb > 0:
        gpus = list(
            (await db.scalars(select(GpuDevice).where(GpuDevice.worker_id.in_(target_worker_ids)))).all()
        )
        gpus_by_worker: dict[UUID, list[GpuDevice]] = {}
        for gpu in gpus:
            gpus_by_worker.setdefault(gpu.worker_id, []).append(gpu)
        for wid in target_worker_ids:
            worker_gpus = [g for g in gpus_by_worker.get(wid, []) if g.status != "offline"]
            if not any(g.available_vram_mb >= min_vram_mb for g in worker_gpus):
                raise JobServiceError(
                    status_code=409,
                    message=f"Worker '{worker_by_id[wid].worker_name}' does not have a GPU meeting min_vram_mb={min_vram_mb}.",
                    code="INSUFFICIENT_VRAM",
                    field=field_name,
                )
    return worker_by_id
