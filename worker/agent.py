"""Local Aether worker daemon registering NVML telemetry, heartbeats, and job execution."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
import hashlib
import logging
from pathlib import Path
import signal
import socket
import tarfile
import tempfile
import threading
import time
from types import FrameType
from typing import Literal
import zipfile
import zlib

from docker.errors import DockerException
import httpx
from pydantic_settings import BaseSettings, SettingsConfigDict

from gpu_probe import GpuProbeError, GpuProbeResult, probe_gpus
from runner import (
    ContainerJobRunner,
    InsufficientVramError,
    JobRunConfig,
    RequirementsValidationError,
    RunnerConfig,
    RunnerError,
    UnsafeArchiveError,
    cleanup_orphan_containers,
    safe_extract_archive,
)
from safety import scan_directory

logger = logging.getLogger("aether.worker")
_CHUNK_SIZE = 64 * 1024
_MAX_EVENT_BUFFER = 5_000
_MAX_ERROR_MESSAGE_LEN = 1_900
_RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})


class WorkerSettings(BaseSettings):
    """Runtime configuration resolved from environment variables or .env."""

    model_config = SettingsConfigDict(
        env_prefix="AETHER_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    api_url: str = "http://127.0.0.1:8000"
    access_token: str | None = None
    email: str | None = None
    password: str | None = None
    worker_name: str | None = None
    hostname: str | None = None
    listen_port: int = 8765
    advertise_host: str = "127.0.0.1"
    ddp_interface: str | None = None
    heartbeat_interval_seconds: float = 5.0


@dataclass(slots=True)
class WorkerConfig:
    """Resolved CLI + environment worker configuration."""

    api_url: str
    access_token: str | None
    email: str | None
    password: str | None
    worker_name: str
    hostname: str
    listen_port: int
    heartbeat_interval_seconds: float
    once: bool
    enable_job_execution: bool = True
    event_flush_interval_seconds: float = 0.6
    shutdown_grace_seconds: float = 45.0
    runner_config: RunnerConfig = field(default_factory=RunnerConfig)
    advertised_host: str = "127.0.0.1"
    ddp_interface: str | None = None


def parse_args(argv: Sequence[str] | None = None) -> WorkerConfig:
    """Merge pydantic-settings defaults with CLI flag overrides."""
    defaults = WorkerSettings()
    default_host = defaults.hostname or socket.gethostname()
    default_worker_name = defaults.worker_name or f"{default_host}-gpu"

    parser = argparse.ArgumentParser(description="Aether local GPU worker heartbeat agent")
    parser.add_argument("--api-url", default=defaults.api_url, help="Aether FastAPI base URL")
    parser.add_argument("--token", default=defaults.access_token, help="Aether Bearer JWT")
    parser.add_argument("--email", default=defaults.email, help="Account email for login")
    parser.add_argument("--password", default=defaults.password, help="Account password for login")
    parser.add_argument("--worker-name", default=default_worker_name, help="Registered worker name")
    parser.add_argument("--hostname", default=default_host, help="Machine hostname")
    parser.add_argument("--listen-port", type=int, default=defaults.listen_port, help="Local agent listen port")
    parser.add_argument(
        "--advertise-host",
        default=defaults.advertise_host,
        help="IP or hostname sent as advertised_host for PyTorch DDP MASTER_ADDR",
    )
    parser.add_argument(
        "--ddp-interface",
        default=defaults.ddp_interface,
        help="Optional network interface (e.g. tailscale0, wlan0, eth0) for DDP sockets",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=defaults.heartbeat_interval_seconds,
        help="Heartbeat interval in seconds",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Register and send one heartbeat, leaving the worker online on exit",
    )
    parser.add_argument(
        "--no-jobs",
        action="store_true",
        help="Report telemetry heartbeats only without polling or executing training jobs",
    )
    args = parser.parse_args(argv)

    advertised_host = (args.advertise_host or "").strip() or "127.0.0.1"
    ddp_interface = (args.ddp_interface or "").strip() or None if args.ddp_interface else None

    return WorkerConfig(
        api_url=args.api_url.rstrip("/"),
        access_token=args.token,
        email=args.email,
        password=args.password,
        worker_name=args.worker_name,
        hostname=args.hostname,
        listen_port=args.listen_port,
        heartbeat_interval_seconds=max(0.25, float(args.interval)),
        once=bool(args.once),
        enable_job_execution=not bool(args.no_jobs),
        advertised_host=advertised_host,
        ddp_interface=ddp_interface,
    )


def _truncate_error(message: str | None) -> str | None:
    if message is None:
        return None
    cleaned = message.strip()
    if not cleaned:
        return None
    if len(cleaned) <= _MAX_ERROR_MESSAGE_LEN:
        return cleaned
    return cleaned[: _MAX_ERROR_MESSAGE_LEN - 3] + "..."


class _TokenManager:
    """Thread-safe holder supporting automatic token refresh when email/password are configured."""

    def __init__(self, config: WorkerConfig) -> None:
        self._config = config
        self._lock = threading.Lock()
        self._token: str | None = None

    def resolve_initial(self, client: httpx.Client) -> str:
        with self._lock:
            if self._config.access_token:
                self._token = self._config.access_token.strip()
                return self._token
        return self.refresh(client)

    def current(self) -> str:
        with self._lock:
            return self._token or ""

    def can_refresh(self) -> bool:
        return bool(self._config.email and self._config.password)

    def refresh(self, client: httpx.Client) -> str:
        if not self._config.email or not self._config.password:
            raise ValueError(
                "Provide either --token / AETHER_ACCESS_TOKEN or both --email and --password."
            )
        response = client.post(
            "/api/v1/auth/login",
            json={"email": self._config.email, "password": self._config.password},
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


def _http_with_retry(
    op: Callable[[], httpx.Response],
    *,
    max_attempts: int = 4,
    base_delay: float = 0.4,
    on_unauthorized: Callable[[], None] | None = None,
) -> httpx.Response:
    """Retry transient network/5xx errors with exponential backoff (and optional 401 refresh)."""
    refreshed = False
    last_exc: Exception | None = None

    for attempt in range(max_attempts):
        try:
            response = op()
            if response.status_code == 401 and on_unauthorized is not None and not refreshed:
                refreshed = True
                on_unauthorized()
                continue
            if response.status_code in _RETRYABLE_STATUS_CODES and attempt < max_attempts - 1:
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


@dataclass(frozen=True, slots=True)
class _HeartbeatResult:
    """Authoritative worker state and distributed cancellation signals from heartbeat."""

    sharing_enabled: bool
    cancelling_job_ids: frozenset[str] = frozenset()
    cancelling_job_worker_ids: frozenset[str] = frozenset()


def _register_worker(
    client: httpx.Client,
    config: WorkerConfig,
    probe: GpuProbeResult,
) -> tuple[str, bool, list[str]]:
    response = _http_with_retry(
        lambda: client.post(
            "/api/v1/workers/register",
            json={
                "worker_name": config.worker_name,
                "hostname": config.hostname,
                "cuda_version": probe.cuda_version,
                "listen_port": config.listen_port,
                "advertised_host": config.advertised_host,
                "ddp_interface": config.ddp_interface,
                "gpu_devices": [gpu.to_register_payload() for gpu in probe.gpus],
            },
        )
    )
    data = response.json()
    gpu_ids = [str(item["gpu_id"]) for item in data.get("gpus", [])]
    return str(data["worker_id"]), bool(data["sharing_enabled"]), gpu_ids


def _send_heartbeat(
    client: httpx.Client,
    worker_id: str,
    probe: GpuProbeResult,
    gpu_ids: list[str],
    *,
    worker_status: str = "online",
    force_gpu_busy: bool = False,
    advertised_host: str | None = None,
    ddp_interface: str | None = None,
    token_mgr: _TokenManager | None = None,
) -> _HeartbeatResult:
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
    if advertised_host is not None:
        hb_payload["advertised_host"] = advertised_host

    def _on_unauth() -> None:
        if token_mgr is not None and token_mgr.can_refresh():
            token_mgr.refresh(client)

    response = _http_with_retry(
        lambda: client.post(
            f"/api/v1/workers/{worker_id}/heartbeat",
            json=hb_payload,
        ),
        max_attempts=2,
        on_unauthorized=_on_unauth if token_mgr and token_mgr.can_refresh() else None,
    )
    data = response.json()
    return _HeartbeatResult(
        sharing_enabled=bool(data["sharing_enabled"]),
        cancelling_job_ids=frozenset(str(item) for item in data.get("cancelling_job_ids", [])),
        cancelling_job_worker_ids=frozenset(
            str(item) for item in data.get("cancelling_job_worker_ids", [])
        ),
    )


class _ActiveJobController:
    """Job-scoped cancellation and lifecycle coordination across heartbeat and executor threads."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.busy_event = threading.Event()
        self.remote_stop_event = threading.Event()
        self._active_job_id: str | None = None
        self._active_job_worker_id: str | None = None
        self._runner: ContainerJobRunner | None = None
        self._thread: threading.Thread | None = None

    def begin_job(self, job_id: str, *, job_worker_id: str | None = None) -> None:
        with self._lock:
            self._active_job_id = job_id
            self._active_job_worker_id = job_worker_id
            self._runner = None
            self.remote_stop_event.clear()
            self.busy_event.set()

    def active_identifiers(self) -> tuple[str | None, str | None]:
        with self._lock:
            return self._active_job_id, self._active_job_worker_id

    def set_runner(self, runner: ContainerJobRunner | None, *, job_id: str | None = None) -> None:
        with self._lock:
            if job_id is not None and self._active_job_id != job_id:
                return
            self._runner = runner

    def finish_job(self, job_id: str) -> None:
        with self._lock:
            if self._active_job_id == job_id:
                self._active_job_id = None
                self._active_job_worker_id = None
                self._runner = None
                self.remote_stop_event.clear()
                self.busy_event.clear()

    def request_remote_stop(self, *, expected_job_id: str | None = None) -> None:
        with self._lock:
            if expected_job_id is not None and self._active_job_id != expected_job_id:
                return
            self.remote_stop_event.set()
            runner = self._runner
        if runner is not None:
            try:
                runner.cancel()
            except (RunnerError, DockerException, OSError) as exc:
                logger.warning("Container cancel raised error for job %s: %s", expected_job_id or "active", exc)

    def request_remote_stop_async(self, *, expected_job_id: str | None = None) -> None:
        with self._lock:
            if expected_job_id is not None and self._active_job_id != expected_job_id:
                return
            self.remote_stop_event.set()
            target_job = self._active_job_id
        if target_job is not None:
            threading.Thread(
                target=self.request_remote_stop,
                kwargs={"expected_job_id": target_job},
                daemon=True,
            ).start()

    def set_thread(self, thread: threading.Thread | None) -> None:
        with self._lock:
            self._thread = thread

    def wait_current_job(self, timeout: float = 45.0) -> None:
        with self._lock:
            thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)


