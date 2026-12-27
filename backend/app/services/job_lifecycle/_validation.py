"""Pure DB-free job validation, status constants, shared predicates, and liveness checks."""

from __future__ import annotations

from datetime import datetime, timedelta
import math
import re
from typing import Any
from uuid import UUID

from shared.aether_policy import SUPPORTED_ARCHIVE_SUFFIXES, validate_relative_posix_path
from sqlalchemy import and_, or_, select
from sqlalchemy.sql.elements import ColumnElement

from app.core.exceptions import AppServiceError
from app.models.job import Job
from app.models.job_worker import JobWorker
from app.models.worker import Worker
from app.schemas.jobs import CompletedArtifactInput, JobCreateRequest
from app.services.job_lifecycle._metadata import JobRuntimeMetadata, read_metadata
from app.services.job_lifecycle._storage_keys import (
    ALLOWED_OUTPUT_ARTIFACT_TYPES,
    job_output_key,
)

PRE_APPROVAL_JOB_STATUSES: frozenset[str] = frozenset({"pending", "pending_approval"})
ACTIVE_JOB_STATUSES: frozenset[str] = frozenset(
    {"pending", "pending_approval", "approved", "running"}
)
STOPPABLE_JOB_STATUSES: frozenset[str] = ACTIVE_JOB_STATUSES
TERMINAL_JOB_STATUSES: frozenset[str] = frozenset(
    {"completed", "failed", "rejected", "stopped"}
)
DRAINING_JOB_STATUSES: frozenset[str] = frozenset({"stopped", "failed"})
TERMINAL_WORKER_STATUSES: frozenset[str] = frozenset(
    {"completed", "failed", "rejected", "stopped"}
)
ACTIVE_WORKER_STATUSES: frozenset[str] = frozenset({"running", "cancelling"})

MAX_DDP_WORKERS = 8
DDP_MASTER_PORT_MIN = 29500
DDP_MASTER_PORT_MAX = 29699

_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")


class JobServiceError(AppServiceError):
    """Domain error raised across job submission, approval, claiming, and execution."""


def draining_job_predicate(*, include_approved: bool = False) -> ColumnElement[bool]:
    """Match running jobs plus stopped/failed jobs that still have unfinished JobWorker rows."""
    active_statuses = ("approved", "running") if include_approved else ("running",)
    return or_(
        Job.status.in_(active_statuses),
        and_(
            Job.status.in_(DRAINING_JOB_STATUSES),
            Job.job_id.in_(select(JobWorker.job_id).where(JobWorker.finished_at.is_(None))),
        ),
    )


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
    posix = validate_relative_posix_path(
        raw.strip(),
        error_factory=lambda msg: _validation_error(f"{field}: {msg}", field),
        allow_root=False,
    )
    normalized = posix.as_posix()
    if require_py and not normalized.lower().endswith(".py"):
        raise _validation_error("entry_file must point to a .py Python script.", field)
    return normalized


def validate_archive_filename(raw: str) -> str:
    """Validate an uploaded project archive basename and supported extension."""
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
    if not cleaned.lower().endswith(SUPPORTED_ARCHIVE_SUFFIXES):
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


def extract_timeout_seconds(configuration: dict[str, Any] | None) -> float | None:
    """Validate optional configuration.timeout_seconds as a finite positive number."""
    if not configuration or "timeout_seconds" not in configuration:
        return None
    raw = configuration.get("timeout_seconds")
    if raw is None:
        return None
    if (
        isinstance(raw, bool)
        or not isinstance(raw, (int, float))
        or not math.isfinite(raw)
        or raw <= 0
    ):
        raise _validation_error(
            "configuration.timeout_seconds must be a finite positive number.",
            "configuration.timeout_seconds",
        )
    return float(raw)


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
    """Validate worker-declared output artifacts match allowed types and exact storage keys."""
    validated: list[tuple[str, str, str, str, int]] = []
    seen_keys: set[str] = set()
    for item in artifacts:
        artifact_type = item.artifact_type.strip()
        if artifact_type not in ALLOWED_OUTPUT_ARTIFACT_TYPES:
            raise _validation_error(
                f"artifact_type must be one of {sorted(ALLOWED_OUTPUT_ARTIFACT_TYPES)}.",
                "artifact_type",
            )
        rel_name = validate_relative_path(item.artifact_name, "artifact_name")
        expected_key = job_output_key(job_id, rel_name)
        if item.storage_key != expected_key:
            raise JobServiceError(
                status_code=422,
                message=f"Output artifact storage_key must equal '{expected_key}'.",
                code="INVALID_STORAGE_KEY",
            )
        if item.storage_key in seen_keys:
            continue
        seen_keys.add(item.storage_key)
        validated.append(
            (
                rel_name,
                artifact_type,
                expected_key,
                validate_sha256(item.file_hash, "file_hash"),
                item.size_bytes,
            )
        )
    return validated


def assert_worker_completable(
    job: Job,
    job_worker: JobWorker,
    *,
    meta: JobRuntimeMetadata | None = None,
) -> None:
    resolved_meta = meta if meta is not None else read_metadata(job)
    if (
        job_worker.started_at is None
        or resolved_meta.is_worker_finalized(job, job_worker)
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
