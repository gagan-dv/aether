from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
import json
import urllib.error
from uuid import UUID

import httpx
import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import Worker
from tests.conftest import auth_headers, register_user


def _sample_register_payload(
    worker_name: str = "ryzen-workstation",
    hostname: str = "ryzen-shine.local",
    gpu_name: str = "NVIDIA GeForce RTX 3050 Laptop GPU",
    total_vram_mb: int = 4096,
    available_vram_mb: int = 3759,
    utilization_percent: int = 6,
    temperature_c: int = 40,
) -> dict[str, object]:
    return {
        "worker_name": worker_name,
        "hostname": hostname,
        "cuda_version": "CUDA 12.4",
        "listen_port": 8443,
        "gpu_devices": [
            {
                "gpu_name": gpu_name,
                "total_vram_mb": total_vram_mb,
                "available_vram_mb": available_vram_mb,
                "utilization_percent": utilization_percent,
                "temperature_c": temperature_c,
                "status": "available",
            }
        ],
    }


@pytest.mark.asyncio
async def test_worker_routes_require_valid_non_revoked_jwt(
    client: httpx.AsyncClient,
) -> None:
    fake_wid = "00000000-0000-0000-0000-000000000001"
    assert (await client.post("/api/v1/workers/register", json=_sample_register_payload())).status_code == 401
    assert (await client.post(f"/api/v1/workers/{fake_wid}/heartbeat", json={"gpu_devices": []})).status_code == 401
    assert (await client.patch(f"/api/v1/workers/{fake_wid}/sharing", json={"sharing_enabled": True})).status_code == 401
    assert (await client.get("/api/v1/workers/me")).status_code == 401
    assert (await client.get("/api/v1/gpus/available")).status_code == 401

    alice = await register_user(client, "Alice Chen", "alice@aether.dev")
    headers = auth_headers(alice["token"])
    assert (await client.post("/api/v1/auth/logout", headers=headers)).status_code == 200

    revoked = await client.get("/api/v1/workers/me", headers=headers)
    assert revoked.status_code == 401
    assert revoked.json()["code"] == "TOKEN_REVOKED"


