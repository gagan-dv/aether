"""DDP quorum, rendezvous port allocation (29500-29699), and typed sibling cancellation."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.artifact import Artifact
from app.models.job import Job
from app.models.job_approval import JobApproval
from app.models.job_event import JobEvent
from app.models.job_worker import JobWorker
from app.models.worker import Worker
from app.schemas.jobs import RespondDecision
from app.services.job_lifecycle._locks import lock_job_children
from app.services.job_lifecycle._metadata import (
    DdpRendezvous,
    JobRuntimeMetadata,
    get_job_ddp_context,
    read_metadata,
    write_metadata,
)
from app.services.job_lifecycle._storage_keys import (
    ARTIFACT_TYPE_CHECKPOINT,
    job_input_prefix,
    job_prefix,
)
from app.services.job_lifecycle._validation import (
    ACTIVE_WORKER_STATUSES,
    DDP_MASTER_PORT_MAX,
    DDP_MASTER_PORT_MIN,
    TERMINAL_WORKER_STATUSES,
    JobServiceError,
    draining_job_predicate,
    is_worker_online,
)


@dataclass(frozen=True, slots=True)
class UnclaimedTermination:
    """Typed specification for finalizing a pre-execution job and its children."""

    terminal_status: str
    reason: str
    event_type: str
    error_message: str | None = None
    preserve_existing_error: bool = False
    reject_all_approvals: bool = False
    event_worker_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class SiblingCancelSpec:
    """Typed specification for propagating stop/failure/rejection across a job's workers."""

    terminal_status: str
    reason: str
    event_type: str
    trigger_worker_id: UUID | None = None
    mark_trigger_status: str | None = None
    preserve_existing_error: bool = False
    has_new_checkpoint: bool = False

    @classmethod
    def sharing_disabled(cls, worker: Worker) -> "SiblingCancelSpec":
        return cls(
            terminal_status="stopped",
            reason=f"Provider disabled sharing on worker '{worker.worker_name}'; job stopped.",
            event_type="kill_switch_stopped",
            trigger_worker_id=worker.worker_id,
        )

    @classmethod
    def stop_requested(cls, caller_name: str) -> "SiblingCancelSpec":
        return cls(
            terminal_status="stopped",
            reason=f"Stop requested by {caller_name}.",
            event_type="stop_requested",
        )

    @classmethod
    def worker_lost(
        cls,
        worker_id: UUID,
        *,
        terminal_status: str,
        reason: str,
        preserve_existing_error: bool = False,
    ) -> "SiblingCancelSpec":
        return cls(
            terminal_status=terminal_status,
            reason=reason,
            event_type="worker_lost",
            trigger_worker_id=worker_id,
            mark_trigger_status=terminal_status,
            preserve_existing_error=preserve_existing_error,
        )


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


async def allocate_ddp_rendezvous(
    db: AsyncSession,
    job: Job,
    rank0_worker: Worker,
    *,
    meta: JobRuntimeMetadata | None = None,
) -> DdpRendezvous:
    """Allocate a collision-free TCP rendezvous port in 29500-29699 under an advisory lock."""
    await db.execute(select(func.pg_advisory_xact_lock(DDP_MASTER_PORT_MIN)))
    port_rows = (
        await db.execute(
            select(Job.configuration, Job.runtime_metadata).where(
                Job.job_id != job.job_id,
                Job.training_mode == "distributed",
                draining_job_predicate(include_approved=True),
            )
        )
    ).all()
    used_ports: set[int] = set()
    for cfg_raw, meta_raw in port_rows:
        parsed_meta = JobRuntimeMetadata.from_raw(meta_raw)
        if parsed_meta.ddp is not None:
            used_ports.add(parsed_meta.ddp.master_port)
        elif isinstance(cfg_raw, dict):
            cfg_port = cfg_raw.get("master_port")
            if isinstance(cfg_port, int) and not isinstance(cfg_port, bool):
                used_ports.add(cfg_port)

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
    resolved_meta = meta if meta is not None else read_metadata(job)
    ddp_backend, _, _ = get_job_ddp_context(job, meta=resolved_meta)
    rendezvous = DdpRendezvous(
        master_addr=master_addr,
        master_port=chosen_port,
        world_size=job.world_size,
        ddp_backend=ddp_backend,
    )
    resolved_meta.ddp = rendezvous
    write_metadata(job, resolved_meta)
    return rendezvous


