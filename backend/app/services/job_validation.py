"""Pure DB-free job validation, status constants, liveness check, and runtime metadata helpers."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import PurePosixPath
import re
from typing import Any
from uuid import UUID

from app.core.exceptions import AppServiceError
from app.models.job import Job
from app.models.job_worker import JobWorker
from app.models.worker import Worker
from app.schemas.jobs import CompletedArtifactInput, JobCreateRequest

# Single source of truth for job/worker lifecycle status sets and DDP limits.
PRE_APPROVAL_JOB_STATUSES: frozenset[str] = frozenset({"pending", "pending_approval"})
ACTIVE_JOB_STATUSES: frozenset[str] = frozenset(
    {"pending", "pending_approval", "approved", "running"}
)
STOPPABLE_JOB_STATUSES: frozenset[str] = ACTIVE_JOB_STATUSES
TERMINAL_JOB_STATUSES: frozenset[str] = frozenset(
    {"completed", "failed", "rejected", "stopped"}
)
TERMINAL_WORKER_STATUSES: frozenset[str] = frozenset(
    {"completed", "failed", "rejected", "stopped"}
)
ACTIVE_WORKER_STATUSES: frozenset[str] = frozenset({"running", "cancelling"})

MAX_DDP_WORKERS = 8
DDP_MASTER_PORT_MIN = 29500
DDP_MASTER_PORT_MAX = 29699

_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_ARCHIVE_SUFFIXES = (".zip", ".tar.gz", ".tgz", ".tar.bz2", ".tar.xz", ".tar")


class JobServiceError(AppServiceError):
    """Domain error raised across job submission, approval, claiming, and execution."""


def is_worker_online(worker: Worker, now: datetime, timeout_seconds: int) -> bool:
    """Return True only when a worker's DB status is online and heartbeat is fresh."""
    if worker.status != "online" or worker.last_seen is None:
        return False
    return (now - worker.last_seen) <= timedelta(seconds=timeout_seconds)


def _validation_error(message: str, field: str) -> JobServiceError:
    return JobServiceError(
        status_code=422,
        message=message,
        code="VALIDATION_ERROR",
        field=field,
    )


def validate_relative_path(raw: str, field: str, *, require_py: bool = False) -> str:
    """Validate a workspace-relative POSIX path without traversal segments."""
    cleaned = raw.strip()
    if not cleaned or "\x00" in cleaned or "\\" in cleaned:
        raise _validation_error(f"Invalid relative path for {field}.", field)
    if cleaned.startswith("/") or re.match(r"^[A-Za-z]:", cleaned):
        raise _validation_error(f"{field} must be a relative path inside the job workspace.", field)
    posix = PurePosixPath(cleaned)
    if posix.is_absolute() or any(part in {"..", "", "."} for part in posix.parts):
        raise _validation_error(f"{field} contains forbidden traversal segments.", field)
    normalized = posix.as_posix()
    if require_py and not normalized.lower().endswith(".py"):
        raise _validation_error("entry_file must point to a .py Python script.", field)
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
        raise _validation_error(
            "archive_filename must be a plain filename without directories.",
            "archive_filename",
        )
    if not cleaned.lower().endswith(_ARCHIVE_SUFFIXES):
        raise _validation_error(
            "archive_filename must end with .zip, .tar, .tar.gz, .tgz, .tar.bz2, or .tar.xz.",
            "archive_filename",
        )
    return cleaned


def validate_sha256(raw: str, field: str = "archive_sha256") -> str:
    """Validate and lowercase-normalize a 64-character SHA-256 hex digest."""
    cleaned = raw.strip().lower()
    if not _SHA256_RE.match(cleaned):
        raise _validation_error(f"{field} must be a valid 64-character SHA-256 hex digest.", field)
    return cleaned


def extract_min_vram_mb(configuration: dict[str, Any] | None) -> int:
    """Validate and extract optional configuration.min_vram_mb constraint."""
    if not configuration or "min_vram_mb" not in configuration:
        return 0
    raw = configuration.get("min_vram_mb")
    if raw is None:
        return 0
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise _validation_error(
            "configuration.min_vram_mb must be a non-negative integer.",
            "configuration.min_vram_mb",
        )
    if raw < 0:
        raise _validation_error(
            "configuration.min_vram_mb must be non-negative.",
            "configuration.min_vram_mb",
        )
    return raw


