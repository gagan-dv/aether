"""Typed control-plane HTTP client and streaming RustFS transfer helpers for Aether workers."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from contextlib import nullcontext
from dataclasses import dataclass
import hashlib
import logging
import math
from pathlib import Path
import threading
import time
from typing import Annotated, Literal, TypedDict

import httpx
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError, field_validator, model_validator

from gpu_probe import GpuProbeResult

logger = logging.getLogger("aether.worker.api")
CHUNK_SIZE = 64 * 1024
MAX_ERROR_MESSAGE_LEN = 1_900
RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})


def truncate_error(message: str | None) -> str | None:
    """Clamp error messages under backend schema length bounds (max 2000)."""
    if message is None:
        return None
    cleaned = message.strip()
    if not cleaned:
        return None
    if len(cleaned) <= MAX_ERROR_MESSAGE_LEN:
        return cleaned
    return cleaned[: MAX_ERROR_MESSAGE_LEN - 3] + "..."


@dataclass(frozen=True, slots=True)
class WorkerRegistrationResult:
    """Worker registration response including optional ephemeral Headscale mesh credentials."""

    worker_id: str
    sharing_enabled: bool
    gpu_ids: list[str]
    mesh_login_server: str | None = None
    mesh_auth_key: str | None = None


@dataclass(frozen=True, slots=True)
class HeartbeatResult:
    """Authoritative worker sharing state and distributed cancellation signals from heartbeat."""

    sharing_enabled: bool
    cancelling_job_ids: frozenset[str] = frozenset()
    cancelling_job_worker_ids: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class ClaimedJob:
    """Typed claim payload decoded once at the control-plane adapter seam."""

    job_id: str
    job_worker_id: str | None
    entry_file: str
    requirements_file: str | None
    archive_filename: str
    input_download_url: str
    input_sha256: str
    resume_download_url: str | None
    resume_sha256: str | None
    resume_filename: str
    training_mode: Literal["single", "distributed"]
    worker_rank: int
    world_size: int
    master_addr: str | None
    master_port: int | None
    ddp_backend: Literal["auto", "nccl", "gloo"]
    min_vram_mb: int
    timeout_seconds: float | None
    transfer_base_url: str | None = None
    transfer_token: str | None = None


class UploadedArtifact(TypedDict):
    """Control-plane artifact descriptor produced after uploading to RustFS."""

    artifact_name: str
    artifact_type: Literal["output_artifact", "checkpoint"]
    storage_key: str
    file_hash: str
    size_bytes: int


def _opt_int(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("Expected an integer (not bool).")
    return value


def _opt_float(value: object) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("Expected a number (not bool).")
    num = float(value)
    if not math.isfinite(num):
        raise ValueError("Expected a finite number.")
    return num


def _opt_pos_float(value: object) -> float | None:
    num = _opt_float(value)
    if num is not None and num <= 0:
        raise ValueError("Expected a positive finite number.")
    return num


def _safe_basename(value: object, *, default: str) -> str:
    if value is None:
        return default
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError("Filename must be a non-empty string without outer whitespace.")
    if "\x00" in value or "/" in value or "\\" in value or value in {".", ".."}:
        raise ValueError("Filename must be a single safe basename without path separators.")
    return value


_StrictOptInt = Annotated[int | None, BeforeValidator(_opt_int)]
_StrictOptPosFloat = Annotated[float | None, BeforeValidator(_opt_pos_float)]
_ArchiveName = Annotated[str, BeforeValidator(lambda v: _safe_basename(v, default="input.zip"))]
_ResumeName = Annotated[str, BeforeValidator(lambda v: _safe_basename(v, default="checkpoint_latest.pt"))]


class _ClaimWorkerAssignment(BaseModel):
    model_config = ConfigDict(extra="ignore")
    job_worker_id: str | None = None
    worker_rank: _StrictOptInt = None


class _ClaimJobConfiguration(BaseModel):
    model_config = ConfigDict(extra="ignore")
    min_vram_mb: _StrictOptInt = 0
    timeout_seconds: _StrictOptPosFloat = None


class _ClaimJobInner(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)
    job_id: str = Field(min_length=1)
    entry_file: str = Field(min_length=1)
    requirements_file: str | None = None
    training_mode: Literal["single", "distributed"] | None = None
    worker_rank: _StrictOptInt = None
    world_size: _StrictOptInt = None
    master_addr: str | None = None
    master_port: _StrictOptInt = None
    ddp_backend: Literal["auto", "nccl", "gloo"] | None = None
    configuration: _ClaimJobConfiguration = Field(default_factory=_ClaimJobConfiguration)
    worker_assignment: _ClaimWorkerAssignment | None = None

    @field_validator("entry_file")
    @classmethod
    def _validate_entry_file(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned or "\x00" in cleaned or "\\" in cleaned or cleaned.startswith("/") or ".." in cleaned.split("/"):
            raise ValueError("entry_file must be a safe relative POSIX path.")
        return cleaned


class _ClaimPayload(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)
    job: _ClaimJobInner
    input_download_url: str | None = None
    input_sha256: str = Field(min_length=1)
    transfer_base_url: str | None = None
    transfer_token: str | None = None
    archive_filename: _ArchiveName = "input.zip"
    resume_download_url: str | None = None
    resume_sha256: str | None = None
    resume_filename: _ResumeName = "checkpoint_latest.pt"
    training_mode: Literal["single", "distributed"] | None = None
    worker_rank: _StrictOptInt = None
    world_size: _StrictOptInt = None
    master_addr: str | None = None
    master_port: _StrictOptInt = None
    ddp_backend: Literal["auto", "nccl", "gloo"] | None = None

    @model_validator(mode="after")
    def _validate_download_source(self) -> "_ClaimPayload":
        has_input_url = bool(self.input_download_url and self.input_download_url.strip())
        has_p2p = bool(
            self.transfer_base_url
            and self.transfer_base_url.strip()
            and self.transfer_token
            and self.transfer_token.strip()
        )
        if not has_input_url and not has_p2p:
            raise ValueError("Claim payload must provide input_download_url or transfer_base_url + transfer_token.")
        has_url = bool(self.resume_download_url and self.resume_download_url.strip())
        has_sha = bool(self.resume_sha256 and self.resume_sha256.strip())
        if has_url != has_sha:
            raise ValueError("resume_download_url and resume_sha256 must both be present or both omitted.")
        return self


def parse_claimed_job(payload: dict[str, object]) -> ClaimedJob | None:
    """Decode /jobs/claim JSON into a strict typed ClaimedJob, or None when no job is queued."""
    if not payload or payload.get("job") is None:
        return None
    try:
        parsed = _ClaimPayload.model_validate(payload)
    except ValidationError as exc:
        raise ValueError(f"Malformed job claim payload: {exc}") from exc

    job = parsed.job
    assignment = job.worker_assignment
    raw_req = job.requirements_file
    raw_addr = parsed.master_addr if parsed.master_addr is not None else job.master_addr
    worker_rank = next(
        (v for v in (parsed.worker_rank, job.worker_rank, assignment.worker_rank if assignment else None) if v is not None),
        0,
    )
    world_size = parsed.world_size if parsed.world_size is not None else (job.world_size if job.world_size is not None else 1)

    transfer_base_url = (
        parsed.transfer_base_url.strip().rstrip("/")
        if parsed.transfer_base_url and parsed.transfer_base_url.strip()
        else None
    )
    transfer_token = (
        parsed.transfer_token.strip()
        if parsed.transfer_token and parsed.transfer_token.strip()
        else None
    )
    input_download_url = (
        parsed.input_download_url.strip()
        if parsed.input_download_url and parsed.input_download_url.strip()
        else f"{transfer_base_url}/transfer/{job.job_id}/bundle"
    )

    return ClaimedJob(
        job_id=job.job_id,
        job_worker_id=(assignment.job_worker_id if assignment and assignment.job_worker_id else None),
        entry_file=job.entry_file,
        requirements_file=(raw_req.strip() if raw_req and raw_req.strip() else None),
        archive_filename=parsed.archive_filename,
        input_download_url=input_download_url,
        input_sha256=parsed.input_sha256,
        transfer_base_url=transfer_base_url,
        transfer_token=transfer_token,
        resume_download_url=(parsed.resume_download_url.strip() if parsed.resume_download_url and parsed.resume_download_url.strip() else None),
        resume_sha256=(parsed.resume_sha256.strip() if parsed.resume_sha256 and parsed.resume_sha256.strip() else None),
        resume_filename=parsed.resume_filename,
        training_mode=parsed.training_mode or job.training_mode or "single",
        worker_rank=worker_rank,
        world_size=world_size,
        master_addr=(raw_addr.strip() if raw_addr and raw_addr.strip() else None),
        master_port=(parsed.master_port if parsed.master_port is not None else job.master_port),
        ddp_backend=parsed.ddp_backend or job.ddp_backend or "auto",
        min_vram_mb=max(0, job.configuration.min_vram_mb or 0),
        timeout_seconds=job.configuration.timeout_seconds,
    )


class TokenManager:
    """Thread-safe Bearer token manager with optional email/password re-login refresh."""

    def __init__(
        self,
        *,
        access_token: str | None = None,
        email: str | None = None,
        password: str | None = None,
    ) -> None:
        self._access_token = access_token
        self._email = email
        self._password = password
        self._lock = threading.Lock()
        self._token: str | None = None

    def resolve_initial(self, client: httpx.Client) -> str:
        with self._lock:
            if self._access_token:
                self._token = self._access_token.strip()
                return self._token
        return self.refresh(client)

    def current(self) -> str:
        with self._lock:
            return self._token or ""

    def can_refresh(self) -> bool:
        return bool(self._email and self._password)

    def refresh(self, client: httpx.Client) -> str:
        if not self._email or not self._password:
            raise ValueError(
                "Provide either --token / AETHER_ACCESS_TOKEN or both --email and --password."
            )
        response = client.post(
            "/api/v1/auth/login",
            json={"email": self._email, "password": self._password},
        )
        response.raise_for_status()
        payload = response.json()
        token = payload.get("access_token")
        if not isinstance(token, str) or not token:
            raise RuntimeError("Login response did not include an access_token.")
        with self._lock:
            self._token = token
            client.headers["Authorization"] = f"Bearer {token}"
        return token


def http_with_retry(
    op: Callable[[], httpx.Response],
    *,
    max_attempts: int = 4,
    base_delay: float = 0.4,
    on_unauthorized: Callable[[], None] | None = None,
    raise_for_status: bool = True,
) -> httpx.Response:
    """Retry transient transport or 5xx responses without letting a 401 refresh consume attempts."""
    refreshed = False
    attempt = 0

    while True:
        try:
            response = op()
            if response.status_code == 401 and on_unauthorized is not None and not refreshed:
                refreshed = True
                on_unauthorized()
                continue
            if response.status_code in RETRYABLE_STATUS_CODES and attempt < max_attempts - 1:
                time.sleep(base_delay * (2**attempt))
                attempt += 1
                continue
            if raise_for_status:
                response.raise_for_status()
            return response
        except (httpx.TransportError, httpx.TimeoutException):
            if attempt >= max_attempts - 1:
                raise
            time.sleep(base_delay * (2**attempt))
            attempt += 1


def _iter_file_chunks(path: Path, chunk_size: int = CHUNK_SIZE) -> Iterator[bytes]:
    with path.open("rb") as handle:
        while chunk := handle.read(chunk_size):
            yield chunk


def download_and_verify_archive(
    download_url: str,
    expected_sha256: str,
    archive_path: Path,
    *,
    stop_check: Callable[[], bool] | None = None,
    transfer_token: str | None = None,
    s3_client: httpx.Client | None = None,
) -> None:
    """Stream an input bundle (P2P mesh or presigned URL) and verify SHA-256 digest."""
    last_exc: Exception | None = None
    headers: dict[str, str] = {}
    if transfer_token:
        headers["Authorization"] = f"Bearer {transfer_token}"
        headers["X-Aether-Transfer-Token"] = transfer_token
    client_ctx = (
        nullcontext(s3_client)
        if s3_client is not None
        else httpx.Client(timeout=120.0, follow_redirects=True)
    )
    with client_ctx as active_client:
        for attempt in range(3):
            if stop_check is not None and stop_check():
                raise RuntimeError("Job cancelled before archive download finished.")
            hasher = hashlib.sha256()
            try:
                with active_client.stream("GET", download_url, headers=headers) as response:
                    if response.status_code in RETRYABLE_STATUS_CODES and attempt < 2:
                        time.sleep(0.5 * (2**attempt))
                        continue
                    response.raise_for_status()
                    with archive_path.open("wb") as handle:
                        for chunk in response.iter_bytes(chunk_size=CHUNK_SIZE):
                            if stop_check is not None and stop_check():
                                raise RuntimeError("Job cancelled during archive download.")
                            if not chunk:
                                continue
                            hasher.update(chunk)
                            handle.write(chunk)
                break
            except (httpx.TransportError, httpx.TimeoutException) as exc:
                last_exc = exc
                if attempt >= 2:
                    raise
                time.sleep(0.5 * (2**attempt))
        else:
            assert last_exc is not None
            raise last_exc

    actual_sha256 = hasher.hexdigest()
    if actual_sha256 != expected_sha256.strip().lower():
        try:
            archive_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise ValueError(
            f"Input archive SHA-256 mismatch: expected {expected_sha256}, got {actual_sha256}."
        )


def upload_artifact_to_peer(
    transfer_base_url: str,
    job_id: str,
    transfer_token: str,
    artifact_name: str,
    expected_sha256: str,
    local_file: Path,
    *,
    max_attempts: int = 3,
    base_delay: float = 0.5,
    s3_client: httpx.Client | None = None,
) -> dict[str, object]:
    """Upload a trained artifact directly to the requester's mesh HTTP transfer server."""
    url = f"{transfer_base_url.rstrip('/')}/transfer/{job_id}/artifacts"
    file_size = local_file.stat().st_size
    headers = {
        "Authorization": f"Bearer {transfer_token}",
        "X-Aether-Transfer-Token": transfer_token,
        "X-Aether-Artifact-Name": artifact_name,
        "X-Aether-SHA256": expected_sha256.strip().lower(),
        "Content-Type": "application/octet-stream",
        "Content-Length": str(file_size),
    }
    client_ctx = (
        nullcontext(s3_client)
        if s3_client is not None
        else httpx.Client(timeout=120.0, follow_redirects=True)
    )
    last_exc: Exception | None = None
    with client_ctx as active_client:
        for attempt in range(max_attempts):
            try:
                response = active_client.post(
                    url,
                    content=_iter_file_chunks(local_file),
                    headers=headers,
                )
                if response.status_code in RETRYABLE_STATUS_CODES and attempt < max_attempts - 1:
                    time.sleep(base_delay * (2**attempt))
                    continue
                response.raise_for_status()
                return response.json() if response.content else {}
            except (httpx.TransportError, httpx.TimeoutException) as exc:
                last_exc = exc
                if attempt >= max_attempts - 1:
                    raise RuntimeError(
                        f"Failed to upload artifact '{artifact_name}' to requester at "
                        f"{transfer_base_url} after {max_attempts} attempt(s) "
                        f"(requester may be offline): {exc}"
                    ) from exc
                time.sleep(base_delay * (2**attempt))
    raise RuntimeError(f"Failed to upload artifact '{artifact_name}': {last_exc}")


