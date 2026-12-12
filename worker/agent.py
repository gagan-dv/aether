"""Local Aether worker daemon registering NVML telemetry, heartbeats, and job execution."""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import hashlib
import logging
from pathlib import Path
import shutil
import signal
import socket
import tempfile
import threading
import time
from types import FrameType
from typing import Sequence

import httpx
from pydantic_settings import BaseSettings, SettingsConfigDict

from gpu_probe import GpuProbeError, GpuProbeResult, probe_gpus
from runner import (
    ContainerJobRunner,
    InsufficientVramError,
    JobRunConfig,
    RunnerConfig,
    RunnerError,
    UnsafeArchiveError,
    safe_extract_archive,
)
from safety import scan_directory

logger = logging.getLogger("aether.worker")
_CHUNK_SIZE = 64 * 1024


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
    runner_config: RunnerConfig = field(default_factory=RunnerConfig)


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
    )


def _resolve_access_token(client: httpx.Client, config: WorkerConfig) -> str:
    if config.access_token:
        return config.access_token.strip()
    if not config.email or not config.password:
        raise ValueError(
            "Provide either --token / AETHER_ACCESS_TOKEN or both --email and --password."
        )

    response = client.post(
        "/api/v1/auth/login",
        json={"email": config.email, "password": config.password},
    )
    response.raise_for_status()
    payload = response.json()
    token = payload.get("access_token")
    if not isinstance(token, str) or not token:
        raise RuntimeError("Login response did not include an access_token.")
    return token


def _register_worker(
    client: httpx.Client,
    config: WorkerConfig,
    probe: GpuProbeResult,
) -> tuple[str, bool, list[str]]:
    response = client.post(
        "/api/v1/workers/register",
        json={
            "worker_name": config.worker_name,
            "hostname": config.hostname,
            "cuda_version": probe.cuda_version,
            "listen_port": config.listen_port,
            "gpu_devices": [gpu.to_register_payload() for gpu in probe.gpus],
        },
    )
    response.raise_for_status()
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
) -> bool:
    device_payloads: list[dict[str, object]] = []
    for idx, gpu in enumerate(probe.gpus):
        gpu_id = gpu_ids[idx] if idx < len(gpu_ids) else None
        payload = gpu.to_heartbeat_payload(gpu_id=gpu_id)
        if worker_status == "offline":
            payload["status"] = "offline"
        elif force_gpu_busy:
            payload["status"] = "busy"
        device_payloads.append(payload)

    response = client.post(
        f"/api/v1/workers/{worker_id}/heartbeat",
        json={"gpu_devices": device_payloads, "status": worker_status},
    )
    response.raise_for_status()
    data = response.json()
    return bool(data["sharing_enabled"])


