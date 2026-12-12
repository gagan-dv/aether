"""Hardened Docker GPU execution runner for Aether single-GPU and DDP training jobs."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
import hashlib
import logging
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import tarfile
import tempfile
import threading
import time
from typing import Any, Literal
from uuid import uuid4
import zipfile

import docker
from docker.errors import APIError, DockerException, NotFound
from docker.models.containers import Container
from docker.types import DeviceRequest
from requests.exceptions import RequestException

from gpu_probe import GpuProbeError, probe_gpus
from safety import SafetyScanResult, scan_directory

logger = logging.getLogger("aether.runner")
DEFAULT_IMAGE = "aether-trainer:latest"
_CHUNK_SIZE = 64 * 1024
_DEFAULT_MAX_ARCHIVE_BYTES = 2 * 1024 * 1024 * 1024
_DEFAULT_MAX_ARCHIVE_FILES = 10_000
_MAX_RETAINED_LOGS = 5_000
_MAX_REQUIREMENT_ENTRIES = 50
_MAX_REQUIREMENT_LINE_LEN = 200
_MAX_REQUIREMENTS_FILE_BYTES = 64 * 1024
_FORBIDDEN_REQ_SUBSTRINGS = (
    "http://",
    "https://",
    "git+",
    "hg+",
    "svn+",
    "bzr+",
    "file:",
    "://",
    "@",
    "/",
    "./",
    "../",
    "~",
    "\\",
)
_PEP508_NAME_RE = r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?"
_PEP508_EXTRAS_RE = rf"(?:\[\s*{_PEP508_NAME_RE}(?:\s*,\s*{_PEP508_NAME_RE})*\s*\])?"
_PEP508_VER_RE = r"[A-Za-z0-9.*+_!-]+"
_PEP508_SPEC_RE = rf"(?:\s*(?:===|==|~=|!=|<=|>=|<|>)\s*{_PEP508_VER_RE}(?:\s*,\s*(?:===|==|~=|!=|<=|>=|<|>)\s*{_PEP508_VER_RE})*)?"
_VALID_REQUIREMENT_RE = re.compile(rf"^{_PEP508_NAME_RE}{_PEP508_EXTRAS_RE}{_PEP508_SPEC_RE}$")
_OOM_PATTERN = re.compile(
    r"(?:cuda\s+out\s+of\s+memory|outofmemoryerror|cublas_status_alloc_failed)",
    re.IGNORECASE,
)
_WHEEL_ERROR_MARKERS = (
    "only-binary",
    "no matching distribution found",
    "could not find a version that satisfies",
)
_DEPS_PREP_SCRIPT = """
import json
import subprocess
import sys

req_path = sys.argv[1]
dry = subprocess.run(
    [
        sys.executable, "-m", "pip", "install",
        "--dry-run", "--quiet", "--report", "/tmp/pip-report.json",
        "--break-system-packages", "--no-cache-dir", "--disable-pip-version-check",
        "--only-binary=:all:", "-r", req_path,
    ],
    capture_output=True,
    text=True,
)
if dry.returncode != 0:
    msg = (dry.stderr or dry.stdout or "pip dependency resolution failed").strip()
    print(msg, file=sys.stderr, flush=True)
    lower = msg.lower()
    if (
        "only-binary" in lower
        or "no matching distribution" in lower
        or "could not find a version" in lower
    ):
        print(
            "AETHER_HINT: Package lacks a compatible binary wheel (.whl) under --only-binary=:all:.",
            file=sys.stderr,
            flush=True,
        )
    sys.exit(dry.returncode)

with open("/tmp/pip-report.json", encoding="utf-8") as handle:
    report = json.load(handle)

pins = [
    f"{item['metadata']['name']}=={item['metadata']['version']}"
    for item in report.get("install", [])
    if isinstance(item, dict) and isinstance(item.get("metadata"), dict)
]
if not pins:
    print("[deps] All requirements already satisfied by base trainer image.", flush=True)
    sys.exit(0)

with open("/tmp/resolved-requirements.txt", "w", encoding="utf-8") as handle:
    handle.write("\\n".join(pins) + "\\n")

print(f"[deps] Installing {len(pins)} wheel(s): {', '.join(pins)}", flush=True)
inst = subprocess.run(
    [
        sys.executable, "-m", "pip", "install",
        "--no-cache-dir", "--disable-pip-version-check",
        "--only-binary=:all:", "--no-deps",
        "--target", "/workspace/deps",
        "-r", "/tmp/resolved-requirements.txt",
    ],
    check=False,
)
sys.exit(inst.returncode)
""".strip()


class RunnerError(RuntimeError):
    """Base error raised by the hardened Docker job runner."""


class InsufficientVramError(RunnerError):
    """Raised when live NVML free VRAM is below the job's requested minimum."""

    def __init__(self, available_vram_mb: int, required_vram_mb: int, gpu_name: str) -> None:
        super().__init__(
            f"GPU '{gpu_name}' has {available_vram_mb} MB free VRAM, below job requirement {required_vram_mb} MB."
        )
        self.available_vram_mb = available_vram_mb
        self.required_vram_mb = required_vram_mb
        self.gpu_name = gpu_name


