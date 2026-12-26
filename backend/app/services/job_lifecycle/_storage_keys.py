"""Single owner for job object keys, prefixes, artifact types, and deferred reclamation."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
import logging
from uuid import UUID

from app.services.storage_service import StorageService, StorageServiceError

logger = logging.getLogger("aether.job_lifecycle.storage")

ARTIFACT_TYPE_INPUT = "input_archive"
ARTIFACT_TYPE_OUTPUT = "output_artifact"
ARTIFACT_TYPE_CHECKPOINT = "checkpoint"
ALLOWED_OUTPUT_ARTIFACT_TYPES: frozenset[str] = frozenset(
    {ARTIFACT_TYPE_OUTPUT, ARTIFACT_TYPE_CHECKPOINT}
)
CHECKPOINT_LATEST_NAME = "checkpoint_latest.pt"


def job_prefix(job_id: UUID) -> str:
    return f"jobs/{job_id}/"


def job_input_prefix(job_id: UUID) -> str:
    return f"jobs/{job_id}/input/"


def job_input_key(job_id: UUID, filename: str) -> str:
    return f"jobs/{job_id}/input/{filename}"


def job_output_prefix(job_id: UUID) -> str:
    return f"jobs/{job_id}/output/"


def job_output_key(job_id: UUID, relative_name: str) -> str:
    return f"jobs/{job_id}/output/{relative_name}"


async def reclaim_job_object(storage: StorageService | None, key: str) -> None:
    """Best-effort post-commit deletion of a single S3 object inside RustFS."""
    if storage is None:
        return
    cleaned = key.strip().lstrip("/")
    if not cleaned:
        return
    try:
        await asyncio.to_thread(storage.delete_object, cleaned)
    except (StorageServiceError, OSError) as exc:
        logger.warning("Orphan RustFS cleanup failed for object '%s': %s", cleaned, exc)


async def reclaim_job_prefixes(storage: StorageService | None, prefixes: Iterable[str]) -> None:
    """Best-effort post-commit deletion of orphaned S3 prefixes inside RustFS."""
    if storage is None:
        return
    unique_prefixes = list(
        dict.fromkeys(cleaned for raw in prefixes if (cleaned := raw.strip().lstrip("/")))
    )
    for prefix in unique_prefixes:
        try:
            await asyncio.to_thread(storage.delete_prefix, prefix)
        except (StorageServiceError, OSError) as exc:
            logger.warning("Orphan RustFS cleanup failed for prefix '%s': %s", prefix, exc)
