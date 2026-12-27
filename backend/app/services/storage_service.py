"""S3 / RustFS object storage client and presigned URL helpers for Aether artifacts."""

from __future__ import annotations

from collections import OrderedDict
from contextvars import ContextVar, Token
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
import hashlib
import ipaddress
import re
import threading
from typing import Any
from urllib.parse import urlsplit

import boto3
from botocore.client import BaseClient
from botocore.config import Config as BotoConfig
from botocore.exceptions import BotoCoreError, ClientError

from app.core.config import Settings, get_settings
from app.core.exceptions import AppServiceError

_STREAM_CHUNK_BYTES = 64 * 1024
_MAX_PRESIGN_CLIENTS = 32
_RFC_HOSTNAME_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")
_INTERNAL_SERVICE_HOSTS = frozenset({"testserver", "rustfs", "minio", "postgres", "backend"})


def _is_valid_public_host(hostname: str, *, internal_hostname: str | None = None) -> bool:
    unbracketed = hostname.strip("[]")
    lowered = unbracketed.lower()
    if not unbracketed or lowered in _INTERNAL_SERVICE_HOSTS:
        return False
    try:
        ipaddress.ip_address(unbracketed)
        return True
    except ValueError:
        is_bare_internal = bool(internal_hostname and "." not in internal_hostname and internal_hostname.lower() != "localhost" and lowered == internal_hostname.lower())
        return not is_bare_internal and bool(_RFC_HOSTNAME_RE.match(unbracketed)) and ".." not in unbracketed
_request_s3_origin: ContextVar[tuple[str | None, str | None] | None] = ContextVar(
    "aether_s3_request_origin",
    default=None,
)


def set_request_s3_origin(
    scheme: str | None,
    host: str | None,
) -> Token[tuple[str | None, str | None] | None]:
    """Bind incoming HTTP request scheme and Host header for auto S3 presign resolution."""
    return _request_s3_origin.set((scheme, host))


def reset_request_s3_origin(
    token: Token[tuple[str | None, str | None] | None],
) -> None:
    """Restore previous S3 request origin ContextVar value."""
    _request_s3_origin.reset(token)


class StorageServiceError(AppServiceError):
    """Domain error raised for RustFS / S3 storage and verification failures."""


@dataclass(frozen=True, slots=True)
class ObjectMetadata:
    """Stored S3 object metadata returned by head_object."""

    bucket: str
    key: str
    size_bytes: int
    etag: str
    content_type: str | None
    last_modified: datetime | None


@dataclass(frozen=True, slots=True)
class Sha256VerificationResult:
    """Result of streaming an object from S3 and comparing its SHA-256 digest."""

    matches: bool
    expected_sha256: str
    actual_sha256: str
    size_bytes: int


def compute_sha256(data: bytes) -> str:
    """Compute lowercase hexadecimal SHA-256 digest for in-memory bytes."""
    return hashlib.sha256(data).hexdigest()


def _error_code(exc: ClientError) -> str:
    return str(exc.response.get("Error", {}).get("Code", ""))


def _build_s3_client(
    *,
    endpoint_url: str,
    access_key: str,
    secret_key: str,
    region_name: str,
) -> BaseClient:
    return boto3.client(
        "s3",
        endpoint_url=endpoint_url,
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        region_name=region_name,
        config=BotoConfig(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
        ),
    )


def _raise_storage_error(status_code: int, message: str, code: str, cause: Exception) -> None:
    raise StorageServiceError(status_code=status_code, message=message, code=code) from cause


