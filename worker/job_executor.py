"""Per-job execution lifecycle: archive staging, AST filter, container run, and event streaming."""

from __future__ import annotations

from dataclasses import dataclass, field
import logging
from pathlib import Path
import tarfile
import tempfile
import threading
import time
from typing import TYPE_CHECKING, Literal
import zipfile
import zlib

from docker.errors import DockerException
import httpx

from api_client import (
    TokenManager,
    WorkerControlPlaneClient,
    download_and_verify_archive,
    upload_file_to_presigned_url,
)
from gpu_probe import GpuProbeError
from runner import (
    ContainerJobRunner,
    InsufficientVramError,
    JobRunConfig,
    RequirementsValidationError,
    RunnerConfig,
    RunnerError,
    UnsafeArchiveError,
    is_checkpoint_artifact_path,
    safe_extract_archive,
)
from safety import scan_directory

if TYPE_CHECKING:
    from agent import WorkerConfig

logger = logging.getLogger("aether.worker.executor")
MAX_EVENT_BUFFER = 5_000


class ActiveJobController:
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


class JobEventStream:
    """Bounded thread-safe log/event queue and background control-plane shipper."""

    def __init__(
        self,
        *,
        api_url: str,
        token_mgr: TokenManager,
        job_id: str,
        worker_id: str,
        controller: ActiveJobController,
        shutdown_event: threading.Event,
        flush_interval_seconds: float,
    ) -> None:
        self._api_url = api_url
        self._token_mgr = token_mgr
        self._job_id = job_id
        self._worker_id = worker_id
        self._controller = controller
        self._shutdown_event = shutdown_event
        self._flush_interval = max(0.2, flush_interval_seconds)
        self._buffer: list[dict[str, str]] = []
        self._dropped_log_count = 0
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._terminal_on_server = threading.Event()
        self._thread = threading.Thread(target=self._flush_loop, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def enqueue(self, event_type: str, message: str) -> None:
        text = message[:7900] if message else " "
        with self._lock:
            if len(self._buffer) >= MAX_EVENT_BUFFER:
                if event_type == "log":
                    self._dropped_log_count += 1
                    return
                self._buffer.pop(0)
            if self._dropped_log_count > 0 and event_type != "log":
                self._buffer.append(
                    {"event_type": "log", "message": f"[... {self._dropped_log_count} noisy log lines omitted ...]"}
                )
                self._dropped_log_count = 0
            self._buffer.append({"event_type": event_type, "message": text})

    def flush_once(self, api: WorkerControlPlaneClient) -> None:
        if self._terminal_on_server.is_set():
            with self._lock:
                self._buffer.clear()
            return
        with self._lock:
            batch = list(self._buffer[:200])

        if batch:
            resp = api.post_job_events(self._job_id, self._worker_id, batch)
            if resp.status_code == 409:
                self._terminal_on_server.set()
                with self._lock:
                    self._buffer.clear()
                return
            resp.raise_for_status()
            with self._lock:
                del self._buffer[: len(batch)]
            if resp.json().get("should_stop"):
                self._controller.request_remote_stop(expected_job_id=self._job_id)
        elif api.get_job_status(self._job_id) in {"stopped", "failed"}:
            self._controller.request_remote_stop(expected_job_id=self._job_id)

    def _flush_loop(self) -> None:
        with WorkerControlPlaneClient(
            api_url=self._api_url,
            token_mgr=self._token_mgr,
            timeout=15.0,
        ) as flush_api:
            while not self._stop_event.wait(timeout=self._flush_interval):
                if self._shutdown_event.is_set():
                    self._controller.request_remote_stop(expected_job_id=self._job_id)
                try:
                    flush_api.sync_auth_header()
                    self.flush_once(flush_api)
                except (httpx.HTTPError, ValueError, RunnerError, DockerException, OSError) as exc:
                    logger.warning("Event stream flush error for job %s: %s", self._job_id, exc)

    def stop_and_drain(self, api: WorkerControlPlaneClient, *, join_timeout: float = 3.0) -> None:
        self._stop_event.set()
        if self._thread.is_alive():
            self._thread.join(timeout=join_timeout)
        for _ in range(10):
            with self._lock:
                if not self._buffer:
                    return
            try:
                self.flush_once(api)
            except (httpx.HTTPError, ValueError) as exc:
                logger.warning("Final event drain failed for job %s: %s", self._job_id, exc)
                return


@dataclass(slots=True)
class _ExecutionState:
    t_download: float = 0.0
    t_setup: float = 0.0
    t_train: float = 0.0
    t_upload: float = 0.0
    completed_reported: bool = False
    uploaded_artifacts: list[dict[str, object]] = field(default_factory=list)


def _extract_ddp_params(
    claim_data: dict[str, object],
    job: dict[str, object],
) -> tuple[Literal["single", "distributed"], int, int, str | None, int | None, Literal["auto", "nccl", "gloo"]]:
    raw_mode = str(claim_data.get("training_mode") or job.get("training_mode") or "single")
    training_mode: Literal["single", "distributed"] = (
        "distributed" if raw_mode == "distributed" else "single"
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

    raw_addr = claim_data.get("master_addr") or job.get("master_addr")
    master_addr = str(raw_addr).strip() if raw_addr else None
    raw_port = claim_data.get("master_port") or job.get("master_port")
    master_port = int(raw_port) if isinstance(raw_port, (int, float)) else None

    raw_backend = str(claim_data.get("ddp_backend") or job.get("ddp_backend") or "auto")
    ddp_backend: Literal["auto", "nccl", "gloo"] = (
        raw_backend if raw_backend in {"auto", "nccl", "gloo"} else "auto"  # type: ignore[assignment]
    )
    return training_mode, worker_rank, world_size, master_addr, master_port, ddp_backend


def execute_claimed_job(
    config: WorkerConfig,
    token_mgr: TokenManager,
    worker_id: str,
    claim_data: dict[str, object],
    controller: ActiveJobController,
    shutdown_event: threading.Event,
) -> None:
    """Download input archive, validate safety, run GPU container, upload outputs, and complete job."""
    job = claim_data["job"]
    assert isinstance(job, dict)
    job_id = str(job["job_id"])
    entry_file = str(job["entry_file"])
    raw_req = job.get("requirements_file")
    requirements_file = raw_req.strip() if isinstance(raw_req, str) and raw_req.strip() else None
    archive_filename = Path(str(claim_data.get("archive_filename") or "input.zip")).name or "input.zip"
    input_download_url = str(claim_data["input_download_url"])
    input_sha256 = str(claim_data["input_sha256"])
    resume_download_url = (
        str(claim_data["resume_download_url"])
        if claim_data.get("resume_download_url")
        else None
    )
    resume_sha256 = str(claim_data["resume_sha256"]) if claim_data.get("resume_sha256") else None
    resume_filename = (
        Path(str(claim_data.get("resume_filename") or "checkpoint_latest.pt")).name
        or "checkpoint_latest.pt"
    )

    training_mode, worker_rank, world_size, master_addr, master_port, ddp_backend = _extract_ddp_params(
        claim_data, job
    )
    job_config = job.get("configuration")
    min_vram_mb = (
        int(job_config.get("min_vram_mb", 0))
        if isinstance(job_config, dict) and isinstance(job_config.get("min_vram_mb"), (int, float))
        else 0
    )
    timeout_seconds = (
        float(job_config["timeout_seconds"])
        if isinstance(job_config, dict) and isinstance(job_config.get("timeout_seconds"), (int, float))
        else None
    )

    stage_root = Path(tempfile.mkdtemp(prefix=f"aether-exec-{job_id[:8]}-"))
    archive_path = stage_root / archive_filename
    extract_dir = stage_root / "input"
    output_dir = stage_root / "output"
    extract_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)

    events = JobEventStream(
        api_url=config.api_url,
        token_mgr=token_mgr,
        job_id=job_id,
        worker_id=worker_id,
        controller=controller,
        shutdown_event=shutdown_event,
        flush_interval_seconds=config.event_flush_interval_seconds,
    )
    state = _ExecutionState()

    def _finalize(
        api: WorkerControlPlaneClient,
        *,
        status: str,
        error_message: str | None,
        oom: bool = False,
        artifacts: list[dict[str, object]] | None = None,
        join_timeout: float = 3.0,
    ) -> None:
        if state.completed_reported:
            return
        state.completed_reported = True
        events.stop_and_drain(api, join_timeout=join_timeout)
        api.complete_job(
            job_id,
            worker_id=worker_id,
            status=status,
            t_download=state.t_download,
            t_setup=state.t_setup,
            t_train=state.t_train,
            t_upload=state.t_upload,
            cuda_oom_detected=oom,
            error_message=error_message,
            artifacts=artifacts,
        )

    with (
        WorkerControlPlaneClient(api_url=config.api_url, token_mgr=token_mgr, timeout=30.0) as api,
        httpx.Client(timeout=120.0, follow_redirects=True) as s3_client,
    ):
        events.start()
        try:
            dl_start = time.monotonic()
            try:
                download_and_verify_archive(
                    input_download_url,
                    input_sha256,
                    archive_path,
                    stop_check=lambda: controller.remote_stop_event.is_set() or shutdown_event.is_set(),
                )
            except Exception as exc:
                state.t_download = time.monotonic() - dl_start
                is_cancel = controller.remote_stop_event.is_set() or shutdown_event.is_set()
                events.enqueue("job_stopped" if is_cancel else "download_failed", f"Input archive download interrupted: {exc}")
                _finalize(api, status="stopped" if is_cancel else "failed", error_message=str(exc))
                return
            state.t_download = time.monotonic() - dl_start

            try:
                safe_extract_archive(archive_path, extract_dir)
                scan_result = scan_directory(extract_dir)
            except (UnsafeArchiveError, zipfile.BadZipFile, tarfile.TarError, EOFError, zlib.error, OSError, RecursionError) as exc:
                events.enqueue("preflight_failed", f"Invalid or unsafe archive rejected: {exc}")
                _finalize(api, status="failed", error_message=str(exc))
                return

            if not scan_result.passed:
                for violation in scan_result.violations[:25]:
                    events.enqueue("preflight_failed", f"{violation.file_path}:{violation.line} [{violation.rule}] {violation.message}")
                _finalize(api, status="failed", error_message=f"Pre-flight AST check flagged {len(scan_result.violations)} violation(s).")
                return

            if controller.remote_stop_event.is_set() or shutdown_event.is_set():
                _finalize(api, status="stopped", error_message="Job stopped before container execution.")
                return

            resume_path: Path | None = None
            if resume_download_url and resume_sha256:
                resume_dir = stage_root / "resume"
                resume_dir.mkdir(parents=True, exist_ok=True)
                resume_path = resume_dir / resume_filename
                try:
                    download_and_verify_archive(
                        resume_download_url,
                        resume_sha256,
                        resume_path,
                        stop_check=lambda: controller.remote_stop_event.is_set() or shutdown_event.is_set(),
                    )
                    events.enqueue("setup", f"Downloaded resume checkpoint '{resume_filename}'.")
                except Exception as exc:
                    is_cancel = controller.remote_stop_event.is_set() or shutdown_event.is_set()
                    events.enqueue(
                        "job_stopped" if is_cancel else "download_failed",
                        f"Resume checkpoint download failed: {exc}",
                    )
                    _finalize(api, status="stopped" if is_cancel else "failed", error_message=str(exc))
                    return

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
                        advertise_host=config.advertised_host,
                        resume_file=resume_path,
                    ),
                    on_log=lambda line: events.enqueue("log", line),
                    on_setup_log=lambda line: events.enqueue("setup", line),
                )
            except RequirementsValidationError as exc:
                events.enqueue("preflight_failed", str(exc))
                _finalize(api, status="stopped" if controller.remote_stop_event.is_set() else "failed", error_message=str(exc))
                return
            except (RunnerError, InsufficientVramError, GpuProbeError, DockerException, OSError) as exc:
                events.enqueue("runner_error", str(exc))
                _finalize(api, status="stopped" if controller.remote_stop_event.is_set() else "failed", error_message=str(exc))
                return
            finally:
                controller.set_runner(None, job_id=job_id)

            state.t_setup = run_result.timings.t_setup
            state.t_train = run_result.timings.t_train
            is_rank0_uploader = (training_mode != "distributed") or (worker_rank == 0)

            if controller.remote_stop_event.is_set() or run_result.status == "cancelled":
                final_status, final_error = "stopped", "Job cancelled by kill-switch."
            elif run_result.status == "completed":
                if not is_rank0_uploader:
                    final_status, final_error = "completed", None
                else:
                    upload_start = time.monotonic()
                    try:
                        for artifact in run_result.artifacts:
                            if controller.remote_stop_event.is_set() or shutdown_event.is_set():
                                break
                            storage_key, upload_url = api.presign_output_artifact(job_id, worker_id, artifact.relative_path)
                            upload_file_to_presigned_url(upload_url, output_dir / artifact.relative_path, s3_client=s3_client)
                            state.uploaded_artifacts.append(
                                {
                                    "artifact_name": artifact.relative_path,
                                    "artifact_type": (
                                        "checkpoint"
                                        if is_checkpoint_artifact_path(artifact.relative_path)
                                        else "output_artifact"
                                    ),
                                    "storage_key": storage_key,
                                    "file_hash": artifact.sha256,
                                    "size_bytes": artifact.size_bytes,
                                }
                            )
                    except Exception as exc:
                        state.t_upload = time.monotonic() - upload_start
                        events.enqueue("upload_failed", f"Output artifact upload failed: {exc}")
                        final_status, final_error = "failed", str(exc)
                    else:
                        state.t_upload = time.monotonic() - upload_start
                        if controller.remote_stop_event.is_set() or shutdown_event.is_set():
                            final_status, final_error = "stopped", "Job cancelled during output upload."
                        else:
                            final_status, final_error = "completed", None
            else:
                final_status, final_error = "failed", run_result.error_message
                if is_rank0_uploader and run_result.checkpoint_artifacts:
                    upload_start = time.monotonic()
                    for artifact in run_result.checkpoint_artifacts:
                        try:
                            storage_key, upload_url = api.presign_output_artifact(job_id, worker_id, artifact.relative_path)
                            upload_file_to_presigned_url(upload_url, output_dir / artifact.relative_path, s3_client=s3_client)
                            state.uploaded_artifacts.append(
                                {
                                    "artifact_name": artifact.relative_path,
                                    "artifact_type": "checkpoint",
                                    "storage_key": storage_key,
                                    "file_hash": artifact.sha256,
                                    "size_bytes": artifact.size_bytes,
                                }
                            )
                            events.enqueue("setup", f"Preserved checkpoint '{artifact.relative_path}' after job failure.")
                        except Exception as exc:  # noqa: BLE001
                            logger.warning("Failed preserving checkpoint '%s' for job %s: %s", artifact.relative_path, job_id, exc)
                    state.t_upload = time.monotonic() - upload_start

            uploaded_to_report = (
                state.uploaded_artifacts
                if final_status == "completed"
                else [a for a in state.uploaded_artifacts if a.get("artifact_type") == "checkpoint"]
            )
            _finalize(
                api,
                status=final_status,
                error_message=final_error,
                oom=run_result.cuda_oom_detected,
                artifacts=uploaded_to_report,
                join_timeout=5.0,
            )
            logger.info("Finished job %s with status=%s", job_id, final_status)
        except Exception as exc:
            logger.exception("Unexpected error executing job %s: %s", job_id, exc)
            events.enqueue("runner_error", f"Worker unexpected error: {exc}")
            _finalize(api, status="stopped" if controller.remote_stop_event.is_set() else "failed", error_message=str(exc))
        finally:
            events.stop_and_drain(api, join_timeout=2.0)
            controller.finish_job(job_id)
            ContainerJobRunner.remove_tree_safe(stage_root, config.runner_config)