class UnsafeArchiveError(RunnerError):
    """Raised when an archive contains path traversal, symlinks, or unsafe entries."""


class SafetyViolationError(RunnerError):
    """Raised when the pre-flight AST/requirements filter rejects job files."""

    def __init__(self, scan_result: SafetyScanResult) -> None:
        summary = "; ".join(
            f"{v.file_path}:{v.line} [{v.rule}] {v.message}"
            for v in scan_result.violations[:5]
        )
        super().__init__(f"Pre-flight safety check failed: {summary}")
        self.scan_result = scan_result


class RequirementsValidationError(RunnerError, ValueError):
    """Raised when requirements_file violates path containment or static PEP 508 rules."""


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
    max_archive_bytes: int = _DEFAULT_MAX_ARCHIVE_BYTES
    max_archive_files: int = _DEFAULT_MAX_ARCHIVE_FILES
    nano_cpus: int = 4_000_000_000
    deps_mem_limit: str = "2g"
    deps_pids_limit: int = 128
    deps_nano_cpus: int = 2_000_000_000
    deps_timeout_seconds: float = 120.0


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
    download_fn: Callable[[Path], None] | None = None
    upload_fn: Callable[[list[OutputArtifact], Path], None] | None = None
    worker_id: str | None = None
    requirements_file: str | None = None
    training_mode: Literal["single", "distributed"] = "single"
    worker_rank: int = 0
    world_size: int = 1
    master_addr: str | None = None
    master_port: int | None = None
    ddp_backend: Literal["auto", "nccl", "gloo"] = "auto"
    ddp_interface: str | None = None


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


def _validate_relative_member_path(raw_name: str) -> PurePosixPath:
    if not raw_name or "\x00" in raw_name or "\\" in raw_name:
        raise UnsafeArchiveError(f"Invalid archive member path: {raw_name!r}")
    if raw_name.startswith("/") or re.match(r"^[A-Za-z]:", raw_name):
        raise UnsafeArchiveError(f"Absolute archive member path is forbidden: {raw_name!r}")

    normalized = raw_name.rstrip("/")
    if not normalized:
        return PurePosixPath(".")

    posix = PurePosixPath(normalized)
    if posix.is_absolute() or any(part in {"..", ""} for part in posix.parts):
        raise UnsafeArchiveError(f"Path traversal segment is forbidden: {raw_name!r}")
    if posix.parts == (".",):
        return posix
    return PurePosixPath(*[part for part in posix.parts if part != "."])


def _ensure_safe_destination(dest_root: Path, rel_path: PurePosixPath) -> Path:
    target = (dest_root / Path(*rel_path.parts)).resolve()
    if target != dest_root and not target.is_relative_to(dest_root):
        raise UnsafeArchiveError(f"Archive member escapes destination root: {rel_path}")

    current = dest_root
    for part in rel_path.parts:
        current = current / part
        if current.exists() and current.is_symlink():
            raise UnsafeArchiveError(f"Existing symlink in extraction path: {current}")
    return target