class _ActiveJobController:
    """Coordinates active ContainerJobRunner cancellation and execution completion."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.busy_event = threading.Event()
        self.remote_stop_event = threading.Event()
        self._runner: ContainerJobRunner | None = None
        self._thread: threading.Thread | None = None

    def set_runner(self, runner: ContainerJobRunner | None) -> None:
        with self._lock:
            self._runner = runner

    def request_remote_stop(self) -> None:
        self.remote_stop_event.set()
        with self._lock:
            runner = self._runner
        if runner is not None:
            runner.cancel()

    def set_thread(self, thread: threading.Thread | None) -> None:
        with self._lock:
            self._thread = thread

    def wait_current_job(self, timeout: float = 15.0) -> None:
        with self._lock:
            thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)


def _download_and_verify_archive(
    download_url: str,
    expected_sha256: str,
    archive_path: Path,
) -> None:
    hasher = hashlib.sha256()
    with httpx.Client(timeout=120.0, follow_redirects=True) as s3_client:
        with s3_client.stream("GET", download_url) as response:
            response.raise_for_status()
            with archive_path.open("wb") as handle:
                for chunk in response.iter_bytes(chunk_size=_CHUNK_SIZE):
                    if not chunk:
                        continue
                    hasher.update(chunk)
                    handle.write(chunk)

    actual_sha256 = hasher.hexdigest()
    if actual_sha256 != expected_sha256.strip().lower():
        raise ValueError(
            f"Input archive SHA-256 mismatch: expected {expected_sha256}, got {actual_sha256}."
        )


def _complete_job_call(
    api_client: httpx.Client,
    job_id: str,
    *,
    status: str,
    t_download: float,
    t_setup: float,
    t_train: float,
    t_upload: float,
    cuda_oom_detected: bool = False,
    error_message: str | None = None,
    artifacts: list[dict[str, object]] | None = None,
) -> None:
    response = api_client.post(
        f"/api/v1/jobs/{job_id}/complete",
        json={
            "status": status,
            "phase_timings": {
                "t_download": round(max(0.0, t_download), 4),
                "t_setup": round(max(0.0, t_setup), 4),
                "t_train": round(max(0.0, t_train), 4),
                "t_upload": round(max(0.0, t_upload), 4),
            },
            "cuda_oom_detected": cuda_oom_detected,
            "error_message": error_message,
            "artifacts": artifacts or [],
        },
    )
    response.raise_for_status()


def _execute_claimed_job(
    config: WorkerConfig,
    token: str,
    claim_data: dict[str, object],
    controller: _ActiveJobController,
    shutdown_event: threading.Event,
) -> None:
    job = claim_data["job"]
    assert isinstance(job, dict)
    job_id = str(job["job_id"])
    entry_file = str(job["entry_file"])
    archive_filename = str(claim_data.get("archive_filename") or "input.zip")
    input_download_url = str(claim_data["input_download_url"])
    input_sha256 = str(claim_data["input_sha256"])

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
    buf_lock = threading.Lock()
    flush_stop = threading.Event()

    def enqueue_event(event_type: str, message: str) -> None:
        text = message[:7900] if message else " "
        with buf_lock:
            event_buffer.append({"event_type": event_type, "message": text})

    def flush_once(api_client: httpx.Client) -> None:
        with buf_lock:
            if not event_buffer:
                batch: list[dict[str, str]] = []
            else:
                batch = event_buffer[:200]
                del event_buffer[:200]

        if batch:
            resp = api_client.post(
                f"/api/v1/jobs/{job_id}/events",
                json={"events": batch},
            )
            resp.raise_for_status()
            if resp.json().get("should_stop"):
                controller.request_remote_stop()
        else:
            # Poll stop status even if training script produces no stdout lines.
            feed = api_client.get(f"/api/v1/jobs/{job_id}/events", params={"limit": 1})
            if feed.status_code == 200 and feed.json().get("job_status") == "stopped":
                controller.request_remote_stop()

    def flush_loop() -> None:
        with httpx.Client(
            base_url=config.api_url,
            headers={"Authorization": f"Bearer {token}"},
            timeout=15.0,
        ) as flush_client:
            while not flush_stop.wait(timeout=max(0.2, config.event_flush_interval_seconds)):
                if shutdown_event.is_set():
                    controller.request_remote_stop()
                try:
                    flush_once(flush_client)
                except httpx.HTTPError as exc:
                    logger.warning("Event stream flush failed for job %s: %s", job_id, exc)

    t_download = 0.0
    t_setup = 0.0
    t_train = 0.0
    t_upload = 0.0

    with (
        httpx.Client(
            base_url=config.api_url,
            headers={"Authorization": f"Bearer {token}"},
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
                _download_and_verify_archive(input_download_url, input_sha256, archive_path)
            except Exception as exc:
                t_download = time.monotonic() - dl_start
                enqueue_event("download_failed", f"Input archive download failed: {exc}")
                flush_stop.set()
                flusher.join(timeout=3.0)
                flush_once(api_client)
                _complete_job_call(
                    api_client,
                    job_id,
                    status="failed",
                    t_download=t_download,
                    t_setup=0.0,
                    t_train=0.0,
                    t_upload=0.0,
                    error_message=str(exc),
                )
                return
            t_download = time.monotonic() - dl_start

            # 2. Safe extraction + AST safety pre-flight filter
            try:
                safe_extract_archive(archive_path, extract_dir)
                scan_result = scan_directory(extract_dir)
            except UnsafeArchiveError as exc:
                enqueue_event("preflight_failed", f"Unsafe archive rejected: {exc}")
                flush_stop.set()
                flusher.join(timeout=3.0)
                flush_once(api_client)
                _complete_job_call(
                    api_client,
                    job_id,
                    status="failed",
                    t_download=t_download,
                    t_setup=0.0,
                    t_train=0.0,
                    t_upload=0.0,
                    error_message=str(exc),
                )
                return

            if not scan_result.passed:
                for violation in scan_result.violations[:25]:
                    enqueue_event(
                        "preflight_failed",
                        f"{violation.file_path}:{violation.line} [{violation.rule}] {violation.message}",
                    )
                flush_stop.set()
                flusher.join(timeout=3.0)
                flush_once(api_client)
                _complete_job_call(
                    api_client,
                    job_id,
                    status="failed",
                    t_download=t_download,
                    t_setup=0.0,
                    t_train=0.0,
                    t_upload=0.0,
                    error_message=f"Pre-flight AST check flagged {len(scan_result.violations)} violation(s).",
                )
                return

            if controller.remote_stop_event.is_set() or shutdown_event.is_set():
                flush_stop.set()
                flusher.join(timeout=3.0)
                flush_once(api_client)
                _complete_job_call(
                    api_client,
                    job_id,
                    status="stopped",
                    t_download=t_download,
                    t_setup=0.0,
                    t_train=0.0,
                    t_upload=0.0,
                    error_message="Job stopped before container execution.",
                )
                return

            # 3. Execute hardened GPU container
            runner = ContainerJobRunner(config=config.runner_config)
            controller.set_runner(runner)
            try:
                run_result = runner.run(
                    JobRunConfig(
                        job_id=job_id,
                        entry_file=entry_file,
                        source_dir=extract_dir,
                        output_dir=output_dir,
                        min_vram_mb=min_vram_mb,
                        timeout_seconds=timeout_seconds,
                        run_safety_scan=False,
                    ),
                    on_log=lambda line: enqueue_event("log", line),
                )
            except (RunnerError, InsufficientVramError, GpuProbeError) as exc:
                controller.set_runner(None)
                enqueue_event("runner_error", str(exc))
                flush_stop.set()
                flusher.join(timeout=3.0)
                flush_once(api_client)
                _complete_job_call(
                    api_client,
                    job_id,
                    status="failed",
                    t_download=t_download,
                    t_setup=0.0,
                    t_train=0.0,
                    t_upload=0.0,
                    error_message=str(exc),
                )
                return
            finally:
                controller.set_runner(None)

            t_setup = run_result.timings.t_setup
            t_train = run_result.timings.t_train

            # 4. Upload output artifacts if completed and not remotely stopped
            uploaded_artifacts: list[dict[str, object]] = []
            if controller.remote_stop_event.is_set() or run_result.status == "cancelled":
                final_status = "stopped"
                final_error: str | None = "Job cancelled by kill-switch."
            elif run_result.status == "completed":
                upload_start = time.monotonic()
                try:
                    for artifact in run_result.artifacts:
                        if controller.remote_stop_event.is_set():
                            break
                        presign_resp = api_client.post(
                            f"/api/v1/jobs/{job_id}/artifacts/presign",
                            json={
                                "artifact_name": artifact.relative_path,
                                "content_type": "application/octet-stream",
                            },
                        )
                        presign_resp.raise_for_status()
                        presign_data = presign_resp.json()
                        storage_key = str(presign_data["storage_key"])
                        upload_url = str(presign_data["upload_url"])

                        local_file = output_dir / artifact.relative_path
                        with local_file.open("rb") as fh:
                            put_resp = s3_client.put(
                                upload_url,
                                content=fh.read(),
                                headers={"Content-Type": "application/octet-stream"},
                            )
                        put_resp.raise_for_status()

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
                    if controller.remote_stop_event.is_set():
                        final_status = "stopped"
                        final_error = "Job cancelled during output upload."
                    else:
                        final_status = "completed"
                        final_error = None
            else:
                final_status = "failed"
                final_error = run_result.error_message

            flush_stop.set()
            flusher.join(timeout=5.0)
            while True:
                with buf_lock:
                    remaining = len(event_buffer)
                if remaining == 0:
                    break
                flush_once(api_client)

            _complete_job_call(
                api_client,
                job_id,
                status=final_status,
                t_download=t_download,
                t_setup=t_setup,
                t_train=t_train,
                t_upload=t_upload,
                cuda_oom_detected=run_result.cuda_oom_detected,
                error_message=final_error,
                artifacts=uploaded_artifacts if final_status == "completed" else [],
            )
            logger.info("Finished job %s with status=%s", job_id, final_status)
        except Exception as exc:
            logger.exception("Unexpected error executing job %s: %s", job_id, exc)
            flush_stop.set()
        finally:
            flush_stop.set()
            controller.set_runner(None)
            controller.remote_stop_event.clear()
            controller.busy_event.clear()
            shutil.rmtree(stage_root, ignore_errors=True)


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

    with httpx.Client(base_url=config.api_url, timeout=10.0) as client:
        try:
            token = _resolve_access_token(client, config)
        except (ValueError, RuntimeError, httpx.HTTPError) as exc:
            logger.error("Authentication failed: %s", exc)
            return 2

        client.headers["Authorization"] = f"Bearer {token}"

        try:
            worker_id, sharing_enabled, gpu_ids = _register_worker(client, config, initial_probe)
        except httpx.HTTPError as exc:
            logger.error("Worker registration failed: %s", exc)
            return 1

        logger.info(
            "Registered worker=%s (%s) with %d GPU(s); sharing_enabled=%s",
            config.worker_name,
            worker_id,
            len(initial_probe.gpus),
            sharing_enabled,
        )

        if config.once:
            try:
                sharing_enabled = _send_heartbeat(client, worker_id, initial_probe, gpu_ids)
                logger.info("Sent single heartbeat; sharing_enabled=%s", sharing_enabled)
                return 0
            except httpx.HTTPError as exc:
                logger.error("Single heartbeat failed: %s", exc)
                return 1

        while not stop_event.wait(timeout=config.heartbeat_interval_seconds):
            try:
                last_probe = probe_gpus()
            except GpuProbeError as exc:
                logger.warning("NVML probe skipped during heartbeat: %s", exc)
                continue

            try:
                next_sharing = _send_heartbeat(
                    client,
                    worker_id,
                    last_probe,
                    gpu_ids,
                    force_gpu_busy=controller.busy_event.is_set(),
                )
                if next_sharing != sharing_enabled:
                    sharing_enabled = next_sharing
                    logger.info("Sharing state synced from control plane: sharing_enabled=%s", sharing_enabled)
            except httpx.HTTPError as exc:
                logger.warning("Heartbeat failed: %s", exc)
                continue

            if not sharing_enabled:
                if controller.busy_event.is_set():
                    logger.info("Sharing disabled while executing job; firing local kill-switch.")
                    controller.request_remote_stop()
                continue

            if config.enable_job_execution and not controller.busy_event.is_set():
                try:
                    claim_resp = client.post(f"/api/v1/workers/{worker_id}/jobs/claim")
                    claim_resp.raise_for_status()
                    claim_data = claim_resp.json()
                except httpx.HTTPError as exc:
                    logger.warning("Job claim poll failed: %s", exc)
                    continue

                if claim_data.get("job") is not None:
                    controller.remote_stop_event.clear()
                    controller.busy_event.set()
                    try:
                        _send_heartbeat(
                            client,
                            worker_id,
                            last_probe,
                            gpu_ids,
                            force_gpu_busy=True,
                        )
                    except httpx.HTTPError:
                        pass

                    job_thread = threading.Thread(
                        target=_execute_claimed_job,
                        args=(config, token, claim_data, controller, stop_event),
                        daemon=True,
                    )
                    controller.set_thread(job_thread)
                    job_thread.start()

        if controller.busy_event.is_set():
            controller.request_remote_stop()
            controller.wait_current_job(timeout=15.0)

        try:
            _send_heartbeat(
                client,
                worker_id,
                last_probe,
                gpu_ids,
                worker_status="offline",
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
