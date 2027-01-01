"""High-level ContainerJobRunner orchestrating staging, safety checks, deps, and GPU execution."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
import os
from pathlib import Path
import tempfile
import threading
import time
from typing import Literal
from uuid import uuid4

import docker

from archive_utils import (
    DEFAULT_MAX_ARCHIVE_BYTES,
    DEFAULT_MAX_ARCHIVE_FILES,
    UnsafeArchiveError,
    compute_sha256_file,
    copy_source_tree,
    ensure_world_readable_tree,
    remove_tree_safe,
    safe_extract_archive,
    validate_entry_file,
)
from deps_staging import (
    RequirementsValidationError,
    resolve_safe_project_file,
    stage_job_dependencies,
    validate_requirements_file,
)
from ddp_network import build_distributed_env, format_distributed_failure
from docker_launcher import (
    DEFAULT_IMAGE,
    MAX_RETAINED_LOGS,
    ContainerLimits,
    DockerContainerExecutor,
    RunnerError,
    TrainContainerSpec,
    build_base_labels,
    build_container_name,
    build_train_container_spec,
    check_docker_socket_access,
    cleanup_orphan_containers,
)
from gpu_probe import GpuProbeError, GpuProbeResult, probe_gpus
from safety import SafetyScanResult, scan_directory

__all__ = [
    "DEFAULT_IMAGE",
    "ContainerJobRunner",
    "InsufficientVramError",
    "JobRunConfig",
    "JobRunResult",
    "OutputArtifact",
    "PhaseTimings",
    "RequirementsValidationError",
    "RunnerConfig",
    "RunnerError",
    "SafetyViolationError",
    "UnsafeArchiveError",
    "check_docker_socket_access",
    "cleanup_orphan_containers",
    "collect_checkpoint_artifacts",
    "compute_output_artifacts",
    "resolve_safe_project_file",
    "safe_extract_archive",
    "validate_requirements_file",
]


class InsufficientVramError(RunnerError):
    """Raised when live NVML free VRAM is below the job's requested minimum."""

    def __init__(self, available_vram_mb: int, required_vram_mb: int, gpu_name: str) -> None:
        super().__init__(
            f"GPU '{gpu_name}' has {available_vram_mb} MB free VRAM, below job requirement {required_vram_mb} MB."
        )
        self.available_vram_mb = available_vram_mb
        self.required_vram_mb = required_vram_mb
        self.gpu_name = gpu_name


class SafetyViolationError(RunnerError):
    """Raised when the pre-flight AST/requirements filter rejects job files."""

    def __init__(self, scan_result: SafetyScanResult) -> None:
        summary = "; ".join(
            f"{v.file_path}:{v.line} [{v.rule}] {v.message}"
            for v in scan_result.violations[:5]
        )
        super().__init__(f"Pre-flight safety check failed: {summary}")
        self.scan_result = scan_result


@dataclass(frozen=True, slots=True)
class RunnerConfig:
    """Host isolation and resource-limit defaults for trainer containers."""

    image: str = DEFAULT_IMAGE
    mem_limit: str = "4g"
    pids_limit: int = 64
    shm_size: str = "512m"
    tmpfs_size: str = "256m"
    user: str = "10001:10001"
    default_timeout_seconds: float = 1800.0
    gpu_index: int = 0
    max_archive_bytes: int = DEFAULT_MAX_ARCHIVE_BYTES
    max_archive_files: int = DEFAULT_MAX_ARCHIVE_FILES
    nano_cpus: int = 4_000_000_000
    deps_mem_limit: str = "2g"
    deps_pids_limit: int = 128
    deps_nano_cpus: int = 2_000_000_000
    deps_timeout_seconds: float = 120.0
    pip_cache_dir: Path | None = None


@dataclass(frozen=True, slots=True)
class JobRunConfig:
    """Per-job input, output, resource, and runtime options."""

    job_id: str
    entry_file: str
    source_dir: Path | None = None
    archive_path: Path | None = None
    output_dir: Path | None = None
    min_vram_mb: int = 0
    timeout_seconds: float | None = None
    command_args: tuple[str, ...] = ()
    extra_env: dict[str, str] = field(default_factory=dict)
    run_safety_scan: bool = True
    gpu_index: int | None = None
    worker_id: str | None = None
    requirements_file: str | None = None
    training_mode: Literal["single", "distributed"] = "single"
    worker_rank: int = 0
    world_size: int = 1
    master_addr: str | None = None
    master_port: int | None = None
    ddp_backend: Literal["auto", "nccl", "gloo"] = "auto"
    ddp_interface: str | None = None
    advertise_host: str | None = None
    resume_file: Path | None = None


