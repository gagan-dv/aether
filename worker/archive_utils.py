"""Safe archive extraction, host workspace permissions, and output SHA-256 hashing."""

from __future__ import annotations

import hashlib
from importlib.util import find_spec
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import sys
import tarfile
import zipfile

import docker
from docker.errors import APIError, DockerException, ImageNotFound
from requests.exceptions import RequestException

from config import DEFAULT_TRAINER_IMAGE

if find_spec("shared") is None:
    _repo_root = Path(__file__).resolve().parents[1]
    if (_repo_root / "shared" / "aether_policy.py").is_file() and str(_repo_root) not in sys.path:
        sys.path.insert(0, str(_repo_root))

from shared.aether_policy import (  # noqa: E402
    detect_archive_format,
    validate_relative_posix_path,
    validate_tar_member,
    validate_zip_entry_mode,
)

from docker_launcher import RunnerError

CHUNK_SIZE = 64 * 1024
DEFAULT_MAX_ARCHIVE_BYTES = 2 * 1024 * 1024 * 1024
DEFAULT_MAX_ARCHIVE_FILES = 10_000


class UnsafeArchiveError(RunnerError):
    """Raised when an archive contains path traversal, symlinks, or unsafe entries."""


def ensure_safe_destination(dest_root: Path, rel_path: PurePosixPath) -> Path:
    """Resolve destination path inside dest_root and block intermediate symlinks."""
    target = (dest_root / Path(*rel_path.parts)).resolve()
    if target != dest_root and not target.is_relative_to(dest_root):
        raise UnsafeArchiveError(f"Archive member escapes destination root: {rel_path}")
    current = dest_root
    for part in rel_path.parts:
        current = current / part
        if current.is_symlink():
            raise UnsafeArchiveError(f"Existing symlink in extraction path: {current}")
    return target


def _safe_extract_zip(archive_path: Path, dest_root: Path, max_bytes: int, max_files: int) -> None:
    total_written = 0
    file_count = 0
    with zipfile.ZipFile(archive_path, "r") as zf:
        for info in zf.infolist():
            validate_zip_entry_mode(
                info.filename,
                info.external_attr,
                error_factory=UnsafeArchiveError,
            )
            rel_path = validate_relative_posix_path(info.filename, error_factory=UnsafeArchiveError)
            if rel_path == PurePosixPath("."):
                continue
            target = ensure_safe_destination(dest_root, rel_path)
            file_count += 1
            if file_count > max_files:
                raise UnsafeArchiveError(f"Archive exceeds maximum file limit ({max_files}).")
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, target.open("wb") as dst:
                while chunk := src.read(CHUNK_SIZE):
                    total_written += len(chunk)
                    if total_written > max_bytes:
                        raise UnsafeArchiveError(
                            f"Archive exceeds maximum uncompressed size limit ({max_bytes} bytes)."
                        )
                    dst.write(chunk)


def _safe_extract_tar(archive_path: Path, dest_root: Path, max_bytes: int, max_files: int) -> None:
    total_written = 0
    file_count = 0
    with tarfile.open(archive_path, "r:*") as tf:
        for member in tf.getmembers():
            validate_tar_member(
                member.name,
                is_symlink=member.issym(),
                is_hardlink=member.islnk(),
                is_regular=member.isreg(),
                is_dir=member.isdir(),
                error_factory=UnsafeArchiveError,
            )
            rel_path = validate_relative_posix_path(member.name, error_factory=UnsafeArchiveError)
            if rel_path == PurePosixPath("."):
                continue
            target = ensure_safe_destination(dest_root, rel_path)
            file_count += 1
            if file_count > max_files:
                raise UnsafeArchiveError(f"Archive exceeds maximum file limit ({max_files}).")
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            src = tf.extractfile(member)
            if src is None:
                continue
            with src, target.open("wb") as dst:
                while chunk := src.read(CHUNK_SIZE):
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
    max_bytes: int = DEFAULT_MAX_ARCHIVE_BYTES,
    max_files: int = DEFAULT_MAX_ARCHIVE_FILES,
) -> None:
    """Safely extract .zip or .tar* archive while blocking traversal, symlinks, and bombs."""
    dest_root = dest_dir.resolve()
    dest_root.mkdir(parents=True, exist_ok=True)
    with archive_path.open("rb") as handle:
        archive_format = detect_archive_format(archive_path.name, source=handle)
    if archive_format == "zip":
        _safe_extract_zip(archive_path, dest_root, max_bytes, max_files)
        return
    if archive_format == "tar":
        _safe_extract_tar(archive_path, dest_root, max_bytes, max_files)
        return
    raise UnsafeArchiveError(f"Unsupported archive format: {archive_path.name}")