@pytest.mark.asyncio
async def test_worker_register_idempotent_heartbeat_and_sharing_toggle(
    client: httpx.AsyncClient,
    db_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    alice = await register_user(client, "Alice Chen", "alice@aether.dev")
    bob = await register_user(client, "Bob Verma", "bob@aether.dev")
    alice_h = auth_headers(alice["token"])
    bob_h = auth_headers(bob["token"])

    # Initial registration creates worker with sharing_enabled=False and online status.
    reg1 = await client.post(
        "/api/v1/workers/register",
        json=_sample_register_payload(),
        headers=alice_h,
    )
    assert reg1.status_code == 200, reg1.text
    worker_data = reg1.json()
    worker_id = worker_data["worker_id"]
    assert worker_data["sharing_enabled"] is False
    assert worker_data["status"] == "online"
    assert len(worker_data["gpus"]) == 1
    gpu_id = worker_data["gpus"][0]["gpu_id"]
    assert worker_data["gpus"][0]["gpu_name"] == "NVIDIA GeForce RTX 3050 Laptop GPU"
    assert worker_data["gpus"][0]["temperature_c"] == 40

    # Other user cannot toggle sharing or heartbeat Alice's worker (403).
    bob_toggle = await client.patch(
        f"/api/v1/workers/{worker_id}/sharing",
        json={"sharing_enabled": True},
        headers=bob_h,
    )
    bob_hb = await client.post(
        f"/api/v1/workers/{worker_id}/heartbeat",
        json={"gpu_devices": []},
        headers=bob_h,
    )
    assert bob_toggle.status_code == 403
    assert bob_hb.status_code == 403

    # Alice enables sharing via PATCH /sharing.
    toggle_on = await client.patch(
        f"/api/v1/workers/{worker_id}/sharing",
        json={"sharing_enabled": True},
        headers=alice_h,
    )
    assert toggle_on.status_code == 200
    assert toggle_on.json()["sharing_enabled"] is True

    # Idempotent re-register (and concurrent register) preserves worker_id, gpu_id, and sharing_enabled=True.
    r_a, r_b = await asyncio.gather(
        client.post(
            "/api/v1/workers/register",
            json=_sample_register_payload(available_vram_mb=3500, utilization_percent=18, temperature_c=45),
            headers=alice_h,
        ),
        client.post(
            "/api/v1/workers/register",
            json=_sample_register_payload(available_vram_mb=3500, utilization_percent=18, temperature_c=45),
            headers=alice_h,
        ),
    )
    assert r_a.status_code == 200
    assert r_b.status_code == 200
    assert r_a.json()["worker_id"] == worker_id
    assert r_b.json()["worker_id"] == worker_id
    assert r_a.json()["sharing_enabled"] is True
    assert r_a.json()["gpus"][0]["gpu_id"] == gpu_id

    # Heartbeat updates VRAM, utilization, status, temperature, and returns authoritative sharing_enabled.
    hb_res = await client.post(
        f"/api/v1/workers/{worker_id}/heartbeat",
        json={
            "gpu_devices": [
                {
                    "gpu_id": gpu_id,
                    "available_vram_mb": 2048,
                    "utilization_percent": 72,
                    "temperature_c": 61,
                    "status": "busy",
                }
            ]
        },
        headers=alice_h,
    )
    assert hb_res.status_code == 200
    hb_body = hb_res.json()
    assert hb_body["sharing_enabled"] is True
    assert hb_body["status"] == "online"
    assert hb_body["gpus"][0]["available_vram_mb"] == 2048
    assert hb_body["gpus"][0]["utilization_percent"] == 72
    assert hb_body["gpus"][0]["temperature_c"] == 61
    assert hb_body["gpus"][0]["status"] == "busy"

    # Toggle sharing off -> next heartbeat reflects sharing_enabled=False cleanly.
    toggle_off = await client.patch(
        f"/api/v1/workers/{worker_id}/sharing",
        json={"sharing_enabled": False},
        headers=alice_h,
    )
    assert toggle_off.status_code == 200
    assert toggle_off.json()["sharing_enabled"] is False

    hb2 = await client.post(
        f"/api/v1/workers/{worker_id}/heartbeat",
        json={
            "gpu_devices": [
                {
                    "available_vram_mb": 3800,
                    "utilization_percent": 4,
                    "status": "available",
                }
            ]
        },
        headers=alice_h,
    )
    assert hb2.status_code == 200
    assert hb2.json()["sharing_enabled"] is False

    # Stale last_seen (> 30s) causes GET /workers/me to compute offline status for worker and GPUs.
    async with db_session_factory() as db:
        await db.execute(
            update(Worker)
            .where(Worker.worker_id == UUID(worker_id))
            .values(last_seen=datetime.now(UTC) - timedelta(seconds=45))
        )
        await db.commit()

    me_res = await client.get("/api/v1/workers/me", headers=alice_h)
    assert me_res.status_code == 200
    assert me_res.json()["workers"][0]["status"] == "offline"
    assert me_res.json()["workers"][0]["gpus"][0]["status"] == "offline"


@pytest.mark.asyncio
async def test_available_gpus_enforces_friends_sharing_liveness_and_self_exclusion(
    client: httpx.AsyncClient,
    db_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    alice = await register_user(client, "Alice Chen", "alice@aether.dev")
    bob = await register_user(client, "Bob Verma", "bob@aether.dev")
    charlie = await register_user(client, "Charlie Rao", "charlie@aether.dev")
    dana = await register_user(client, "Dana Patel", "dana@aether.dev")

    alice_h = auth_headers(alice["token"])
    bob_h = auth_headers(bob["token"])
    charlie_h = auth_headers(charlie["token"])
    dana_h = auth_headers(dana["token"])

    # Register workers for Alice, Bob, Charlie, and Dana.
    alice_w = (
        await client.post(
            "/api/v1/workers/register",
            json=_sample_register_payload("alice-node", "alice.local", "RTX 4090", 24576, 22000, 5),
            headers=alice_h,
        )
    ).json()["worker_id"]
    bob_w = (
        await client.post(
            "/api/v1/workers/register",
            json=_sample_register_payload("bob-node", "bob.local", "A100 80GB", 81920, 79000, 8),
            headers=bob_h,
        )
    ).json()["worker_id"]
    charlie_w = (
        await client.post(
            "/api/v1/workers/register",
            json=_sample_register_payload("charlie-node", "charlie.local", "RTX 4080", 16384, 15000, 12),
            headers=charlie_h,
        )
    ).json()["worker_id"]
    dana_w = (
        await client.post(
            "/api/v1/workers/register",
            json=_sample_register_payload("dana-node", "dana.local", "RTX 3090", 24576, 21000, 3),
            headers=dana_h,
        )
    ).json()["worker_id"]

    # Enable sharing on Alice, Bob, Charlie, Dana.
    for w_id, hdrs in [
        (alice_w, alice_h),
        (bob_w, bob_h),
        (charlie_w, charlie_h),
        (dana_w, dana_h),
    ]:
        res = await client.patch(
            f"/api/v1/workers/{w_id}/sharing",
            json={"sharing_enabled": True},
            headers=hdrs,
        )
        assert res.status_code == 200

    # Alice & Bob: accepted friendship.
    req_ab = (
        await client.post(
            "/api/v1/friends/requests",
            json={"aether_id": bob["aether_id"]},
            headers=alice_h,
        )
    ).json()
    fid_ab = req_ab["friendship_id"]
    assert (
        await client.post(
            f"/api/v1/friends/requests/{fid_ab}/respond",
            json={"decision": "accepted"},
            headers=bob_h,
        )
    ).status_code == 200

    # Alice & Charlie: only pending (NOT accepted yet).
    await client.post(
        "/api/v1/friends/requests",
        json={"aether_id": charlie["aether_id"]},
        headers=alice_h,
    )
    # Dana is NOT a friend at all.

    # Alice sees ONLY Bob's GPU (not Alice's own, not pending Charlie, not stranger Dana).
    avail_1 = (await client.get("/api/v1/gpus/available", headers=alice_h)).json()
    assert len(avail_1["gpus"]) == 1
    bob_gpu = avail_1["gpus"][0]
    assert bob_gpu["owner_name"] == "Bob Verma"
    assert bob_gpu["owner_aether_id"] == bob["aether_id"]
    assert bob_gpu["worker_id"] == bob_w
    assert bob_gpu["worker_name"] == "bob-node"
    assert bob_gpu["gpu_name"] == "A100 80GB"
    assert bob_gpu["total_vram_mb"] == 81920
    assert bob_gpu["available_vram_mb"] == 79000
    assert bob_gpu["utilization_percent"] == 8
    assert bob_gpu["status"] == "available"
    assert "last_seen" in bob_gpu

    # If Bob disables sharing, Bob's GPU vanishes immediately.
    await client.patch(
        f"/api/v1/workers/{bob_w}/sharing",
        json={"sharing_enabled": False},
        headers=bob_h,
    )
    avail_2 = (await client.get("/api/v1/gpus/available", headers=alice_h)).json()
    assert avail_2["gpus"] == []

    # Re-enable Bob's sharing, then simulate stale heartbeat (> 30s) -> excluded.
    await client.patch(
        f"/api/v1/workers/{bob_w}/sharing",
        json={"sharing_enabled": True},
        headers=bob_h,
    )
    async with db_session_factory() as db:
        await db.execute(
            update(Worker)
            .where(Worker.worker_id == UUID(bob_w))
            .values(last_seen=datetime.now(UTC) - timedelta(seconds=60))
        )
        await db.commit()

    avail_stale = (await client.get("/api/v1/gpus/available", headers=alice_h)).json()
    assert avail_stale["gpus"] == []

    # Fresh heartbeat brings Bob back, then unfriending excludes Bob immediately.
    await client.post(
        f"/api/v1/workers/{bob_w}/heartbeat",
        json={"gpu_devices": []},
        headers=bob_h,
    )
    assert len((await client.get("/api/v1/gpus/available", headers=alice_h)).json()["gpus"]) == 1

    await client.delete(f"/api/v1/friends/{fid_ab}", headers=alice_h)
    avail_unfriended = (await client.get("/api/v1/gpus/available", headers=alice_h)).json()
    assert avail_unfriended["gpus"] == []


@pytest.mark.asyncio
async def test_worker_advertised_host_and_ddp_interface_validation_and_defaults(
    client: httpx.AsyncClient,
) -> None:
    alice = await register_user(client, "Alice Chen", "alice@aether.dev")
    alice_h = auth_headers(alice["token"])

    # Omitting advertised_host/ddp_interface defaults to advertised_host='127.0.0.1' and ddp_interface=None.
    default_reg = await client.post(
        "/api/v1/workers/register",
        json=_sample_register_payload("default-node", "default.local"),
        headers=alice_h,
    )
    assert default_reg.status_code == 200, default_reg.text
    default_body = default_reg.json()
    assert default_body["advertised_host"] == "127.0.0.1"
    assert default_body["ddp_interface"] is None

    # Registering with Tailscale IP and DDP interface strips whitespace and persists across responses.
    net_payload = _sample_register_payload("tailscale-node", "gpu-box.local")
    net_payload["advertised_host"] = "  100.64.0.10  "
    net_payload["ddp_interface"] = "  tailscale0  "
    reg_net = await client.post(
        "/api/v1/workers/register",
        json=net_payload,
        headers=alice_h,
    )
    assert reg_net.status_code == 200, reg_net.text
    reg_body = reg_net.json()
    wid = reg_body["worker_id"]
    assert reg_body["advertised_host"] == "100.64.0.10"
    assert reg_body["ddp_interface"] == "tailscale0"

    me_body = (await client.get("/api/v1/workers/me", headers=alice_h)).json()
    by_id = {w["worker_id"]: w for w in me_body["workers"]}
    assert by_id[wid]["advertised_host"] == "100.64.0.10"
    assert by_id[wid]["ddp_interface"] == "tailscale0"

    # Heartbeat omitting networking fields preserves existing values.
    hb_keep = await client.post(
        f"/api/v1/workers/{wid}/heartbeat",
        json={"gpu_devices": []},
        headers=alice_h,
    )
    assert hb_keep.status_code == 200
    assert hb_keep.json()["advertised_host"] == "100.64.0.10"
    assert hb_keep.json()["ddp_interface"] == "tailscale0"

    # Heartbeat can update advertised_host (including RFC-1123 / IPv6) and clear/update ddp_interface.
    hb_update = await client.post(
        f"/api/v1/workers/{wid}/heartbeat",
        json={
            "gpu_devices": [],
            "advertised_host": "node-1.tailnet.ts.net",
            "ddp_interface": "wlan0",
        },
        headers=alice_h,
    )
    assert hb_update.status_code == 200
    assert hb_update.json()["advertised_host"] == "node-1.tailnet.ts.net"
    assert hb_update.json()["ddp_interface"] == "wlan0"

    hb_ipv6 = await client.post(
        f"/api/v1/workers/{wid}/heartbeat",
        json={
            "gpu_devices": [],
            "advertised_host": "fd7a:115c:a1e0::1",
            "ddp_interface": "",
        },
        headers=alice_h,
    )
    assert hb_ipv6.status_code == 200
    assert hb_ipv6.json()["advertised_host"] == "fd7a:115c:a1e0::1"
    assert hb_ipv6.json()["ddp_interface"] is None

    # Malformed advertised_host and ddp_interface return HTTP 422 on both register and heartbeat.
    for bad_host in (
        "http://10.0.0.5/bad",
        "10.0.0.5/path",
        "10.0.0.5:8000",
        "bad host",
        "999.999.999.999",
        "   ",
    ):
        bad_reg = dict(net_payload, advertised_host=bad_host)
        assert (
            await client.post("/api/v1/workers/register", json=bad_reg, headers=alice_h)
        ).status_code == 422
        assert (
            await client.post(
                f"/api/v1/workers/{wid}/heartbeat",
                json={"gpu_devices": [], "advertised_host": bad_host},
                headers=alice_h,
            )
        ).status_code == 422

    bad_iface_reg = dict(net_payload, ddp_interface="eth0/bad")
    assert (
        await client.post("/api/v1/workers/register", json=bad_iface_reg, headers=alice_h)
    ).status_code == 422
    assert (
        await client.post(
            f"/api/v1/workers/{wid}/heartbeat",
            json={"gpu_devices": [], "ddp_interface": "x" * 65},
            headers=alice_h,
        )
    ).status_code == 422


@pytest.mark.asyncio
async def test_gpu_hardware_runtime_telemetry_and_peer_reachability(
    client: httpx.AsyncClient,
) -> None:
    alice = await register_user(client, "Alice Runtime", "alice-rt@aether.dev")
    bob = await register_user(client, "Bob Runtime", "bob-rt@aether.dev")
    stranger = await register_user(client, "Eve Outsider", "eve-rt@aether.dev")
    alice_h = auth_headers(alice["token"])
    bob_h = auth_headers(bob["token"])
    stranger_h = auth_headers(stranger["token"])

    # Become friends (Alice <-> Bob).
    req = (
        await client.post(
            "/api/v1/friends/requests",
            json={"aether_id": bob["aether_id"]},
            headers=alice_h,
        )
    ).json()
    assert (
        await client.post(
            f"/api/v1/friends/requests/{req['friendship_id']}/respond",
            json={"decision": "accepted"},
            headers=bob_h,
        )
    ).status_code == 200

    # Register Bob's worker with extended hardware + runtime telemetry.
    reg_payload = _sample_register_payload("bob-rt-node", "bob-rt.local")
    reg_payload["advertised_host"] = "100.64.0.42"
    reg_payload["listen_port"] = 59999
    reg_payload["driver_version"] = "570.133.20"
    reg_payload["pytorch_version"] = "2.6.0+cu124"
    reg_payload["cuda_runtime_version"] = "CUDA 12.4"
    reg_payload["gpu_devices"][0]["compute_capability"] = "8.6"
    reg = await client.post("/api/v1/workers/register", json=reg_payload, headers=bob_h)
    assert reg.status_code == 200, reg.text
    reg_body = reg.json()
    bob_wid = reg_body["worker_id"]
    assert reg_body["driver_version"] == "570.133.20"
    assert reg_body["pytorch_version"] == "2.6.0+cu124"
    assert reg_body["cuda_runtime_version"] == "CUDA 12.4"
    assert reg_body["gpus"][0]["compute_capability"] == "8.6"

    # Enable sharing so Alice sees Bob in /api/v1/gpus/available with full telemetry.
    assert (
        await client.patch(
            f"/api/v1/workers/{bob_wid}/sharing",
            json={"sharing_enabled": True},
            headers=bob_h,
        )
    ).status_code == 200
    avail = (await client.get("/api/v1/gpus/available", headers=alice_h)).json()["gpus"]
    assert len(avail) == 1
    assert avail[0]["advertised_host"] == "100.64.0.42"
    assert avail[0]["listen_port"] == 59999
    assert avail[0]["driver_version"] == "570.133.20"
    assert avail[0]["pytorch_version"] == "2.6.0+cu124"
    assert avail[0]["cuda_runtime_version"] == "CUDA 12.4"
    assert avail[0]["compute_capability"] == "8.6"

    # Partial heartbeat omitting new fields preserves existing values.
    hb_keep = await client.post(
        f"/api/v1/workers/{bob_wid}/heartbeat",
        json={"gpu_devices": []},
        headers=bob_h,
    )
    assert hb_keep.status_code == 200
    assert hb_keep.json()["gpus"][0]["compute_capability"] == "8.6"

    # Stranger receives 404 from reachability endpoint.
    stranger_probe = await client.get(
        f"/api/v1/gpus/{bob_wid}/reachability",
        headers=stranger_h,
    )
    assert stranger_probe.status_code == 404

    # Friend probing Tailscale host returns classified tailscale network.
    ts_probe = await client.get(f"/api/v1/gpus/{bob_wid}/reachability", headers=alice_h)
    assert ts_probe.status_code == 200
    ts_body = ts_probe.json()
    assert ts_body["network_class"] == "tailscale"
    assert ts_body["advertised_host"] == "100.64.0.42"

    # Localhost worker produces fast LAN TCP RST reachability when port is idle.
    hb_lan = await client.post(
        f"/api/v1/workers/{bob_wid}/heartbeat",
        json={"gpu_devices": [], "advertised_host": "127.0.0.1"},
        headers=bob_h,
    )
    assert hb_lan.status_code == 200
    lan_probe = await client.get(f"/api/v1/gpus/{bob_wid}/reachability", headers=alice_h)
    assert lan_probe.status_code == 200
    lan_body = lan_probe.json()
    assert lan_body["network_class"] == "lan"
    assert lan_body["reachable"] is True
    assert lan_body["latency_ms"] is not None and lan_body["latency_ms"] >= 1


@pytest.mark.asyncio
async def test_headscale_preauth_key_minting_and_fallback(
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    import logging

    from app.core import config as app_config
    from app.services import headscale_service

    alice = await register_user(client, "Alice Mesh", "alice-mesh@aether.dev")
    alice_h = auth_headers(alice["token"])

    # Unconfigured Headscale leaves mesh fields null and never blocks registration.
    app_config.get_settings.cache_clear()
    monkeypatch.delenv("HEADSCALE_URL", raising=False)
    monkeypatch.delenv("HEADSCALE_API_KEY", raising=False)
    reg_unset = await client.post(
        "/api/v1/workers/register",
        json=_sample_register_payload("lan-node", "lan.local"),
        headers=alice_h,
    )
    assert reg_unset.status_code == 200
    assert reg_unset.json()["mesh_login_server"] is None
    assert reg_unset.json()["mesh_auth_key"] is None

    # Invalid URL scheme (e.g. file://) is rejected before urlopen is called.
    called_urlopen = False

    def fail_if_called(_req: object, timeout: float = 5.0) -> object:
        nonlocal called_urlopen
        called_urlopen = True
        raise AssertionError("urlopen must not be called for invalid HEADSCALE_URL")

    monkeypatch.setattr(headscale_service.urllib.request, "urlopen", fail_if_called)
    monkeypatch.setenv("HEADSCALE_URL", "file:///etc/passwd")
    monkeypatch.setenv("HEADSCALE_API_KEY", "hs-admin-secret")
    app_config.get_settings.cache_clear()
    try:
        bad_scheme_payload = _sample_register_payload("bad-scheme-node", "bad.local")
        bad_scheme_payload["mesh_capable"] = True
        reg_bad_scheme = await client.post(
            "/api/v1/workers/register",
            json=bad_scheme_payload,
            headers=alice_h,
        )
        assert reg_bad_scheme.status_code == 200
        assert reg_bad_scheme.json()["mesh_login_server"] is None
        assert reg_bad_scheme.json()["mesh_auth_key"] is None
        assert called_urlopen is False
    finally:
        app_config.get_settings.cache_clear()

    # Configured Headscale mints an ephemeral, non-reusable pre-auth key via POST /api/v1/preauthkey.
    captured: dict[str, object] = {}

    class FakeResp:
        def __enter__(self) -> "FakeResp":
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def read(self) -> bytes:
            return json.dumps({"preAuthKey": {"key": "hskey-ephemeral-123"}}).encode("utf-8")

    def fake_urlopen(req: object, timeout: float = 5.0) -> FakeResp:
        captured["url"] = getattr(req, "full_url")
        captured["method"] = getattr(req, "get_method")()
        captured["headers"] = dict(getattr(req, "headers"))
        captured["body"] = json.loads(getattr(req, "data").decode("utf-8"))
        captured["timeout"] = timeout
        return FakeResp()

    monkeypatch.setattr(headscale_service.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setenv("HEADSCALE_URL", "https://mesh.aether.example.com/")
    monkeypatch.setenv("HEADSCALE_API_KEY", "hs-admin-secret")
    monkeypatch.setenv("HEADSCALE_USER", "aether-peers")
    app_config.get_settings.cache_clear()
    try:
        # Non-mesh-capable workers skip Headscale pre-auth key minting entirely.
        non_mesh_calls = 0

        def fail_if_non_mesh_called(_req: object, timeout: float = 5.0) -> FakeResp:
            nonlocal non_mesh_calls
            non_mesh_calls += 1
            raise AssertionError("Headscale key must not be minted when mesh_capable=False")

        monkeypatch.setattr(headscale_service.urllib.request, "urlopen", fail_if_non_mesh_called)
        reg_no_mesh = await client.post(
            "/api/v1/workers/register",
            json=_sample_register_payload("no-mesh-node", "nomesh.local"),
            headers=alice_h,
        )
        assert reg_no_mesh.status_code == 200
        assert reg_no_mesh.json()["mesh_login_server"] is None
        assert reg_no_mesh.json()["mesh_auth_key"] is None
        assert non_mesh_calls == 0

        monkeypatch.setattr(headscale_service.urllib.request, "urlopen", fake_urlopen)
        mesh_payload = _sample_register_payload("mesh-node", "mesh.local")
        mesh_payload["mesh_capable"] = True
        reg_mesh = await client.post(
            "/api/v1/workers/register",
            json=mesh_payload,
            headers=alice_h,
        )
        assert reg_mesh.status_code == 200, reg_mesh.text
        body = reg_mesh.json()
        assert body["mesh_login_server"] == "https://mesh.aether.example.com"
        assert body["mesh_auth_key"] == "hskey-ephemeral-123"
        assert captured["url"] == "https://mesh.aether.example.com/api/v1/preauthkey"
        assert captured["method"] == "POST"
        sent_body = captured["body"]
        assert isinstance(sent_body, dict)
        assert sent_body["user"] == "aether-peers"
        assert sent_body["reusable"] is False
        assert sent_body["ephemeral"] is True
        assert "expiration" in sent_body

        # Headscale 401/403 auth errors log at ERROR and return None gracefully.
        def fake_auth_fail(_req: object, timeout: float = 5.0) -> FakeResp:
            raise urllib.error.HTTPError(
                "https://mesh.aether.example.com/api/v1/preauthkey",
                401,
                "Unauthorized",
                hdrs=None,  # type: ignore[arg-type]
                fp=None,
            )

        monkeypatch.setattr(headscale_service.urllib.request, "urlopen", fake_auth_fail)
        with caplog.at_level(logging.ERROR, logger="aether.headscale"):
            auth_fail_payload = _sample_register_payload("mesh-auth-fail", "mesh-auth.local")
            auth_fail_payload["mesh_capable"] = True
            reg_auth_fail = await client.post(
                "/api/v1/workers/register",
                json=auth_fail_payload,
                headers=alice_h,
            )
        assert reg_auth_fail.status_code == 200
        assert reg_auth_fail.json()["mesh_login_server"] is None
        assert reg_auth_fail.json()["mesh_auth_key"] is None
        assert any(rec.levelno == logging.ERROR and "401" in rec.getMessage() for rec in caplog.records)

        # Headscale transient network errors fail gracefully so worker registration still succeeds.
        def fake_fail(_req: object, timeout: float = 5.0) -> FakeResp:
            raise urllib.error.URLError("connection refused")

        monkeypatch.setattr(headscale_service.urllib.request, "urlopen", fake_fail)
        fail_payload = _sample_register_payload("mesh-fallback", "mesh2.local")
        fail_payload["mesh_capable"] = True
        reg_fail = await client.post(
            "/api/v1/workers/register",
            json=fail_payload,
            headers=alice_h,
        )
        assert reg_fail.status_code == 200
        assert reg_fail.json()["mesh_login_server"] is None
        assert reg_fail.json()["mesh_auth_key"] is None
    finally:
        app_config.get_settings.cache_clear()
