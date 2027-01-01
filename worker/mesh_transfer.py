"""Local requester-side HTTP server for peer-to-peer job bundle and artifact transfer.

Binds strictly to a Tailscale/Headscale mesh IPv4 address inside `100.64.0.0/10`
(never `0.0.0.0`), authenticating every request with a short-lived per-job
`transfer_token` compared in constant time.

Endpoints:
- `GET  /transfer/{job_id}/bundle`     — streams the packaged job zip to an approved worker.
- `POST /transfer/{job_id}/artifacts`  — receives output artifacts, verifies SHA-256,
                                         blocks path traversal, and writes to local output_dir.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import hmac
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import logging
from pathlib import Path, PurePosixPath
import re
import tempfile
import threading
import time
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from mesh_manager import is_tailscale_ipv4

logger = logging.getLogger("aether.mesh_transfer")

CHUNK_SIZE = 256 * 1024
DEFAULT_MAX_ARTIFACT_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB
HEADER_TRANSFER_TOKEN = "X-Aether-Transfer-Token"
HEADER_ARTIFACT_NAME = "X-Aether-Artifact-Name"
HEADER_SHA256 = "X-Aether-SHA256"

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_BUNDLE_PATH_RE = re.compile(r"^/transfer/([^/]+)/bundle$")
_ARTIFACTS_PATH_RE = re.compile(r"^/transfer/([^/]+)/artifacts$")


def validate_mesh_bind_host(
    host: str,
    *,
    allow_loopback_for_tests: bool = False,
) -> str:
    """Validate that the transfer server binds strictly to a mesh IP (never 0.0.0.0)."""
    cleaned = (host or "").strip()
    if not cleaned:
        raise ValueError("Transfer server bind host cannot be empty.")
    try:
        ip = ipaddress.ip_address(cleaned)
    except ValueError as exc:
        raise ValueError(f"Invalid transfer server bind host: {cleaned!r}") from exc

    if ip.is_unspecified:
        raise ValueError("Transfer server must never bind to 0.0.0.0 or ::.")
    if is_tailscale_ipv4(cleaned):
        return cleaned
    if allow_loopback_for_tests and cleaned == "127.0.0.1":
        return cleaned
    raise ValueError(
        f"Transfer server bind host {cleaned!r} must be a Tailscale/Headscale IPv4 in 100.64.0.0/10."
    )


def validate_artifact_relpath(raw_name: str, output_dir: Path) -> tuple[str, Path]:
    """Validate an uploaded artifact relative path and block path traversal."""
    decoded = unquote((raw_name or "").strip()).replace("\\", "/")
    if not decoded or "\x00" in decoded:
        raise ValueError("Artifact filename is missing or contains null bytes.")
    if decoded.startswith("/") or re.match(r"^[A-Za-z]:", decoded):
        raise ValueError("Absolute artifact paths are not allowed.")

    posix = PurePosixPath(decoded)
    parts = [part for part in posix.parts if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        raise ValueError("Path traversal ('..') is not allowed in artifact filenames.")

    rel_norm = "/".join(parts)
    root = output_dir.resolve()
    target = (root / rel_norm).resolve()
    if not target.is_relative_to(root) or target == root:
        raise ValueError("Resolved artifact path escapes the job output directory.")
    return rel_norm, target


def _extract_request_token(headers: Any) -> str | None:
    auth = headers.get("Authorization")
    if isinstance(auth, str) and auth.lower().startswith("bearer "):
        candidate = auth[7:].strip()
        if candidate:
            return candidate
    header_tok = headers.get(HEADER_TRANSFER_TOKEN)
    if isinstance(header_tok, str) and header_tok.strip():
        return header_tok.strip()
    return None


@dataclass(frozen=True, slots=True)
class RegisteredTransferJob:
    """Per-job transfer authorization and local filesystem paths."""

    job_id: str
    transfer_token: str
    bundle_path: Path
    expected_bundle_sha256: str
    output_dir: Path
    expires_at: float | None = None

    def is_expired(self, now: float | None = None) -> bool:
        if self.expires_at is None:
            return False
        ref = time.time() if now is None else now
        return ref >= self.expires_at

    def matches_token(self, candidate: str | None) -> bool:
        if not candidate or self.is_expired():
            return False
        return hmac.compare_digest(self.transfer_token, candidate)


class _MeshTransferHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        handler_class: type[BaseHTTPRequestHandler],
        owner: "MeshTransferServer",
    ) -> None:
        self.owner = owner
        super().__init__(server_address, handler_class)


class _MeshTransferRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        logger.debug("mesh_transfer: " + format, *args)

    def _send_json(self, status: HTTPStatus, payload: dict[str, Any]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(int(status))
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def _authorize_job(self, job_id: str) -> RegisteredTransferJob | None:
        owner: MeshTransferServer = self.server.owner  # type: ignore[attr-defined]
        record = owner.get_job(job_id)
        token = _extract_request_token(self.headers)
        if record is None or not record.matches_token(token):
            self._send_json(
                HTTPStatus.UNAUTHORIZED,
                {"detail": "Invalid, missing, or expired transfer token.", "code": "UNAUTHORIZED"},
            )
            return None
        return record

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        match = _BUNDLE_PATH_RE.match(parsed.path)
        if match is None:
            self._send_json(HTTPStatus.NOT_FOUND, {"detail": "Not found."})
            return

        record = self._authorize_job(match.group(1))
        if record is None:
            return

        if not record.bundle_path.is_file():
            self._send_json(
                HTTPStatus.NOT_FOUND,
                {"detail": "Job bundle file is not available.", "code": "BUNDLE_NOT_FOUND"},
            )
            return

        file_size = record.bundle_path.stat().st_size
        self.send_response(int(HTTPStatus.OK))
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Length", str(file_size))
        self.send_header(HEADER_SHA256, record.expected_bundle_sha256)
        self.send_header("Connection", "close")
        self.end_headers()

        with record.bundle_path.open("rb") as handle:
            while chunk := handle.read(CHUNK_SIZE):
                self.wfile.write(chunk)

    def do_POST(self) -> None:  # noqa: N802
        owner: MeshTransferServer = self.server.owner  # type: ignore[attr-defined]
        parsed = urlparse(self.path)
        match = _ARTIFACTS_PATH_RE.match(parsed.path)
        if match is None:
            self._send_json(HTTPStatus.NOT_FOUND, {"detail": "Not found."})
            return

        record = self._authorize_job(match.group(1))
        if record is None:
            return

        query = parse_qs(parsed.query)
        raw_name = self.headers.get(HEADER_ARTIFACT_NAME) or (
            query.get("name", [""])[0]
        )
        try:
            rel_name, target_path = validate_artifact_relpath(raw_name, record.output_dir)
        except ValueError as exc:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"detail": str(exc), "code": "INVALID_ARTIFACT_PATH"},
            )
            return

        expected_sha256 = (self.headers.get(HEADER_SHA256) or "").strip().lower()
        if not _SHA256_RE.match(expected_sha256):
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"detail": f"Missing or invalid {HEADER_SHA256} header.", "code": "INVALID_SHA256"},
            )
            return

        raw_length = self.headers.get("Content-Length")
        try:
            content_length = int(raw_length) if raw_length is not None else -1
        except ValueError:
            content_length = -1
        if content_length < 0:
            self._send_json(
                HTTPStatus.LENGTH_REQUIRED,
                {"detail": "Content-Length header is required.", "code": "LENGTH_REQUIRED"},
            )
            return
        if content_length > owner.max_artifact_bytes:
            self._send_json(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                {"detail": "Artifact exceeds maximum allowed size.", "code": "ARTIFACT_TOO_LARGE"},
            )
            return

        record.output_dir.mkdir(parents=True, exist_ok=True)
        target_path.parent.mkdir(parents=True, exist_ok=True)

        hasher = hashlib.sha256()
        received = 0
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=str(target_path.parent),
                prefix=".aether-upload-",
                delete=False,
            ) as tmp_file:
                tmp_path = Path(tmp_file.name)
                remaining = content_length
                while remaining > 0:
                    chunk = self.rfile.read(min(CHUNK_SIZE, remaining))
                    if not chunk:
                        break
                    hasher.update(chunk)
                    tmp_file.write(chunk)
                    received += len(chunk)
                    remaining -= len(chunk)

            if received != content_length:
                raise IOError(
                    f"Incomplete artifact upload: expected {content_length} bytes, got {received}."
                )

            actual_sha256 = hasher.hexdigest()
            if not hmac.compare_digest(actual_sha256, expected_sha256):
                self._send_json(
                    HTTPStatus.CONFLICT,
                    {
                        "detail": f"Artifact SHA-256 mismatch: expected {expected_sha256}, got {actual_sha256}.",
                        "code": "HASH_MISMATCH",
                        "expected_sha256": expected_sha256,
                        "actual_sha256": actual_sha256,
                    },
                )
                return

            tmp_path.replace(target_path)
            tmp_path = None
        except OSError as exc:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"detail": str(exc), "code": "UPLOAD_FAILED"},
            )
            return
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass

        self._send_json(
            HTTPStatus.CREATED,
            {
                "artifact_name": rel_name,
                "file_hash": expected_sha256,
                "size_bytes": received,
                "saved_path": str(target_path),
            },
        )


class MeshTransferServer:
    """Thread-safe local HTTP transfer server bound strictly to the requester's mesh IP."""

    def __init__(
        self,
        bind_host: str,
        port: int = 0,
        *,
        max_artifact_bytes: int = DEFAULT_MAX_ARTIFACT_BYTES,
        allow_loopback_for_tests: bool = False,
    ) -> None:
        self.bind_host = validate_mesh_bind_host(
            bind_host,
            allow_loopback_for_tests=allow_loopback_for_tests,
        )
        self.max_artifact_bytes = max_artifact_bytes
        self._lock = threading.Lock()
        self._jobs: dict[str, RegisteredTransferJob] = {}
        self._httpd = _MeshTransferHTTPServer(
            (self.bind_host, port),
            _MeshTransferRequestHandler,
            self,
        )
        self.port: int = int(self._httpd.server_address[1])
        self._thread: threading.Thread | None = None

    @property
    def transfer_base_url(self) -> str:
        """Base HTTP URL advertised to approved workers on the mesh."""
        return f"http://{self.bind_host}:{self.port}"

    def start(self) -> str:
        """Start serving in a background daemon thread and return transfer_base_url."""
        if self._thread is None:
            self._thread = threading.Thread(
                target=self._httpd.serve_forever,
                kwargs={"poll_interval": 0.2},
                name=f"aether-mesh-transfer-{self.port}",
                daemon=True,
            )
            self._thread.start()
        return self.transfer_base_url

    def stop(self) -> None:
        """Stop the transfer server and close its listening socket."""
        if self._thread is not None:
            self._httpd.shutdown()
            self._thread.join(timeout=5.0)
            self._thread = None
        self._httpd.server_close()

    def __enter__(self) -> "MeshTransferServer":
        self.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.stop()

    def register_job(
        self,
        *,
        job_id: str,
        transfer_token: str,
        bundle_path: Path,
        expected_bundle_sha256: str,
        output_dir: Path,
        ttl_seconds: float | None = 3600.0,
    ) -> RegisteredTransferJob:
        """Register a packaged job bundle and output folder for token-gated P2P transfer."""
        normalized_sha = expected_bundle_sha256.strip().lower()
        if not _SHA256_RE.match(normalized_sha):
            raise ValueError("expected_bundle_sha256 must be a 64-character hex string.")
        if not transfer_token.strip():
            raise ValueError("transfer_token cannot be empty.")
        expires_at = (time.time() + ttl_seconds) if ttl_seconds is not None else None
        record = RegisteredTransferJob(
            job_id=job_id,
            transfer_token=transfer_token.strip(),
            bundle_path=bundle_path.resolve(),
            expected_bundle_sha256=normalized_sha,
            output_dir=output_dir.resolve(),
            expires_at=expires_at,
        )
        with self._lock:
            self._jobs[job_id] = record
        return record

    def unregister_job(self, job_id: str) -> None:
        with self._lock:
            self._jobs.pop(job_id, None)

    def get_job(self, job_id: str) -> RegisteredTransferJob | None:
        with self._lock:
            return self._jobs.get(job_id)