def _iter_file_chunks(path: Path, chunk_size: int = _CHUNK_SIZE) -> Iterator[bytes]:
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(chunk_size)
            if not chunk:
                break
            yield chunk


def _download_and_verify_archive(
    download_url: str,
    expected_sha256: str,
    archive_path: Path,
    *,
    stop_check: Callable[[], bool] | None = None,
) -> None:
    last_exc: Exception | None = None
    for attempt in range(3):
        if stop_check is not None and stop_check():
            raise RuntimeError("Job cancelled before archive download finished.")
        hasher = hashlib.sha256()
        try:
            with httpx.Client(timeout=120.0, follow_redirects=True) as s3_client:
                with s3_client.stream("GET", download_url) as response:
                    if response.status_code in _RETRYABLE_STATUS_CODES and attempt < 2:
                        time.sleep(0.5 * (2**attempt))
                        continue
                    response.raise_for_status()
                    with archive_path.open("wb") as handle:
                        for chunk in response.iter_bytes(chunk_size=_CHUNK_SIZE):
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


def _safe_complete_job(
    api_client: httpx.Client,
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
    token_mgr: _TokenManager | None = None,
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
        "error_message": _truncate_error(error_message),
        "artifacts": artifacts or [],
    }
    if worker_id is not None:
        payload["worker_id"] = worker_id
    try:
        _http_with_retry(
            lambda: api_client.post(f"/api/v1/jobs/{job_id}/complete", json=payload),
            max_attempts=4,
            on_unauthorized=(
                (lambda: token_mgr.refresh(api_client))
                if token_mgr is not None and token_mgr.can_refresh()
                else None
            ),
        )
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 409:
            logger.info("Job %s already finalized on control plane (409).", job_id)
            return
        logger.warning("Control plane rejected /complete for job %s: %s", job_id, exc)
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("Failed to report completion for job %s after retries: %s", job_id, exc)


