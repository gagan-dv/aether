"""Unified static safety, PEP 508 requirements, and archive path policy.

Pure Python stdlib module shared by both the FastAPI control plane (`backend/`)
and the Docker GPU worker (`worker/`). Keep zero third-party or runtime-specific
imports here so both services enforce identical rules.

IMPORTANT SECURITY BOUNDARY:
The AST and requirements scanners are fast UX pre-flight filters that provide
line-numbered feedback before approval/launch. They can be bypassed by obfuscated
Python and MUST NOT be treated as a sandbox. The authoritative execution boundary
remains Docker container hardening inside `worker/docker_launcher.py` and
`worker/runner.py`.
"""

from __future__ import annotations

import ast
from collections.abc import Callable
from dataclasses import dataclass
import io
import ipaddress
from pathlib import PurePosixPath
import re
from typing import BinaryIO, Literal
import zipfile

# Shared archive extension policy and overlay network CIDRs (Tailscale / Headscale RFC 6598 + ULA).
ZIP_ARCHIVE_SUFFIXES: tuple[str, ...] = (".zip",)
TAR_ARCHIVE_SUFFIXES: tuple[str, ...] = (".tar.gz", ".tgz", ".tar.bz2", ".tar.xz", ".tar")
SUPPORTED_ARCHIVE_SUFFIXES: tuple[str, ...] = (*ZIP_ARCHIVE_SUFFIXES, *TAR_ARCHIVE_SUFFIXES)

TAILSCALE_IPV4_NET = ipaddress.ip_network("100.64.0.0/10")
TAILSCALE_IPV6_NET = ipaddress.ip_network("fd7a:115c:a1e0::/48")

# ---------------------------------------------------------------------------
# AST Safety Scanner Rules
# ---------------------------------------------------------------------------

BLOCKED_MODULES: frozenset[str] = frozenset(
    {
        "subprocess",
        "socket",
        "ctypes",
        "http",
        "urllib",
        "requests",
        "httpx",
        "aiohttp",
        "urllib3",
        "ftplib",
        "telnetlib",
        "smtplib",
        "poplib",
        "imaplib",
        "webbrowser",
        "pty",
        "fcntl",
    }
)

BLOCKED_BUILTINS: frozenset[str] = frozenset({"eval", "exec", "__import__"})

BLOCKED_OS_ATTRS: frozenset[str] = frozenset(
    {
        "system",
        "popen",
        "fork",
        "forkpty",
        "execl",
        "execle",
        "execlp",
        "execlpe",
        "execv",
        "execve",
        "execvp",
        "execvpe",
        "spawnl",
        "spawnle",
        "spawnlp",
        "spawnlpe",
        "spawnv",
        "spawnve",
        "spawnvp",
        "spawnvpe",
    }
)

# ---------------------------------------------------------------------------
# Requirements.txt PEP 508 Policy Rules
# ---------------------------------------------------------------------------

MAX_REQUIREMENT_ENTRIES = 50
MAX_REQUIREMENT_LINE_LEN = 200
MAX_REQUIREMENTS_FILE_BYTES = 64 * 1024

