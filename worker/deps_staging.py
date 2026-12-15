"""Strict PEP 508 requirements validation and Stage-1 CPU-only wheel staging lifecycle."""

from __future__ import annotations

from collections.abc import Callable
import os
from pathlib import Path, PurePosixPath
import re
from typing import Any

from docker_launcher import (
    ContainerOutcome,
    DockerContainerExecutor,
    RunnerError,
    build_container_name,
)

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
    if any(marker in joined_logs.lower() for marker in _WHEEL_ERROR_MARKERS):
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
        "command": ["python", "-c", _DEPS_PREP_SCRIPT, f"/workspace/project/{req_rel}"],
        "working_dir": "/workspace/project",
        "user": user,
        "environment": {
            "PYTHONUNBUFFERED": "1",
            "HOME": "/tmp",
            "XDG_CACHE_HOME": "/tmp/.cache",
            "PIP_NO_CACHE_DIR": "1",
            "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        },
        "cap_drop": ["ALL"],
        "security_opt": ["no-new-privileges:true"],
        "read_only": True,
        "tmpfs": {"/tmp": f"rw,nosuid,nodev,size={tmpfs_size}"},
        "volumes": {
            str(input_dir): {"bind": "/workspace/project", "mode": "ro"},
            str(deps_dir): {"bind": "/workspace/deps", "mode": "rw"},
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

    deps_container_name = build_container_name(job_id, stage="deps")
    create_kwargs = build_deps_container_spec(
        image=image,
        container_name=deps_container_name,
        req_rel=req_rel,
        input_dir=input_dir,
        deps_dir=deps_dir,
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