def _emit_json(payload: dict[str, Any]) -> None:
    import sys

    sys.stdout.write(json.dumps(payload) + "\n")
    sys.stdout.flush()


def main(argv: list[str] | None = None) -> int:
    """Run MeshTransferServer controlled via stdin/stdout JSON lines (for Electron main)."""
    import argparse
    import signal
    import sys

    parser = argparse.ArgumentParser(description="Aether local P2P mesh transfer server")
    parser.add_argument("--bind", required=True, help="Tailscale/Headscale IPv4 in 100.64.0.0/10")
    parser.add_argument("--port", type=int, default=0, help="Port to bind (0 for ephemeral)")
    parser.add_argument(
        "--allow-loopback-for-tests",
        action="store_true",
        help="Allow 127.0.0.1 bind strictly for automated tests",
    )
    args = parser.parse_args(argv)

    try:
        server = MeshTransferServer(
            args.bind,
            args.port,
            allow_loopback_for_tests=args.allow_loopback_for_tests,
        )
    except (ValueError, OSError) as exc:
        _emit_json({"ok": False, "event": "error", "error": str(exc)})
        return 1

    stop_event = threading.Event()

    def _handle_signal(_sig: int, _frame: Any) -> None:
        stop_event.set()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    server.start()
    _emit_json(
        {
            "ok": True,
            "event": "ready",
            "transfer_base_url": server.transfer_base_url,
            "bind_host": server.bind_host,
            "port": server.port,
        }
    )

    try:
        for raw_line in sys.stdin:
            if stop_event.is_set():
                break
            line = raw_line.strip()
            if not line:
                continue
            try:
                cmd = json.loads(line)
                action = str(cmd.get("cmd") or "").strip().lower()
                if action == "register":
                    job_id = str(cmd["job_id"]).strip()
                    output_dir = Path(str(cmd["output_dir"]))
                    output_dir.mkdir(parents=True, exist_ok=True)
                    ttl_raw = cmd.get("ttl_seconds", 3600.0)
                    server.register_job(
                        job_id=job_id,
                        transfer_token=str(cmd["transfer_token"]),
                        bundle_path=Path(str(cmd["bundle_path"])),
                        expected_bundle_sha256=str(cmd["expected_bundle_sha256"]),
                        output_dir=output_dir,
                        ttl_seconds=(float(ttl_raw) if ttl_raw is not None else None),
                    )
                    _emit_json(
                        {
                            "ok": True,
                            "event": "registered",
                            "job_id": job_id,
                            "output_dir": str(output_dir.resolve()),
                            "transfer_base_url": server.transfer_base_url,
                        }
                    )
                elif action == "unregister":
                    job_id = str(cmd["job_id"]).strip()
                    server.unregister_job(job_id)
                    _emit_json({"ok": True, "event": "unregistered", "job_id": job_id})
                elif action == "status":
                    _emit_json(
                        {
                            "ok": True,
                            "event": "status",
                            "transfer_base_url": server.transfer_base_url,
                            "bind_host": server.bind_host,
                            "port": server.port,
                        }
                    )
                elif action == "stop":
                    _emit_json({"ok": True, "event": "stopping"})
                    break
                else:
                    _emit_json({"ok": False, "event": "error", "error": f"Unknown command: {action!r}"})
            except Exception as exc:  # noqa: BLE001
                _emit_json({"ok": False, "event": "error", "error": str(exc)})
    finally:
        server.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
