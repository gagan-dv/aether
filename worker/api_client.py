"""Typed control-plane HTTP client and streaming RustFS transfer helpers for Aether workers."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
import hashlib
import logging
from pathlib import Path
import threading
import time

import httpx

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
) -> httpx.Response:
    """Retry transient transport or 5xx responses with exponential backoff."""
    refreshed = False
    last_exc: Exception | None = None

    for attempt in range(max_attempts):
        try:
            response = op()
            if response.status_code == 401 and on_unauthorized is not None and not refreshed:
                refreshed = True
                on_unauthorized()
                continue
            if response.status_code in RETRYABLE_STATUS_CODES and attempt < max_attempts - 1:
                time.sleep(base_delay * (2**attempt))
                continue
            response.raise_for_status()
            return response
        except (httpx.TransportError, httpx.TimeoutException) as exc:
            last_exc = exc
            if attempt >= max_attempts - 1:
                raise
            time.sleep(base_delay * (2**attempt))

    assert last_exc is not None
    raise last_exc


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
) -> None:
    """Stream an input bundle from presigned S3 GET URL and verify SHA-256 digest."""
    last_exc: Exception | None = None
    for attempt in range(3):
        if stop_check is not None and stop_check():
            raise RuntimeError("Job cancelled before archive download finished.")
        hasher = hashlib.sha256()
        try:
            with httpx.Client(timeout=120.0, follow_redirects=True) as s3_client:
                with s3_client.stream("GET", download_url) as response:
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
        raise ValueError(
            f"Input archive SHA-256 mismatch: expected {expected_sha256}, got {actual_sha256}."
        )


def upload_file_to_presigned_url(
    upload_url: str,
    local_file: Path,
    *,
    s3_client: httpx.Client | None = None,
) -> None:
    """Stream an output artifact to a presigned RustFS PUT URL with Content-Length."""
    file_size = local_file.stat().st_size
    if s3_client is not None:
        http_with_retry(
            lambda: s3_client.put(
                upload_url,
                content=_iter_file_chunks(local_file),
                headers={
                    "Content-Type": "application/octet-stream",
                    "Content-Length": str(file_size),
                },
            ),
            max_attempts=3,
        )
        return

    with httpx.Client(timeout=120.0, follow_redirects=True) as owned_client:
        http_with_retry(
            lambda: owned_client.put(
                upload_url,
                content=_iter_file_chunks(local_file),
                headers={
                    "Content-Type": "application/octet-stream",
                    "Content-Length": str(file_size),
                },
            ),
            max_attempts=3,
        )


class WorkerControlPlaneClient:
    """Typed HTTP client for Aether control-plane worker and job lifecycle routes."""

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

    @property
    def raw(self) -> httpx.Client:
        return self._client

    def sync_auth_header(self) -> None:
        token = self.token_mgr.current()
        if token:
            self._client.headers["Authorization"] = f"Bearer {token}"

    def _on_unauthorized(self) -> Callable[[], None] | None:
        if self.token_mgr.can_refresh():
            return lambda: self.token_mgr.refresh(self._client)
        return None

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
    ) -> WorkerRegistrationResult:
        response = http_with_retry(
            lambda: self._client.post(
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
                    "gpu_devices": [gpu.to_register_payload() for gpu in probe.gpus],
                },
            )
        )
        data = response.json()
        gpu_ids = [str(item["gpu_id"]) for item in data.get("gpus", [])]
        raw_server = data.get("mesh_login_server")
        raw_key = data.get("mesh_auth_key")
        return WorkerRegistrationResult(
            worker_id=str(data["worker_id"]),
            sharing_enabled=bool(data["sharing_enabled"]),
            gpu_ids=gpu_ids,
            mesh_login_server=str(raw_server).strip() if isinstance(raw_server, str) and raw_server.strip() else None,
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
        }
        if probe.driver_version is not None:
            hb_payload["driver_version"] = probe.driver_version
        if probe.pytorch_version is not None:
            hb_payload["pytorch_version"] = probe.pytorch_version
        if probe.cuda_runtime_version is not None:
            hb_payload["cuda_runtime_version"] = probe.cuda_runtime_version
        if advertised_host is not None:
            hb_payload["advertised_host"] = advertised_host

        response = http_with_retry(
            lambda: self._client.post(
                f"/api/v1/workers/{worker_id}/heartbeat",
                json=hb_payload,
            ),
            max_attempts=2,
            on_unauthorized=self._on_unauthorized(),
        )
        data = response.json()
        return HeartbeatResult(
            sharing_enabled=bool(data["sharing_enabled"]),
            cancelling_job_ids=frozenset(str(item) for item in data.get("cancelling_job_ids", [])),
            cancelling_job_worker_ids=frozenset(
                str(item) for item in data.get("cancelling_job_worker_ids", [])
            ),
        )

    def claim_next_job(self, worker_id: str) -> dict[str, object]:
        claim_resp = self._client.post(f"/api/v1/workers/{worker_id}/jobs/claim")
        if claim_resp.status_code == 401 and self.token_mgr.can_refresh():
            self.token_mgr.refresh(self._client)
            claim_resp = self._client.post(f"/api/v1/workers/{worker_id}/jobs/claim")
        claim_resp.raise_for_status()
        payload = claim_resp.json()
        return payload if isinstance(payload, dict) else {}

    def post_job_events(
        self,
        job_id: str,
        worker_id: str,
        batch: list[dict[str, str]],
    ) -> httpx.Response:
        resp = self._client.post(
            f"/api/v1/jobs/{job_id}/events",
            json={"worker_id": worker_id, "events": batch},
        )
        if resp.status_code == 401 and self.token_mgr.can_refresh():
            self.token_mgr.refresh(self._client)
            resp = self._client.post(
                f"/api/v1/jobs/{job_id}/events",
                json={"worker_id": worker_id, "events": batch},
            )
        return resp

    def get_job_status(self, job_id: str) -> str | None:
        feed = self._client.get(f"/api/v1/jobs/{job_id}/events", params={"limit": 1})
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
        resp = http_with_retry(
            lambda: self._client.post(
                f"/api/v1/jobs/{job_id}/artifacts/presign",
                json={
                    "worker_id": worker_id,
                    "artifact_name": artifact_name,
                    "content_type": "application/octet-stream",
                },
            ),
            on_unauthorized=self._on_unauthorized(),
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
        artifacts: list[dict[str, object]] | None = None,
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
            http_with_retry(
                lambda: self._client.post(f"/api/v1/jobs/{job_id}/complete", json=payload),
                max_attempts=4,
                on_unauthorized=self._on_unauthorized(),
            )
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 409:
                logger.info("Job %s already finalized on control plane (409).", job_id)
                return
            logger.warning("Control plane rejected /complete for job %s: %s", job_id, exc)
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("Failed to report completion for job %s after retries: %s", job_id, exc)
