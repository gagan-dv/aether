"""Safe pre-approval archive inspection, bounded text previews, and AST safety scanning."""

from __future__ import annotations

import ast
import asyncio
from dataclasses import dataclass
import io
from pathlib import PurePosixPath
import re
import tarfile
from uuid import UUID
import zipfile

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.artifact import Artifact
from app.models.job import Job
from app.models.job_approval import JobApproval
from app.models.job_worker import JobWorker
from app.models.user import User
from app.models.worker import Worker
from app.schemas.jobs import ArchiveFileEntry, JobArchivePreviewResponse
from app.services.job_validation import JobServiceError
from app.services.storage_service import StorageService, StorageServiceError

MAX_LISTED_FILES = 200
MAX_PREVIEW_FILES = 15
MAX_PREVIEW_BYTES = 32_768
MAX_SCAN_BYTES_PER_FILE = 262_144
MAX_PREVIEW_ARCHIVE_BYTES = 64 * 1024 * 1024

TEXT_EXTENSIONS: frozenset[str] = frozenset(
    {".py", ".txt", ".md", ".json", ".yaml", ".yml", ".toml", ".cfg", ".ini", ".sh"}
)

# Mirrored from worker/safety.py so providers see static findings without importing Docker.
_BLOCKED_MODULES: frozenset[str] = frozenset(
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
_BLOCKED_BUILTINS: frozenset[str] = frozenset({"eval", "exec", "__import__"})
_BLOCKED_OS_ATTRS: frozenset[str] = frozenset(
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
_URL_SCHEME_RE = re.compile(
    r"(?:^|[\s@])(?:git\+|hg\+|svn\+|bzr\+|https?://|ftp://|file://)",
    re.IGNORECASE,
)
_PIP_OPTION_RE = re.compile(
    r"^(?:-e|--editable|-f|--find-links|-i|--index-url|--extra-index-url|-c|--constraint)\b",
    re.IGNORECASE,
)
_LOCAL_PATH_RE = re.compile(r"^(?:\./|\.\./|/|~/)")
_ARCHIVE_REF_RE = re.compile(r"(?:\.whl|\.tar\.gz|\.zip)(?:$|[#?\s])", re.IGNORECASE)


class _PythonSafetyVisitor(ast.NodeVisitor):
    def __init__(self, file_path: str) -> None:
        self.file_path = file_path
        self.warnings: list[tuple[str, int, str]] = []
        self._os_aliases: set[str] = set()
        self._blocked_call_aliases: dict[str, str] = {}

    def _add(self, line: int, message: str) -> None:
        lineno = max(1, line)
        self.warnings.append((self.file_path, lineno, f"{self.file_path}:{lineno}: {message}"))

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            root = alias.name.split(".")[0]
            bound_name = alias.asname or root
            if root in _BLOCKED_MODULES:
                self._add(node.lineno, f"Import of '{alias.name}' is blocked by pre-flight policy.")
            elif (root == "os" and alias.name == "os") or root == "posix":
                self._os_aliases.add(bound_name)
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        module_name = node.module or ""
        root = module_name.split(".")[0]
        if root in _BLOCKED_MODULES:
            self._add(node.lineno, f"Import from '{module_name}' is blocked by pre-flight policy.")
        elif root in {"os", "posix"}:
            for alias in node.names:
                if alias.name in _BLOCKED_OS_ATTRS:
                    bound = alias.asname or alias.name
                    self._blocked_call_aliases[bound] = f"{root}.{alias.name}"
                    self._add(
                        node.lineno,
                        f"Import of '{root}.{alias.name}' is blocked by pre-flight policy.",
                    )
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        if isinstance(func, ast.Name):
            if func.id in _BLOCKED_BUILTINS:
                self._add(
                    node.lineno,
                    f"Dynamic execution builtin '{func.id}()' is blocked by pre-flight policy.",
                )
            elif func.id in self._blocked_call_aliases:
                target = self._blocked_call_aliases[func.id]
                self._add(node.lineno, f"Call to '{target}()' is blocked by pre-flight policy.")
        elif isinstance(func, ast.Attribute):
            if (
                isinstance(func.value, ast.Name)
                and func.value.id in (self._os_aliases | {"os", "posix"})
                and func.attr in _BLOCKED_OS_ATTRS
            ):
                self._add(
                    node.lineno,
                    f"Call to 'os.{func.attr}()' is blocked by pre-flight policy.",
                )
            elif (
                isinstance(func.value, ast.Name)
                and func.value.id == "importlib"
                and func.attr == "import_module"
            ):
                self._add(
                    node.lineno,
                    "Dynamic import via 'importlib.import_module()' is blocked by pre-flight policy.",
                )
        self.generic_visit(node)


def _scan_python_text(source: str, file_path: str) -> list[tuple[str, int, str]]:
    try:
        tree = ast.parse(source, filename=file_path)
    except SyntaxError as exc:
        lineno = exc.lineno or 1
        return [(file_path, lineno, f"{file_path}:{lineno}: Python syntax error: {exc.msg}")]
    visitor = _PythonSafetyVisitor(file_path=file_path)
    visitor.visit(tree)
    return visitor.warnings


def _scan_requirements_text(content: str, file_path: str) -> list[tuple[str, int, str]]:
    warnings: list[tuple[str, int, str]] = []
    for lineno, raw_line in enumerate(content.splitlines(), start=1):
        stripped = raw_line.split("#", 1)[0].strip()
        if not stripped:
            continue
        if _PIP_OPTION_RE.match(stripped):
            warnings.append(
                (
                    file_path,
                    lineno,
                    f"{file_path}:{lineno}: Unsupported pip option or index override '{stripped}'.",
                )
            )
        elif _URL_SCHEME_RE.search(stripped):
            warnings.append(
                (
                    file_path,
                    lineno,
                    f"{file_path}:{lineno}: Non-PyPI URL or VCS reference '{stripped}'.",
                )
            )
        elif _LOCAL_PATH_RE.match(stripped) or _ARCHIVE_REF_RE.search(stripped):
            warnings.append(
                (
                    file_path,
                    lineno,
                    f"{file_path}:{lineno}: Local path or direct archive requirement '{stripped}'.",
                )
            )
    return warnings


def _normalize_member_path(raw_name: str) -> str:
    if "\x00" in raw_name or "\\" in raw_name:
        raise JobServiceError(
            status_code=422,
            message=f"Unsafe archive entry path '{raw_name}'.",
            code="INVALID_ARCHIVE_PATH",
        )
    clean_input = raw_name.strip()
    if clean_input.startswith("/") or re.match(r"^[A-Za-z]:", clean_input):
        raise JobServiceError(
            status_code=422,
            message=f"Unsafe archive entry path '{raw_name}'.",
            code="INVALID_ARCHIVE_PATH",
        )
    while clean_input.startswith("./"):
        clean_input = clean_input[2:]
    if clean_input.startswith("/"):
        raise JobServiceError(
            status_code=422,
            message=f"Unsafe archive entry path '{raw_name}'.",
            code="INVALID_ARCHIVE_PATH",
        )
    if not clean_input or clean_input == ".":
        return ""
    posix = PurePosixPath(clean_input)
    if posix.is_absolute() or any(part in {"..", ""} for part in posix.parts):
        raise JobServiceError(
            status_code=422,
            message=f"Archive entry '{raw_name}' contains forbidden traversal segments.",
            code="INVALID_ARCHIVE_PATH",
        )
    return posix.as_posix()


def _has_text_extension(path: str) -> bool:
    posix = PurePosixPath(path)
    return posix.suffix.lower() in TEXT_EXTENSIONS or posix.name.lower() == "requirements.txt"


def _decode_safe_utf8(raw_bytes: bytes, *, is_clipped: bool) -> str | None:
    if b"\x00" in raw_bytes:
        return None
    if not is_clipped:
        try:
            return raw_bytes.decode("utf-8")
        except UnicodeDecodeError:
            return None

    # Trim up to 3 trailing incomplete UTF-8 sequence bytes when clipped at buffer cap.
    for trim in range(0, min(4, len(raw_bytes) + 1)):
        candidate = raw_bytes[: len(raw_bytes) - trim] if trim else raw_bytes
        try:
            return candidate.decode("utf-8")
        except UnicodeDecodeError:
            continue
    return None


@dataclass(slots=True)
class _ParsedArchiveEntry:
    path: str
    size_bytes: int
    is_text: bool
    is_entry_file: bool
    preview_text: str | None = None
    truncated: bool = False
    warnings: list[tuple[str, int, str]] | None = None


def _read_zip_member_bounded(zf: zipfile.ZipFile, info: zipfile.ZipInfo, limit: int) -> bytes:
    with zf.open(info, "r") as handle:
        return handle.read(limit)


def _read_tar_member_bounded(tf: tarfile.TarFile, member: tarfile.TarInfo, limit: int) -> bytes:
    extracted = tf.extractfile(member)
    if extracted is None:
        return b""
    with extracted:
        return extracted.read(limit)


def _inspect_member_content(
    rel_path: str,
    reported_size: int,
    read_fn: object,
    *,
    entry_file: str,
    requirements_file: str | None,
) -> _ParsedArchiveEntry:
    ext_is_text = _has_text_extension(rel_path)
    is_python = PurePosixPath(rel_path).suffix.lower() == ".py" and "__pycache__" not in PurePosixPath(rel_path).parts
    is_req = (
        rel_path == requirements_file
        or PurePosixPath(rel_path).name == "requirements.txt"
        or (
            PurePosixPath(rel_path).name.startswith("requirements")
            and PurePosixPath(rel_path).suffix.lower() == ".txt"
        )
    )

    if not ext_is_text:
        return _ParsedArchiveEntry(
            path=rel_path,
            size_bytes=max(0, reported_size),
            is_text=False,
            is_entry_file=(rel_path == entry_file),
        )

    read_limit = MAX_SCAN_BYTES_PER_FILE if (is_python or is_req) else MAX_PREVIEW_BYTES
    raw = read_fn(read_limit + 1)  # type: ignore[operator]
    actual_size = max(reported_size, len(raw)) if len(raw) <= read_limit else max(reported_size, read_limit + 1)
    was_scan_clipped = len(raw) > read_limit
    full_for_scan = _decode_safe_utf8(raw[:read_limit], is_clipped=was_scan_clipped)
    if full_for_scan is None:
        return _ParsedArchiveEntry(
            path=rel_path,
            size_bytes=max(0, reported_size),
            is_text=False,
            is_entry_file=(rel_path == entry_file),
        )

    warnings: list[tuple[str, int, str]] = []
    if is_python:
        warnings.extend(_scan_python_text(full_for_scan, rel_path))
    elif is_req:
        warnings.extend(_scan_requirements_text(full_for_scan, rel_path))

    preview_truncated = actual_size > MAX_PREVIEW_BYTES or len(raw) > MAX_PREVIEW_BYTES
    if preview_truncated:
        prefix_text = _decode_safe_utf8(raw[:MAX_PREVIEW_BYTES], is_clipped=True)
        preview_text = (prefix_text or full_for_scan[:16000]) + "\n\n... [truncated — showing first 32 KB]"
    else:
        preview_text = full_for_scan

    return _ParsedArchiveEntry(
        path=rel_path,
        size_bytes=max(0, reported_size),
        is_text=True,
        is_entry_file=(rel_path == entry_file),
        preview_text=preview_text,
        truncated=preview_truncated,
        warnings=warnings or None,
    )


def _inspect_archive_bytes(
    archive_bytes: bytes,
    *,
    archive_filename: str,
    entry_file: str,
    requirements_file: str | None,
) -> tuple[int, list[ArchiveFileEntry], dict[str, str], list[str], list[str]]:
    raw_entries: list[_ParsedArchiveEntry] = []
    buf = io.BytesIO(archive_bytes)

    if archive_filename.lower().endswith(".zip") or zipfile.is_zipfile(io.BytesIO(archive_bytes)):
        try:
            with zipfile.ZipFile(buf, "r") as zf:
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    rel_path = _normalize_member_path(info.filename)
                    if not rel_path:
                        continue
                    raw_entries.append(
                        _inspect_member_content(
                            rel_path,
                            info.file_size,
                            lambda lim, _zf=zf, _info=info: _read_zip_member_bounded(_zf, _info, lim),
                            entry_file=entry_file,
                            requirements_file=requirements_file,
                        )
                    )
        except zipfile.BadZipFile as exc:
            raise JobServiceError(
                status_code=422,
                message="Uploaded input archive is corrupted or not a valid .zip bundle.",
                code="INVALID_ARCHIVE",
            ) from exc
    else:
        try:
            with tarfile.open(fileobj=buf, mode="r:*") as tf:
                for member in tf.getmembers():
                    if member.isdir():
                        continue
                    if member.issym() or member.islnk() or not member.isfile():
                        raise JobServiceError(
                            status_code=422,
                            message=f"Unsupported or unsafe tar link entry '{member.name}'.",
                            code="INVALID_ARCHIVE_PATH",
                        )
                    rel_path = _normalize_member_path(member.name)
                    if not rel_path:
                        continue
                    raw_entries.append(
                        _inspect_member_content(
                            rel_path,
                            member.size,
                            lambda lim, _tf=tf, _m=member: _read_tar_member_bounded(_tf, _m, lim),
                            entry_file=entry_file,
                            requirements_file=requirements_file,
                        )
                    )
        except tarfile.TarError as exc:
            raise JobServiceError(
                status_code=422,
                message="Uploaded input archive could not be unpacked cleanly.",
                code="INVALID_ARCHIVE",
            ) from exc

    def _sort_key(item: _ParsedArchiveEntry) -> tuple[int, str, str]:
        if item.path == entry_file:
            rank = 0
        elif requirements_file and item.path == requirements_file:
            rank = 1
        elif PurePosixPath(item.path).name == "requirements.txt":
            rank = 1
        else:
            rank = 2
        return (rank, item.path.lower(), item.path)

    raw_entries.sort(key=_sort_key)
    total_files = len(raw_entries)
    listed = raw_entries[:MAX_LISTED_FILES]

    files = [
        ArchiveFileEntry(
            path=item.path,
            size_bytes=item.size_bytes,
            is_text=item.is_text,
            is_entry_file=item.is_entry_file,
        )
        for item in listed
    ]

    previews: dict[str, str] = {}
    truncated_files: list[str] = []
    for item in listed:
        if not item.is_text or item.preview_text is None:
            continue
        if len(previews) >= MAX_PREVIEW_FILES:
            break
        previews[item.path] = item.preview_text
        if item.truncated:
            truncated_files.append(item.path)

    all_warnings: list[tuple[str, int, str]] = []
    for item in raw_entries:
        if item.warnings:
            all_warnings.extend(item.warnings)
    all_warnings.sort(key=lambda w: (w[0], w[1], w[2]))
    safety_warnings = [w[2] for w in all_warnings]
    return total_files, files, previews, truncated_files, safety_warnings


async def preview_job_archive(
    db: AsyncSession,
    current_user: User,
    job_id: UUID,
    *,
    storage: StorageService,
) -> JobArchivePreviewResponse:
    """Safely inspect uploaded job archive files and run AST safety checks before approval."""
    caller_user_id = current_user.user_id

    job = await db.scalar(select(Job).where(Job.job_id == job_id))
    if job is None:
        raise JobServiceError(status_code=404, message="Training job not found.", code="JOB_NOT_FOUND")

    is_sender = job.sender_user_id == caller_user_id
    has_approval = (
        await db.scalar(
            select(JobApproval.approval_id)
            .where(JobApproval.job_id == job.job_id, JobApproval.approver_user_id == caller_user_id)
            .limit(1)
        )
    ) is not None
    has_worker = (
        await db.scalar(
            select(JobWorker.job_worker_id)
            .join(Worker, Worker.worker_id == JobWorker.worker_id)
            .where(JobWorker.job_id == job.job_id, Worker.owner_user_id == caller_user_id)
            .limit(1)
        )
    ) is not None
    if not (is_sender or has_approval or has_worker):
        raise JobServiceError(status_code=404, message="Training job not found.", code="JOB_NOT_FOUND")

    input_artifact = await db.scalar(
        select(Artifact).where(
            Artifact.job_id == job.job_id,
            Artifact.artifact_type == "input_archive",
        )
    )
    if input_artifact is None:
        raise JobServiceError(
            status_code=409,
            message="Input archive has not been registered or is no longer available.",
            code="INPUT_ARCHIVE_NOT_READY",
        )

    storage_key = input_artifact.storage_key
    archive_filename = input_artifact.artifact_name
    entry_file = job.entry_file
    requirements_file = job.requirements_file
    max_preview_bytes = min(get_settings().max_archive_size_bytes, MAX_PREVIEW_ARCHIVE_BYTES)
    await db.rollback()

    try:
        archive_bytes = await asyncio.to_thread(
            storage.download_object_bytes,
            storage_key,
            max_size_bytes=max_preview_bytes,
        )
    except StorageServiceError as exc:
        if exc.status_code == 404:
            raise JobServiceError(
                status_code=409,
                message="Input archive has not been uploaded to storage yet.",
                code="INPUT_ARCHIVE_NOT_READY",
            ) from exc
        raise

    total_files, files, previews, truncated_files, safety_warnings = await asyncio.to_thread(
        _inspect_archive_bytes,
        archive_bytes,
        archive_filename=archive_filename,
        entry_file=entry_file,
        requirements_file=requirements_file,
    )

    return JobArchivePreviewResponse(
        job_id=str(job_id),
        archive_filename=archive_filename,
        total_files=total_files,
        files=files,
        previews=previews,
        truncated_files=truncated_files,
        safety_warnings=safety_warnings,
    )