@dataclass(frozen=True, slots=True)
class OutputArtifact:
    """Digest and size metadata for a file produced in /workspace/output."""

    relative_path: str
    size_bytes: int
    sha256: str


@dataclass(frozen=True, slots=True)
class PhaseTimings:
    """Per-phase execution timings recorded in seconds."""

    t_download: float
    t_setup: float
    t_train: float
    t_upload: float


@dataclass(frozen=True, slots=True)
class JobRunResult:
    """Structured result emitted when a containerized training job finishes or stops."""

    job_id: str
    status: Literal["completed", "failed", "cancelled", "timed_out"]
    exit_code: int | None
    container_name: str
    logs: list[str]
    cuda_oom_detected: bool
    artifacts: list[OutputArtifact]
    timings: PhaseTimings
    error_message: str | None = None
    checkpoint_artifacts: list[OutputArtifact] = field(default_factory=list)


def is_checkpoint_artifact_path(relative_path: str) -> bool:
    """Return True if a relative output path belongs to the checkpoint convention."""
    return relative_path.startswith("checkpoints/") or Path(relative_path).name == "checkpoint_latest.pt"


def collect_checkpoint_artifacts(output_dir: Path) -> list[OutputArtifact]:
    """Collect saved checkpoint_latest.pt / checkpoints/*.pt files even after job failure."""
    resolved_root = output_dir.resolve()
    artifacts: list[OutputArtifact] = []
    if not resolved_root.exists():
        return artifacts
    candidates: list[Path] = []
    ckpt_dir = resolved_root / "checkpoints"
    if ckpt_dir.is_dir():
        candidates.extend(sorted(ckpt_dir.rglob("*.pt")))
    top_latest = resolved_root / "checkpoint_latest.pt"
    if top_latest.is_file():
        candidates.append(top_latest)

    seen: set[str] = set()
    for path in candidates:
        if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(resolved_root):
            continue
        rel = path.relative_to(resolved_root).as_posix()
        if rel in seen:
            continue
        seen.add(rel)
        sha256, size_bytes = compute_sha256_file(path)
        artifacts.append(OutputArtifact(relative_path=rel, size_bytes=size_bytes, sha256=sha256))
    return artifacts


def compute_output_artifacts(output_dir: Path) -> list[OutputArtifact]:
    """Compute SHA-256 digests and sizes for all regular files under output_dir."""
    resolved_root = output_dir.resolve()
    artifacts: list[OutputArtifact] = []
    if not resolved_root.exists():
        return artifacts
    for path in sorted(resolved_root.rglob("*")):
        if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(resolved_root):
            continue
        sha256, size_bytes = compute_sha256_file(path)
        artifacts.append(
            OutputArtifact(
                relative_path=path.relative_to(resolved_root).as_posix(),
                size_bytes=size_bytes,
                sha256=sha256,
            )
        )
    return artifacts