def _execute_claimed_job(
    config: WorkerConfig,
    token_mgr: _TokenManager,
    worker_id: str,
    claim_data: dict[str, object],
    controller: _ActiveJobController,
    shutdown_event: threading.Event,
) -> None:
    job = claim_data["job"]
    assert isinstance(job, dict)
    job_id = str(job["job_id"])
    entry_file = str(job["entry_file"])
    raw_req_file = job.get("requirements_file")
    requirements_file = (
        raw_req_file.strip() if isinstance(raw_req_file, str) and raw_req_file.strip() else None
    )
    archive_filename = Path(str(claim_data.get("archive_filename") or "input.zip")).name or "input.zip"
    input_download_url = str(claim_data["input_download_url"])
    input_sha256 = str(claim_data["input_sha256"])

    raw_training_mode = str(claim_data.get("training_mode") or job.get("training_mode") or "single")
    training_mode: Literal["single", "distributed"] = (
        "distributed" if raw_training_mode == "distributed" else "single"
    )
    assignment = job.get("worker_assignment") if isinstance(job.get("worker_assignment"), dict) else {}
    raw_rank = claim_data.get("worker_rank")
    if raw_rank is None:
        raw_rank = job.get("worker_rank")
    if raw_rank is None:
        raw_rank = assignment.get("worker_rank", 0)
    worker_rank = int(raw_rank)

    raw_world_size = claim_data.get("world_size")
    if raw_world_size is None:
        raw_world_size = job.get("world_size", 1)
    world_size = int(raw_world_size)

    raw_master_addr = claim_data.get("master_addr") or job.get("master_addr")
    master_addr = str(raw_master_addr).strip() if raw_master_addr else None
    raw_master_port = claim_data.get("master_port") or job.get("master_port")
    master_port = int(raw_master_port) if isinstance(raw_master_port, (int, float)) else None
    raw_ddp_backend = str(claim_data.get("ddp_backend") or job.get("ddp_backend") or "auto")
    ddp_backend: Literal["auto", "nccl", "gloo"] = (
        raw_ddp_backend if raw_ddp_backend in {"auto", "nccl", "gloo"} else "auto"  # type: ignore[assignment]
    )

    job_config = job.get("configuration")
    min_vram_mb = (
        int(job_config.get("min_vram_mb", 0))
        if isinstance(job_config, dict) and isinstance(job_config.get("min_vram_mb"), (int, float))
        else 0
    )
    timeout_seconds = (
        float(job_config["timeout_seconds"])
        if isinstance(job_config, dict)
        and isinstance(job_config.get("timeout_seconds"), (int, float))
        else None
    )

    stage_root = Path(tempfile.mkdtemp(prefix=f"aether-exec-{job_id[:8]}-"))
    archive_path = stage_root / archive_filename
    extract_dir = stage_root / "input"
    output_dir = stage_root / "output"
    extract_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)

    event_buffer: list[dict[str, str]] = []
    dropped_log_count = 0
    buf_lock = threading.Lock()
    flush_stop = threading.Event()
    terminal_on_server = threading.Event()

    def enqueue_event(event_type: str, message: str) -> None:
        nonlocal dropped_log_count
        text = message[:7900] if message else " "
        with buf_lock:
            if len(event_buffer) >= _MAX_EVENT_BUFFER:
                if event_type == "log":
                    dropped_log_count += 1
                    return
                event_buffer.pop(0)
            if dropped_log_count > 0 and event_type != "log":
                event_buffer.append(
                    {"event_type": "log", "message": f"[... {dropped_log_count} noisy log lines omitted ...]"}
                )
                dropped_log_count = 0
            event_buffer.append({"event_type": event_type, "message": text})

    def flush_once(api_client: httpx.Client) -> None:
        if terminal_on_server.is_set():
            with buf_lock:
                event_buffer.clear()
            return
        with buf_lock:
            batch = list(event_buffer[:200])

        if batch:
            try:
                resp = api_client.post(
                    f"/api/v1/jobs/{job_id}/events",
                    json={"worker_id": worker_id, "events": batch},
                )
                if resp.status_code == 401 and token_mgr.can_refresh():
                    token_mgr.refresh(api_client)
                    resp = api_client.post(
                        f"/api/v1/jobs/{job_id}/events",
                        json={"worker_id": worker_id, "events": batch},
                    )
                if resp.status_code == 409:
                    terminal_on_server.set()
                    with buf_lock:
                        event_buffer.clear()
                    return
                resp.raise_for_status()
            except httpx.HTTPError:
                raise
            with buf_lock:
                del event_buffer[: len(batch)]
            if resp.json().get("should_stop"):
                controller.request_remote_stop(expected_job_id=job_id)
        else:
            feed = api_client.get(f"/api/v1/jobs/{job_id}/events", params={"limit": 1})
            if feed.status_code == 200 and feed.json().get("job_status") in {"stopped", "failed"}:
                controller.request_remote_stop(expected_job_id=job_id)

    def drain_events_best_effort(api_client: httpx.Client, max_batches: int = 10) -> None:
        for _ in range(max_batches):
            with buf_lock:
                if not event_buffer:
                    return
            try:
                flush_once(api_client)
            except (httpx.HTTPError, ValueError) as exc:
                logger.warning("Final event drain failed for job %s: %s", job_id, exc)
                return

    def flush_loop() -> None:
        with httpx.Client(
            base_url=config.api_url,
            headers={"Authorization": f"Bearer {token_mgr.current()}"},
            timeout=15.0,
        ) as flush_client:
            while not flush_stop.wait(timeout=max(0.2, config.event_flush_interval_seconds)):
                if shutdown_event.is_set():
                    controller.request_remote_stop(expected_job_id=job_id)
                try:
                    flush_client.headers["Authorization"] = f"Bearer {token_mgr.current()}"
                    flush_once(flush_client)
                except (httpx.HTTPError, ValueError, RunnerError, DockerException, OSError) as exc:
                    logger.warning("Event stream flush error for job %s: %s", job_id, exc)

    t_download = 0.0
    t_setup = 0.0
    t_train = 0.0
    t_upload = 0.0
    final_status = "failed"
    final_error: str | None = "Unexpected worker failure."
    cuda_oom_detected = False
    uploaded_artifacts: list[dict[str, object]] = []
    completed_reported = False

    def _finalize_and_complete(
        api_client: httpx.Client,
        flusher: threading.Thread,
        *,
        status: str,
        error_message: str | None,
        oom: bool = False,
        artifacts: list[dict[str, object]] | None = None,
        join_timeout: float = 3.0,
    ) -> None:
        nonlocal completed_reported
        if completed_reported:
            return
        completed_reported = True
        flush_stop.set()
        if flusher.is_alive():
            flusher.join(timeout=join_timeout)
        drain_events_best_effort(api_client)
        _safe_complete_job(
            api_client,
            job_id,
            worker_id=worker_id,
            status=status,
            t_download=t_download,
            t_setup=t_setup,
            t_train=t_train,
            t_upload=t_upload,
            cuda_oom_detected=oom,
            error_message=error_message,
            artifacts=artifacts,
            token_mgr=token_mgr,
        )

    with (
        httpx.Client(
            base_url=config.api_url,
            headers={"Authorization": f"Bearer {token_mgr.current()}"},
            timeout=30.0,
        ) as api_client,
        httpx.Client(timeout=120.0, follow_redirects=True) as s3_client,
    ):
        flusher = threading.Thread(target=flush_loop, daemon=True)
        flusher.start()

        try:
            # 1. Download & verify input archive SHA-256
            dl_start = time.monotonic()
            try:
                _download_and_verify_archive(
                    input_download_url,
                    input_sha256,
                    archive_path,
                    stop_check=lambda: controller.remote_stop_event.is_set() or shutdown_event.is_set(),
                )
            except Exception as exc:
                t_download = time.monotonic() - dl_start
                is_cancel = controller.remote_stop_event.is_set() or shutdown_event.is_set()
                enqueue_event(
                    "job_stopped" if is_cancel else "download_failed",
                    f"Input archive download interrupted: {exc}",
                )
                _finalize_and_complete(
                    api_client,
                    flusher,
                    status="stopped" if is_cancel else "failed",
                    error_message=str(exc),
                )
                return
            t_download = time.monotonic() - dl_start

            # 2. Safe extraction + AST safety pre-flight filter
            try:
                safe_extract_archive(archive_path, extract_dir)
                scan_result = scan_directory(extract_dir)
            except (
                UnsafeArchiveError,
                zipfile.BadZipFile,
                tarfile.TarError,
                EOFError,
                zlib.error,
                OSError,
                RecursionError,
            ) as exc:
                enqueue_event("preflight_failed", f"Invalid or unsafe archive rejected: {exc}")
                _finalize_and_complete(
                    api_client,
                    flusher,
                    status="failed",
                    error_message=str(exc),
                )
                return

            if not scan_result.passed:
                for violation in scan_result.violations[:25]:
                    enqueue_event(
                        "preflight_failed",
                        f"{violation.file_path}:{violation.line} [{violation.rule}] {violation.message}",
                    )
                _finalize_and_complete(
                    api_client,
                    flusher,
                    status="failed",
                    error_message=f"Pre-flight AST check flagged {len(scan_result.violations)} violation(s).",
                )
                return

            if controller.remote_stop_event.is_set() or shutdown_event.is_set():
                _finalize_and_complete(
                    api_client,
                    flusher,
                    status="stopped",
                    error_message="Job stopped before container execution.",
                )
                return

            # 3. Execute hardened GPU container
            try:
                runner = ContainerJobRunner(config=config.runner_config)
                controller.set_runner(runner, job_id=job_id)
                run_result = runner.run(
                    JobRunConfig(
                        job_id=job_id,
                        entry_file=entry_file,
                        source_dir=extract_dir,
                        output_dir=output_dir,
                        min_vram_mb=min_vram_mb,
                        timeout_seconds=timeout_seconds,
                        run_safety_scan=False,
                        worker_id=worker_id,
                        requirements_file=requirements_file,
                        training_mode=training_mode,
                        worker_rank=worker_rank,
                        world_size=world_size,
                        master_addr=master_addr,
                        master_port=master_port,
                        ddp_backend=ddp_backend,
                        ddp_interface=config.ddp_interface,
                    ),
                    on_log=lambda line: enqueue_event("log", line),
                    on_setup_log=lambda line: enqueue_event("setup", line),
                )
            except RequirementsValidationError as exc:
                controller.set_runner(None, job_id=job_id)
                enqueue_event("preflight_failed", str(exc))
                _finalize_and_complete(
                    api_client,
                    flusher,
                    status="stopped" if controller.remote_stop_event.is_set() else "failed",
                    error_message=str(exc),
                )
                return
            except (RunnerError, InsufficientVramError, GpuProbeError, DockerException, OSError) as exc:
                controller.set_runner(None, job_id=job_id)
                enqueue_event("runner_error", str(exc))
                _finalize_and_complete(
                    api_client,
                    flusher,
                    status="stopped" if controller.remote_stop_event.is_set() else "failed",
                    error_message=str(exc),
                )
                return
            finally:
                controller.set_runner(None, job_id=job_id)

            t_setup = run_result.timings.t_setup
            t_train = run_result.timings.t_train
            cuda_oom_detected = run_result.cuda_oom_detected

            # 4. Upload output artifacts (Rank 0 only in distributed mode) if completed and not stopped
            is_rank0_uploader = (training_mode != "distributed") or (worker_rank == 0)
            if controller.remote_stop_event.is_set() or run_result.status == "cancelled":
                final_status = "stopped"
                final_error = "Job cancelled by kill-switch."
            elif run_result.status == "completed":
                if not is_rank0_uploader:
                    t_upload = 0.0
                    uploaded_artifacts = []
                    final_status = "completed"
                    final_error = None
                else:
                    upload_start = time.monotonic()
                    try:
                        for artifact in run_result.artifacts:
                            if controller.remote_stop_event.is_set() or shutdown_event.is_set():
                                break
                            presign_resp = _http_with_retry(
                                lambda a_name=artifact.relative_path: api_client.post(
                                    f"/api/v1/jobs/{job_id}/artifacts/presign",
                                    json={
                                        "worker_id": worker_id,
                                        "artifact_name": a_name,
                                        "content_type": "application/octet-stream",
                                    },
                                ),
                                on_unauthorized=(
                                    (lambda: token_mgr.refresh(api_client))
                                    if token_mgr.can_refresh()
                                    else None
                                ),
                            )
                            presign_data = presign_resp.json()
                            storage_key = str(presign_data["storage_key"])
                            upload_url = str(presign_data["upload_url"])

                            local_file = output_dir / artifact.relative_path
                            file_size = local_file.stat().st_size
                            _http_with_retry(
                                lambda url=upload_url, path=local_file, sz=file_size: s3_client.put(
                                    url,
                                    content=_iter_file_chunks(path),
                                    headers={
                                        "Content-Type": "application/octet-stream",
                                        "Content-Length": str(sz),
                                    },
                                ),
                                max_attempts=3,
                            )

                            uploaded_artifacts.append(
                                {
                                    "artifact_name": artifact.relative_path,
                                    "artifact_type": "output_artifact",
                                    "storage_key": storage_key,
                                    "file_hash": artifact.sha256,
                                    "size_bytes": artifact.size_bytes,
                                }
                            )
                    except Exception as exc:
                        t_upload = time.monotonic() - upload_start
                        enqueue_event("upload_failed", f"Output artifact upload failed: {exc}")
                        final_status = "failed"
                        final_error = str(exc)
                    else:
                        t_upload = time.monotonic() - upload_start
                        if controller.remote_stop_event.is_set() or shutdown_event.is_set():
                            final_status = "stopped"
                            final_error = "Job cancelled during output upload."
                        else:
                            final_status = "completed"
                            final_error = None
            else:
                final_status = "failed"
                final_error = run_result.error_message

            _finalize_and_complete(
                api_client,
                flusher,
                status=final_status,
                error_message=final_error,
                oom=cuda_oom_detected,
                artifacts=uploaded_artifacts if final_status == "completed" else [],
                join_timeout=5.0,
            )
            logger.info("Finished job %s with status=%s", job_id, final_status)
        except Exception as exc:
            logger.exception("Unexpected error executing job %s: %s", job_id, exc)
            enqueue_event("runner_error", f"Worker unexpected error: {exc}")
            _finalize_and_complete(
                api_client,
                flusher,
                status="stopped" if controller.remote_stop_event.is_set() else "failed",
                error_message=str(exc),
            )
        finally:
            flush_stop.set()
            if flusher.is_alive():
                flusher.join(timeout=2.0)
            controller.finish_job(job_id)
            ContainerJobRunner.remove_tree_safe(stage_root, config.runner_config)


