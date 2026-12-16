"""Safe pre-approval archive inspection, bounded text previews, and AST safety scanning."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import io
from pathlib import PurePosixPath
import tarfile
from uuid import UUID
import zipfile

from shared.aether_policy import (
    is_python_source_path,
    is_requirements_path,
    scan_python_source,
    scan_requirements_text,
    validate_relative_posix_path,
    validate_tar_member,
    validate_zip_entry_mode,
)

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

def _invalid_archive_path(message: str) -> JobServiceError:
    return JobServiceError(
        status_code=422,
        message=message,
        code="INVALID_ARCHIVE_PATH",
    )


def _normalize_member_path(raw_name: str) -> str:
    rel = validate_relative_posix_path(
        raw_name.strip(),
        error_factory=_invalid_archive_path,
        allow_root=True,
    )
    return "" if rel == PurePosixPath(".") else rel.as_posix()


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
    is_python = is_python_source_path(rel_path)
    is_req = is_requirements_path(rel_path, requirements_file=requirements_file)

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
        warnings.extend(
            (v.file_path, v.line, v.format_line())
            for v in scan_python_source(full_for_scan, rel_path)
        )
    elif is_req:
        warnings.extend(
            (v.file_path, v.line, v.format_line())
            for v in scan_requirements_text(full_for_scan, rel_path)
        )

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
                    validate_zip_entry_mode(
                        info.filename,
                        info.external_attr,
                        error_factory=_invalid_archive_path,
                    )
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
                    validate_tar_member(
                        member.name,
                        is_symlink=member.issym(),
                        is_hardlink=member.islnk(),
                        is_regular=member.isreg(),
                        is_dir=member.isdir(),
                        error_factory=_invalid_archive_path,
                    )
                    if member.isdir():
                        continue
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