def resolve_target_worker_ids(payload: JobCreateRequest) -> tuple[list[UUID], str]:
    """Resolve and validate single-GPU or ordered unique DDP target worker IDs."""
    if payload.training_mode == "single":
        if payload.target_worker_ids is not None:
            if len(payload.target_worker_ids) != 1:
                raise _validation_error(
                    "Single-GPU jobs require exactly one target worker.",
                    "target_worker_ids",
                )
            if (
                payload.target_worker_id is not None
                and payload.target_worker_id != payload.target_worker_ids[0]
            ):
                raise _validation_error(
                    "target_worker_id and target_worker_ids do not match.",
                    "target_worker_ids",
                )
            return [payload.target_worker_ids[0]], "target_worker_id"
        if payload.target_worker_id is None:
            raise _validation_error(
                "target_worker_id is required for single-GPU jobs.",
                "target_worker_id",
            )
        return [payload.target_worker_id], "target_worker_id"

    worker_ids = list(payload.target_worker_ids or [])
    if len(worker_ids) < 2:
        raise _validation_error(
            "Distributed training requires at least 2 distinct target workers.",
            "target_worker_ids",
        )
    if len(worker_ids) > MAX_DDP_WORKERS:
        raise _validation_error(
            f"Distributed training supports at most {MAX_DDP_WORKERS} target workers.",
            "target_worker_ids",
        )
    seen: set[UUID] = set()
    for wid in worker_ids:
        if wid in seen:
            raise _validation_error(
                "Duplicate worker IDs are not permitted in target_worker_ids.",
                "target_worker_ids",
            )
        seen.add(wid)
    if payload.target_worker_id is not None and payload.target_worker_id not in seen:
        raise _validation_error(
            "target_worker_id must be included in target_worker_ids when provided.",
            "target_worker_id",
        )
    return worker_ids, "target_worker_ids"


def validate_declared_artifacts(
    job_id: UUID,
    artifacts: list[CompletedArtifactInput],
) -> list[tuple[str, str, str, str, int]]:
    """Validate worker-declared output artifacts stay scoped under jobs/{job_id}/output/."""
    expected_prefix = f"jobs/{job_id}/output/"
    validated: list[tuple[str, str, str, str, int]] = []
    seen_keys: set[str] = set()
    for item in artifacts:
        if not item.storage_key.startswith(expected_prefix):
            raise JobServiceError(
                status_code=422,
                message=f"Output artifact storage_key must start with '{expected_prefix}'.",
                code="INVALID_STORAGE_KEY",
            )
        if item.storage_key in seen_keys:
            continue
        seen_keys.add(item.storage_key)
        validated.append(
            (
                validate_relative_path(item.artifact_name, "artifact_name"),
                item.artifact_type.strip(),
                item.storage_key,
                validate_sha256(item.file_hash, "file_hash"),
                item.size_bytes,
            )
        )
    return validated


# ---------------------------------------------------------------------------
# Typed runtime_metadata invariants (single owner of JSONB copy/reassign)
# ---------------------------------------------------------------------------


def read_runtime_metadata(job: Job) -> dict[str, Any]:
    return dict(job.runtime_metadata or {})


def mutate_runtime_metadata(job: Job, mutator: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
    """Copy, mutate, and reassign job.runtime_metadata so SQLAlchemy always marks it dirty."""
    meta = read_runtime_metadata(job)
    mutator(meta)
    job.runtime_metadata = meta
    return meta


def finalized_workers_map(meta: dict[str, Any]) -> dict[str, bool]:
    raw = meta.get("finalized_workers")
    return dict(raw) if isinstance(raw, dict) else {}


def mark_worker_finalized(meta: dict[str, Any], worker_id: UUID) -> None:
    finalized = finalized_workers_map(meta)
    finalized[str(worker_id)] = True
    meta["finalized_workers"] = finalized


def is_worker_finalized(job: Job, job_worker: JobWorker) -> bool:
    meta = read_runtime_metadata(job)
    finalized = finalized_workers_map(meta)
    return (
        job_worker.finished_at is not None
        or str(job_worker.worker_id) in finalized
        or (job.training_mode == "single" and bool(meta.get("execution_finalized", False)))
    )


def assert_worker_completable(job: Job, job_worker: JobWorker) -> None:
    if (
        job_worker.started_at is None
        or is_worker_finalized(job, job_worker)
        or job.status not in {"running", "stopped", "failed"}
        or job_worker.status not in ACTIVE_WORKER_STATUSES
    ):
        raise JobServiceError(
            status_code=409,
            message=f"Job in status '{job.status}' is already finalized or unclaimed.",
            code="JOB_ALREADY_TERMINAL",
        )


def resolve_rank_final_status(job: Job, requested_status: str) -> str:
    if job.status == "stopped":
        return "stopped"
    if job.status == "failed":
        return "failed" if requested_status == "failed" else "stopped"
    return requested_status