FORBIDDEN_REQ_SUBSTRINGS: tuple[str, ...] = (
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

_URL_SCHEME_RE = re.compile(
    r"(?:^|[\s@])(?:git\+|hg\+|svn\+|bzr\+|https?://|ftp://|file://)|://",
    re.IGNORECASE,
)
_LOCAL_PATH_RE = re.compile(r"^(?:\./|\.\./|/|~/)")
_ARCHIVE_REF_RE = re.compile(r"(?:\.whl|\.tar\.gz|\.zip)(?:$|[#?\s])", re.IGNORECASE)
_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")

_PEP508_NAME_RE = r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?"
_PEP508_EXTRAS_RE = rf"(?:\[\s*{_PEP508_NAME_RE}(?:\s*,\s*{_PEP508_NAME_RE})*\s*\])?"
_PEP508_VER_RE = r"[A-Za-z0-9.*+_!-]+"
_PEP508_SPEC_RE = (
    rf"(?:\s*(?:===|==|~=|!=|<=|>=|<|>)\s*{_PEP508_VER_RE}"
    rf"(?:\s*,\s*(?:===|==|~=|!=|<=|>=|<|>)\s*{_PEP508_VER_RE})*)?"
)
VALID_REQUIREMENT_RE = re.compile(rf"^{_PEP508_NAME_RE}{_PEP508_EXTRAS_RE}{_PEP508_SPEC_RE}$")


@dataclass(frozen=True, slots=True)
class PolicyViolation:
    """One actionable static pre-flight finding with file and line location."""

    file_path: str
    line: int
    rule: str
    message: str

    def format_line(self) -> str:
        """Render the finding in stable `path:line: message` format."""
        return f"{self.file_path}:{self.line}: {self.message}"


# ---------------------------------------------------------------------------
# Path Classification & AST Scanning
# ---------------------------------------------------------------------------


def is_python_source_path(rel_path: str) -> bool:
    """Return True for non-pycache Python source paths."""
    posix = PurePosixPath(rel_path)
    return posix.suffix.lower() == ".py" and "__pycache__" not in posix.parts


def is_requirements_path(rel_path: str, *, requirements_file: str | None = None) -> bool:
    """Return True for declared requirements files or standard requirements*.txt manifests."""
    posix = PurePosixPath(rel_path)
    return (
        (requirements_file is not None and rel_path == requirements_file)
        or posix.name == "requirements.txt"
        or (posix.name.startswith("requirements") and posix.suffix.lower() == ".txt")
    )


class _PythonSafetyVisitor(ast.NodeVisitor):
    def __init__(self, file_path: str) -> None:
        self.file_path = file_path
        self.violations: list[PolicyViolation] = []
        self._os_aliases: set[str] = set()
        self._blocked_call_aliases: dict[str, str] = {}

    def _add(self, line: int, rule: str, message: str) -> None:
        self.violations.append(
            PolicyViolation(
                file_path=self.file_path,
                line=max(1, line),
                rule=rule,
                message=message,
            )
        )

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            root = alias.name.split(".")[0]
            bound_name = alias.asname or root
            if root in BLOCKED_MODULES:
                self._add(
                    node.lineno,
                    f"blocked_import:{root}",
                    f"Import of '{alias.name}' is blocked by pre-flight policy.",
                )
            elif (root == "os" and alias.name == "os") or root == "posix":
                self._os_aliases.add(bound_name)
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        module_name = node.module or ""
        root = module_name.split(".")[0]
        if root in BLOCKED_MODULES:
            self._add(
                node.lineno,
                f"blocked_import:{root}",
                f"Import from '{module_name}' is blocked by pre-flight policy.",
            )
        elif root in {"os", "posix"}:
            for alias in node.names:
                if alias.name in BLOCKED_OS_ATTRS:
                    bound = alias.asname or alias.name
                    self._blocked_call_aliases[bound] = f"{root}.{alias.name}"
                    self._add(
                        node.lineno,
                        f"blocked_import:{root}.{alias.name}",
                        f"Import of '{root}.{alias.name}' is blocked by pre-flight policy.",
                    )
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        if isinstance(func, ast.Name):
            if func.id in BLOCKED_BUILTINS:
                self._add(
                    node.lineno,
                    f"blocked_builtin:{func.id}",
                    f"Dynamic execution builtin '{func.id}()' is blocked by pre-flight policy.",
                )
            elif func.id in self._blocked_call_aliases:
                target = self._blocked_call_aliases[func.id]
                self._add(
                    node.lineno,
                    f"blocked_call:{target}",
                    f"Call to '{target}()' is blocked by pre-flight policy.",
                )
        elif isinstance(func, ast.Attribute):
            if (
                isinstance(func.value, ast.Name)
                and func.value.id in (self._os_aliases | {"os", "posix"})
                and func.attr in BLOCKED_OS_ATTRS
            ):
                self._add(
                    node.lineno,
                    f"blocked_call:os.{func.attr}",
                    f"Call to 'os.{func.attr}()' is blocked by pre-flight policy.",
                )
            elif (
                isinstance(func.value, ast.Name)
                and func.value.id == "importlib"
                and func.attr == "import_module"
            ):
                self._add(
                    node.lineno,
                    "blocked_call:importlib.import_module",
                    "Dynamic import via 'importlib.import_module()' is blocked by pre-flight policy.",
                )
        self.generic_visit(node)


def scan_python_source(source: str, file_path: str) -> list[PolicyViolation]:
    """Parse one Python source string and return all static safety violations."""
    try:
        tree = ast.parse(source, filename=file_path)
    except SyntaxError as exc:
        return [
            PolicyViolation(
                file_path=file_path,
                line=exc.lineno or 1,
                rule="syntax_error",
                message=f"Python syntax error: {exc.msg}",
            )
        ]

    visitor = _PythonSafetyVisitor(file_path=file_path)
    visitor.visit(tree)
    return visitor.violations


# ---------------------------------------------------------------------------
# Requirements.txt PEP 508 Parsing & Scanning
# ---------------------------------------------------------------------------


def validate_requirements_text(
    content: str,
    file_path: str = "requirements.txt",
) -> tuple[list[str], list[PolicyViolation]]:
    """Validate requirements text against strict PEP 508 rules.

    Returns `(accepted_entries, violations)` so pre-approval previews can report
    all findings while Stage-1 dependency staging fails closed on the first error.
    """
    entries: list[str] = []
    violations: list[PolicyViolation] = []
    limit_reported = False

    for line_no, raw_line in enumerate(content.splitlines(), start=1):
        if not raw_line.strip() or raw_line.lstrip().startswith("#"):
            continue
        if len(raw_line) > MAX_REQUIREMENT_LINE_LEN:
            violations.append(
                PolicyViolation(
                    file_path=file_path,
                    line=line_no,
                    rule="requirement_line_too_long",
                    message=f"Requirement line exceeds {MAX_REQUIREMENT_LINE_LEN} characters.",
                )
            )
            continue

        entry = raw_line.split("#", 1)[0].strip()
        if not entry:
            continue

        if any(token.startswith("-") for token in entry.split()):
            violations.append(
                PolicyViolation(
                    file_path=file_path,
                    line=line_no,
                    rule="blocked_requirement_option",
                    message=f"Unsupported pip option or flag in requirement line: '{entry}'.",
                )
            )
            continue

        lowered = entry.lower()
        if _URL_SCHEME_RE.search(entry) or "file:" in lowered:
            violations.append(
                PolicyViolation(
                    file_path=file_path,
                    line=line_no,
                    rule="blocked_requirement_url",
                    message=f"Non-PyPI URL or VCS reference is not allowed: '{entry}'.",
                )
            )
            continue

        if _LOCAL_PATH_RE.match(entry) or _ARCHIVE_REF_RE.search(entry):
            violations.append(
                PolicyViolation(
                    file_path=file_path,
                    line=line_no,
                    rule="blocked_requirement_path",
                    message=f"Local path or direct archive requirement is not allowed: '{entry}'.",
                )
            )
            continue

        forbidden_hit = next((tok for tok in FORBIDDEN_REQ_SUBSTRINGS if tok in lowered), None)
        if forbidden_hit is not None:
            violations.append(
                PolicyViolation(
                    file_path=file_path,
                    line=line_no,
                    rule="blocked_requirement_path",
                    message=f"URL, VCS, or local path reference '{forbidden_hit}' is forbidden: '{entry}'.",
                )
            )
            continue

        if not VALID_REQUIREMENT_RE.fullmatch(entry):
            violations.append(
                PolicyViolation(
                    file_path=file_path,
                    line=line_no,
                    rule="invalid_requirement_spec",
                    message=(
                        "Only standard PEP 508 package names, extras, and version "
                        f"specifiers are allowed: '{entry}'."
                    ),
                )
            )
            continue

        entries.append(entry)
        if len(entries) > MAX_REQUIREMENT_ENTRIES and not limit_reported:
            limit_reported = True
            violations.append(
                PolicyViolation(
                    file_path=file_path,
                    line=line_no,
                    rule="requirement_limit_exceeded",
                    message=f"Exceeds maximum of {MAX_REQUIREMENT_ENTRIES} package entries.",
                )
            )

    return entries, violations


def scan_requirements_text(
    content: str,
    file_path: str = "requirements.txt",
) -> list[PolicyViolation]:
    """Return all static PEP 508 policy violations for requirements.txt content."""
    _, violations = validate_requirements_text(content, file_path)
    return violations


# ---------------------------------------------------------------------------
# Archive POSIX Relative-Path & Entry Type Policy
# ---------------------------------------------------------------------------


def validate_relative_posix_path(
    raw_name: str,
    *,
    error_factory: Callable[[str], Exception] = ValueError,
    allow_root: bool = True,
) -> PurePosixPath:
    """Validate a workspace-relative POSIX path without drive prefixes or traversal segments."""
    if not raw_name or "\x00" in raw_name or "\\" in raw_name:
        raise error_factory(f"Invalid relative path: {raw_name!r}")
    if raw_name.startswith("/") or _DRIVE_PREFIX_RE.match(raw_name):
        raise error_factory(f"Absolute path is forbidden: {raw_name!r}")

    normalized = raw_name
    while normalized.startswith("./"):
        normalized = normalized[2:]
    normalized = normalized.rstrip("/")
    if normalized.startswith("/") or _DRIVE_PREFIX_RE.match(normalized):
        raise error_factory(f"Absolute path is forbidden: {raw_name!r}")
    if not normalized or normalized == ".":
        if allow_root:
            return PurePosixPath(".")
        raise error_factory(f"Relative path cannot be empty or '.': {raw_name!r}")

    posix = PurePosixPath(normalized)
    if posix.is_absolute() or any(part in {"..", ""} for part in posix.parts):
        raise error_factory(f"Path traversal segment is forbidden: {raw_name!r}")
    if not posix.parts or posix.parts == (".",):
        if allow_root:
            return PurePosixPath(".")
        raise error_factory(f"Relative path cannot be empty or '.': {raw_name!r}")
    return PurePosixPath(*[part for part in posix.parts if part != "."])


def validate_zip_entry_mode(
    filename: str,
    external_attr: int,
    *,
    error_factory: Callable[[str], Exception] = ValueError,
) -> None:
    """Reject zip symlinks and special non-regular/non-directory entry modes."""
    mode = (external_attr >> 16) & 0o170000
    if mode == 0o120000:
        raise error_factory(f"Symlink entry is forbidden in archive: {filename!r}")
    if mode not in {0, 0o100000, 0o040000}:
        raise error_factory(f"Unsupported special entry in archive: {filename!r}")


def detect_archive_format(
    filename: str,
    *,
    source: bytes | BinaryIO | None = None,
) -> Literal["zip", "tar"] | None:
    """Detect archive format consistently across backend preview and worker extraction."""
    lower_name = filename.strip().lower()
    if lower_name.endswith(ZIP_ARCHIVE_SUFFIXES):
        return "zip"
    if source is not None:
        if isinstance(source, (bytes, bytearray)):
            if zipfile.is_zipfile(io.BytesIO(source)):
                return "zip"
        else:
            pos = source.tell()
            try:
                if zipfile.is_zipfile(source):
                    return "zip"
            finally:
                source.seek(pos)
    if lower_name.endswith(TAR_ARCHIVE_SUFFIXES):
        return "tar"
    return None


def validate_tar_member(
    name: str,
    *,
    is_symlink: bool,
    is_hardlink: bool,
    is_regular: bool,
    is_dir: bool,
    error_factory: Callable[[str], Exception] = ValueError,
) -> None:
    """Reject tar symlinks, hardlinks, and special device/FIFO entries."""
    if is_symlink or is_hardlink:
        raise error_factory(f"Symlink or hardlink is forbidden in archive: {name!r}")
    if not (is_regular or is_dir):
        raise error_factory(f"Special tar entry is forbidden in archive: {name!r}")
