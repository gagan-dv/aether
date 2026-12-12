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

import ast
from dataclasses import dataclass
from pathlib import Path
import re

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

_URL_SCHEME_RE = re.compile(r"(?:^|[\s@])(?:git\+|hg\+|svn\+|bzr\+|https?://|ftp://|file://)", re.IGNORECASE)
_PIP_OPTION_RE = re.compile(
    r"^(?:-e|--editable|-f|--find-links|-i|--index-url|--extra-index-url|-c|--constraint)\b",
    re.IGNORECASE,
)
_LOCAL_PATH_RE = re.compile(r"^(?:\./|\.\./|/|~/)")
_ARCHIVE_REF_RE = re.compile(r"(?:\.whl|\.tar\.gz|\.zip)(?:$|[#?\s])", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class SafetyViolation:
    """One actionable static pre-flight finding with file and line location."""

    file_path: str
    line: int
    rule: str
    message: str


@dataclass(frozen=True, slots=True)
class SafetyScanResult:
    """Aggregated outcome of scanning a staged training workspace."""

    passed: bool
    violations: list[SafetyViolation]
    scanned_files: int


class _PythonSafetyVisitor(ast.NodeVisitor):
    def __init__(self, file_path: str) -> None:
        self.file_path = file_path
        self.violations: list[SafetyViolation] = []
        self._os_aliases: set[str] = set()
        self._blocked_call_aliases: dict[str, str] = {}

    def _add(self, line: int, rule: str, message: str) -> None:
        self.violations.append(
            SafetyViolation(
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
            elif root == "os" and alias.name == "os":
                self._os_aliases.add(bound_name)
            elif root == "posix":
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


def scan_python_source(source: str, file_path: str) -> list[SafetyViolation]:
    """Parse one Python source string and return all static safety violations."""
    try:
        tree = ast.parse(source, filename=file_path)
    except SyntaxError as exc:
        return [
            SafetyViolation(
                file_path=file_path,
                line=exc.lineno or 1,
                rule="syntax_error",
                message=f"Python syntax error: {exc.msg}",
            )
        ]

    visitor = _PythonSafetyVisitor(file_path=file_path)
    visitor.visit(tree)
    return visitor.violations


def scan_requirements_text(
    content: str,
    file_path: str = "requirements.txt",
) -> list[SafetyViolation]:
    """Check requirements.txt lines for non-PyPI URLs, VCS refs, local paths, and pip flags."""
    violations: list[SafetyViolation] = []
    for line_no, raw_line in enumerate(content.splitlines(), start=1):
        stripped = raw_line.split("#", 1)[0].strip()
        if not stripped:
            continue

        if _PIP_OPTION_RE.match(stripped):
            violations.append(
                SafetyViolation(
                    file_path=file_path,
                    line=line_no,
                    rule="blocked_requirement_option",
                    message=f"Unsupported pip option or index override in requirement line: '{stripped}'.",
                )
            )
            continue

        if _URL_SCHEME_RE.search(stripped):
            violations.append(
                SafetyViolation(
                    file_path=file_path,
                    line=line_no,
                    rule="blocked_requirement_url",
                    message=f"Non-PyPI URL or VCS reference is not allowed: '{stripped}'.",
                )
            )
            continue

        if _LOCAL_PATH_RE.match(stripped) or _ARCHIVE_REF_RE.search(stripped):
            violations.append(
                SafetyViolation(
                    file_path=file_path,
                    line=line_no,
                    rule="blocked_requirement_path",
                    message=f"Local path or direct archive requirement is not allowed: '{stripped}'.",
                )
            )

    return violations


def scan_directory(root_dir: Path) -> SafetyScanResult:
    """Scan all Python files and requirements manifests under a directory."""
    resolved_root = root_dir.resolve()
    violations: list[SafetyViolation] = []
    scanned_files = 0

    for path in sorted(resolved_root.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        rel_path = path.relative_to(resolved_root).as_posix()

        if path.suffix == ".py":
            scanned_files += 1
            text = path.read_text(encoding="utf-8", errors="replace")
            violations.extend(scan_python_source(text, rel_path))
        elif path.name == "requirements.txt" or (
            path.name.startswith("requirements") and path.suffix == ".txt"
        ):
            scanned_files += 1
            text = path.read_text(encoding="utf-8", errors="replace")
            violations.extend(scan_requirements_text(text, rel_path))

    violations.sort(key=lambda item: (item.file_path, item.line, item.rule))
    return SafetyScanResult(
        passed=len(violations) == 0,
        violations=violations,
        scanned_files=scanned_files,
    )