class StorageService:
    """Typed wrapper over split internal/public path-style S3v4 boto3 clients for RustFS."""

    def __init__(
        self,
        *,
        endpoint_url: str,
        public_endpoint_url: str | None = None,
        auto_public_endpoint: bool = False,
        access_key: str,
        secret_key: str,
        bucket_name: str,
        region_name: str = "us-east-1",
        client: BaseClient | None = None,
        presign_client: BaseClient | None = None,
    ) -> None:
        cleaned_internal = endpoint_url.strip().rstrip("/")
        if not cleaned_internal:
            raise StorageServiceError(
                status_code=500,
                message="S3 internal endpoint URL cannot be empty.",
                code="STORAGE_CONFIG_ERROR",
            )
        raw_public = (public_endpoint_url or "").strip().rstrip("/")
        is_auto = auto_public_endpoint or raw_public.lower() == "auto"
        cleaned_public = (
            cleaned_internal if (not raw_public or raw_public.lower() == "auto") else raw_public
        )
        self.endpoint_url = cleaned_internal
        self.public_endpoint_url = cleaned_public
        self.auto_public_endpoint = is_auto
        self.bucket_name = bucket_name
        self.region_name = region_name
        self._access_key = access_key
        self._secret_key = secret_key
        self._ensured_buckets: set[str] = set()
        self._custom_presign_override = presign_client is not None
        self._presign_lock = threading.Lock()
        self._internal_client: BaseClient = client or _build_s3_client(
            endpoint_url=cleaned_internal,
            access_key=access_key,
            secret_key=secret_key,
            region_name=region_name,
        )
        if presign_client is not None:
            self._presign_client: BaseClient = presign_client
        elif client is not None and cleaned_public == cleaned_internal:
            self._presign_client = client
        else:
            self._presign_client = _build_s3_client(
                endpoint_url=cleaned_public,
                access_key=access_key,
                secret_key=secret_key,
                region_name=region_name,
            )
        self._presign_clients: OrderedDict[str, BaseClient] = OrderedDict(
            [(cleaned_public, self._presign_client)]
        )

    @property
    def client(self) -> BaseClient:
        """Backward-compatible alias exposing the internal S3 client."""
        return self._internal_client

    @classmethod
    def from_settings(cls, settings: Settings | None = None) -> StorageService:
        """Construct a StorageService from application Settings."""
        cfg = settings or get_settings()
        return cls(
            endpoint_url=cfg.s3_endpoint_url,
            public_endpoint_url=cfg.effective_s3_public_endpoint_url,
            auto_public_endpoint=cfg.is_auto_s3_public_endpoint,
            access_key=cfg.s3_access_key,
            secret_key=cfg.s3_secret_key,
            bucket_name=cfg.s3_bucket_name,
            region_name=cfg.s3_region,
        )

    def resolve_public_endpoint_url(
        self,
        request_host: str | None = None,
        *,
        scheme: str | None = None,
    ) -> str:
        """Derive RustFS public endpoint from incoming Host on S3 port when auto mode is enabled."""
        if not self.auto_public_endpoint and request_host is None:
            return self.public_endpoint_url

        origin_pair = _request_s3_origin.get()
        raw_host = request_host if request_host is not None else (origin_pair[1] if origin_pair else None)
        if not raw_host:
            return self.public_endpoint_url

        candidate = raw_host.split(",")[0].strip()
        if not candidate or any(ch in candidate for ch in ("/", "\\", "@", " ")):
            return self.public_endpoint_url
        try:
            parsed_host = urlsplit(f"//{candidate}")
            hostname = parsed_host.hostname
        except ValueError:
            return self.public_endpoint_url

        internal_parts = urlsplit(self.endpoint_url)
        if not hostname or not _is_valid_public_host(
            hostname,
            internal_hostname=internal_parts.hostname,
        ):
            return self.public_endpoint_url

        origin_scheme = (scheme or (origin_pair[0] if origin_pair else None) or "").strip().lower()
        resolved_scheme = origin_scheme or (internal_parts.scheme or "http").lower()
        formatted_host = f"[{hostname}]" if ":" in hostname and not hostname.startswith("[") else hostname
        if resolved_scheme == "https":
            return f"https://{formatted_host}"
        s3_port = internal_parts.port or 9000
        return f"{resolved_scheme}://{formatted_host}:{s3_port}"

    def _get_presign_client(self, public_endpoint_url: str | None = None) -> BaseClient:
        if self._custom_presign_override:
            return self._presign_client
        target_endpoint = (
            public_endpoint_url.strip().rstrip("/")
            if public_endpoint_url
            else self.resolve_public_endpoint_url()
        )
        if target_endpoint == self.public_endpoint_url:
            return self._presign_client
        with self._presign_lock:
            existing = self._presign_clients.get(target_endpoint)
            if existing is not None:
                self._presign_clients.move_to_end(target_endpoint)
                return existing
            created = _build_s3_client(
                endpoint_url=target_endpoint,
                access_key=self._access_key,
                secret_key=self._secret_key,
                region_name=self.region_name,
            )
            self._presign_clients[target_endpoint] = created
            while len(self._presign_clients) > _MAX_PRESIGN_CLIENTS:
                oldest_key = next(iter(self._presign_clients))
                if oldest_key == self.public_endpoint_url:
                    self._presign_clients.move_to_end(oldest_key)
                    continue
                self._presign_clients.pop(oldest_key, None)
            return created

    def _target_bucket(self, bucket: str | None) -> str:
        return bucket or self.bucket_name

    def _clean_key(self, key: str) -> str:
        cleaned = key.lstrip("/")
        if not cleaned:
            raise StorageServiceError(
                status_code=422,
                message="Object key cannot be empty.",
                code="INVALID_OBJECT_KEY",
            )
        return cleaned

    def ensure_bucket_cors(self, bucket: str | None = None, *, allowed_origins: list[str] | None = None) -> None:
        """Configure bucket CORS so remote/local Electron clients can PUT/GET/HEAD presigned URLs."""
        target = self._target_bucket(bucket)
        origins = [item.strip() for item in (allowed_origins or ["*"]) if item.strip()] or ["*"]
        cors = {"CORSRules": [{"AllowedHeaders": ["*"], "AllowedMethods": ["GET", "PUT", "HEAD"], "AllowedOrigins": origins, "ExposeHeaders": ["ETag", "Content-Length"], "MaxAgeSeconds": 3600}]}
        try:
            self._internal_client.put_bucket_cors(Bucket=target, CORSConfiguration=cors)
        except (ClientError, BotoCoreError) as exc:
            _raise_storage_error(502, f"Unable to configure CORS on S3 bucket '{target}': {exc}", "STORAGE_BUCKET_CORS_FAILED", exc)

    def ensure_bucket_exists(
        self,
        bucket: str | None = None,
        *,
        force: bool = False,
    ) -> str:
        """Create the target S3 bucket idempotently and apply browser/Electron CORS rules."""
        target = self._target_bucket(bucket)
        if not force and target in self._ensured_buckets:
            return target
        bucket_missing = False
        try:
            self._internal_client.head_bucket(Bucket=target)
        except ClientError as exc:
            code = _error_code(exc)
            http_status = int(exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0))
            if code not in {"404", "NoSuchBucket", "NotFound"} and http_status != 404:
                raise StorageServiceError(
                    status_code=502,
                    message=f"Unable to inspect S3 bucket '{target}': {exc}",
                    code="STORAGE_BUCKET_CHECK_FAILED",
                ) from exc
            bucket_missing = True
        except BotoCoreError as exc:
            raise StorageServiceError(
                status_code=502,
                message=f"S3 connection failure checking bucket '{target}': {exc}",
                code="STORAGE_CONNECTION_ERROR",
            ) from exc

        if bucket_missing:
            create_kwargs: dict[str, Any] = {"Bucket": target}
            if self.region_name and self.region_name != "us-east-1":
                create_kwargs["CreateBucketConfiguration"] = {
                    "LocationConstraint": self.region_name
                }

            try:
                self._internal_client.create_bucket(**create_kwargs)
            except ClientError as exc:
                code = _error_code(exc)
                if code not in {"BucketAlreadyOwnedByYou", "BucketAlreadyExists"}:
                    raise StorageServiceError(
                        status_code=502,
                        message=f"Unable to create S3 bucket '{target}': {exc}",
                        code="STORAGE_BUCKET_CREATE_FAILED",
                    ) from exc
            except BotoCoreError as exc:
                raise StorageServiceError(
                    status_code=502,
                    message=f"S3 connection failure creating bucket '{target}': {exc}",
                    code="STORAGE_CONNECTION_ERROR",
                ) from exc

        self.ensure_bucket_cors(target)
        self._ensured_buckets.add(target)
        return target

    def generate_presigned_put_url(
        self,
        key: str,
        *,
        expires_in: int = 900,
        content_type: str | None = None,
        bucket: str | None = None,
        public_endpoint_url: str | None = None,
    ) -> str:
        """Generate a short-lived S3v4 presigned PUT URL signed against the public endpoint."""
        target = self._target_bucket(bucket)
        cleaned_key = self._clean_key(key)
        params: dict[str, Any] = {"Bucket": target, "Key": cleaned_key}
        if content_type:
            params["ContentType"] = content_type

        try:
            presign_client = self._get_presign_client(public_endpoint_url)
            return str(
                presign_client.generate_presigned_url(
                    ClientMethod="put_object",
                    Params=params,
                    ExpiresIn=max(1, int(expires_in)),
                    HttpMethod="PUT",
                )
            )
        except (ClientError, BotoCoreError) as exc:
            raise StorageServiceError(
                status_code=502,
                message=f"Failed to presign PUT URL for '{cleaned_key}': {exc}",
                code="STORAGE_PRESIGN_FAILED",
            ) from exc

    def generate_presigned_get_url(
        self,
        key: str,
        *,
        expires_in: int = 900,
        bucket: str | None = None,
        public_endpoint_url: str | None = None,
    ) -> str:
        """Generate a short-lived S3v4 presigned GET URL signed against the public endpoint."""
        target = self._target_bucket(bucket)
        cleaned_key = self._clean_key(key)
        try:
            presign_client = self._get_presign_client(public_endpoint_url)
            return str(
                presign_client.generate_presigned_url(
                    ClientMethod="get_object",
                    Params={"Bucket": target, "Key": cleaned_key},
                    ExpiresIn=max(1, int(expires_in)),
                    HttpMethod="GET",
                )
            )
        except (ClientError, BotoCoreError) as exc:
            raise StorageServiceError(
                status_code=502,
                message=f"Failed to presign GET URL for '{cleaned_key}': {exc}",
                code="STORAGE_PRESIGN_FAILED",
            ) from exc

    def get_object_metadata(
        self,
        key: str,
        *,
        bucket: str | None = None,
    ) -> ObjectMetadata:
        """Fetch object size, ETag, Content-Type, and timestamp via head_object."""
        target = self._target_bucket(bucket)
        cleaned_key = self._clean_key(key)
        try:
            response = self._internal_client.head_object(Bucket=target, Key=cleaned_key)
        except ClientError as exc:
            code = _error_code(exc)
            http_status = int(exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0))
            if code in {"404", "NoSuchKey", "NotFound"} or http_status == 404:
                _raise_storage_error(404, f"Artifact '{cleaned_key}' not found in bucket '{target}'.", "ARTIFACT_NOT_FOUND", exc)
            _raise_storage_error(502, f"Failed to read metadata for '{cleaned_key}': {exc}", "STORAGE_HEAD_FAILED", exc)
        except BotoCoreError as exc:
            _raise_storage_error(502, f"S3 connection failure inspecting '{cleaned_key}': {exc}", "STORAGE_CONNECTION_ERROR", exc)

        return ObjectMetadata(
            bucket=target,
            key=cleaned_key,
            size_bytes=int(response.get("ContentLength", 0)),
            etag=str(response.get("ETag", "")).strip('"'),
            content_type=response.get("ContentType"),
            last_modified=response.get("LastModified"),
        )

    def delete_object(
        self,
        key: str,
        *,
        bucket: str | None = None,
    ) -> None:
        """Delete an object from RustFS / S3."""
        target = self._target_bucket(bucket)
        cleaned_key = self._clean_key(key)
        try:
            self._internal_client.delete_object(Bucket=target, Key=cleaned_key)
        except (ClientError, BotoCoreError) as exc:
            raise StorageServiceError(
                status_code=502,
                message=f"Failed to delete '{cleaned_key}' from bucket '{target}': {exc}",
                code="STORAGE_DELETE_FAILED",
            ) from exc

    def delete_prefix(
        self,
        prefix: str,
        *,
        bucket: str | None = None,
    ) -> int:
        """Delete all S3 objects matching a prefix cleanly using paginated batch deletes."""
        target = self._target_bucket(bucket)
        cleaned_prefix = self._clean_key(prefix)
        deleted_count = 0
        continuation_token: str | None = None

        while True:
            list_kwargs: dict[str, Any] = {
                "Bucket": target,
                "Prefix": cleaned_prefix,
                "MaxKeys": 1000,
            }
            if continuation_token is not None:
                list_kwargs["ContinuationToken"] = continuation_token
            try:
                page = self._internal_client.list_objects_v2(**list_kwargs)
            except (ClientError, BotoCoreError) as exc:
                raise StorageServiceError(
                    status_code=502,
                    message=f"Failed to list objects under '{cleaned_prefix}' in '{target}': {exc}",
                    code="STORAGE_LIST_FAILED",
                ) from exc

            contents = page.get("Contents") or []
            if contents:
                keys = [{"Key": str(item["Key"])} for item in contents if item.get("Key")]
                if keys:
                    try:
                        delete_resp = self._internal_client.delete_objects(
                            Bucket=target,
                            Delete={"Objects": keys, "Quiet": True},
                        )
                    except (ClientError, BotoCoreError) as exc:
                        raise StorageServiceError(
                            status_code=502,
                            message=f"Failed to delete objects under '{cleaned_prefix}' in '{target}': {exc}",
                            code="STORAGE_DELETE_FAILED",
                        ) from exc
                    delete_errors = (delete_resp or {}).get("Errors") or []
                    if delete_errors:
                        first_err = delete_errors[0]
                        raise StorageServiceError(
                            status_code=502,
                            message=(
                                f"Partial delete failure under '{cleaned_prefix}' in '{target}': "
                                f"{len(delete_errors)} error(s) (first: {first_err.get('Key')} {first_err.get('Code')})."
                            ),
                            code="STORAGE_DELETE_FAILED",
                        )
                    deleted_count += len(keys)

            if not page.get("IsTruncated"):
                break
            next_token = page.get("NextContinuationToken")
            if not next_token:
                break
            continuation_token = str(next_token)

        return deleted_count

    def _stream_bounded_object(
        self,
        key: str,
        *,
        max_size_bytes: int | None,
        bucket: str | None,
        limit_label: str,
        error_context: str,
        on_chunk: Callable[[bytes], None],
    ) -> int:
        """Check HEAD bounds, fetch the object stream, map S3 errors, and stream bounded chunks."""
        target = self._target_bucket(bucket)
        cleaned_key = self._clean_key(key)
        meta = self.get_object_metadata(cleaned_key, bucket=target)
        if max_size_bytes is not None and meta.size_bytes > max_size_bytes:
            raise StorageServiceError(
                status_code=413,
                message=(
                    f"Artifact '{cleaned_key}' ({meta.size_bytes} bytes) exceeds maximum "
                    f"{limit_label} ({max_size_bytes} bytes)."
                ),
                code="ARTIFACT_TOO_LARGE",
            )

        try:
            response = self._internal_client.get_object(Bucket=target, Key=cleaned_key)
        except ClientError as exc:
            code = _error_code(exc)
            http_status = int(exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0))
            if code in {"404", "NoSuchKey", "NotFound"} or http_status == 404:
                raise StorageServiceError(
                    status_code=404,
                    message=f"Artifact '{cleaned_key}' not found in bucket '{target}'.",
                    code="ARTIFACT_NOT_FOUND",
                ) from exc
            raise StorageServiceError(
                status_code=502,
                message=f"Failed to download '{cleaned_key}'{f' {error_context}' if error_context else ''}: {exc}",
                code="STORAGE_GET_FAILED",
            ) from exc
        except BotoCoreError as exc:
            raise StorageServiceError(
                status_code=502,
                message=f"S3 connection failure {error_context or 'downloading'} '{cleaned_key}': {exc}",
                code="STORAGE_CONNECTION_ERROR",
            ) from exc

        body = response["Body"]
        size_bytes = 0
        try:
            for chunk in body.iter_chunks(chunk_size=_STREAM_CHUNK_BYTES):
                size_bytes += len(chunk)
                if max_size_bytes is not None and size_bytes > max_size_bytes:
                    raise StorageServiceError(
                        status_code=413,
                        message=(
                            f"Artifact '{cleaned_key}' exceeds maximum {limit_label} "
                            f"({max_size_bytes} bytes)."
                        ),
                        code="ARTIFACT_TOO_LARGE",
                    )
                on_chunk(chunk)
        finally:
            body.close()
        return size_bytes

    def verify_object_sha256(
        self,
        key: str,
        expected_sha256: str,
        *,
        max_size_bytes: int | None = None,
        bucket: str | None = None,
    ) -> Sha256VerificationResult:
        """Verify metadata bounds via HEAD and stream the object to compute SHA-256."""
        normalized_expected = expected_sha256.strip().lower()
        hasher = hashlib.sha256()
        size_bytes = self._stream_bounded_object(
            key,
            max_size_bytes=max_size_bytes,
            bucket=bucket,
            limit_label="allowed size",
            error_context="for SHA-256 verification",
            on_chunk=hasher.update,
        )
        actual_sha256 = hasher.hexdigest()
        return Sha256VerificationResult(
            matches=(actual_sha256 == normalized_expected),
            expected_sha256=normalized_expected,
            actual_sha256=actual_sha256,
            size_bytes=size_bytes,
        )

    def download_object_bytes(
        self,
        key: str,
        *,
        max_size_bytes: int | None = None,
        bucket: str | None = None,
    ) -> bytes:
        """Download an object into memory up to max_size_bytes."""
        buf = bytearray()
        self._stream_bounded_object(
            key,
            max_size_bytes=max_size_bytes,
            bucket=bucket,
            limit_label="preview limit",
            error_context="",
            on_chunk=buf.extend,
        )
        return bytes(buf)


@lru_cache(maxsize=1)
def get_storage_service() -> StorageService:
    """Return a cached StorageService configured from active Settings."""
    return StorageService.from_settings()
