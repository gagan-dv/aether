"""Static pre-flight AST and requirements.txt safety filter for user training scripts.

IMPORTANT SECURITY BOUNDARY:
This scanner is strictly a fast UX pre-flight filter meant to give immediate,
line-numbered feedback before container startup. It can always be bypassed by
obfuscated Python code and MUST NOT be treated as a security sandbox.
The authoritative security boundary is Docker container hardening inside
`worker/runner.py` (`network_mode="none"`, non-root UID 10001, `cap_drop=["ALL"]`,
`no-new-privileges:true`, `read_only=True`, and cgroup CPU/RAM/PID/timeout limits).
"""

from __future__ import annotations

from dataclasses import dataclass
from importlib.util import find_spec
from pathlib import Path
import sys

if find_spec("shared") is None:
    _repo_root = Path(__file__).resolve().parents[1]
    if (_repo_root / "shared" / "aether_policy.py").is_file() and str(_repo_root) not in sys.path:
        sys.path.insert(0, str(_repo_root))

from shared.aether_policy import (  # noqa: E402
    BLOCKED_BUILTINS,
    BLOCKED_MODULES,
    BLOCKED_OS_ATTRS,
    PolicyViolation as SafetyViolation,
    is_python_source_path,
    is_requirements_path,
    scan_python_source,
    scan_requirements_text,
)

__all__ = [
    "BLOCKED_BUILTINS",
    "BLOCKED_MODULES",
    "BLOCKED_OS_ATTRS",
    "SafetyScanResult",
    "SafetyViolation",
    "scan_directory",
    "scan_python_source",
    "scan_requirements_text",
]


@dataclass(frozen=True, slots=True)
class SafetyScanResult:
    """Aggregated outcome of scanning a staged training workspace."""

    passed: bool
    violations: list[SafetyViolation]
    scanned_files: int


def scan_directory(root_dir: Path) -> SafetyScanResult:
    """Scan all Python files and requirements manifests under a directory."""
    resolved_root = root_dir.resolve()
    violations: list[SafetyViolation] = []
    scanned_files = 0

    for path in sorted(resolved_root.rglob("*")):
        if path.is_symlink() or not path.is_file() or "__pycache__" in path.parts:
            continue
        rel_path = path.relative_to(resolved_root).as_posix()

        if is_python_source_path(rel_path):
            scanned_files += 1
            text = path.read_text(encoding="utf-8", errors="replace")
            violations.extend(scan_python_source(text, rel_path))
        elif is_requirements_path(rel_path):
            scanned_files += 1
            text = path.read_text(encoding="utf-8", errors="replace")
            violations.extend(scan_requirements_text(text, rel_path))

    violations.sort(key=lambda item: (item.file_path, item.line, item.rule))
    return SafetyScanResult(
        passed=len(violations) == 0,
        violations=violations,
        scanned_files=scanned_files,
    )