def compute_sha256_file(path: Path) -> tuple[str, int]:
    """Return (lowercase sha256 hex, size_bytes) for a file on disk."""
    digest = hashlib.sha256()
    size_bytes = 0
    with path.open("rb") as handle:
        while chunk := handle.read(CHUNK_SIZE):
            digest.update(chunk)
            size_bytes += len(chunk)
    return digest.hexdigest(), size_bytes


def copy_source_tree(source_dir: Path, input_dir: Path) -> None:
    """Copy a local project tree into input_dir while rejecting symlinks."""
    resolved_src = source_dir.resolve()
    for path in resolved_src.rglob("*"):
        if path.is_symlink():
            raise UnsafeArchiveError(f"Symlink is forbidden inside staged source tree: {path}")
    shutil.copytree(resolved_src, input_dir, dirs_exist_ok=True, symlinks=False)


def ensure_world_readable_tree(root: Path) -> None:
    """Mark staged input files world-readable while rejecting symlinks inside the staged tree."""
    if root.is_symlink():
        raise UnsafeArchiveError(f"Symlink is forbidden as staged input root: {root}")
    os.chmod(root, 0o755)
    for current_root, dir_names, file_names in os.walk(root, followlinks=False):
        base = Path(current_root)
        for d in dir_names:
            target = base / d
            if target.is_symlink():
                raise UnsafeArchiveError(f"Symlink is forbidden inside staged input tree: {target}")
            os.chmod(target, 0o755)
        for f in file_names:
            target = base / f
            if target.is_symlink():
                raise UnsafeArchiveError(f"Symlink is forbidden inside staged input tree: {target}")
            os.chmod(target, 0o755 if (target.lstat().st_mode & stat.S_IXUSR) else 0o644)


def validate_entry_file(input_dir: Path, entry_file: str) -> str:
    """Validate that entry_file resolves to a regular file inside input_dir."""
    rel = validate_relative_posix_path(entry_file, error_factory=UnsafeArchiveError)
    if rel == PurePosixPath("."):
        raise RunnerError("entry_file cannot be empty.")
    target = (input_dir / Path(*rel.parts)).resolve()
    if not target.is_relative_to(input_dir.resolve()) or not target.is_file():
        raise RunnerError(f"Entry file not found in job input workspace: {entry_file}")
    return rel.as_posix()


def remove_tree_safe(
    target_dir: Path | None,
    *,
    image: str = DEFAULT_TRAINER_IMAGE,
    user: str = "10001:10001",
    docker_client: docker.DockerClient | None = None,
) -> None:
    """Remove a workspace directory, falling back to a UID-matched helper container for UID-10001 dirs."""
    if target_dir is None or not target_dir.exists():
        return
    try:
        shutil.rmtree(target_dir)
        return
    except (PermissionError, OSError):
        pass

    cleanup_targets = [target_dir / "output", target_dir / "deps", target_dir]
    owns_client = docker_client is None
    client = docker_client
    if client is None:
        try:
            client = docker.from_env()
        except (DockerException, RequestException, OSError):
            client = None

    if client is not None:
        try:
            images_api = getattr(client, "images", None)
            has_local_image = False
            if images_api is not None:
                try:
                    images_api.get(image)
                    has_local_image = True
                except (ImageNotFound, APIError, DockerException, RequestException, OSError):
                    has_local_image = False

            if has_local_image:
                for candidate in cleanup_targets:
                    if not candidate.exists():
                        continue
                    try:
                        client.containers.run(
                            image=image,
                            command=["sh", "-c", "rm -rf /cleanup/* /cleanup/.[!.]* 2>/dev/null || true"],
                            user=user,
                            network_mode="none",
                            cap_drop=["ALL"],
                            security_opt=["no-new-privileges:true"],
                            read_only=True,
                            labels={"aether.managed": "true"},
                            volumes={str(candidate): {"bind": "/cleanup", "mode": "rw"}},
                            remove=True,
                        )
                    except (APIError, DockerException, RequestException, OSError):
                        pass
        finally:
            if owns_client:
                client.close()
    shutil.rmtree(target_dir, ignore_errors=True)
