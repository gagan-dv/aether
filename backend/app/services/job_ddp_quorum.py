"""DDP quorum, rendezvous port allocation (29500-29699), and sibling-cancellation coordination."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.artifact import Artifact
from app.models.friendship import Friendship
from app.models.gpu_device import GpuDevice
from app.models.job import Job
from app.models.job_approval import JobApproval
from app.models.job_event import JobEvent
from app.models.job_worker import JobWorker
from app.models.worker import Worker
from app.schemas.jobs import RespondDecision
from app.services.job_hydration import get_job_ddp_context
from app.services.job_validation import (
    ACTIVE_WORKER_STATUSES,
    DDP_MASTER_PORT_MAX,
    DDP_MASTER_PORT_MIN,
    TERMINAL_WORKER_STATUSES,
    JobServiceError,
    is_worker_online,
    mark_worker_finalized,
    mutate_runtime_metadata,
    read_runtime_metadata,
)

__all__ = [
    "DDP_MASTER_PORT_MAX",
    "DDP_MASTER_PORT_MIN",
    "allocate_ddp_rendezvous",
    "apply_approval_quorum_or_reject",
    "cancel_sibling_workers",
    "lock_and_validate_job_targets",
    "lock_friendships_sorted",
    "lock_job_children",
    "lock_workers_sorted",
    "reclaim_prefixes_for_finished_job",
    "reconcile_job_for_lost_worker",
    "scope_pending_approvals",
    "terminate_unclaimed_job",
]


async def lock_friendships_sorted(
    db: AsyncSession,
    sender_user_id: UUID,
    peer_user_ids: list[UUID],
    *,
    field_name: str = "target_worker_ids",
) -> dict[UUID, Friendship]:
    """Lock accepted Friendship rows sorted by UUID to guarantee deadlock freedom."""
    unique_peers = sorted(set(peer_user_ids))
    if not unique_peers:
        return {}
    rows = list(
        (
            await db.scalars(
                select(Friendship)
                .where(
                    Friendship.status == "accepted",
                    or_(
                        and_(Friendship.requester_id == sender_user_id, Friendship.receiver_id.in_(unique_peers)),
                        and_(Friendship.receiver_id == sender_user_id, Friendship.requester_id.in_(unique_peers)),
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


async def lock_workers_sorted(db: AsyncSession, worker_ids: Iterable[UUID]) -> dict[UUID, Worker]:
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
    """Lock accepted friendships + target workers and verify liveness, sharing, and VRAM."""
    peek_workers = list(
        (await db.scalars(select(Worker).where(Worker.worker_id.in_(target_worker_ids)))).all()
    )
    peek_by_id = {w.worker_id: w for w in peek_workers}
    for wid in target_worker_ids:
        worker = peek_by_id.get(wid)
        if worker is None:
            raise JobServiceError(status_code=404, message="Target worker not found.", code="WORKER_NOT_FOUND", field=field_name)
        if worker.owner_user_id == sender_user_id:
            raise JobServiceError(
                status_code=403,
                message="Cannot submit a peer training job to your own worker.",
                code="SELF_TARGET_FORBIDDEN",
                field=field_name,
            )

    await lock_friendships_sorted(db, sender_user_id, [w.owner_user_id for w in peek_workers], field_name=field_name)
    worker_by_id = await lock_workers_sorted(db, target_worker_ids)

    for wid in target_worker_ids:
        worker = worker_by_id.get(wid)
        if worker is None:
            raise JobServiceError(status_code=404, message="Target worker not found.", code="WORKER_NOT_FOUND", field=field_name)
        if not is_worker_online(worker, now, timeout_seconds) or not worker.sharing_enabled:
            raise JobServiceError(
                status_code=409,
                message=f"Target worker '{worker.worker_name}' is currently offline or has GPU sharing disabled.",
                code="WORKER_UNAVAILABLE",
                field=field_name,
            )

    if min_vram_mb > 0:
        gpus = list((await db.scalars(select(GpuDevice).where(GpuDevice.worker_id.in_(target_worker_ids)))).all())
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


def scope_pending_approvals(
    approvals: list[JobApproval],
    caller_user_id: UUID,
    *,
    approval_id: UUID | None,
    worker_id: UUID | None,
) -> list[JobApproval]:
    """Validate ownership and return the pending JobApproval rows scoped to this response."""
    caller_approvals = [a for a in approvals if a.approver_user_id == caller_user_id]
    if not caller_approvals:
        raise JobServiceError(
            status_code=403,
            message="Only the target worker owner may approve or reject this job.",
            code="FORBIDDEN",
        )
    if approval_id is None and worker_id is None:
        return caller_approvals
    matched = next(
        (
            item
            for item in approvals
            if (approval_id is None or item.approval_id == approval_id)
            and (worker_id is None or item.worker_id == worker_id)
        ),
        None,
    )
    if matched is None:
        raise JobServiceError(
            status_code=404,
            message="Matching approval record not found for this job.",
            code="APPROVAL_NOT_FOUND",
        )
    if matched.approver_user_id != caller_user_id:
        raise JobServiceError(
            status_code=403,
            message="Only the target worker owner may respond to that approval.",
            code="FORBIDDEN",
        )
    return [matched]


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


async def allocate_ddp_rendezvous(
    db: AsyncSession,
    job: Job,
    rank0_worker: Worker,
) -> tuple[str, int]:
    """Allocate a collision-free TCP rendezvous port in 29500-29699 under an advisory lock."""
    await db.execute(select(func.pg_advisory_xact_lock(DDP_MASTER_PORT_MIN)))
    active_distributed = list(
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
    used_ports = {
        port
        for active in active_distributed
        if (port := get_job_ddp_context(active)[2]) is not None
    }
    chosen_port = next(
        (p for p in range(DDP_MASTER_PORT_MIN, DDP_MASTER_PORT_MAX + 1) if p not in used_ports),
        None,
    )
    if chosen_port is None:
        raise JobServiceError(
            status_code=409,
            message="No free DDP rendezvous port available in range 29500-29699.",
            code="NO_FREE_DDP_PORT",
        )

    master_addr = (rank0_worker.advertised_host or "").strip() or "127.0.0.1"
    ddp_backend, _, _ = get_job_ddp_context(job)
    mutate_runtime_metadata(
        job,
        lambda meta: meta.__setitem__(
            "ddp",
            {
                "master_addr": master_addr,
                "master_port": chosen_port,
                "world_size": job.world_size,
                "ddp_backend": ddp_backend,
            },
        ),
    )
    return master_addr, chosen_port


def terminate_unclaimed_job(
    db: AsyncSession,
    job: Job,
    approvals: list[JobApproval],
    job_workers: list[JobWorker],
    *,
    terminal_status: str,
    reason: str,
    event_type: str,
    now: datetime,
    error_message: str | None = None,
    preserve_existing_error: bool = False,
    reject_all_approvals: bool = False,
    preserve_approval_decided_at: bool = True,
    event_worker_id: UUID | None = None,
) -> str:
    """Finalize a pre-execution job, its approvals, and its JobWorker rows atomically."""
    job.status = terminal_status
    job.completed_at = now
    err_text = error_message if error_message is not None else reason

    def _apply(meta: dict[str, Any]) -> None:
        meta["execution_finalized"] = True
        if preserve_existing_error:
            meta.setdefault("error_message", err_text)
        else:
            meta["error_message"] = err_text

    mutate_runtime_metadata(job, _apply)

    for item in approvals:
        should_reject = item.decision != "rejected" if reject_all_approvals else item.decision == "pending"
        if should_reject:
            item.decision = "rejected"
            item.decided_at = (item.decided_at or now) if preserve_approval_decided_at else now

    for jw in job_workers:
        if jw.finished_at is None:
            jw.status = terminal_status
            jw.finished_at = now

    db.add(JobEvent(job_id=job.job_id, worker_id=event_worker_id, event_type=event_type, message=reason))
    return f"jobs/{job.job_id}/"


async def apply_approval_quorum_or_reject(
    db: AsyncSession,
    job: Job,
    approvals: list[JobApproval],
    job_workers: list[JobWorker],
    pending_targets: list[JobApproval],
    worker_by_id: dict[UUID, Worker],
    *,
    decision: RespondDecision,
    caller_name: str,
    effective_timeout: int,
    now: datetime,
) -> list[str]:
    """Apply fail-fast rejection or enforce all-peers approval quorum with DDP rendezvous allocation."""
    if decision == "rejected":
        return [
            terminate_unclaimed_job(
                db,
                job,
                approvals,
                job_workers,
                terminal_status="rejected",
                reason=f"Rejected by {caller_name}.",
                event_type="job_rejected",
                now=now,
                preserve_approval_decided_at=False,
                event_worker_id=pending_targets[0].worker_id,
            )
        ]

    if not bool(read_runtime_metadata(job).get("upload_verified", False)):
        raise JobServiceError(
            status_code=409,
            message="Input archive upload has not been verified yet.",
            code="INPUT_UPLOAD_NOT_VERIFIED",
        )
    for target_approval in pending_targets:
        caller_worker = worker_by_id.get(target_approval.worker_id)
        if caller_worker is None or not caller_worker.sharing_enabled:
            raise JobServiceError(
                status_code=409,
                message="Worker must have GPU sharing enabled before approving a job.",
                code="SHARING_DISABLED",
            )
        if not is_worker_online(caller_worker, now, effective_timeout):
            raise JobServiceError(
                status_code=409,
                message="Target worker is currently offline.",
                code="WORKER_UNAVAILABLE",
            )

    for target_approval in pending_targets:
        target_approval.decision = "approved"
        target_approval.decided_at = now

    approved_count = sum(1 for item in approvals if item.decision == "approved")
    total_count = len(approvals)
    if approved_count < total_count:
        job.status = "pending_approval"
        db.add(
            JobEvent(
                job_id=job.job_id,
                worker_id=pending_targets[0].worker_id,
                event_type="peer_approved",
                message=f"Peer approved ({approved_count}/{total_count}) — waiting for remaining peers.",
            )
        )
        return []

    for jw in job_workers:
        peer_worker = worker_by_id.get(jw.worker_id)
        if peer_worker is None or not peer_worker.sharing_enabled:
            raise JobServiceError(
                status_code=409,
                message="All assigned workers must keep GPU sharing enabled to launch.",
                code="SHARING_DISABLED",
            )
        if not is_worker_online(peer_worker, now, effective_timeout):
            raise JobServiceError(
                status_code=409,
                message=f"Assigned worker '{peer_worker.worker_name}' went offline before quorum was reached.",
                code="WORKER_UNAVAILABLE",
            )
    for jw in job_workers:
        jw.status = "assigned"
    if job.training_mode == "distributed":
        rank0_jw = min(job_workers, key=lambda item: item.worker_rank)
        master_addr, master_port = await allocate_ddp_rendezvous(
            db, job, worker_by_id[rank0_jw.worker_id]
        )
        event_msg = f"All {total_count} peers approved; DDP rendezvous assigned at {master_addr}:{master_port}."
    else:
        event_msg = f"Approved by {caller_name}; queued for worker execution."
    job.status = "approved"
    db.add(
        JobEvent(
            job_id=job.job_id,
            worker_id=pending_targets[0].worker_id,
            event_type="job_approved",
            message=event_msg,
        )
    )
    return []


async def reclaim_prefixes_for_finished_job(
    db: AsyncSession,
    job: Job,
    *,
    all_finished: bool,
    terminal_job_status: str,
    has_new_checkpoint: bool = False,
) -> list[str]:
    """Return S3 prefixes safe to delete without wiping sibling ranks or preserved checkpoints."""
    if terminal_job_status == "rejected":
        return [f"jobs/{job.job_id}/"]
    if not all_finished:
        return []
    keep_output = has_new_checkpoint or (
        await db.scalar(
            select(Artifact.artifact_id)
            .where(Artifact.job_id == job.job_id, Artifact.artifact_type == "checkpoint")
            .limit(1)
        )
        is not None
    )
    return [f"jobs/{job.job_id}/input/" if keep_output else f"jobs/{job.job_id}/"]


async def cancel_sibling_workers(
    db: AsyncSession,
    job: Job,
    *,
    trigger_worker_id: UUID | None,
    terminal_job_status: str,
    reason: str,
    now: datetime,
    event_type: str,
    mark_trigger_status: str | None = None,
    preserve_existing_error: bool = False,
    set_error_message: bool = True,
    has_new_checkpoint: bool = False,
) -> list[str]:
    """Propagate failure/stop across a job's workers while preserving canonical lock order."""
    approvals, job_workers = await lock_job_children(db, job.job_id)

    for approval in approvals:
        if approval.decision == "pending":
            approval.decision = "rejected"
            approval.decided_at = approval.decided_at or now

    meta = read_runtime_metadata(job)
    job.status = terminal_job_status
    if job.completed_at is None or terminal_job_status == "failed":
        job.completed_at = now
    if set_error_message and not (preserve_existing_error and meta.get("error_message")):
        meta["error_message"] = reason

    for jw in job_workers:
        if jw.finished_at is not None or jw.status in TERMINAL_WORKER_STATUSES:
            continue
        is_trigger = trigger_worker_id is not None and jw.worker_id == trigger_worker_id
        if is_trigger and mark_trigger_status is not None:
            jw.status = mark_trigger_status
            if mark_trigger_status != "cancelling":
                jw.finished_at = now
                mark_worker_finalized(meta, jw.worker_id)
            continue
        if jw.status in {"assigned", "running", "cancelling"} and (
            jw.started_at is not None or jw.status in ACTIVE_WORKER_STATUSES
        ):
            jw.status = "cancelling"
        else:
            jw.status = "stopped"
            jw.finished_at = now
            mark_worker_finalized(meta, jw.worker_id)

    all_finished = all(jw.finished_at is not None for jw in job_workers)
    if all_finished:
        meta["execution_finalized"] = True
    job.runtime_metadata = meta

    db.add(JobEvent(job_id=job.job_id, worker_id=trigger_worker_id, event_type=event_type, message=reason))
    return await reclaim_prefixes_for_finished_job(
        db,
        job,
        all_finished=all_finished,
        terminal_job_status=terminal_job_status,
        has_new_checkpoint=has_new_checkpoint,
    )


async def reconcile_job_for_lost_worker(
    db: AsyncSession,
    job: Job,
    *,
    worker_id: UUID,
    now: datetime,
    running_reason: str,
    non_running_failed_reason: str,
    non_running_stopped_reason: str,
) -> list[str]:
    """Propagate worker_lost cancellation cleanly based on current parent job status."""
    if job.status == "running":
        return await cancel_sibling_workers(
            db,
            job,
            trigger_worker_id=worker_id,
            terminal_job_status="failed",
            reason=running_reason,
            now=now,
            event_type="worker_lost",
            mark_trigger_status="failed",
        )
    terminal_status = "failed" if job.status == "failed" else "stopped"
    return await cancel_sibling_workers(
        db,
        job,
        trigger_worker_id=worker_id,
        terminal_job_status=terminal_status,
        reason=non_running_failed_reason if terminal_status == "failed" else non_running_stopped_reason,
        now=now,
        event_type="worker_lost",
        mark_trigger_status="failed" if terminal_status == "failed" else "stopped",
        preserve_existing_error=True,
    )
