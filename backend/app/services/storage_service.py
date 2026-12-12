"""S3 / RustFS object storage client and presigned URL helpers for Aether artifacts."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import hashlib
from typing import Any

import boto3
from botocore.client import BaseClient
from botocore.config import Config as BotoConfig
from botocore.exceptions import BotoCoreError, ClientError

from app.core.config import Settings, get_settings
from app.core.exceptions import AppServiceError

_STREAM_CHUNK_BYTES = 64 * 1024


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


class StorageService:
    """Typed wrapper over a path-style S3v4 boto3 client targeting RustFS."""

    def __init__(
        self,
        *,
        endpoint_url: str,
        access_key: str,
        secret_key: str,
        bucket_name: str,
        region_name: str = "us-east-1",
        client: BaseClient | None = None,
    ) -> None:
        self.endpoint_url = endpoint_url
        self.bucket_name = bucket_name
        self.region_name = region_name
        self.client: BaseClient = client or boto3.client(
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

    @classmethod
    def from_settings(cls, settings: Settings | None = None) -> StorageService:
        """Construct a StorageService from application Settings."""
        cfg = settings or get_settings()
        return cls(
            endpoint_url=cfg.s3_endpoint_url,
            access_key=cfg.s3_access_key,
            secret_key=cfg.s3_secret_key,
            bucket_name=cfg.s3_bucket_name,
            region_name=cfg.s3_region,
        )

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

    def ensure_bucket_exists(self, bucket: str | None = None) -> str:
        """Create the target S3 bucket idempotently if it does not already exist."""
        target = self._target_bucket(bucket)
        try:
            self.client.head_bucket(Bucket=target)
            return target
        except ClientError as exc:
            code = _error_code(exc)
            http_status = int(exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0))
            if code not in {"404", "NoSuchBucket", "NotFound"} and http_status != 404:
                raise StorageServiceError(
                    status_code=502,
                    message=f"Unable to inspect S3 bucket '{target}': {exc}",
                    code="STORAGE_BUCKET_CHECK_FAILED",
                ) from exc
        except BotoCoreError as exc:
            raise StorageServiceError(
                status_code=502,
                message=f"S3 connection failure checking bucket '{target}': {exc}",
                code="STORAGE_CONNECTION_ERROR",
            ) from exc

        create_kwargs: dict[str, Any] = {"Bucket": target}
        if self.region_name and self.region_name != "us-east-1":
            create_kwargs["CreateBucketConfiguration"] = {
                "LocationConstraint": self.region_name
            }

        try:
            self.client.create_bucket(**create_kwargs)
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
        return target

    def generate_presigned_put_url(
        self,
        key: str,
        *,
        expires_in: int = 900,
        content_type: str | None = None,
        bucket: str | None = None,
    ) -> str:
        """Generate a short-lived S3v4 presigned PUT URL for artifact upload."""
        target = self._target_bucket(bucket)
        cleaned_key = self._clean_key(key)
        params: dict[str, Any] = {"Bucket": target, "Key": cleaned_key}
        if content_type:
            params["ContentType"] = content_type

        try:
            return str(
                self.client.generate_presigned_url(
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
    ) -> str:
        """Generate a short-lived S3v4 presigned GET URL for artifact download."""
        target = self._target_bucket(bucket)
        cleaned_key = self._clean_key(key)
        try:
            return str(
                self.client.generate_presigned_url(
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
            response = self.client.head_object(Bucket=target, Key=cleaned_key)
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
                message=f"Failed to read metadata for '{cleaned_key}': {exc}",
                code="STORAGE_HEAD_FAILED",
            ) from exc
        except BotoCoreError as exc:
            raise StorageServiceError(
                status_code=502,
                message=f"S3 connection failure inspecting '{cleaned_key}': {exc}",
                code="STORAGE_CONNECTION_ERROR",
            ) from exc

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
            self.client.delete_object(Bucket=target, Key=cleaned_key)
        except (ClientError, BotoCoreError) as exc:
            raise StorageServiceError(
                status_code=502,
                message=f"Failed to delete '{cleaned_key}' from bucket '{target}': {exc}",
                code="STORAGE_DELETE_FAILED",
            ) from exc

    def verify_object_sha256(
        self,
        key: str,
        expected_sha256: str,
        *,
        bucket: str | None = None,
    ) -> Sha256VerificationResult:
        """Stream an S3 object in chunks and verify its SHA-256 digest matches expected_sha256."""
        target = self._target_bucket(bucket)
        cleaned_key = self._clean_key(key)
        normalized_expected = expected_sha256.strip().lower()

        try:
            response = self.client.get_object(Bucket=target, Key=cleaned_key)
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
                message=f"Failed to download '{cleaned_key}' for SHA-256 verification: {exc}",
                code="STORAGE_GET_FAILED",
            ) from exc
        except BotoCoreError as exc:
            raise StorageServiceError(
                status_code=502,
                message=f"S3 connection failure verifying '{cleaned_key}': {exc}",
                code="STORAGE_CONNECTION_ERROR",
            ) from exc

        body = response["Body"]
        hasher = hashlib.sha256()
        size_bytes = 0
        try:
            for chunk in body.iter_chunks(chunk_size=_STREAM_CHUNK_BYTES):
                hasher.update(chunk)
                size_bytes += len(chunk)
        finally:
            body.close()

        actual_sha256 = hasher.hexdigest()
        return Sha256VerificationResult(
            matches=(actual_sha256 == normalized_expected),
            expected_sha256=normalized_expected,
            actual_sha256=actual_sha256,
            size_bytes=size_bytes,
        )


def get_storage_service() -> StorageService:
    """Return a StorageService configured from active Settings."""
    return StorageService.from_settings()