def terminate_unclaimed_job(
    db: AsyncSession,
    job: Job,
    approvals: list[JobApproval],
    job_workers: list[JobWorker],
    spec: UnclaimedTermination,
    *,
    now: datetime,
) -> str:
    """Finalize a pre-execution job, its approvals, and its JobWorker rows atomically."""
    job.status = spec.terminal_status
    job.completed_at = now
    meta = read_metadata(job)
    meta.execution_finalized = True
    err_text = spec.error_message if spec.error_message is not None else spec.reason
    if not (spec.preserve_existing_error and meta.error_message):
        meta.error_message = err_text
    write_metadata(job, meta)

    for item in approvals:
        should_reject = (
            item.decision != "rejected" if spec.reject_all_approvals else item.decision == "pending"
        )
        if should_reject:
            item.decision = "rejected"
            item.decided_at = item.decided_at or now

    for jw in job_workers:
        if jw.finished_at is None:
            jw.status = spec.terminal_status
            jw.finished_at = now

    db.add(
        JobEvent(
            job_id=job.job_id,
            worker_id=spec.event_worker_id,
            event_type=spec.event_type,
            message=spec.reason,
        )
    )
    return job_prefix(job.job_id)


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
    """Apply fail-fast rejection or enforce all-peers approval quorum with DDP rendezvous."""
    if decision == "rejected":
        return [
            terminate_unclaimed_job(
                db,
                job,
                approvals,
                job_workers,
                UnclaimedTermination(
                    terminal_status="rejected",
                    reason=f"Rejected by {caller_name}.",
                    event_type="job_rejected",
                    event_worker_id=pending_targets[0].worker_id,
                ),
                now=now,
            )
        ]

    meta = read_metadata(job)
    if not meta.upload_verified:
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
        rendezvous = await allocate_ddp_rendezvous(
            db, job, worker_by_id[rank0_jw.worker_id], meta=meta
        )
        event_msg = (
            f"All {total_count} peers approved; DDP rendezvous assigned at "
            f"{rendezvous.master_addr}:{rendezvous.master_port}."
        )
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
    """Return S3 prefixes safe to delete once every rank finishes, keeping checkpoints."""
    del terminal_job_status  # Kept explicit in signature; never bypasses all_finished.
    if not all_finished:
        return []
    keep_output = has_new_checkpoint or (
        await db.scalar(
            select(Artifact.artifact_id)
            .where(
                Artifact.job_id == job.job_id,
                Artifact.artifact_type == ARTIFACT_TYPE_CHECKPOINT,
            )
            .limit(1)
        )
        is not None
    )
    return [job_input_prefix(job.job_id) if keep_output else job_prefix(job.job_id)]


async def cancel_sibling_workers(
    db: AsyncSession,
    job: Job,
    spec: SiblingCancelSpec,
    *,
    now: datetime,
    meta: JobRuntimeMetadata | None = None,
) -> list[str]:
    """Propagate failure/stop across a job's workers while preserving canonical lock order."""
    approvals, job_workers = await lock_job_children(db, job.job_id)

    for approval in approvals:
        if approval.decision == "pending":
            approval.decision = "rejected"
            approval.decided_at = approval.decided_at or now

    resolved_meta = meta if meta is not None else read_metadata(job)
    job.status = spec.terminal_status
    if job.completed_at is None or spec.terminal_status == "failed":
        job.completed_at = now
    if not (spec.preserve_existing_error and resolved_meta.error_message):
        resolved_meta.error_message = spec.reason

    for jw in job_workers:
        if jw.finished_at is not None or jw.status in TERMINAL_WORKER_STATUSES:
            continue
        is_trigger = spec.trigger_worker_id is not None and jw.worker_id == spec.trigger_worker_id
        if is_trigger and spec.mark_trigger_status is not None:
            jw.status = spec.mark_trigger_status
            if spec.mark_trigger_status != "cancelling":
                jw.finished_at = now
                resolved_meta.mark_worker_finalized(jw.worker_id)
            continue
        # Only started/actively-running ranks require async container kill via "cancelling";
        # unstarted "assigned" or "pending" ranks finalize immediately as "stopped".
        if jw.status in ACTIVE_WORKER_STATUSES or jw.started_at is not None:
            jw.status = "cancelling"
        else:
            jw.status = "stopped"
            jw.finished_at = now
            resolved_meta.mark_worker_finalized(jw.worker_id)

    all_finished = all(jw.finished_at is not None for jw in job_workers)
    if all_finished:
        resolved_meta.execution_finalized = True
    write_metadata(job, resolved_meta)

    db.add(
        JobEvent(
            job_id=job.job_id,
            worker_id=spec.trigger_worker_id,
            event_type=spec.event_type,
            message=spec.reason,
        )
    )
    return await reclaim_prefixes_for_finished_job(
        db,
        job,
        all_finished=all_finished,
        terminal_job_status=spec.terminal_status,
        has_new_checkpoint=spec.has_new_checkpoint,
    )


async def reconcile_job_for_lost_worker(
    db: AsyncSession,
    job: Job,
    *,
    worker_id: UUID,
    now: datetime,
    failed_reason: str,
    stopped_reason: str | None = None,
) -> list[str]:
    """Propagate worker_lost cancellation cleanly based on current parent job status."""
    if job.status == "running":
        spec = SiblingCancelSpec.worker_lost(
            worker_id,
            terminal_status="failed",
            reason=failed_reason,
        )
    else:
        terminal_status = "failed" if job.status == "failed" else "stopped"
        spec = SiblingCancelSpec.worker_lost(
            worker_id,
            terminal_status=terminal_status,
            reason=failed_reason if terminal_status == "failed" else (stopped_reason or failed_reason),
            preserve_existing_error=True,
        )
    return await cancel_sibling_workers(db, job, spec, now=now)
