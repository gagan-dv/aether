from __future__ import annotations

from uuid import uuid4

import httpx
import pytest

from app.services.storage_service import (
    StorageService,
    StorageServiceError,
    compute_sha256,
)


def test_rustfs_presigned_put_get_and_sha256_roundtrip() -> None:
    storage = StorageService.from_settings()
    bucket = storage.ensure_bucket_exists()
    assert bucket

    object_key = f"phase2b-tests/{uuid4().hex}/sample-weights.bin"
    payload = b"aether-rustfs-checkpoint-payload-" + (b"\x00\x01\x02\x03" * 256)
    expected_sha256 = compute_sha256(payload)

    try:
        put_url = storage.generate_presigned_put_url(
            object_key,
            expires_in=300,
            content_type="application/octet-stream",
        )
        preflight = httpx.options(
            put_url,
            headers={
                "Origin": "http://localhost:5173",
                "Access-Control-Request-Method": "PUT",
                "Access-Control-Request-Headers": "content-type",
            },
            timeout=10.0,
        )
        assert preflight.status_code in {200, 204}, preflight.text
        assert preflight.headers.get("access-control-allow-origin") in {
            "*",
            "http://localhost:5173",
        }
        put_resp = httpx.put(
            put_url,
            content=payload,
            headers={"Content-Type": "application/octet-stream"},
            timeout=10.0,
        )
        assert put_resp.status_code in {200, 204}, put_resp.text

        meta = storage.get_object_metadata(object_key)
        assert meta.bucket == bucket
        assert meta.key == object_key
        assert meta.size_bytes == len(payload)

        get_url = storage.generate_presigned_get_url(object_key, expires_in=300)
        get_resp = httpx.get(get_url, timeout=10.0)
        assert get_resp.status_code == 200, get_resp.text
        assert get_resp.content == payload

        ok_check = storage.verify_object_sha256(object_key, expected_sha256)
        assert ok_check.matches is True
        assert ok_check.actual_sha256 == expected_sha256
        assert ok_check.size_bytes == len(payload)

        bad_check = storage.verify_object_sha256(object_key, "0" * 64)
        assert bad_check.matches is False
        assert bad_check.actual_sha256 == expected_sha256
    finally:
        storage.delete_object(object_key)

    with pytest.raises(StorageServiceError) as exc_info:
        storage.get_object_metadata(object_key)
    assert exc_info.value.status_code == 404
    assert exc_info.value.code == "ARTIFACT_NOT_FOUND"
