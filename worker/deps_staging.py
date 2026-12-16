"""Strict PEP 508 requirements validation and Stage-1 CPU-only wheel staging lifecycle."""

from __future__ import annotations

from collections.abc import Callable
import logging
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
from typing import Any

from deps_prep import has_wheel_error_marker
from docker_launcher import (
    ContainerOutcome,
    DockerContainerExecutor,
    RunnerError,
    build_container_name,
)

logger = logging.getLogger("aether.deps_staging")
DEFAULT_PIP_WHEEL_CACHE_DIR = Path.home() / ".cache" / "aether" / "pip-wheels"
DEPS_PREP_SCRIPT_PATH = Path(__file__).resolve().with_name("deps_prep.py")
DEPS_PREP_CONTAINER_PATH = "/opt/aether/deps_prep.py"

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


def validate_relative_posix_path(
    raw_name: str,
    *,
    error_factory: Callable[[str], Exception] = ValueError,
) -> PurePosixPath:
    """Validate a workspace-relative POSIX path without drive prefixes or traversal segments."""
    if not raw_name or "\x00" in raw_name or "\\" in raw_name:
        raise error_factory(f"Invalid relative path: {raw_name!r}")
    if raw_name.startswith("/") or re.match(r"^[A-Za-z]:", raw_name):
        raise error_factory(f"Absolute path is forbidden: {raw_name!r}")

    normalized = raw_name.rstrip("/")
    if not normalized:
        return PurePosixPath(".")

    posix = PurePosixPath(normalized)
    if posix.is_absolute() or any(part in {"..", ""} for part in posix.parts):
        raise error_factory(f"Path traversal segment is forbidden: {raw_name!r}")
    if posix.parts == (".",):
        return posix
    return PurePosixPath(*[part for part in posix.parts if part != "."])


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


def build_deps_container_spec(
    *,
    image: str,
    container_name: str,
    req_rel: str,
    input_dir: Path,
    deps_dir: Path,
    pip_cache_dir: Path,
    user: str,
    tmpfs_size: str,
    mem_limit: str,
    nano_cpus: int,
    pids_limit: int,
    labels: dict[str, str],
) -> dict[str, Any]:
    """Build hardened CPU-only Stage-1 pip wheel installation container kwargs."""
    return {
        "image": image,
        "name": container_name,
        "command": ["python", DEPS_PREP_CONTAINER_PATH, f"/workspace/project/{req_rel}"],
        "working_dir": "/workspace/project",
        "user": user,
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
        "tmpfs": {"/tmp": f"rw,nosuid,nodev,size={tmpfs_size}"},
        "volumes": {
            str(input_dir): {"bind": "/workspace/project", "mode": "ro"},
            str(deps_dir): {"bind": "/workspace/deps", "mode": "rw"},
            str(pip_cache_dir): {"bind": "/pip-cache", "mode": "rw"},
            str(DEPS_PREP_SCRIPT_PATH): {"bind": DEPS_PREP_CONTAINER_PATH, "mode": "ro"},
        },
        "device_requests": None,
        "mem_limit": mem_limit,
        "nano_cpus": nano_cpus,
        "pids_limit": pids_limit,
        "labels": labels,
    }


def stage_job_dependencies(
    *,
    executor: DockerContainerExecutor,
    job_id: str,
    requirements_file: str | None,
    input_dir: Path,
    temp_root: Path,
    image: str,
    user: str,
    tmpfs_size: str,
    mem_limit: str,
    nano_cpus: int,
    pids_limit: int,
    timeout_seconds: float,
    base_labels: dict[str, str],
    on_setup_log: Callable[[str], None] | None,
    pip_cache_dir: Path | None = None,
) -> tuple[Path | None, list[str], ContainerOutcome | None, str]:
    """Validate requirements_file and run ephemeral CPU-only Stage-1 wheel installation."""
    if not requirements_file or not requirements_file.strip():
        return None, [], None, ""

    req_rel, req_abs = resolve_safe_project_file(
        input_dir,
        requirements_file.strip(),
        label="requirements_file",
    )
    req_entries = validate_requirements_file(req_abs, project_root=input_dir)

    deps_dir = temp_root / "deps"
    deps_dir.mkdir(mode=0o777, exist_ok=True)
    os.chmod(deps_dir, 0o777)

    if not req_entries:
        return deps_dir, [], None, ""

    resolved_cache_dir = ensure_pip_wheel_cache_dir(pip_cache_dir, user=user)
    deps_container_name = build_container_name(job_id, stage="deps")
    create_kwargs = build_deps_container_spec(
        image=image,
        container_name=deps_container_name,
        req_rel=req_rel,
        input_dir=input_dir,
        deps_dir=deps_dir,
        pip_cache_dir=resolved_cache_dir,
        user=user,
        tmpfs_size=tmpfs_size,
        mem_limit=mem_limit,
        nano_cpus=nano_cpus,
        pids_limit=pids_limit,
        labels={**base_labels, "aether.stage": "deps"},
    )
    outcome = executor.run_container_lifecycle(
        create_kwargs=create_kwargs,
        container_name=deps_container_name,
        timeout_seconds=timeout_seconds,
        stage_label="deps",
        on_log=on_setup_log,
        failure_formatter=format_deps_failure_message,
    )
    if outcome.status != "completed":
        return deps_dir, outcome.logs, outcome, deps_container_name
    return deps_dir, outcome.logs, None, deps_container_name