def upload_file_to_presigned_url(
    upload_url: str,
    local_file: Path,
    *,
    s3_client: httpx.Client | None = None,
) -> None:
    """Stream an output artifact to a presigned RustFS PUT URL with Content-Length."""
    file_size = local_file.stat().st_size
    headers = {
        "Content-Type": "application/octet-stream",
        "Content-Length": str(file_size),
    }
    client_ctx = (
        nullcontext(s3_client)
        if s3_client is not None
        else httpx.Client(timeout=120.0, follow_redirects=True)
    )
    with client_ctx as active_client:
        http_with_retry(
            lambda: active_client.put(
                upload_url,
                content=_iter_file_chunks(local_file),
                headers=headers,
            ),
            max_attempts=3,
        )


class WorkerControlPlaneClient:
    """Typed HTTP client routing every call through one retry and 401-refresh seam."""

    def __init__(
        self,
        *,
        api_url: str,
        token_mgr: TokenManager,
        timeout: float = 15.0,
    ) -> None:
        self.token_mgr = token_mgr
        headers: dict[str, str] = {}
        current_tok = token_mgr.current()
        if current_tok:
            headers["Authorization"] = f"Bearer {current_tok}"
        self._client = httpx.Client(base_url=api_url, headers=headers, timeout=timeout)

    def __enter__(self) -> "WorkerControlPlaneClient":
        self._client.__enter__()
        return self

    def __exit__(self, *args: object) -> None:
        self._client.__exit__(*args)

    def sync_auth_header(self) -> None:
        token = self.token_mgr.current()
        if token:
            self._client.headers["Authorization"] = f"Bearer {token}"

    def _on_unauthorized(self) -> Callable[[], None] | None:
        if self.token_mgr.can_refresh():
            return lambda: self.token_mgr.refresh(self._client)
        return None

    def _request(
        self,
        method: str,
        path: str,
        *,
        max_attempts: int = 4,
        base_delay: float = 0.4,
        raise_for_status: bool = True,
        **kwargs: object,
    ) -> httpx.Response:
        return http_with_retry(
            lambda: self._client.request(method, path, **kwargs),  # type: ignore[arg-type]
            max_attempts=max_attempts,
            base_delay=base_delay,
            on_unauthorized=self._on_unauthorized(),
            raise_for_status=raise_for_status,
        )

    def initialize_auth(self) -> str:
        token = self.token_mgr.resolve_initial(self._client)
        self._client.headers["Authorization"] = f"Bearer {token}"
        return token

    def register_worker_with_mesh(
        self,
        *,
        worker_name: str,
        hostname: str,
        listen_port: int,
        advertised_host: str,
        ddp_interface: str | None,
        probe: GpuProbeResult,
        mesh_capable: bool = False,
    ) -> WorkerRegistrationResult:
        response = self._request(
            "POST",
            "/api/v1/workers/register",
            json={
                "worker_name": worker_name,
                "hostname": hostname,
                "cuda_version": probe.cuda_version,
                "driver_version": probe.driver_version,
                "pytorch_version": probe.pytorch_version,
                "cuda_runtime_version": probe.cuda_runtime_version,
                "listen_port": listen_port,
                "advertised_host": advertised_host,
                "ddp_interface": ddp_interface,
                "mesh_capable": mesh_capable,
                "gpu_devices": [gpu.to_register_payload() for gpu in probe.gpus],
            },
        )
        data = response.json()
        gpu_ids = [str(item["gpu_id"]) for item in data.get("gpus", [])]
        raw_server = data.get("mesh_login_server")
        raw_key = data.get("mesh_auth_key")
        return WorkerRegistrationResult(
            worker_id=str(data["worker_id"]),
            sharing_enabled=bool(data["sharing_enabled"]),
            gpu_ids=gpu_ids,
            mesh_login_server=(
                str(raw_server).strip() if isinstance(raw_server, str) and raw_server.strip() else None
            ),
            mesh_auth_key=str(raw_key).strip() if isinstance(raw_key, str) and raw_key.strip() else None,
        )

    def send_heartbeat(
        self,
        worker_id: str,
        probe: GpuProbeResult,
        gpu_ids: list[str],
        *,
        worker_status: str = "online",
        force_gpu_busy: bool = False,
        advertised_host: str | None = None,
        ddp_interface: str | None = None,
        active_job_id: str | None = None,
    ) -> HeartbeatResult:
        device_payloads: list[dict[str, object]] = []
        for idx, gpu in enumerate(probe.gpus):
            gpu_id = gpu_ids[idx] if idx < len(gpu_ids) else None
            payload = gpu.to_heartbeat_payload(gpu_id=gpu_id)
            if worker_status == "offline":
                payload["status"] = "offline"
            elif force_gpu_busy:
                payload["status"] = "busy"
            device_payloads.append(payload)

        hb_payload: dict[str, object] = {
            "gpu_devices": device_payloads,
            "status": worker_status,
            "ddp_interface": ddp_interface,
            "active_job_id": active_job_id,
        }
        if probe.driver_version is not None:
            hb_payload["driver_version"] = probe.driver_version
        if probe.pytorch_version is not None:
            hb_payload["pytorch_version"] = probe.pytorch_version
        if probe.cuda_runtime_version is not None:
            hb_payload["cuda_runtime_version"] = probe.cuda_runtime_version
        if advertised_host is not None:
            hb_payload["advertised_host"] = advertised_host

        response = self._request(
            "POST",
            f"/api/v1/workers/{worker_id}/heartbeat",
            max_attempts=2,
            json=hb_payload,
        )
        data = response.json()
        return HeartbeatResult(
            sharing_enabled=bool(data["sharing_enabled"]),
            cancelling_job_ids=frozenset(str(item) for item in data.get("cancelling_job_ids", [])),
            cancelling_job_worker_ids=frozenset(
                str(item) for item in data.get("cancelling_job_worker_ids", [])
            ),
        )

    def claim_next_job(self, worker_id: str) -> ClaimedJob | None:
        claim_resp = self._request(
            "POST",
            f"/api/v1/workers/{worker_id}/jobs/claim",
            max_attempts=1,
        )
        payload = claim_resp.json()
        return parse_claimed_job(payload) if isinstance(payload, dict) else None

    def post_job_events(
        self,
        job_id: str,
        worker_id: str,
        batch: list[dict[str, str]],
    ) -> httpx.Response:
        return self._request(
            "POST",
            f"/api/v1/jobs/{job_id}/events",
            max_attempts=1,
            raise_for_status=False,
            json={"worker_id": worker_id, "events": batch},
        )

    def get_job_status(self, job_id: str) -> str | None:
        feed = self._request(
            "GET",
            f"/api/v1/jobs/{job_id}/events",
            max_attempts=2,
            raise_for_status=False,
            params={"limit": 1},
        )
        if feed.status_code == 200:
            raw = feed.json().get("job_status")
            return str(raw) if raw is not None else None
        return None

    def presign_output_artifact(
        self,
        job_id: str,
        worker_id: str,
        artifact_name: str,
    ) -> tuple[str, str]:
        resp = self._request(
            "POST",
            f"/api/v1/jobs/{job_id}/artifacts/presign",
            json={
                "worker_id": worker_id,
                "artifact_name": artifact_name,
                "content_type": "application/octet-stream",
            },
        )
        data = resp.json()
        return str(data["storage_key"]), str(data["upload_url"])

    def complete_job(
        self,
        job_id: str,
        *,
        worker_id: str | None = None,
        status: str,
        t_download: float,
        t_setup: float,
        t_train: float,
        t_upload: float,
        cuda_oom_detected: bool = False,
        error_message: str | None = None,
        artifacts: Sequence[UploadedArtifact] | None = None,
    ) -> None:
        payload: dict[str, object] = {
            "status": status,
            "phase_timings": {
                "t_download": round(max(0.0, t_download), 4),
                "t_setup": round(max(0.0, t_setup), 4),
                "t_train": round(max(0.0, t_train), 4),
                "t_upload": round(max(0.0, t_upload), 4),
            },
            "cuda_oom_detected": cuda_oom_detected,
            "error_message": truncate_error(error_message),
            "artifacts": artifacts or [],
        }
        if worker_id is not None:
            payload["worker_id"] = worker_id
        try:
            self._request("POST", f"/api/v1/jobs/{job_id}/complete", max_attempts=4, json=payload)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 409:
                logger.info("Job %s already finalized on control plane (409).", job_id)
                return
            logger.warning("Control plane rejected /complete for job %s: %s", job_id, exc)
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("Failed to report completion for job %s after retries: %s", job_id, exc)
