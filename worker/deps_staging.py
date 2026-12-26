"""Strict PEP 508 requirements validation and Stage-1 CPU-only wheel staging lifecycle."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from importlib.util import find_spec
import logging
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import subprocess
import sys
from typing import Any

if find_spec("shared") is None:
    _repo_root = Path(__file__).resolve().parents[1]
    if (_repo_root / "shared" / "aether_policy.py").is_file() and str(_repo_root) not in sys.path:
        sys.path.insert(0, str(_repo_root))

from shared.aether_policy import (  # noqa: E402
    MAX_REQUIREMENTS_FILE_BYTES,
    validate_relative_posix_path,
    validate_requirements_text,
)

from deps_prep import has_wheel_error_marker
from docker_launcher import (
    ContainerLimits,
    ContainerOutcome,
    DockerContainerExecutor,
    RunnerError,
    build_container_name,
)

logger = logging.getLogger("aether.deps_staging")
DEFAULT_PIP_WHEEL_CACHE_DIR = Path.home() / ".cache" / "aether" / "pip-wheels"
DEPS_PREP_SCRIPT_PATH = Path(__file__).resolve().with_name("deps_prep.py")
DEPS_PREP_CONTAINER_PATH = "/opt/aether/deps_prep.py"


def _parse_uid_gid(user: str) -> tuple[int, int] | None:
    parts = user.strip().split(":", 1)
    if len(parts) != 2:
        return None
    try:
        return int(parts[0]), int(parts[1])
    except ValueError:
        return None


def _is_shared_parent_dir(parent: Path) -> bool:
    shared_roots = {Path("/"), Path("/tmp"), Path("/var/tmp"), Path.home().resolve()}
    return parent.resolve() in shared_roots


def _ensure_private_cache_parent(parent: Path) -> None:
    """Enforce owner-only 0o700 permissions on the wheel cache parent directory."""
    if _is_shared_parent_dir(parent):
        raise RunnerError(
            f"Refusing to relax wheel cache permissions under shared directory '{parent}'. "
            "Place pip_cache_dir inside a private (0700) subdirectory or chown it to the container user."
        )
    parent_stat = parent.stat()
    if hasattr(os, "geteuid") and parent_stat.st_uid != os.geteuid():
        raise RunnerError(
            f"Pip wheel cache parent directory is not owned by the current user: {parent}"
        )
    if (stat.S_IMODE(parent_stat.st_mode) & 0o077) == 0:
        return
    try:
        os.chmod(parent, 0o700)
    except OSError as exc:
        raise RunnerError(
            f"Failed to enforce 0700 permissions on pip wheel cache parent '{parent}': {exc}"
        ) from exc
    if (stat.S_IMODE(parent.stat().st_mode) & 0o077) != 0:
        raise RunnerError(
            f"Pip wheel cache parent directory '{parent}' must not expose group/other permissions."
        )


def _grant_container_user_acl(target: Path, target_uid: int) -> None:
    """Grant scoped rwx access only to host owner and target_uid via POSIX ACL (zero other bits)."""
    setfacl_bin = shutil.which("setfacl")
    if setfacl_bin is None:
        raise RunnerError(
            f"Pip wheel cache '{target}' is not owned by UID {target_uid} and 'setfacl' is unavailable. "
            f"Run 'sudo chown -R {target_uid}:{target_uid} {target}' instead of using world-writable permissions."
        )
    host_uid = os.geteuid() if hasattr(os, "geteuid") else None
    if host_uid is not None:
        acl_spec = (
            f"u:{host_uid}:rwx,u:{target_uid}:rwx,m::rwx,"
            f"d:u:{host_uid}:rwx,d:u:{target_uid}:rwx,d:m::rwx"
        )
    else:
        acl_spec = f"u:{target_uid}:rwx,m::rwx,d:u:{target_uid}:rwx,d:m::rwx"
    try:
        os.chmod(target, 0o700)
        proc = subprocess.run(
            [setfacl_bin, "-m", acl_spec, str(target)],
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RunnerError(
            f"Failed to apply scoped ACL for UID {target_uid} on pip wheel cache '{target}': {exc}"
        ) from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "setfacl failed").strip()
        raise RunnerError(
            f"Cannot grant UID {target_uid} access to pip wheel cache '{target}' without 0777: {detail}"
        )


def ensure_pip_wheel_cache_dir(
    cache_dir: Path | None = None,
    *,
    user: str = "10001:10001",
) -> Path:
    """Ensure the persistent host pip wheel cache exists with fail-closed non-world-writable permissions."""
    target = (cache_dir or DEFAULT_PIP_WHEEL_CACHE_DIR).expanduser()
    if target.is_symlink():
        raise RunnerError(f"Pip wheel cache directory cannot be a symlink: {target}")
    if target.parent.exists() and _is_shared_parent_dir(target.parent) and not target.exists():
        raise RunnerError(
            f"Refusing to relax wheel cache permissions under shared directory '{target.parent}'. "
            "Place pip_cache_dir inside a private (0700) subdirectory or chown it to the container user."
        )
    target.mkdir(parents=True, exist_ok=True)
    target = target.resolve()
    if not target.is_dir():
        raise RunnerError(f"Pip wheel cache path is not a directory: {target}")

    parsed_ids = _parse_uid_gid(user)
    if parsed_ids is None:
        raise RunnerError(f"Invalid container user specification for pip wheel cache: {user!r}")
    target_uid, target_gid = parsed_ids

    st = target.stat()
    if st.st_uid == target_uid and st.st_gid == target_gid:
        return target
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        _ensure_private_cache_parent(target.parent)
        os.chown(target, target_uid, target_gid)
        os.chmod(target, 0o755)
        return target

    _ensure_private_cache_parent(target.parent)
    _grant_container_user_acl(target, target_uid)
    return target


class RequirementsValidationError(RunnerError, ValueError):
    """Raised when requirements_file violates path containment or static PEP 508 rules."""


def resolve_safe_project_file(
    project_root: Path,
    relative_path: str,
    *,
    label: str = "requirements_file",
) -> tuple[str, Path]:
    """Resolve a project-relative file path strictly inside project_root without symlinks."""
    rel = validate_relative_posix_path(
        relative_path,
        error_factory=lambda msg: RequirementsValidationError(f"Unsafe {label} path '{relative_path}': {msg}"),
    )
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
            raise RequirementsValidationError(f"Requirements file escapes project root: {path}")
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
    if path.stat().st_size > MAX_REQUIREMENTS_FILE_BYTES:
        raise RequirementsValidationError(
            f"Requirements file exceeds maximum size ({MAX_REQUIREMENTS_FILE_BYTES} bytes)."
        )

    text = path.read_text(encoding="utf-8")
    entries, violations = validate_requirements_text(text, path.name)
    if violations:
        raise RequirementsValidationError(violations[0].format_line())
    return entries


def format_deps_failure_message(
    exit_code: int,
    logs_snapshot: list[str],
    _oom_detected: bool,
) -> str:
    """Format actionable pip wheel error messages when Stage-1 dependency staging fails."""
    joined_logs = "\n".join(logs_snapshot[-12:])
    if has_wheel_error_marker(joined_logs):
        return (
            f"Dependency installation failed (exit code {exit_code}): "
            "requested package lacks a binary wheel compatible with --only-binary=:all:."
        )
    return f"Dependency installation failed with exit code {exit_code}."


@dataclass(frozen=True, slots=True)
class DepsContainerSpec:
    """Typed specification for building a CPU-only Stage-1 pip wheel installation container."""

    container_name: str
    req_rel: str
    input_dir: Path
    deps_dir: Path
    pip_cache_dir: Path
    limits: ContainerLimits
    labels: dict[str, str]


@dataclass(frozen=True, slots=True)
class DepsStageRequest:
    """Typed request for validating requirements and staging wheels into temp_root/deps."""

    job_id: str
    requirements_file: str | None
    input_dir: Path
    temp_root: Path
    limits: ContainerLimits
    timeout_seconds: float
    base_labels: dict[str, str]
    on_setup_log: Callable[[str], None] | None = None
    pip_cache_dir: Path | None = None


def build_deps_container_spec(spec: DepsContainerSpec) -> dict[str, Any]:
    """Build hardened CPU-only Stage-1 pip wheel installation container kwargs."""
    limits = spec.limits
    return {
        "image": limits.image,
        "name": spec.container_name,
        "command": ["python", DEPS_PREP_CONTAINER_PATH, f"/workspace/project/{spec.req_rel}"],
        "working_dir": "/workspace/project",
        "user": limits.user,
        "environment": {
            "PYTHONUNBUFFERED": "1",
            "HOME": "/tmp",
            "XDG_CACHE_HOME": "/tmp/.cache",
            "PIP_CACHE_DIR": "/pip-cache",
            "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        },
        "cap_drop": ["ALL"],
        "security_opt": ["no-new-privileges:true"],
        "read_only": True,
        "tmpfs": {"/tmp": f"rw,nosuid,nodev,size={limits.tmpfs_size}"},
        "volumes": {
            str(spec.input_dir): {"bind": "/workspace/project", "mode": "ro"},
            str(spec.deps_dir): {"bind": "/workspace/deps", "mode": "rw"},
            str(spec.pip_cache_dir): {"bind": "/pip-cache", "mode": "rw"},
            str(DEPS_PREP_SCRIPT_PATH): {"bind": DEPS_PREP_CONTAINER_PATH, "mode": "ro"},
        },
        "device_requests": None,
        "mem_limit": limits.mem_limit,
        "nano_cpus": limits.nano_cpus,
        "pids_limit": limits.pids_limit,
        "labels": spec.labels,
    }


def stage_job_dependencies(
    request: DepsStageRequest,
    *,
    executor: DockerContainerExecutor,
) -> tuple[Path | None, list[str], ContainerOutcome | None, str]:
    """Validate requirements_file and run ephemeral CPU-only Stage-1 wheel installation."""
    if not request.requirements_file or not request.requirements_file.strip():
        return None, [], None, ""

    req_rel, req_abs = resolve_safe_project_file(
        request.input_dir,
        request.requirements_file.strip(),
        label="requirements_file",
    )
    req_entries = validate_requirements_file(req_abs, project_root=request.input_dir)

    deps_dir = request.temp_root / "deps"
    deps_dir.mkdir(mode=0o777, exist_ok=True)
    os.chmod(deps_dir, 0o777)

    if not req_entries:
        return deps_dir, [], None, ""

    resolved_cache_dir = ensure_pip_wheel_cache_dir(request.pip_cache_dir, user=request.limits.user)
    deps_container_name = build_container_name(request.job_id, stage="deps")
    create_kwargs = build_deps_container_spec(
        DepsContainerSpec(
            container_name=deps_container_name,
            req_rel=req_rel,
            input_dir=request.input_dir,
            deps_dir=deps_dir,
            pip_cache_dir=resolved_cache_dir,
            limits=request.limits,
            labels={**request.base_labels, "aether.stage": "deps"},
        )
    )
    outcome = executor.run_container_lifecycle(
        create_kwargs=create_kwargs,
        container_name=deps_container_name,
        timeout_seconds=request.timeout_seconds,
        stage_label="deps",
        on_log=request.on_setup_log,
        failure_formatter=format_deps_failure_message,
    )
    if outcome.status != "completed":
        return deps_dir, outcome.logs, outcome, deps_container_name
    return deps_dir, outcome.logs, None, deps_container_name