def _safe_extract_zip(
    archive_path: Path,
    dest_root: Path,
    max_bytes: int,
    max_files: int,
) -> None:
    total_written = 0
    file_count = 0

    with zipfile.ZipFile(archive_path, "r") as zf:
        for info in zf.infolist():
            mode = (info.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                raise UnsafeArchiveError(f"Symlink entry is forbidden in archive: {info.filename!r}")
            if mode not in {0, 0o100000, 0o040000}:
                raise UnsafeArchiveError(f"Unsupported special entry in archive: {info.filename!r}")

            rel_path = _validate_relative_member_path(info.filename)
            if rel_path == PurePosixPath("."):
                continue

            target = _ensure_safe_destination(dest_root, rel_path)
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue

            file_count += 1
            if file_count > max_files:
                raise UnsafeArchiveError(f"Archive exceeds maximum file limit ({max_files}).")

            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, target.open("wb") as dst:
                while chunk := src.read(_CHUNK_SIZE):
                    total_written += len(chunk)
                    if total_written > max_bytes:
                        raise UnsafeArchiveError(
                            f"Archive exceeds maximum uncompressed size limit ({max_bytes} bytes)."
                        )
                    dst.write(chunk)


def _safe_extract_tar(
    archive_path: Path,
    dest_root: Path,
    max_bytes: int,
    max_files: int,
) -> None:
    total_written = 0
    file_count = 0

    with tarfile.open(archive_path, "r:*") as tf:
        for member in tf.getmembers():
            if member.issym() or member.islnk():
                raise UnsafeArchiveError(f"Symlink or hardlink is forbidden in archive: {member.name!r}")
            if not (member.isreg() or member.isdir()):
                raise UnsafeArchiveError(f"Special tar entry is forbidden in archive: {member.name!r}")

            rel_path = _validate_relative_member_path(member.name)
            if rel_path == PurePosixPath("."):
                continue

            target = _ensure_safe_destination(dest_root, rel_path)
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue

            file_count += 1
            if file_count > max_files:
                raise UnsafeArchiveError(f"Archive exceeds maximum file limit ({max_files}).")

            target.parent.mkdir(parents=True, exist_ok=True)
            src = tf.extractfile(member)
            if src is None:
                continue
            with src, target.open("wb") as dst:
                while chunk := src.read(_CHUNK_SIZE):
                    total_written += len(chunk)
                    if total_written > max_bytes:
                        raise UnsafeArchiveError(
                            f"Archive exceeds maximum uncompressed size limit ({max_bytes} bytes)."
                        )
                    dst.write(chunk)


def safe_extract_archive(
    archive_path: Path,
    dest_dir: Path,
    *,
    max_bytes: int = _DEFAULT_MAX_ARCHIVE_BYTES,
    max_files: int = _DEFAULT_MAX_ARCHIVE_FILES,
) -> None:
    """Safely extract .zip or .tar* archive while blocking traversal, symlinks, and bombs."""
    dest_root = dest_dir.resolve()
    dest_root.mkdir(parents=True, exist_ok=True)

    lower_name = archive_path.name.lower()
    if lower_name.endswith(".zip"):
        _safe_extract_zip(archive_path, dest_root, max_bytes, max_files)
        return
    if lower_name.endswith((".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tar.xz")):
        _safe_extract_tar(archive_path, dest_root, max_bytes, max_files)
        return
    raise UnsafeArchiveError(f"Unsupported archive format: {archive_path.name}")


def compute_output_artifacts(output_dir: Path) -> list[OutputArtifact]:
    """Compute SHA-256 digests and sizes for all regular files under output_dir."""
    resolved_root = output_dir.resolve()
    artifacts: list[OutputArtifact] = []
    if not resolved_root.exists():
        return artifacts

    for path in sorted(resolved_root.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        if not path.resolve().is_relative_to(resolved_root):
            continue

        digest = hashlib.sha256()
        size_bytes = 0
        with path.open("rb") as handle:
            while chunk := handle.read(_CHUNK_SIZE):
                digest.update(chunk)
                size_bytes += len(chunk)

        artifacts.append(
            OutputArtifact(
                relative_path=path.relative_to(resolved_root).as_posix(),
                size_bytes=size_bytes,
                sha256=digest.hexdigest(),
            )
        )
    return artifacts


def _copy_source_tree(source_dir: Path, input_dir: Path) -> None:
    resolved_src = source_dir.resolve()
    for path in resolved_src.rglob("*"):
        if path.is_symlink():
            raise UnsafeArchiveError(f"Symlink is forbidden inside staged source tree: {path}")
    shutil.copytree(resolved_src, input_dir, dirs_exist_ok=True, symlinks=False)


def _ensure_world_readable_tree(root: Path) -> None:
    os.chmod(root, 0o755)
    for current_root, dir_names, file_names in os.walk(root):
        base = Path(current_root)
        for d in dir_names:
            os.chmod(base / d, 0o755)
        for f in file_names:
            target = base / f
            mode = target.stat().st_mode
            is_exec = bool(mode & stat.S_IXUSR)
            os.chmod(target, 0o755 if is_exec else 0o644)


def _validate_entry_file(input_dir: Path, entry_file: str) -> str:
    rel = _validate_relative_member_path(entry_file)
    if rel == PurePosixPath("."):
        raise RunnerError("entry_file cannot be empty.")
    target = (input_dir / Path(*rel.parts)).resolve()
    resolved_input = input_dir.resolve()
    if not target.is_relative_to(resolved_input) or not target.is_file():
        raise RunnerError(f"Entry file not found in job input workspace: {entry_file}")
    return rel.as_posix()


def resolve_safe_project_file(
    project_root: Path,
    relative_path: str,
    *,
    label: str = "requirements_file",
) -> tuple[str, Path]:
    """Resolve a project-relative file path strictly inside project_root without symlinks."""
    try:
        rel = _validate_relative_member_path(relative_path)
    except UnsafeArchiveError as exc:
        raise RequirementsValidationError(f"Unsafe {label} path '{relative_path}': {exc}") from exc
    if rel == PurePosixPath("."):
        raise RequirementsValidationError(f"{label} cannot be empty.")

    resolved_root = project_root.resolve()
    current = project_root
    for part in rel.parts:
        current = current / part
        if current.is_symlink():
            raise RequirementsValidationError(
                f"Symlink segment is forbidden in {label} path: '{relative_path}'."
            )

    resolved_target = current.resolve()
    if resolved_target == resolved_root or not resolved_target.is_relative_to(resolved_root):
        raise RequirementsValidationError(
            f"{label} escapes extracted project root: '{relative_path}'."
        )
    if not resolved_target.is_file():
        raise RequirementsValidationError(
            f"{label} not found inside extracted project root: '{relative_path}'."
        )
    return rel.as_posix(), resolved_target


def validate_requirements_file(
    path: Path,
    *,
    project_root: Path | None = None,
) -> list[str]:
    """Validate requirements.txt strictly to safe PEP 508 PyPI names/extras/version specs."""
    if path.is_symlink():
        raise RequirementsValidationError(f"Requirements file cannot be a symlink: {path}")

    if project_root is not None:
        resolved_root = project_root.resolve()
        resolved_path = path.resolve()
        if resolved_path == resolved_root or not resolved_path.is_relative_to(resolved_root):
            raise RequirementsValidationError(
                f"Requirements file escapes project root: {path}"
            )
        rel_parts = resolved_path.relative_to(resolved_root).parts
        cur = project_root
        for part in rel_parts:
            cur = cur / part
            if cur.is_symlink():
                raise RequirementsValidationError(
                    f"Requirements path contains forbidden symlink: {cur}"
                )

    if not path.is_file():
        raise RequirementsValidationError(f"Requirements file not found: {path}")
    if path.stat().st_size > _MAX_REQUIREMENTS_FILE_BYTES:
        raise RequirementsValidationError(
            f"Requirements file exceeds maximum size ({_MAX_REQUIREMENTS_FILE_BYTES} bytes)."
        )

    text = path.read_text(encoding="utf-8")
    entries: list[str] = []

    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        if not raw_line.strip() or raw_line.lstrip().startswith("#"):
            continue
        if len(raw_line) > _MAX_REQUIREMENT_LINE_LEN:
            raise RequirementsValidationError(
                f"{path.name}:{line_no}: requirement line exceeds {_MAX_REQUIREMENT_LINE_LEN} characters."
            )

        entry = raw_line.split("#", 1)[0].strip()
        if not entry:
            continue

        tokens = entry.split()
        if any(token.startswith("-") for token in tokens):
            raise RequirementsValidationError(
                f"{path.name}:{line_no}: pip option/flag is forbidden: '{entry}'."
            )

        lowered = entry.lower()
        for forbidden in _FORBIDDEN_REQ_SUBSTRINGS:
            if forbidden in lowered:
                raise RequirementsValidationError(
                    f"{path.name}:{line_no}: URL, VCS, or local path reference '{forbidden}' is forbidden: '{entry}'."
                )

        if not _VALID_REQUIREMENT_RE.fullmatch(entry):
            raise RequirementsValidationError(
                f"{path.name}:{line_no}: only standard PEP 508 package names, extras, and version specifiers are allowed: '{entry}'."
            )

        entries.append(entry)
        if len(entries) > _MAX_REQUIREMENT_ENTRIES:
            raise RequirementsValidationError(
                f"{path.name}: exceeds maximum of {_MAX_REQUIREMENT_ENTRIES} package entries."
            )

    return entries


def cleanup_orphan_containers(
    docker_client: docker.DockerClient | None = None,
    *,
    worker_id: str | None = None,
) -> int:
    """Best-effort sweep of lingering aether.managed=true containers on worker startup."""
    labels = ["aether.managed=true"]
    if worker_id:
        labels.append(f"aether.worker_id={worker_id}")
    try:
        client = docker_client or docker.from_env()
        rows = client.api.containers(
            all=True,
            filters={"label": labels},
        )
    except (DockerException, RequestException, OSError) as exc:
        logger.warning("Unable to sweep orphan Aether containers: %s", exc)
        return 0

    removed = 0
    for row in rows:
        cid = str(row.get("Id") or "")
        if not cid:
            continue
        try:
            client.api.kill(cid)
        except (APIError, DockerException, RequestException):
            pass
        try:
            client.api.remove_container(cid, force=True)
            removed += 1
        except NotFound:
            pass
        except (APIError, DockerException, RequestException) as exc:
            logger.warning("Failed to remove orphan container %s: %s", cid, exc)
    return removed


class ContainerJobRunner:
    """Runs isolated PyTorch GPU training jobs inside hardened Docker containers."""

    def __init__(
        self,
        config: RunnerConfig | None = None,
        docker_client: docker.DockerClient | None = None,
    ) -> None:
        self.config = config or RunnerConfig()
        try:
            self._client = docker_client or docker.from_env()
        except (DockerException, RequestException, OSError) as exc:
            raise RunnerError(f"Docker daemon is unavailable: {exc}") from exc
        self._lock = threading.Lock()
        self._remove_lock = threading.Lock()
        self._logs_lock = threading.Lock()
        self._cancel_event = threading.Event()
        self._cancel_requested = False
        self._active_container: Container | None = None
        self._active_container_id: str | None = None
        self._active_temp_root: Path | None = None
        self._active_log_stream: Any = None

    def _close_active_log_stream(self) -> None:
        with self._lock:
            stream = self._active_log_stream
            self._active_log_stream = None
        if stream is not None and hasattr(stream, "close"):
            try:
                stream.close()
            except Exception:
                pass

    def _check_vram_headroom(self, min_vram_mb: int, gpu_index: int) -> None:
        probe = probe_gpus()
        if gpu_index < 0 or gpu_index >= len(probe.gpus):
            raise GpuProbeError(
                f"Requested GPU index {gpu_index}, but only {len(probe.gpus)} GPU(s) detected."
            )
        gpu = probe.gpus[gpu_index]
        if gpu.available_vram_mb < min_vram_mb:
            raise InsufficientVramError(gpu.available_vram_mb, min_vram_mb, gpu.gpu_name)

    def _force_kill_and_remove(self, container: Container) -> None:
        container_id = container.id
        self._close_active_log_stream()
        with self._remove_lock:
            try:
                container.kill()
            except (APIError, DockerException, RequestException):
                pass
            try:
                container.remove(force=True)
            except NotFound:
                return
            except (APIError, DockerException, RequestException):
                pass

            if not container_id:
                return

            deadline = time.monotonic() + 3.0
            while True:
                try:
                    info = self._client.api.inspect_container(container_id)
                except NotFound:
                    return
                except (APIError, DockerException, RequestException) as exc:
                    raise RunnerError(
                        f"Unable to verify removal of container {container_id}: {exc}"
                    ) from exc

                state = info.get("State") or {}
                if time.monotonic() >= deadline:
                    raise RunnerError(
                        f"Orphaned container still exists after cleanup: {container_id} "
                        f"(status={state.get('Status')})"
                    )
                if state.get("Status") != "removing":
                    try:
                        self._client.api.remove_container(container_id, force=True)
                    except NotFound:
                        return
                    except (APIError, DockerException, RequestException):
                        pass
                time.sleep(0.05)

    def cancel(self) -> bool:
        """Thread-safe kill-switch immediately killing and removing the running container."""
        with self._lock:
            self._cancel_requested = True
            container = self._active_container

        self._close_active_log_stream()
        if container is None:
            self._cancel_event.set()
            return False

        try:
            self._force_kill_and_remove(container)
        finally:
            self._cancel_event.set()
            with self._lock:
                if self._active_container is container:
                    self._active_container = None
                    self._active_container_id = None
        return True

    @classmethod
    def remove_tree_safe(
        cls,
        target_dir: Path | None,
        config: RunnerConfig | None = None,
        docker_client: docker.DockerClient | None = None,
    ) -> None:
        """Remove a workspace directory, using a UID-matched helper container if UID 10001 locked subdirs."""
        if target_dir is None or not target_dir.exists():
            return
        try:
            shutil.rmtree(target_dir)
            return
        except PermissionError:
            pass
        except OSError:
            pass

        cfg = config or RunnerConfig()
        cleanup_targets = [target_dir / "output", target_dir / "deps", target_dir]
        client = docker_client
        if client is None:
            try:
                client = docker.from_env()
            except (DockerException, RequestException, OSError):
                client = None

        if client is not None:
            for candidate in cleanup_targets:
                if not candidate.exists():
                    continue
                try:
                    client.containers.run(
                        image=cfg.image,
                        command=["sh", "-c", "rm -rf /cleanup/* /cleanup/.[!.]* 2>/dev/null || true"],
                        user=cfg.user,
                        network_mode="none",
                        cap_drop=["ALL"],
                        security_opt=["no-new-privileges:true"],
                        read_only=True,
                        volumes={str(candidate): {"bind": "/cleanup", "mode": "rw"}},
                        remove=True,
                    )
                except (APIError, DockerException, RequestException, OSError):
                    pass
        shutil.rmtree(target_dir, ignore_errors=True)

    def _cleanup_temp_root(
        self,
        temp_root: Path | None,
        extra_dirs: Sequence[Path] = (),
    ) -> None:
        for extra in extra_dirs:
            self.remove_tree_safe(extra, self.config, self._client)
        self.remove_tree_safe(temp_root, self.config, self._client)

    def _build_container_name(self, job_id: str, stage: str | None = None) -> str:
        safe_id = re.sub(r"[^a-zA-Z0-9_.-]+", "-", job_id).strip("-") or "job"
        suffix = f"-{stage}" if stage else ""
        return f"aether-job-{safe_id[:28]}{suffix}-{uuid4().hex[:8]}"

    def _build_distributed_env(self, job: JobRunConfig) -> dict[str, str]:
        if job.world_size < 2:
            raise RunnerError(f"Distributed training requires world_size >= 2, got {job.world_size}.")
        if job.worker_rank < 0 or job.worker_rank >= job.world_size:
            raise RunnerError(
                f"Distributed worker_rank {job.worker_rank} out of bounds for world_size={job.world_size}."
            )
        master_addr = (job.master_addr or "").strip()
        if not master_addr:
            raise RunnerError("Distributed training requires a non-empty master_addr.")
        if job.master_port is None or job.master_port < 1 or job.master_port > 65535:
            raise RunnerError(f"Distributed training requires a valid master_port, got {job.master_port!r}.")

        raw_backend = (job.ddp_backend or "auto").strip().lower()
        if raw_backend == "auto":
            resolved_backend = "nccl"
        elif raw_backend in {"nccl", "gloo"}:
            resolved_backend = raw_backend
        else:
            raise RunnerError(f"Unsupported DDP backend: {job.ddp_backend!r}")

        env: dict[str, str] = {
            "MASTER_ADDR": master_addr,
            "MASTER_PORT": str(job.master_port),
            "WORLD_SIZE": str(job.world_size),
            "RANK": str(job.worker_rank),
            "LOCAL_RANK": "0",
            "AETHER_DDP_BACKEND": resolved_backend,
            "NCCL_IB_DISABLE": "1",
            "NCCL_P2P_DISABLE": "0",
        }
        iface = (job.ddp_interface or "").strip() or None
        is_loopback = master_addr in {"127.0.0.1", "localhost"}
        if iface is not None:
            env["NCCL_SOCKET_IFNAME"] = iface
            env["GLOO_SOCKET_IFNAME"] = iface
        else:
            if not is_loopback:
                env["NCCL_SOCKET_IFNAME"] = "^docker0,lo"
            else:
                env["GLOO_SOCKET_IFNAME"] = "lo"
        return env

    def _run_container_lifecycle(
        self,
        *,
        create_kwargs: dict[str, Any],
        container_name: str,
        timeout_seconds: float,
        stage_label: str,
        on_log: Callable[[str], None] | None,
    ) -> tuple[Literal["completed", "failed", "cancelled", "timed_out"], int | None, list[str], bool, str | None, float]:
        logs: list[str] = []
        oom_flag = [False]
        container: Container | None = None

        try:
            try:
                container = self._client.containers.create(**create_kwargs)
            except (DockerException, RequestException, OSError) as exc:
                raise RunnerError(f"Failed to create Docker {stage_label} container: {exc}") from exc

            with self._lock:
                if self._cancel_requested:
                    self._force_kill_and_remove(container)
                    container = None
                    return "cancelled", None, [], False, f"Job cancelled before {stage_label} container start.", 0.0
                self._active_container = container
                self._active_container_id = container.id

            try:
                container.start()
            except NotFound:
                if self._cancel_requested or self._cancel_event.is_set():
                    container = None
                    return "cancelled", None, [], False, f"Job cancelled before {stage_label} container start.", 0.0
                raise RunnerError(f"Container vanished before start: {container_name}")
            except (DockerException, RequestException, OSError) as exc:
                raise RunnerError(f"Failed to start Docker {stage_label} container: {exc}") from exc

            run_start = time.monotonic()
            log_thread = threading.Thread(
                target=self._stream_container_logs,
                args=(container, logs, oom_flag, on_log),
                daemon=True,
            )
            log_thread.start()

            wait_result: dict[str, object] = {}
            wait_done = threading.Event()

            def _wait_container() -> None:
                try:
                    assert container is not None
                    wait_result["res"] = container.wait()
                except (APIError, DockerException, RequestException) as exc:
                    wait_result["err"] = exc
                finally:
                    wait_done.set()

            wait_thread = threading.Thread(target=_wait_container, daemon=True)
            wait_thread.start()

            deadline = run_start + timeout_seconds
            timed_out = False
            cancelled = False

            while not wait_done.wait(timeout=0.1):
                if self._cancel_event.is_set() or self._cancel_requested:
                    cancelled = True
                    break
                if time.monotonic() >= deadline:
                    timed_out = True
                    try:
                        self._force_kill_and_remove(container)
                    except RunnerError:
                        pass
                    break

            wait_thread.join(timeout=5.0)
            self._close_active_log_stream()
            log_thread.join(timeout=5.0)
            elapsed = round(time.monotonic() - run_start, 4)

            with self._logs_lock:
                logs_snapshot = list(logs)
                oom_detected = oom_flag[0]

            if cancelled or self._cancel_requested or self._cancel_event.is_set():
                return "cancelled", None, logs_snapshot, oom_detected, "Job terminated by kill-switch.", elapsed
            if timed_out:
                return (
                    "timed_out",
                    None,
                    logs_snapshot,
                    oom_detected,
                    f"{stage_label.capitalize()} exceeded execution timeout ({timeout_seconds:.1f}s).",
                    elapsed,
                )
            if wait_result.get("err") is not None:
                return (
                    "failed",
                    None,
                    logs_snapshot,
                    oom_detected,
                    f"Docker daemon error while waiting for container: {wait_result['err']}",
                    elapsed,
                )

            res_payload = wait_result.get("res")
            exit_code = int(res_payload.get("StatusCode", -1)) if isinstance(res_payload, dict) else -1
            if exit_code == 0:
                return "completed", exit_code, logs_snapshot, oom_detected, None, elapsed

            if oom_detected:
                err_msg = "CUDA out of memory inside trainer container."
            elif stage_label == "deps":
                joined_logs = "\n".join(logs_snapshot[-12:])
                if any(marker in joined_logs.lower() for marker in _WHEEL_ERROR_MARKERS):
                    err_msg = (
                        f"Dependency installation failed (exit code {exit_code}): "
                        "requested package lacks a binary wheel compatible with --only-binary=:all:."
                    )
                else:
                    err_msg = f"Dependency installation failed with exit code {exit_code}."
            else:
                err_msg = f"Container exited with status code {exit_code}."
            return "failed", exit_code, logs_snapshot, oom_detected, err_msg, elapsed
        finally:
            if container is not None:
                try:
                    self._force_kill_and_remove(container)
                except (RunnerError, DockerException, RequestException, OSError):
                    pass
            with self._lock:
                self._active_container = None
                self._active_container_id = None

    def _stream_container_logs(
        self,
        container: Container,
        logs: list[str],
        oom_flag: list[bool],
        on_log: Callable[[str], None] | None,
    ) -> None:
        pending = ""
        stream: Any = None
        try:
            stream = container.logs(stream=True, follow=True, stdout=True, stderr=True)
            with self._lock:
                self._active_log_stream = stream
            for chunk in stream:
                text = chunk.decode("utf-8", errors="replace").replace("\r\n", "\n")
                pending += text
                while "\n" in pending:
                    line, pending = pending.split("\n", 1)
                    with self._logs_lock:
                        if _OOM_PATTERN.search(line):
                            oom_flag[0] = True
                        if len(logs) < _MAX_RETAINED_LOGS:
                            logs.append(line)
                    if on_log is not None:
                        on_log(line)
        except (APIError, DockerException, RequestException, OSError, ValueError):
            pass
        finally:
            with self._lock:
                if self._active_log_stream is stream:
                    self._active_log_stream = None
            if stream is not None and hasattr(stream, "close"):
                try:
                    stream.close()
                except Exception:
                    pass
            if pending:
                with self._logs_lock:
                    if _OOM_PATTERN.search(pending):
                        oom_flag[0] = True
                    if len(logs) < _MAX_RETAINED_LOGS:
                        logs.append(pending)
                if on_log is not None:
                    on_log(pending)

    def run(
        self,
        job: JobRunConfig,
        *,
        on_log: Callable[[str], None] | None = None,
        on_setup_log: Callable[[str], None] | None = None,
    ) -> JobRunResult:
        """Stage input workspace and dependencies, verify VRAM/safety, execute container, and hash outputs."""
        with self._lock:
            self._cancel_requested = False
            self._cancel_event.clear()
            self._active_container = None
            self._active_container_id = None

        temp_root = Path(tempfile.mkdtemp(prefix=f"aether-job-{uuid4().hex[:8]}-"))
        os.chmod(temp_root, 0o700)
        input_dir = temp_root / "input"
        input_dir.mkdir(mode=0o755)
        deps_dir: Path | None = None

        caller_owns_output = job.output_dir is not None
        output_dir = job.output_dir.resolve() if job.output_dir is not None else (temp_root / "output")
        output_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(output_dir, 0o777)

        with self._lock:
            self._active_temp_root = temp_root

        container_name = self._build_container_name(job.job_id, stage="train")
        t_download = 0.0
        t_setup = 0.0
        t_train = 0.0
        t_upload = 0.0
        setup_logs: list[str] = []

        try:
            dl_start = time.monotonic()
            if job.download_fn is not None:
                job.download_fn(input_dir)
            if job.archive_path is not None:
                safe_extract_archive(
                    job.archive_path,
                    input_dir,
                    max_bytes=self.config.max_archive_bytes,
                    max_files=self.config.max_archive_files,
                )
            elif job.source_dir is not None:
                _copy_source_tree(job.source_dir, input_dir)
            elif job.download_fn is None:
                raise RunnerError("JobRunConfig must supply source_dir, archive_path, or download_fn.")

            _ensure_world_readable_tree(input_dir)
            t_download = round(time.monotonic() - dl_start, 4)

            setup_start = time.monotonic()
            gpu_index = self.config.gpu_index if job.gpu_index is None else job.gpu_index
            self._check_vram_headroom(job.min_vram_mb, gpu_index)

            entry_rel = _validate_entry_file(input_dir, job.entry_file)
            if job.run_safety_scan:
                scan_result = scan_directory(input_dir)
                if not scan_result.passed:
                    raise SafetyViolationError(scan_result)

            # Validate requirements_file strictly before creating any prep or training container.
            req_rel: str | None = None
            req_entries: list[str] = []
            if job.requirements_file and job.requirements_file.strip():
                req_rel, req_abs = resolve_safe_project_file(
                    input_dir,
                    job.requirements_file.strip(),
                    label="requirements_file",
                )
                req_entries = validate_requirements_file(req_abs, project_root=input_dir)

            if job.training_mode == "distributed":
                ddp_env = self._build_distributed_env(job)
                network_mode = "host"
            elif job.training_mode == "single":
                ddp_env = {}
                network_mode = "none"
            else:
                raise RunnerError(f"Unsupported training_mode: {job.training_mode!r}")

            base_labels: dict[str, str] = {
                "aether.managed": "true",
                "aether.job_id": job.job_id,
            }
            if job.worker_id:
                base_labels["aether.worker_id"] = job.worker_id

            # Stage 1: Ephemeral CPU-only prep container for safe wheel staging into deps_dir.
            if req_rel is not None:
                deps_dir = temp_root / "deps"
                deps_dir.mkdir(mode=0o777, exist_ok=True)
                os.chmod(deps_dir, 0o777)

                if req_entries:
                    deps_container_name = self._build_container_name(job.job_id, stage="deps")
                    deps_labels = {**base_labels, "aether.stage": "deps"}
                    deps_env = {
                        "PYTHONUNBUFFERED": "1",
                        "HOME": "/tmp",
                        "XDG_CACHE_HOME": "/tmp/.cache",
                        "PIP_NO_CACHE_DIR": "1",
                        "PIP_DISABLE_PIP_VERSION_CHECK": "1",
                    }
                    deps_create_kwargs: dict[str, Any] = {
                        "image": self.config.image,
                        "name": deps_container_name,
                        "command": ["python", "-c", _DEPS_PREP_SCRIPT, f"/workspace/project/{req_rel}"],
                        "working_dir": "/workspace/project",
                        "user": self.config.user,
                        "environment": deps_env,
                        "cap_drop": ["ALL"],
                        "security_opt": ["no-new-privileges:true"],
                        "read_only": True,
                        "tmpfs": {"/tmp": f"rw,nosuid,nodev,size={self.config.tmpfs_size}"},
                        "volumes": {
                            str(input_dir): {"bind": "/workspace/project", "mode": "ro"},
                            str(deps_dir): {"bind": "/workspace/deps", "mode": "rw"},
                        },
                        "device_requests": None,
                        "mem_limit": self.config.deps_mem_limit,
                        "nano_cpus": self.config.deps_nano_cpus,
                        "pids_limit": self.config.deps_pids_limit,
                        "labels": deps_labels,
                    }
                    setup_sink = on_setup_log or on_log
                    (
                        deps_status,
                        deps_exit,
                        setup_logs,
                        _deps_oom,
                        deps_err,
                        _deps_elapsed,
                    ) = self._run_container_lifecycle(
                        create_kwargs=deps_create_kwargs,
                        container_name=deps_container_name,
                        timeout_seconds=self.config.deps_timeout_seconds,
                        stage_label="deps",
                        on_log=setup_sink,
                    )
                    if deps_status != "completed":
                        t_setup = round(time.monotonic() - setup_start, 4)
                        return JobRunResult(
                            job_id=job.job_id,
                            status=deps_status,
                            exit_code=deps_exit,
                            container_name=deps_container_name,
                            logs=setup_logs,
                            cuda_oom_detected=False,
                            artifacts=[],
                            timings=PhaseTimings(t_download, t_setup, 0.0, 0.0),
                            error_message=deps_err,
                        )

            env: dict[str, str] = {
                "PYTHONUNBUFFERED": "1",
                "PYTORCH_CUDA_ALLOC_CONF": "expandable_segments:True",
                "HOME": "/tmp",
                "XDG_CACHE_HOME": "/tmp/.cache",
                "TORCH_HOME": "/tmp/.cache/torch",
                "TRITON_CACHE_DIR": "/tmp/.cache/triton",
            }
            env.update(ddp_env)
            env.update(job.extra_env)
            if deps_dir is not None:
                existing_pp = env.get("PYTHONPATH", "").strip()
                env["PYTHONPATH"] = (
                    f"/workspace/deps:{existing_pp}" if existing_pp else "/workspace/deps"
                )

            volumes: dict[str, dict[str, str]] = {
                str(input_dir): {"bind": "/workspace/input", "mode": "ro"},
                str(output_dir): {"bind": "/workspace/output", "mode": "rw"},
            }
            if deps_dir is not None:
                volumes[str(deps_dir)] = {"bind": "/workspace/deps", "mode": "ro"}

            timeout_seconds = (
                self.config.default_timeout_seconds
                if job.timeout_seconds is None
                else max(0.5, float(job.timeout_seconds))
            )

            train_create_kwargs: dict[str, Any] = {
                "image": self.config.image,
                "name": container_name,
                "command": ["python", entry_rel, *job.command_args],
                "working_dir": "/workspace/input",
                "user": self.config.user,
                "environment": env,
                "network_mode": network_mode,
                "cap_drop": ["ALL"],
                "security_opt": ["no-new-privileges:true"],
                "read_only": True,
                "tmpfs": {"/tmp": f"rw,nosuid,nodev,size={self.config.tmpfs_size}"},
                "volumes": volumes,
                "device_requests": [DeviceRequest(device_ids=[str(gpu_index)], capabilities=[["gpu"]])],
                "mem_limit": self.config.mem_limit,
                "nano_cpus": self.config.nano_cpus,
                "pids_limit": self.config.pids_limit,
                "shm_size": self.config.shm_size,
                "labels": {**base_labels, "aether.stage": "train"},
            }
            t_setup = round(time.monotonic() - setup_start, 4)

            status, exit_code, train_logs, oom_detected, err_msg, t_train = (
                self._run_container_lifecycle(
                    create_kwargs=train_create_kwargs,
                    container_name=container_name,
                    timeout_seconds=timeout_seconds,
                    stage_label="train",
                    on_log=on_log,
                )
            )
            if status == "cancelled" and not train_logs and setup_logs:
                combined_logs = setup_logs
            elif on_setup_log is None and setup_logs:
                combined_logs = [*setup_logs, *train_logs][:_MAX_RETAINED_LOGS]
            else:
                combined_logs = train_logs

            upload_start = time.monotonic()
            artifacts = compute_output_artifacts(output_dir) if status == "completed" else []
            if status == "completed" and job.upload_fn is not None:
                job.upload_fn(artifacts, output_dir)
            t_upload = round(time.monotonic() - upload_start, 4)

            return JobRunResult(
                job_id=job.job_id,
                status=status,
                exit_code=exit_code,
                container_name=container_name,
                logs=combined_logs,
                cuda_oom_detected=oom_detected,
                artifacts=artifacts,
                timings=PhaseTimings(t_download, t_setup, t_train, t_upload),
                error_message=err_msg,
            )
        finally:
            with self._lock:
                self._active_temp_root = None
            should_remove_owned_output = caller_owns_output and (
                self._cancel_requested or self._cancel_event.is_set()
            )
            extra_cleanup: list[Path] = []
            if deps_dir is not None:
                extra_cleanup.append(deps_dir)
            if should_remove_owned_output:
                extra_cleanup.append(output_dir)
            self._cleanup_temp_root(temp_root, extra_dirs=extra_cleanup)
