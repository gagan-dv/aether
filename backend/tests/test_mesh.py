from __future__ import annotations

import io
import json
import logging
import urllib.error

import httpx
import pytest

from app.core import config as app_config
from app.services import headscale_service
from tests.conftest import auth_headers, register_user


@pytest.mark.asyncio
async def test_mesh_auth_key_requires_authentication(client: httpx.AsyncClient) -> None:
    resp = await client.post("/api/v1/mesh/auth-key")
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_mesh_auth_key_returns_503_when_unconfigured_or_invalid_url(
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alice = await register_user(client, "Alice Mesh Key", "alice-mesh-key@aether.dev")
    headers = auth_headers(alice["token"])

    monkeypatch.delenv("HEADSCALE_URL", raising=False)
    monkeypatch.delenv("HEADSCALE_API_KEY", raising=False)
    monkeypatch.delenv("HEADSCALE_USER_ID", raising=False)
    app_config.get_settings.cache_clear()
    try:
        unset_resp = await client.post("/api/v1/mesh/auth-key", headers=headers)
        assert unset_resp.status_code == 503
        assert "not configured" in unset_resp.json()["detail"].lower()

        def fail_if_called(_req: object, timeout: float = 5.0) -> object:
            raise AssertionError("urlopen must not run for invalid HEADSCALE_URL")

        monkeypatch.setattr(headscale_service.urllib.request, "urlopen", fail_if_called)
        monkeypatch.setenv("HEADSCALE_URL", "file:///etc/passwd")
        monkeypatch.setenv("HEADSCALE_API_KEY", "hs-secret-admin-key")
        app_config.get_settings.cache_clear()
        invalid_resp = await client.post("/api/v1/mesh/auth-key", headers=headers)
        assert invalid_resp.status_code == 503
        assert "invalid" in invalid_resp.json()["detail"].lower()
    finally:
        app_config.get_settings.cache_clear()


@pytest.mark.asyncio
async def test_mesh_auth_key_mints_ephemeral_key_without_logging_secrets(
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    alice = await register_user(client, "Bob Mesh Key", "bob-mesh-key@aether.dev")
    headers = auth_headers(alice["token"])
    api_key = "hs-admin-super-secret-token"
    issued_key = "hskey-auth-ephemeral-xyz789"
    expected_expiry = "2027-01-01T05:00:00Z"
    captured: dict[str, object] = {}

    class FakeResp:
        def __enter__(self) -> "FakeResp":
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def read(self) -> bytes:
            return json.dumps(
                {
                    "preAuthKey": {
                        "key": issued_key,
                        "expiration": expected_expiry,
                    }
                }
            ).encode("utf-8")

    def fake_urlopen(req: object, timeout: float = 5.0) -> FakeResp:
        captured["url"] = getattr(req, "full_url")
        captured["method"] = getattr(req, "get_method")()
        captured["headers"] = dict(getattr(req, "headers"))
        captured["body"] = json.loads(getattr(req, "data").decode("utf-8"))
        captured["timeout"] = timeout
        return FakeResp()

    monkeypatch.setattr(headscale_service.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setenv("HEADSCALE_URL", "https://mesh.65.2.80.12.sslip.io/")
    monkeypatch.setenv("HEADSCALE_API_KEY", api_key)
    monkeypatch.setenv("HEADSCALE_USER_ID", "1")
    app_config.get_settings.cache_clear()
    try:
        with caplog.at_level(logging.DEBUG, logger="aether.headscale"):
            resp = await client.post("/api/v1/mesh/auth-key", headers=headers)
        assert resp.status_code == 200, resp.text
        assert resp.json() == {
            "login_server": "https://mesh.65.2.80.12.sslip.io",
            "auth_key": issued_key,
            "expires_at": expected_expiry,
        }
        assert captured["url"] == "https://mesh.65.2.80.12.sslip.io/api/v1/preauthkey"
        assert captured["method"] == "POST"
        sent_body = captured["body"]
        assert isinstance(sent_body, dict)
        assert sent_body["user"] == "1"
        assert sent_body["reusable"] is False
        assert sent_body["ephemeral"] is True
        assert api_key not in caplog.text
        assert issued_key not in caplog.text
    finally:
        app_config.get_settings.cache_clear()


@pytest.mark.asyncio
async def test_mesh_auth_key_handles_upstream_http_error_with_503(
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    alice = await register_user(client, "Carol Mesh Key", "carol-mesh-key@aether.dev")
    headers = auth_headers(alice["token"])
    api_key = "hs-admin-secret-never-log"

    def fail_http(req: object, timeout: float = 5.0) -> object:
        del timeout
        raise urllib.error.HTTPError(
            url=getattr(req, "full_url"),
            code=403,
            msg="Forbidden",
            hdrs=None,  # type: ignore[arg-type]
            fp=io.BytesIO(b"forbidden"),
        )

    monkeypatch.setattr(headscale_service.urllib.request, "urlopen", fail_http)
    monkeypatch.setenv("HEADSCALE_URL", "https://mesh.65.2.80.12.sslip.io")
    monkeypatch.setenv("HEADSCALE_API_KEY", api_key)
    monkeypatch.setenv("HEADSCALE_USER_ID", "1")
    app_config.get_settings.cache_clear()
    try:
        with caplog.at_level(logging.DEBUG, logger="aether.headscale"):
            resp = await client.post("/api/v1/mesh/auth-key", headers=headers)
        assert resp.status_code == 503
        assert api_key not in caplog.text
    finally:
        app_config.get_settings.cache_clear()