class ContainerJobRunner:
    """Runs isolated PyTorch GPU training jobs inside hardened Docker containers."""

    def __init__(
        self,
        config: RunnerConfig | None = None,
        docker_client: docker.DockerClient | None = None,
        *,
        gpu_probe: Callable[[], GpuProbeResult] = probe_gpus,
    ) -> None:
        self.config = config or RunnerConfig()
        self._executor = DockerContainerExecutor(docker_client=docker_client)
        self._gpu_probe = gpu_probe

    def _check_vram_headroom(self, min_vram_mb: int, gpu_index: int) -> None:
        probe = self._gpu_probe()
        if gpu_index < 0 or gpu_index >= len(probe.gpus):
            raise GpuProbeError(
                f"Requested GPU index {gpu_index}, but only {len(probe.gpus)} GPU(s) detected."
            )
        gpu = probe.gpus[gpu_index]
        if gpu.available_vram_mb < min_vram_mb:
            raise InsufficientVramError(gpu.available_vram_mb, min_vram_mb, gpu.gpu_name)

    def cancel(self) -> bool:
        """Thread-safe kill-switch immediately killing and removing the running container."""
        return self._executor.cancel()

    @classmethod
    def remove_tree_safe(
        cls,
        target_dir: Path | None,
        config: RunnerConfig | None = None,
        docker_client: docker.DockerClient | None = None,
    ) -> None:
        """Remove a workspace directory cleanly, handling nested UID-10001 directories."""
        cfg = config or RunnerConfig()
        remove_tree_safe(target_dir, image=cfg.image, user=cfg.user, docker_client=docker_client)

    def _cleanup_temp_root(self, temp_root: Path | None, extra_dirs: Sequence[Path] = ()) -> None:
        for extra in extra_dirs:
            self.remove_tree_safe(extra, self.config, self._executor.client)
        self.remove_tree_safe(temp_root, self.config, self._executor.client)

    def run(
        self,
        job: JobRunConfig,
        *,
        on_log: Callable[[str], None] | None = None,
        on_setup_log: Callable[[str], None] | None = None,
        stop_event: threading.Event | None = None,
    ) -> JobRunResult:
        """Stage workspace and dependencies, verify VRAM/safety, execute container, and hash outputs."""
        self._executor.reset_for_run(external_stop_event=stop_event)

        if job.archive_path is not None and job.source_dir is not None:
            raise RunnerError("JobRunConfig must supply either source_dir or archive_path, not both.")
        if job.archive_path is None and job.source_dir is None:
            raise RunnerError("JobRunConfig must supply source_dir or archive_path.")

        resume_file: Path | None = None
        if job.resume_file is not None:
            if job.resume_file.is_symlink() or not job.resume_file.is_file():
                raise RunnerError(f"Resume checkpoint must be a regular non-symlink file: {job.resume_file}")
            resume_file = job.resume_file.resolve()

        temp_root = Path(tempfile.mkdtemp(prefix=f"aether-job-{uuid4().hex[:8]}-"))
        os.chmod(temp_root, 0o700)
        caller_owns_output = job.output_dir is not None
        output_dir = job.output_dir.resolve() if job.output_dir is not None else (temp_root / "output")
        container_name = build_container_name(job.job_id, stage="train")
        t_download = t_setup = t_train = t_upload = 0.0

        def _cancelled(logs: list[str] | None = None) -> JobRunResult:
            return JobRunResult(
                job_id=job.job_id,
                status="cancelled",
                exit_code=None,
                container_name=container_name,
                logs=list(logs or ()),
                cuda_oom_detected=False,
                artifacts=[],
                timings=PhaseTimings(t_download, t_setup, t_train, t_upload),
                error_message="Job cancelled before completion.",
            )

        try:
            output_dir.mkdir(parents=True, exist_ok=True)
            os.chmod(output_dir, 0o777)
            checkpoint_dir = output_dir / "checkpoints"
            checkpoint_dir.mkdir(parents=True, exist_ok=True)
            os.chmod(checkpoint_dir, 0o777)

            if self._executor.is_cancelled():
                return _cancelled()

            dl_start = time.monotonic()
            input_dir = temp_root / "input"
            input_dir.mkdir(mode=0o755)
            if job.archive_path is not None:
                safe_extract_archive(
                    job.archive_path,
                    input_dir,
                    max_bytes=self.config.max_archive_bytes,
                    max_files=self.config.max_archive_files,
                )
            else:
                assert job.source_dir is not None
                if job.source_dir.is_symlink():
                    raise UnsafeArchiveError(f"Symlink is forbidden as staged source_dir: {job.source_dir}")
                copy_source_tree(job.source_dir, input_dir)
            ensure_world_readable_tree(input_dir)
            t_download = round(time.monotonic() - dl_start, 4)

            if self._executor.is_cancelled():
                return _cancelled()

            setup_start = time.monotonic()
            gpu_index = self.config.gpu_index if job.gpu_index is None else job.gpu_index
            self._check_vram_headroom(job.min_vram_mb, gpu_index)

            entry_rel = validate_entry_file(input_dir, job.entry_file)
            if job.run_safety_scan:
                scan_result = scan_directory(input_dir)
                if not scan_result.passed:
                    raise SafetyViolationError(scan_result)

            if self._executor.is_cancelled():
                t_setup = round(time.monotonic() - setup_start, 4)
                return _cancelled()

            ddp_env = (
                build_distributed_env(
                    world_size=job.world_size,
                    worker_rank=job.worker_rank,
                    master_addr=job.master_addr,
                    master_port=job.master_port,
                    ddp_backend=job.ddp_backend,
                    ddp_interface=job.ddp_interface,
                    advertise_host=job.advertise_host,
                )
                if job.training_mode == "distributed"
                else {}
            )
            base_labels = build_base_labels(job.job_id, job.worker_id)

            deps_limits = ContainerLimits(
                image=self.config.image,
                user=self.config.user,
                tmpfs_size=self.config.tmpfs_size,
                mem_limit=self.config.deps_mem_limit,
                nano_cpus=self.config.deps_nano_cpus,
                pids_limit=self.config.deps_pids_limit,
            )
            deps_dir, setup_logs, deps_failure, deps_container_name = stage_job_dependencies(
                job_id=job.job_id,
                requirements_file=job.requirements_file,
                input_dir=input_dir,
                temp_root=temp_root,
                limits=deps_limits,
                timeout_seconds=self.config.deps_timeout_seconds,
                base_labels=base_labels,
                executor=self._executor,
                on_setup_log=on_setup_log or on_log,
                pip_cache_dir=self.config.pip_cache_dir,
            )
            if deps_failure is not None:
                t_setup = round(time.monotonic() - setup_start, 4)
                return JobRunResult(
                    job_id=job.job_id,
                    status=deps_failure.status,
                    exit_code=deps_failure.exit_code,
                    container_name=deps_container_name,
                    logs=setup_logs,
                    cuda_oom_detected=False,
                    artifacts=[],
                    timings=PhaseTimings(t_download, t_setup, 0.0, 0.0),
                    error_message=deps_failure.error_message,
                )

            if self._executor.is_cancelled():
                t_setup = round(time.monotonic() - setup_start, 4)
                return _cancelled(setup_logs)

            train_limits = ContainerLimits(
                image=self.config.image,
                user=self.config.user,
                tmpfs_size=self.config.tmpfs_size,
                mem_limit=self.config.mem_limit,
                nano_cpus=self.config.nano_cpus,
                pids_limit=self.config.pids_limit,
            )
            train_create_kwargs = build_train_container_spec(
                TrainContainerSpec(
                    container_name=container_name,
                    entry_rel=entry_rel,
                    command_args=job.command_args,
                    input_dir=input_dir,
                    output_dir=output_dir,
                    deps_dir=deps_dir,
                    resume_file=resume_file,
                    gpu_index=gpu_index,
                    training_mode=job.training_mode,
                    ddp_env=ddp_env,
                    extra_env=job.extra_env,
                    limits=train_limits,
                    shm_size=self.config.shm_size,
                    labels={**base_labels, "aether.stage": "train"},
                )
            )
            timeout_seconds = (
                self.config.default_timeout_seconds
                if job.timeout_seconds is None
                else max(0.5, float(job.timeout_seconds))
            )
            t_setup = round(time.monotonic() - setup_start, 4)

            failure_formatter = (
                (
                    lambda exit_code, logs, oom: format_distributed_failure(
                        exit_code,
                        logs,
                        oom,
                        master_addr=job.master_addr,
                        master_port=job.master_port,
                    )
                )
                if job.training_mode == "distributed"
                else None
            )
            outcome = self._executor.run_container_lifecycle(
                create_kwargs=train_create_kwargs,
                container_name=container_name,
                timeout_seconds=timeout_seconds,
                stage_label="train",
                on_log=on_log,
                failure_formatter=failure_formatter,
            )
            t_train = outcome.elapsed_seconds
            if outcome.status == "cancelled" and not outcome.logs and setup_logs:
                combined_logs = setup_logs
            elif on_setup_log is None and setup_logs:
                combined_logs = [*setup_logs, *outcome.logs][:MAX_RETAINED_LOGS]
            else:
                combined_logs = outcome.logs

            upload_start = time.monotonic()
            artifacts = compute_output_artifacts(output_dir) if outcome.status == "completed" else []
            checkpoint_artifacts = (
                collect_checkpoint_artifacts(output_dir)
                if outcome.status in {"failed", "timed_out"}
                else []
            )
            t_upload = round(time.monotonic() - upload_start, 4)

            return JobRunResult(
                job_id=job.job_id,
                status=outcome.status,
                exit_code=outcome.exit_code,
                container_name=container_name,
                logs=combined_logs,
                cuda_oom_detected=outcome.cuda_oom_detected,
                artifacts=artifacts,
                timings=PhaseTimings(t_download, t_setup, t_train, t_upload),
                error_message=outcome.error_message,
                checkpoint_artifacts=checkpoint_artifacts,
            )
        finally:
            should_remove_owned_output = caller_owns_output and self._executor.is_cancelled()
            extra_cleanup = [output_dir] if should_remove_owned_output else []
            self._cleanup_temp_root(temp_root, extra_dirs=extra_cleanup)
