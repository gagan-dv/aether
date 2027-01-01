"""Per-job execution lifecycle: download, handoff to ContainerJobRunner, events, and uploads."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
import logging
import os
from pathlib import Path
import tarfile
import tempfile
import threading
import time
from typing import Literal
import zipfile
import zlib

from docker.errors import DockerException
import httpx

from api_client import (
    ClaimedJob,
    TokenManager,
    UploadedArtifact,
    WorkerControlPlaneClient,
    download_and_verify_archive,
    upload_artifact_to_peer,
    upload_file_to_presigned_url,
)
from archive_utils import remove_tree_safe
from gpu_probe import GpuProbeError, GpuProbeResult, probe_gpus
from runner import (
    ContainerJobRunner,
    InsufficientVramError,
    JobRunConfig,
    OutputArtifact,
    RequirementsValidationError,
    RunnerConfig,
    RunnerError,
    SafetyViolationError,
    UnsafeArchiveError,
    is_checkpoint_artifact_path,
)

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
        self._dropped_front = 0
        self._lock = threading.Lock()
        self._flush_lock = threading.Lock()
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
                self._dropped_front += 1
            if self._dropped_log_count > 0 and event_type != "log":
                self._buffer.append(
                    {"event_type": "log", "message": f"[... {self._dropped_log_count} noisy log lines omitted ...]"}
                )
                self._dropped_log_count = 0
            self._buffer.append({"event_type": event_type, "message": text})

    def flush_once(self, api: WorkerControlPlaneClient) -> None:
        with self._flush_lock:
            if self._terminal_on_server.is_set():
                with self._lock:
                    self._buffer.clear()
                    self._dropped_front = 0
                return
            with self._lock:
                self._dropped_front = 0
                batch = list(self._buffer[:200])

            if batch:
                resp = api.post_job_events(self._job_id, self._worker_id, batch)
                if resp.status_code == 409:
                    self._terminal_on_server.set()
                    with self._lock:
                        self._buffer.clear()
                        self._dropped_front = 0
                    return
                resp.raise_for_status()
                with self._lock:
                    remaining_to_drop = max(0, len(batch) - self._dropped_front)
                    del self._buffer[:remaining_to_drop]
                    self._dropped_front = 0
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
    uploaded_artifacts: list[UploadedArtifact] = field(default_factory=list)


def _download_verified_stage_file(
    download_url: str,
    expected_sha256: str,
    target_path: Path,
    *,
    label: str,
    controller: ActiveJobController,
    shutdown_event: threading.Event,
    events: JobEventStream,
    s3_client: httpx.Client,
    transfer_token: str | None = None,
) -> tuple[Literal["ok", "cancelled", "failed"], float, str | None]:
    """Download and SHA-256-verify a staged archive or checkpoint with cancel handling."""
    start = time.monotonic()
    try:
        download_and_verify_archive(
            download_url,
            expected_sha256,
            target_path,
            stop_check=lambda: controller.remote_stop_event.is_set() or shutdown_event.is_set(),
            transfer_token=transfer_token,
            s3_client=s3_client,
        )
        return "ok", time.monotonic() - start, None
    except Exception as exc:  # noqa: BLE001
        is_cancel = controller.remote_stop_event.is_set() or shutdown_event.is_set()
        events.enqueue(
            "job_stopped" if is_cancel else "download_failed",
            f"{label} download interrupted: {exc}",
        )
        return ("cancelled" if is_cancel else "failed"), time.monotonic() - start, str(exc)


def _presign_and_upload_one(
    api: WorkerControlPlaneClient,
    s3_client: httpx.Client,
    artifact: OutputArtifact,
    *,
    job_id: str,
    worker_id: str,
    output_dir: Path,
    artifact_type: Literal["output_artifact", "checkpoint"],
) -> UploadedArtifact:
    rel_path = artifact.relative_path
    storage_key, upload_url = api.presign_output_artifact(job_id, worker_id, rel_path)
    upload_file_to_presigned_url(upload_url, output_dir / rel_path, s3_client=s3_client)
    return UploadedArtifact(
        artifact_name=rel_path,
        artifact_type=artifact_type,
        storage_key=storage_key,
        file_hash=artifact.sha256,
        size_bytes=artifact.size_bytes,
    )


def _upload_one_artifact(
    api: WorkerControlPlaneClient,
    s3_client: httpx.Client,
    artifact: OutputArtifact,
    *,
    job_id: str,
    worker_id: str,
    output_dir: Path,
    artifact_type: Literal["output_artifact", "checkpoint"],
    transfer_base_url: str | None = None,
    transfer_token: str | None = None,
) -> UploadedArtifact:
    rel_path = artifact.relative_path
    if transfer_base_url and transfer_token:
        upload_artifact_to_peer(
            transfer_base_url,
            job_id,
            transfer_token,
            rel_path,
            artifact.sha256,
            output_dir / rel_path,
            s3_client=s3_client,
        )
        return UploadedArtifact(
            artifact_name=rel_path,
            artifact_type=artifact_type,
            storage_key=f"p2p://{job_id}/output/{rel_path}",
            file_hash=artifact.sha256,
            size_bytes=artifact.size_bytes,
        )
    return _presign_and_upload_one(
        api,
        s3_client,
        artifact,
        job_id=job_id,
        worker_id=worker_id,
        output_dir=output_dir,
        artifact_type=artifact_type,
    )


def _upload_completed_outputs(
    api: WorkerControlPlaneClient,
    s3_client: httpx.Client,
    artifacts: Sequence[OutputArtifact],
    *,
    job_id: str,
    worker_id: str,
    output_dir: Path,
    controller: ActiveJobController,
    shutdown_event: threading.Event,
    events: JobEventStream,
    transfer_base_url: str | None = None,
    transfer_token: str | None = None,
) -> tuple[list[UploadedArtifact], float, str | None]:
    """Fail-fast upload of completed job outputs, halting immediately on cancellation."""
    start = time.monotonic()
    uploaded: list[UploadedArtifact] = []
    for artifact in artifacts:
        if controller.remote_stop_event.is_set() or shutdown_event.is_set():
            break
        artifact_type: Literal["output_artifact", "checkpoint"] = (
            "checkpoint" if is_checkpoint_artifact_path(artifact.relative_path) else "output_artifact"
        )
        try:
            uploaded.append(
                _upload_one_artifact(
                    api,
                    s3_client,
                    artifact,
                    job_id=job_id,
                    worker_id=worker_id,
                    output_dir=output_dir,
                    artifact_type=artifact_type,
                    transfer_base_url=transfer_base_url,
                    transfer_token=transfer_token,
                )
            )
        except Exception as exc:  # noqa: BLE001
            events.enqueue("upload_failed", f"Output artifact upload failed: {exc}")
            return uploaded, time.monotonic() - start, str(exc)
    return uploaded, time.monotonic() - start, None


def _preserve_failure_checkpoints(
    api: WorkerControlPlaneClient,
    s3_client: httpx.Client,
    artifacts: Sequence[OutputArtifact],
    *,
    job_id: str,
    worker_id: str,
    output_dir: Path,
    events: JobEventStream,
    transfer_base_url: str | None = None,
    transfer_token: str | None = None,
) -> tuple[list[UploadedArtifact], float]:
    """Best-effort checkpoint preservation after job failure so retries can resume."""
    start = time.monotonic()
    uploaded: list[UploadedArtifact] = []
    for artifact in artifacts:
        try:
            uploaded.append(
                _upload_one_artifact(
                    api,
                    s3_client,
                    artifact,
                    job_id=job_id,
                    worker_id=worker_id,
                    output_dir=output_dir,
                    artifact_type="checkpoint",
                    transfer_base_url=transfer_base_url,
                    transfer_token=transfer_token,
                )
            )
            events.enqueue("setup", f"Preserved checkpoint '{artifact.relative_path}' after job failure.")
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Failed preserving checkpoint '%s' for job %s: %s",
                artifact.relative_path,
                job_id,
                exc,
            )
    return uploaded, time.monotonic() - start


def execute_claimed_job(
    token_mgr: TokenManager,
    worker_id: str,
    claimed: ClaimedJob,
    controller: ActiveJobController,
    shutdown_event: threading.Event,
    *,
    api_url: str,
    event_flush_interval_seconds: float,
    runner_config: RunnerConfig,
    ddp_interface: str | None = None,
    advertised_host: str = "127.0.0.1",
    gpu_probe: Callable[[], GpuProbeResult] = probe_gpus,
) -> None:
    """Download input archive, run ContainerJobRunner (single owner for extract/scan/cleanup), upload outputs."""
    job_id = claimed.job_id
    stage_root: Path | None = None
    state = _ExecutionState()

    def _finalize(
        api: WorkerControlPlaneClient,
        events: JobEventStream,
        *,
        status: str,
        error_message: str | None,
        oom: bool = False,
        artifacts: Sequence[UploadedArtifact] | None = None,
        join_timeout: float = 3.0,
    ) -> None:
        if state.completed_reported:
            return
        state.completed_reported = True
        try:
            events.stop_and_drain(api, join_timeout=join_timeout)
        except Exception as drain_exc:  # noqa: BLE001
            logger.warning("Event drain failed during finalize for job %s: %s", job_id, drain_exc)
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

    try:
        stage_root = Path(tempfile.mkdtemp(prefix=f"aether-exec-{job_id[:8]}-"))
        archive_path = stage_root / claimed.archive_filename
        output_dir = stage_root / "output"
        output_dir.mkdir(parents=True, exist_ok=True)
        events = JobEventStream(
            api_url=api_url,
            token_mgr=token_mgr,
            job_id=job_id,
            worker_id=worker_id,
            controller=controller,
            shutdown_event=shutdown_event,
            flush_interval_seconds=event_flush_interval_seconds,
        )

        with (
            WorkerControlPlaneClient(api_url=api_url, token_mgr=token_mgr, timeout=30.0) as api,
            httpx.Client(timeout=120.0, follow_redirects=True) as s3_client,
        ):
            events.start()
            try:
                dl_status, state.t_download, dl_err = _download_verified_stage_file(
                    claimed.input_download_url,
                    claimed.input_sha256,
                    archive_path,
                    label="Input archive",
                    controller=controller,
                    shutdown_event=shutdown_event,
                    events=events,
                    s3_client=s3_client,
                    transfer_token=claimed.transfer_token,
                )
                if dl_status != "ok":
                    _finalize(api, events, status="stopped" if dl_status == "cancelled" else "failed", error_message=dl_err)
                    return

                if controller.remote_stop_event.is_set() or shutdown_event.is_set():
                    _finalize(api, events, status="stopped", error_message="Job stopped before container execution.")
                    return

                resume_path: Path | None = None
                if claimed.resume_download_url and claimed.resume_sha256:
                    resume_dir = stage_root / "resume"
                    resume_dir.mkdir(parents=True, exist_ok=True)
                    resume_path = resume_dir / claimed.resume_filename
                    resume_status, _resume_elapsed, resume_err = _download_verified_stage_file(
                        claimed.resume_download_url,
                        claimed.resume_sha256,
                        resume_path,
                        label="Resume checkpoint",
                        controller=controller,
                        shutdown_event=shutdown_event,
                        events=events,
                        s3_client=s3_client,
                    )
                    if resume_status != "ok":
                        _finalize(
                            api,
                            events,
                            status="stopped" if resume_status == "cancelled" else "failed",
                            error_message=resume_err,
                        )
                        return
                    os.chmod(resume_path, 0o644)
                    events.enqueue("setup", f"Downloaded resume checkpoint '{claimed.resume_filename}'.")

                try:
                    runner = ContainerJobRunner(config=runner_config, gpu_probe=gpu_probe)
                    controller.set_runner(runner, job_id=job_id)
                    if controller.remote_stop_event.is_set() or shutdown_event.is_set():
                        _finalize(api, events, status="stopped", error_message="Job stopped before container execution.")
                        return
                    run_result = runner.run(
                        JobRunConfig(
                            job_id=job_id,
                            entry_file=claimed.entry_file,
                            archive_path=archive_path,
                            output_dir=output_dir,
                            min_vram_mb=claimed.min_vram_mb,
                            timeout_seconds=claimed.timeout_seconds,
                            run_safety_scan=True,
                            worker_id=worker_id,
                            requirements_file=claimed.requirements_file,
                            training_mode=claimed.training_mode,
                            worker_rank=claimed.worker_rank,
                            world_size=claimed.world_size,
                            master_addr=claimed.master_addr,
                            master_port=claimed.master_port,
                            ddp_backend=claimed.ddp_backend,
                            ddp_interface=ddp_interface,
                            advertise_host=advertised_host,
                            resume_file=resume_path,
                        ),
                        on_log=lambda line: events.enqueue("log", line),
                        on_setup_log=lambda line: events.enqueue("setup", line),
                        stop_event=controller.remote_stop_event,
                    )
                except SafetyViolationError as exc:
                    for violation in exc.scan_result.violations[:25]:
                        events.enqueue(
                            "preflight_failed",
                            f"{violation.file_path}:{violation.line} [{violation.rule}] {violation.message}",
                        )
                    _finalize(
                        api,
                        events,
                        status="failed",
                        error_message=f"Pre-flight AST check flagged {len(exc.scan_result.violations)} violation(s).",
                    )
                    return
                except RequirementsValidationError as exc:
                    events.enqueue("preflight_failed", f"Invalid requirements file rejected: {exc}")
                    _finalize(api, events, status="stopped" if controller.remote_stop_event.is_set() else "failed", error_message=str(exc))
                    return
                except (
                    UnsafeArchiveError,
                    zipfile.BadZipFile,
                    tarfile.TarError,
                    EOFError,
                    zlib.error,
                    RecursionError,
                ) as exc:
                    events.enqueue("preflight_failed", f"Invalid or unsafe archive rejected: {exc}")
                    _finalize(api, events, status="stopped" if controller.remote_stop_event.is_set() else "failed", error_message=str(exc))
                    return
                except (RunnerError, InsufficientVramError, GpuProbeError, DockerException, OSError) as exc:
                    events.enqueue("runner_error", str(exc))
                    _finalize(api, events, status="stopped" if controller.remote_stop_event.is_set() else "failed", error_message=str(exc))
                    return
                finally:
                    controller.set_runner(None, job_id=job_id)

                state.t_setup = run_result.timings.t_setup
                state.t_train = run_result.timings.t_train
                is_rank0_uploader = (claimed.training_mode != "distributed") or (claimed.worker_rank == 0)

                if controller.remote_stop_event.is_set() or run_result.status == "cancelled":
                    final_status, final_error = "stopped", "Job cancelled by kill-switch."
                elif run_result.status == "completed":
                    if not is_rank0_uploader:
                        final_status, final_error = "completed", None
                    else:
                        state.uploaded_artifacts, state.t_upload, upload_err = _upload_completed_outputs(
                            api,
                            s3_client,
                            run_result.artifacts,
                            job_id=job_id,
                            worker_id=worker_id,
                            output_dir=output_dir,
                            controller=controller,
                            shutdown_event=shutdown_event,
                            events=events,
                            transfer_base_url=claimed.transfer_base_url,
                            transfer_token=claimed.transfer_token,
                        )
                        if upload_err is not None:
                            final_status, final_error = "failed", upload_err
                        elif controller.remote_stop_event.is_set() or shutdown_event.is_set():
                            final_status, final_error = "stopped", "Job cancelled during output upload."
                        else:
                            final_status, final_error = "completed", None
                else:
                    final_status, final_error = "failed", run_result.error_message
                    if is_rank0_uploader and run_result.checkpoint_artifacts:
                        state.uploaded_artifacts, state.t_upload = _preserve_failure_checkpoints(
                            api,
                            s3_client,
                            run_result.checkpoint_artifacts,
                            job_id=job_id,
                            worker_id=worker_id,
                            output_dir=output_dir,
                            events=events,
                            transfer_base_url=claimed.transfer_base_url,
                            transfer_token=claimed.transfer_token,
                        )

                uploaded_to_report = (
                    state.uploaded_artifacts
                    if final_status == "completed"
                    else [a for a in state.uploaded_artifacts if a["artifact_type"] == "checkpoint"]
                )
                _finalize(
                    api,
                    events,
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
                _finalize(api, events, status="stopped" if controller.remote_stop_event.is_set() else "failed", error_message=str(exc))
            finally:
                try:
                    events.stop_and_drain(api, join_timeout=2.0)
                except Exception as drain_exc:  # noqa: BLE001
                    logger.warning("Event drain failed during cleanup for job %s: %s", job_id, drain_exc)
    except Exception as exc:
        logger.exception("Unexpected error setting up execution for job %s: %s", job_id, exc)
    finally:
        controller.finish_job(job_id)
        remove_tree_safe(stage_root, image=runner_config.image, user=runner_config.user)