def run_agent(
    config: WorkerConfig,
    *,
    external_stop_event: threading.Event | None = None,
) -> int:
    """Authenticate, register worker + NVML GPUs, stream heartbeats, and run claimed jobs."""
    stop_event = external_stop_event or threading.Event()

    def _handle_signal(signum: int, _frame: FrameType | None) -> None:
        logger.info("Received signal %s; shutting down worker gracefully.", signum)
        stop_event.set()

    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGINT, _handle_signal)
        signal.signal(signal.SIGTERM, _handle_signal)

    try:
        initial_probe = probe_gpus()
    except GpuProbeError as exc:
        logger.error("%s", exc)
        return 1

    worker_id: str | None = None
    gpu_ids: list[str] = []
    last_probe = initial_probe
    controller = _ActiveJobController()
    token_mgr = _TokenManager(config)

    with httpx.Client(base_url=config.api_url, timeout=10.0) as client:
        try:
            token = token_mgr.resolve_initial(client)
        except (ValueError, RuntimeError, httpx.HTTPError) as exc:
            logger.error("Authentication failed: %s", exc)
            return 2

        client.headers["Authorization"] = f"Bearer {token}"

        try:
            worker_id, sharing_enabled, gpu_ids = _register_worker(client, config, initial_probe)
        except httpx.HTTPError as exc:
            logger.error("Worker registration failed: %s", exc)
            return 1

        removed_orphans = cleanup_orphan_containers(worker_id=worker_id)
        if removed_orphans:
            logger.info("Cleaned %d orphaned trainer container(s) for worker %s.", removed_orphans, worker_id)

        logger.info(
            "Registered worker=%s (%s) advertised_host=%s ddp_interface=%s with %d GPU(s); sharing_enabled=%s",
            config.worker_name,
            worker_id,
            config.advertised_host,
            config.ddp_interface,
            len(initial_probe.gpus),
            sharing_enabled,
        )

        if config.once:
            try:
                hb_once = _send_heartbeat(
                    client,
                    worker_id,
                    initial_probe,
                    gpu_ids,
                    advertised_host=config.advertised_host,
                    ddp_interface=config.ddp_interface,
                    token_mgr=token_mgr,
                )
                logger.info("Sent single heartbeat; sharing_enabled=%s", hb_once.sharing_enabled)
                return 0
            except httpx.HTTPError as exc:
                logger.error("Single heartbeat failed: %s", exc)
                return 1

        while not stop_event.wait(timeout=config.heartbeat_interval_seconds):
            try:
                last_probe = probe_gpus()
            except GpuProbeError as exc:
                logger.warning("NVML probe skipped during heartbeat; reusing last snapshot: %s", exc)

            try:
                hb_result = _send_heartbeat(
                    client,
                    worker_id,
                    last_probe,
                    gpu_ids,
                    force_gpu_busy=controller.busy_event.is_set(),
                    advertised_host=config.advertised_host,
                    ddp_interface=config.ddp_interface,
                    token_mgr=token_mgr,
                )
                if hb_result.sharing_enabled != sharing_enabled:
                    sharing_enabled = hb_result.sharing_enabled
                    logger.info("Sharing state synced from control plane: sharing_enabled=%s", sharing_enabled)
            except httpx.HTTPError as exc:
                logger.warning("Heartbeat failed: %s", exc)
                continue

            active_job_id, active_job_worker_id = controller.active_identifiers()
            is_cancelling = (
                (active_job_id is not None and active_job_id in hb_result.cancelling_job_ids)
                or (
                    active_job_worker_id is not None
                    and active_job_worker_id in hb_result.cancelling_job_worker_ids
                )
            )
            if not sharing_enabled:
                if controller.busy_event.is_set():
                    logger.info("Sharing disabled while executing job; firing local kill-switch.")
                    controller.request_remote_stop_async()
                continue
            if is_cancelling and controller.busy_event.is_set():
                logger.info(
                    "Control plane marked active job %s as cancelling; firing local kill-switch.",
                    active_job_id,
                )
                controller.request_remote_stop_async(expected_job_id=active_job_id)
                continue

            if config.enable_job_execution and not controller.busy_event.is_set():
                try:
                    claim_resp = client.post(f"/api/v1/workers/{worker_id}/jobs/claim")
                    if claim_resp.status_code == 401 and token_mgr.can_refresh():
                        token_mgr.refresh(client)
                        claim_resp = client.post(f"/api/v1/workers/{worker_id}/jobs/claim")
                    claim_resp.raise_for_status()
                    claim_data = claim_resp.json()
                except (httpx.HTTPError, ValueError) as exc:
                    logger.warning("Job claim poll failed: %s", exc)
                    continue

                claimed_job = claim_data.get("job")
                if isinstance(claimed_job, dict) and claimed_job.get("job_id"):
                    job_id = str(claimed_job["job_id"])
                    assignment = (
                        claimed_job.get("worker_assignment")
                        if isinstance(claimed_job.get("worker_assignment"), dict)
                        else {}
                    )
                    raw_jwid = assignment.get("job_worker_id")
                    controller.begin_job(
                        job_id,
                        job_worker_id=str(raw_jwid) if raw_jwid else None,
                    )
                    try:
                        _send_heartbeat(
                            client,
                            worker_id,
                            last_probe,
                            gpu_ids,
                            force_gpu_busy=True,
                            advertised_host=config.advertised_host,
                            ddp_interface=config.ddp_interface,
                            token_mgr=token_mgr,
                        )
                    except httpx.HTTPError:
                        pass

                    job_thread = threading.Thread(
                        target=_execute_claimed_job,
                        args=(config, token_mgr, worker_id, claim_data, controller, stop_event),
                        daemon=True,
                    )
                    controller.set_thread(job_thread)
                    job_thread.start()

        if controller.busy_event.is_set():
            controller.request_remote_stop_async()
            controller.wait_current_job(timeout=config.shutdown_grace_seconds)

        try:
            _send_heartbeat(
                client,
                worker_id,
                last_probe,
                gpu_ids,
                worker_status="offline",
                advertised_host=config.advertised_host,
                ddp_interface=config.ddp_interface,
                token_mgr=token_mgr,
            )
            logger.info("Marked worker %s offline cleanly.", worker_id)
        except httpx.HTTPError as exc:
            logger.warning("Could not mark worker %s offline on exit: %s", worker_id, exc)

    return 0


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    config = parse_args(argv)
    return run_agent(config)


if __name__ == "__main__":
    raise SystemExit(main())
