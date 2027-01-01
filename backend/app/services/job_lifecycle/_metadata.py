"""Typed runtime_metadata contract and copy-on-write helpers for Job rows."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from pydantic import ValidationError

from app.models.job import Job
from app.models.job_worker import JobWorker
from app.schemas.jobs import DdpBackend, PhaseTimingsPayload

META_KEY_ARTIFACTS_EXPIRED_AT = "artifacts_expired_at"
META_KEY_ARTIFACTS_PURGE_PENDING = "artifacts_purge_pending"

_VALID_DDP_BACKENDS: frozenset[str] = frozenset({"auto", "nccl", "gloo"})


def _is_int_not_bool(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _normalize_ddp_backend(raw: object) -> DdpBackend:
    if isinstance(raw, str) and raw in _VALID_DDP_BACKENDS:
        return raw  # type: ignore[return-value]
    return "auto"


def _parse_phase_timings(raw: object) -> PhaseTimingsPayload | None:
    if not isinstance(raw, dict):
        return None
    try:
        return PhaseTimingsPayload.model_validate(raw)
    except ValidationError:
        return None


@dataclass(frozen=True, slots=True)
class DdpRendezvous:
    master_addr: str
    master_port: int
    world_size: int
    ddp_backend: DdpBackend

    def to_dict(self) -> dict[str, Any]:
        return {
            "master_addr": self.master_addr,
            "master_port": self.master_port,
            "world_size": self.world_size,
            "ddp_backend": self.ddp_backend,
        }


@dataclass(frozen=True, slots=True)
class ResumeCheckpoint:
    artifact_id: str
    source_job_id: str
    artifact_name: str
    storage_key: str
    file_hash: str
    size_bytes: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "artifact_id": self.artifact_id,
            "source_job_id": self.source_job_id,
            "artifact_name": self.artifact_name,
            "storage_key": self.storage_key,
            "file_hash": self.file_hash,
            "size_bytes": self.size_bytes,
        }


@dataclass(slots=True)
class JobRuntimeMetadata:
    """Typed view over Job.runtime_metadata JSONB preserving unknown extension keys."""

    upload_verified: bool = False
    upload_verified_at: str | None = None
    execution_finalized: bool = False
    finalized_workers: dict[str, bool] = field(default_factory=dict)
    error_message: str | None = None
    cuda_oom_detected: bool = False
    phase_timings: PhaseTimingsPayload | None = None
    archive_filename: str | None = None
    archive_sha256: str | None = None
    archive_size_bytes: int | None = None
    transfer_base_url: str | None = None
    transfer_token: str | None = None
    artifacts_expired_at: str | None = None
    artifacts_purge_pending: bool = False
    ddp: DdpRendezvous | None = None
    resume: ResumeCheckpoint | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    _KNOWN_KEYS = frozenset(
        {
            "upload_verified",
            "upload_verified_at",
            "execution_finalized",
            "finalized_workers",
            "error_message",
            "cuda_oom_detected",
            "phase_timings",
            "archive_filename",
            "archive_sha256",
            "archive_size_bytes",
            "transfer_base_url",
            "transfer_token",
            META_KEY_ARTIFACTS_EXPIRED_AT,
            META_KEY_ARTIFACTS_PURGE_PENDING,
            "ddp",
            "resume",
        }
    )

    @property
    def is_p2p_transfer(self) -> bool:
        return bool(self.transfer_base_url and self.transfer_token)

    @classmethod
    def from_raw(cls, raw: dict[str, Any] | None) -> "JobRuntimeMetadata":
        data = dict(raw or {})
        raw_ddp = data.get("ddp")
        ddp: DdpRendezvous | None = None
        if isinstance(raw_ddp, dict) and _is_int_not_bool(raw_ddp.get("master_port")):
            raw_ws = raw_ddp.get("world_size")
            ddp = DdpRendezvous(
                master_addr=str(raw_ddp.get("master_addr") or ""),
                master_port=int(raw_ddp["master_port"]),
                world_size=int(raw_ws) if _is_int_not_bool(raw_ws) else 1,
                ddp_backend=_normalize_ddp_backend(raw_ddp.get("ddp_backend")),
            )

        raw_resume = data.get("resume")
        resume: ResumeCheckpoint | None = None
        if isinstance(raw_resume, dict) and raw_resume.get("storage_key"):
            raw_size = raw_resume.get("size_bytes")
            resume = ResumeCheckpoint(
                artifact_id=str(raw_resume.get("artifact_id") or ""),
                source_job_id=str(raw_resume.get("source_job_id") or ""),
                artifact_name=str(raw_resume.get("artifact_name") or ""),
                storage_key=str(raw_resume["storage_key"]),
                file_hash=str(raw_resume.get("file_hash") or ""),
                size_bytes=int(raw_size) if _is_int_not_bool(raw_size) else 0,
            )

        raw_finalized = data.get("finalized_workers")
        finalized = (
            {str(k): True for k, v in raw_finalized.items() if v}
            if isinstance(raw_finalized, dict)
            else {}
        )
        raw_archive_size = data.get("archive_size_bytes")
        extra = {k: v for k, v in data.items() if k not in cls._KNOWN_KEYS}

        return cls(
            upload_verified=bool(data.get("upload_verified", False)),
            upload_verified_at=(
                str(data["upload_verified_at"]) if data.get("upload_verified_at") else None
            ),
            execution_finalized=bool(data.get("execution_finalized", False)),
            finalized_workers=finalized,
            error_message=(
                str(data["error_message"]) if data.get("error_message") is not None else None
            ),
            cuda_oom_detected=bool(data.get("cuda_oom_detected", False)),
            phase_timings=_parse_phase_timings(data.get("phase_timings")),
            archive_filename=(
                str(data["archive_filename"]) if data.get("archive_filename") is not None else None
            ),
            archive_sha256=(
                str(data["archive_sha256"]) if data.get("archive_sha256") is not None else None
            ),
            archive_size_bytes=int(raw_archive_size) if _is_int_not_bool(raw_archive_size) else None,
            transfer_base_url=(
                str(data["transfer_base_url"]) if data.get("transfer_base_url") else None
            ),
            transfer_token=(
                str(data["transfer_token"]) if data.get("transfer_token") else None
            ),
            artifacts_expired_at=(
                str(data[META_KEY_ARTIFACTS_EXPIRED_AT])
                if data.get(META_KEY_ARTIFACTS_EXPIRED_AT)
                else None
            ),
            artifacts_purge_pending=bool(data.get(META_KEY_ARTIFACTS_PURGE_PENDING, False)),
            ddp=ddp,
            resume=resume,
            extra=extra,
        )

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = dict(self.extra)
        out["upload_verified"] = self.upload_verified
        if self.upload_verified_at is not None:
            out["upload_verified_at"] = self.upload_verified_at
        if self.execution_finalized:
            out["execution_finalized"] = True
        if self.finalized_workers:
            out["finalized_workers"] = {k: True for k, v in self.finalized_workers.items() if v}
        if self.error_message is not None:
            out["error_message"] = self.error_message
        if self.cuda_oom_detected:
            out["cuda_oom_detected"] = True
        if self.phase_timings is not None:
            out["phase_timings"] = self.phase_timings.model_dump()
        if self.archive_filename is not None:
            out["archive_filename"] = self.archive_filename
        if self.archive_sha256 is not None:
            out["archive_sha256"] = self.archive_sha256
        if self.archive_size_bytes is not None:
            out["archive_size_bytes"] = self.archive_size_bytes
        if self.transfer_base_url is not None:
            out["transfer_base_url"] = self.transfer_base_url
        if self.transfer_token is not None:
            out["transfer_token"] = self.transfer_token
        if self.artifacts_expired_at is not None:
            out[META_KEY_ARTIFACTS_EXPIRED_AT] = self.artifacts_expired_at
        if self.artifacts_purge_pending:
            out[META_KEY_ARTIFACTS_PURGE_PENDING] = True
        if self.ddp is not None:
            out["ddp"] = self.ddp.to_dict()
        if self.resume is not None:
            out["resume"] = self.resume.to_dict()
        return out

    def mark_worker_finalized(self, worker_id: UUID) -> None:
        self.finalized_workers[str(worker_id)] = True

    def is_worker_finalized(self, job: Job, job_worker: JobWorker) -> bool:
        return (
            job_worker.finished_at is not None
            or bool(self.finalized_workers.get(str(job_worker.worker_id)))
            or (job.training_mode == "single" and self.execution_finalized)
        )


def read_metadata(job: Job) -> JobRuntimeMetadata:
    return JobRuntimeMetadata.from_raw(job.runtime_metadata)


def write_metadata(job: Job, meta: JobRuntimeMetadata) -> None:
    """Reassign job.runtime_metadata with a fresh dict so SQLAlchemy marks JSONB dirty."""
    job.runtime_metadata = meta.to_dict()


def get_job_ddp_context(
    job: Job,
    *,
    meta: JobRuntimeMetadata | None = None,
) -> tuple[DdpBackend, str | None, int | None]:
    """Read ddp_backend, master_addr, and master_port from job metadata/configuration."""
    config = dict(job.configuration or {})
    resolved_meta = meta if meta is not None else read_metadata(job)
    raw_backend = (
        resolved_meta.ddp.ddp_backend if resolved_meta.ddp is not None else None
    ) or config.get("ddp_backend", "auto")
    ddp_backend = _normalize_ddp_backend(raw_backend)
    master_addr = (
        (resolved_meta.ddp.master_addr or None)
        if resolved_meta.ddp is not None
        else config.get("master_addr")
    )
    cfg_port = config.get("master_port")
    master_port = (
        resolved_meta.ddp.master_port
        if resolved_meta.ddp is not None
        else (cfg_port if _is_int_not_bool(cfg_port) else None)
    )
    return ddp_backend, str(master_addr) if master_addr else None, master_port
