"""Optional self-hosted Headscale pre-auth key minting client."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
import json
import logging
import urllib.error
from urllib.parse import urlparse
import urllib.request

logger = logging.getLogger("aether.headscale")


def validate_headscale_url(raw_url: str) -> str | None:
    """Validate that Headscale URL uses http:// or https:// with a non-empty host."""
    cleaned = raw_url.strip().rstrip("/")
    if not cleaned:
        return None
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        logger.warning(
            "Ignoring invalid HEADSCALE_URL %r: expected http:// or https:// with a host.",
            raw_url,
        )
        return None
    return cleaned


def _request_preauth_key(
    base_url: str,
    api_key: str,
    user: str,
    *,
    ttl_minutes: int = 10,
    timeout_seconds: float = 5.0,
) -> str | None:
    endpoint = f"{base_url}/api/v1/preauthkey"
    expiration = (datetime.now(UTC) + timedelta(minutes=ttl_minutes)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    body = json.dumps(
        {
            "user": user,
            "reusable": False,
            "ephemeral": True,
            "expiration": expiration,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            if exc.code in {401, 403}:
                logger.error(
                    "Headscale authentication failed (HTTP %s) for %s: check HEADSCALE_API_KEY configuration.",
                    exc.code,
                    endpoint,
                )
            else:
                logger.warning("Headscale HTTP %s error for %s: %s", exc.code, endpoint, exc.reason)
        finally:
            exc.close()
        return None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        logger.warning("Headscale pre-auth key minting failed for %s: %s", endpoint, exc)
        return None

    if isinstance(payload, dict):
        nested = payload.get("preAuthKey")
        if isinstance(nested, dict) and isinstance(nested.get("key"), str) and nested["key"].strip():
            return nested["key"].strip()
        direct = payload.get("key")
        if isinstance(direct, str) and direct.strip():
            return direct.strip()
    logger.warning("Headscale response from %s did not contain a pre-auth key.", endpoint)
    return None


async def mint_headscale_preauth_key(
    *,
    headscale_url: str | None,
    headscale_api_key: str | None,
    headscale_user: str = "aether-peers",
) -> tuple[str | None, str | None]:
    """Mint an ephemeral Headscale pre-auth key when configured; fail gracefully otherwise."""
    clean_url = validate_headscale_url(headscale_url or "")
    clean_key = (headscale_api_key or "").strip()
    clean_user = (headscale_user or "aether-peers").strip() or "aether-peers"
    if not clean_url or not clean_key:
        return None, None
    key = await asyncio.to_thread(_request_preauth_key, clean_url, clean_key, clean_user)
    if key is None:
        return None, None
    return clean_url, key
