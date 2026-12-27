from __future__ import annotations

import asyncio
import json
import socket
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

import httpx
import pytest

from app.core.config import Settings, get_settings
from app.main import _is_trusted_proxy, _parse_trusted_proxy_networks, resolve_request_s3_origin
from app.services.lan_discovery import start_lan_discovery
from app.services.storage_service import (
    StorageService,
    StorageServiceError,
    compute_sha256,
    get_storage_service,
    reset_request_s3_origin,
    set_request_s3_origin,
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
        cors_rules = storage._internal_client.get_bucket_cors(Bucket=bucket)["CORSRules"]
        assert "ETag" in cors_rules[0]["ExposeHeaders"]
        assert "Content-Length" in cors_rules[0]["ExposeHeaders"]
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


def test_presigned_urls_use_public_endpoint_while_server_ops_use_internal() -> None:
    cfg = Settings(
        s3_endpoint_url="http://127.0.0.1:9000",
        s3_public_endpoint_url="http://100.64.0.10:9000/",
    )
    assert cfg.effective_s3_public_endpoint_url == "http://100.64.0.10:9000"

    storage = StorageService.from_settings(cfg)
    assert storage.endpoint_url == "http://127.0.0.1:9000"
    assert storage.public_endpoint_url == "http://100.64.0.10:9000"

    bucket = storage.ensure_bucket_exists()
    object_key = f"phase4a-tests/{uuid4().hex}/split-endpoint.bin"
    payload = b"aether-cross-machine-s3-payload-" + (b"\xaa\xbb" * 128)
    expected_sha256 = compute_sha256(payload)

    put_url = storage.generate_presigned_put_url(object_key, expires_in=300)
    get_url = storage.generate_presigned_get_url(object_key, expires_in=300)

    for url in (put_url, get_url):
        parsed = urlparse(url)
        query = parse_qs(parsed.query)
        assert parsed.scheme == "http"
        assert parsed.netloc == "100.64.0.10:9000"
        assert parsed.path == f"/{bucket}/{object_key}"
        assert query.get("X-Amz-Algorithm") == ["AWS4-HMAC-SHA256"]
        assert query.get("X-Amz-Signature") and len(query["X-Amz-Signature"][0]) == 64
        assert "host" in query.get("X-Amz-SignedHeaders", [])

    # Server-side operations still talk to internal 127.0.0.1:9000 endpoint cleanly.
    try:
        storage._internal_client.put_object(Bucket=bucket, Key=object_key, Body=payload)
        meta = storage.get_object_metadata(object_key)
        assert meta.size_bytes == len(payload)
        check = storage.verify_object_sha256(object_key, expected_sha256)
        assert check.matches is True
        assert check.actual_sha256 == expected_sha256
    finally:
        deleted = storage.delete_prefix(f"phase4a-tests/")
        assert deleted >= 0

    with pytest.raises(StorageServiceError) as exc_info:
        storage.get_object_metadata(object_key)
    assert exc_info.value.status_code == 404


def test_public_s3_endpoint_falls_back_when_none_or_blank_and_cache_resets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    none_cfg = Settings(
        s3_endpoint_url="http://127.0.0.1:9000/",
        s3_public_endpoint_url=None,
    )
    blank_cfg = Settings(
        s3_endpoint_url="http://127.0.0.1:9000/",
        s3_public_endpoint_url="   ",
    )
    assert none_cfg.effective_s3_public_endpoint_url == "http://127.0.0.1:9000"
    assert blank_cfg.effective_s3_public_endpoint_url == "http://127.0.0.1:9000"

    fallback_storage = StorageService.from_settings(blank_cfg)
    put_url = urlparse(fallback_storage.generate_presigned_put_url("phase4a/fallback.bin"))
    get_url = urlparse(fallback_storage.generate_presigned_get_url("phase4a/fallback.bin"))
    assert put_url.netloc == "127.0.0.1:9000"
    assert get_url.netloc == "127.0.0.1:9000"

    try:
        monkeypatch.setenv("S3_ENDPOINT_URL", "http://127.0.0.1:9000")
        monkeypatch.setenv("S3_PUBLIC_ENDPOINT_URL", "http://192.168.1.42:9000")
        get_settings.cache_clear()
        get_storage_service.cache_clear()

        cached_storage = get_storage_service()
        assert cached_storage is get_storage_service()
        assert cached_storage.public_endpoint_url == "http://192.168.1.42:9000"
        assert urlparse(cached_storage.generate_presigned_put_url("phase4a/cache.bin")).netloc == "192.168.1.42:9000"
    finally:
        monkeypatch.delenv("S3_PUBLIC_ENDPOINT_URL", raising=False)
        monkeypatch.delenv("S3_ENDPOINT_URL", raising=False)
        get_settings.cache_clear()
        get_storage_service.cache_clear()


def test_auto_s3_public_endpoint_derives_host_per_request() -> None:
    cfg = Settings(
        s3_endpoint_url="http://127.0.0.1:9000",
        s3_public_endpoint_url="auto",
    )
    assert cfg.is_auto_s3_public_endpoint is True
    assert cfg.effective_s3_public_endpoint_url == "http://127.0.0.1:9000"

    storage = StorageService.from_settings(cfg)
    assert storage.auto_public_endpoint is True
    assert storage.resolve_public_endpoint_url("192.168.1.42:8000") == "http://192.168.1.42:9000"
    assert storage.resolve_public_endpoint_url("100.64.0.10:8000") == "http://100.64.0.10:9000"
    assert storage.resolve_public_endpoint_url("[::1]:8000") == "http://[::1]:9000"
    assert storage.resolve_public_endpoint_url("testserver") == "http://127.0.0.1:9000"
    assert storage.resolve_public_endpoint_url("s3.aether.example.com", scheme="https") == "https://s3.aether.example.com"

    tok_https = set_request_s3_origin("https", "s3.aether.example.com")
    try:
        put_https = urlparse(storage.generate_presigned_put_url("auto/model.zip"))
        assert put_https.scheme == "https"
        assert put_https.netloc == "s3.aether.example.com"
    finally:
        reset_request_s3_origin(tok_https)

    tok_lan = set_request_s3_origin("http", "192.168.1.55:8000")
    try:
        put_lan = urlparse(storage.generate_presigned_put_url("auto/model.zip"))
        assert put_lan.netloc == "192.168.1.55:9000"
    finally:
        reset_request_s3_origin(tok_lan)

    tok_ts = set_request_s3_origin("http", "100.64.0.12:8000")
    try:
        get_ts = urlparse(storage.generate_presigned_get_url("auto/model.zip"))
        assert get_ts.netloc == "100.64.0.12:9000"
    finally:
        reset_request_s3_origin(tok_ts)


@pytest.mark.asyncio
async def test_lan_discovery_udp_broadcast_responder() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        probe_port = int(s.getsockname()[1])

    stop = await start_lan_discovery(api_port=8123, discovery_port=probe_port)
    try:
        def _probe_roundtrip() -> bytes:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                probe.settimeout(2.0)
                probe.sendto(b"AETHER_DISCOVER", ("127.0.0.1", probe_port))
                data, _addr = probe.recvfrom(2048)
                return data

        data = await asyncio.to_thread(_probe_roundtrip)
        payload = json.loads(data.decode("utf-8"))
        assert payload["service"] == "aether-control-plane"
        assert payload["port"] == 8123
        assert payload["hostname"]
    finally:
        await stop()


def test_delete_prefix_raises_on_partial_s3_errors() -> None:
    class _PartialFailClient:
        def list_objects_v2(self, **_kwargs):
            return {"Contents": [{"Key": "jobs/x/a.bin"}], "IsTruncated": False}

        def delete_objects(self, **_kwargs):
            return {"Errors": [{"Key": "jobs/x/a.bin", "Code": "InternalError"}]}

    storage = StorageService(
        endpoint_url="http://127.0.0.1:9000",
        access_key="k",
        secret_key="s",
        bucket_name="b",
        client=_PartialFailClient(),  # type: ignore[arg-type]
    )
    with pytest.raises(StorageServiceError) as exc_info:
        storage.delete_prefix("jobs/x/")
    assert exc_info.value.code == "STORAGE_DELETE_FAILED"


def test_presign_clients_lru_bounded_and_rejects_bad_hosts() -> None:
    cfg = Settings(
        s3_endpoint_url="http://127.0.0.1:9000",
        s3_public_endpoint_url="auto",
    )
    storage = StorageService.from_settings(cfg)
    assert storage.resolve_public_endpoint_url("bad..host:8000") == "http://127.0.0.1:9000"
    assert storage.resolve_public_endpoint_url("evil.com/@spoof:8000") == "http://127.0.0.1:9000"

    for idx in range(45):
        storage._get_presign_client(f"http://10.0.0.{idx + 1}:9000")
    assert len(storage._presign_clients) <= 32
    assert storage.public_endpoint_url in storage._presign_clients


def test_presigned_urls_never_expose_internal_hostnames() -> None:
    explicit_cfg = Settings(
        s3_endpoint_url="http://rustfs:9000",
        s3_public_endpoint_url="https://s3.aether.example.com",
        s3_access_key="test_access_key",
        s3_secret_key="test_secret_key",
    )
    explicit_storage = StorageService.from_settings(explicit_cfg)
    tok = set_request_s3_origin("http", "rustfs:9000")
    try:
        for url in (
            explicit_storage.generate_presigned_put_url("jobs/a/input.zip"),
            explicit_storage.generate_presigned_get_url("jobs/a/model.pt"),
        ):
            parsed = urlparse(url)
            assert parsed.scheme == "https"
            assert parsed.netloc == "s3.aether.example.com"
            assert "rustfs" not in (parsed.hostname or "")
            assert "rustfs:9000" not in url
    finally:
        reset_request_s3_origin(tok)

    auto_cfg = Settings(
        s3_endpoint_url="http://objectstore:9000",
        s3_public_endpoint_url="auto",
    )
    auto_storage = StorageService.from_settings(auto_cfg)
    auto_storage.public_endpoint_url = "https://s3.aether.example.com"
    assert auto_storage.resolve_public_endpoint_url("rustfs:9000") == "https://s3.aether.example.com"
    assert auto_storage.resolve_public_endpoint_url("objectstore:9000") == "https://s3.aether.example.com"
    assert auto_storage.resolve_public_endpoint_url("192.168.1.42:8000", scheme="http") == "http://192.168.1.42:9000"


def test_trusted_proxy_cidrs_gate_forwarded_headers() -> None:
    class _FakeClient:
        def __init__(self, host: str) -> None:
            self.host = host

    class _FakeUrl:
        scheme = "http"

    class _FakeRequest:
        def __init__(self, client_host: str | None, headers: dict[str, str]) -> None:
            self.client = _FakeClient(client_host) if client_host is not None else None
            self.headers = {k.lower(): v for k, v in headers.items()}
            self.url = _FakeUrl()

    cfg = Settings(trusted_proxy_cidrs="127.0.0.1/32, ::1/128, 172.16.0.0/12")
    networks = _parse_trusted_proxy_networks(cfg.trusted_proxy_cidrs)
    assert _is_trusted_proxy("172.18.0.2", networks) is True
    assert _is_trusted_proxy("::ffff:172.18.0.2", networks) is True
    assert _is_trusted_proxy("203.0.113.10", networks) is False
    assert _is_trusted_proxy("testclient", networks) is False
    assert _is_trusted_proxy(None, networks) is False

    # Untrusted public client cannot spoof X-Forwarded-Host or X-Forwarded-Proto.
    spoofed = _FakeRequest(
        "203.0.113.10",
        {
            "Host": "api.aether.example.com",
            "X-Forwarded-Host": "evil.example.com",
            "X-Forwarded-Proto": "https",
        },
    )
    assert resolve_request_s3_origin(spoofed, networks) == ("http", "api.aether.example.com")  # type: ignore[arg-type]

    # Missing/non-IP client fails closed.
    no_client = _FakeRequest(
        None,
        {
            "Host": "api.aether.example.com",
            "X-Forwarded-Host": "evil.example.com",
            "X-Forwarded-Proto": "https",
        },
    )
    assert resolve_request_s3_origin(no_client, networks) == ("http", "api.aether.example.com")  # type: ignore[arg-type]

    # Trusted Caddy bridge proxy forwards public host and scheme safely.
    proxied = _FakeRequest(
        "172.18.0.2",
        {
            "Host": "backend:8000",
            "X-Forwarded-Host": "s3.aether.example.com",
            "X-Forwarded-Proto": "https, http",
        },
    )
    assert resolve_request_s3_origin(proxied, networks) == ("https", "s3.aether.example.com")  # type: ignore[arg-type]

    # Invalid forwarded protocol falls back to request.url.scheme.
    bad_proto = _FakeRequest(
        "172.18.0.2",
        {
            "Host": "s3.aether.example.com",
            "X-Forwarded-Proto": "javascript",
        },
    )
    assert resolve_request_s3_origin(bad_proto, networks) == ("http", "s3.aether.example.com")  # type: ignore[arg-type]

    with pytest.raises(ValueError):
        Settings(trusted_proxy_cidrs="not-a-cidr")
