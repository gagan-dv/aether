from __future__ import annotations

import asyncio
from contextlib import contextmanager
import hashlib
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import threading
import time
import zipfile

import docker
import httpx
import pytest
import websockets

from agent import WorkerConfig, run_agent

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
BACKEND_PYTHON = BACKEND_DIR / ".venv" / "bin" / "python"
BACKEND_UVICORN = BACKEND_DIR / ".venv" / "bin" / "uvicorn"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _make_zip(files: dict[str, str]) -> tuple[bytes, str]:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    raw = buf.getvalue()
    return raw, hashlib.sha256(raw).hexdigest()


def _test_database_url() -> str:
    configured = os.environ.get(
        "TEST_DATABASE_URL",
        "postgresql+asyncpg://aether:aether_dev_password@127.0.0.1:5432/aether_test",
    )
    return configured


def _prepare_test_db(db_url: str) -> None:
    prep_script = f"""
import asyncio
import os
import subprocess
from pathlib import Path
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

db_url = {db_url!r}
backend_dir = Path({str(BACKEND_DIR)!r})

async def reset():
    engine = create_async_engine(db_url, poolclass=NullPool)
    try:
        async with engine.begin() as conn:
            await conn.execute(text(
                "TRUNCATE TABLE artifacts, job_events, job_workers, job_approvals, "
                "jobs, gpu_devices, workers, friendships, revoked_tokens, users CASCADE"
            ))
    finally:
        await engine.dispose()

env = os.environ.copy()
env["DATABASE_URL"] = db_url
subprocess.run(["{BACKEND_PYTHON}", "-m", "alembic", "upgrade", "head"], cwd=str(backend_dir), env=env, check=True)
asyncio.run(reset())
"""
    subprocess.run([str(BACKEND_PYTHON), "-c", prep_script], check=True)


@contextmanager
def _live_backend_server():
    db_url = _test_database_url()
    _prepare_test_db(db_url)
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env["DATABASE_URL"] = db_url
    env["WORKER_HEARTBEAT_TIMEOUT_SECONDS"] = "30"

    proc = subprocess.Popen(
        [str(BACKEND_UVICORN), "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(BACKEND_DIR),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    try:
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            try:
                r = httpx.get(f"{base_url}/health", timeout=1.0)
                if r.status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.15)
        else:
            out = proc.stdout.read().decode("utf-8", errors="replace") if proc.stdout else ""
            raise RuntimeError(f"Live uvicorn failed to start:\n{out}")

        yield base_url
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5.0)


def _list_managed_containers() -> list[dict[str, object]]:
    return docker.from_env().api.containers(all=True, filters={"label": ["aether.managed=true"]})


def _cleanup_s3_keys(keys: list[str]) -> None:
    if not keys:
        return
    script = f"""
import sys
sys.path.insert(0, {str(BACKEND_DIR)!r})
from app.services.storage_service import StorageService
s = StorageService.from_settings()
for k in {keys!r}:
    s.delete_object(k)
"""
    subprocess.run([str(BACKEND_PYTHON), "-c", script], check=False)


def _setup_friends_and_worker(client: httpx.Client, api_url: str) -> tuple[dict[str, str], dict[str, str], str, threading.Event, threading.Thread]:
    reg_a = client.post("/api/v1/auth/register", json={"name": "Alice Provider", "email": "e2e-a@aether.dev", "password": "password123"})
    reg_b = client.post("/api/v1/auth/register", json={"name": "Bob Requester", "email": "e2e-b@aether.dev", "password": "password123"})
    assert reg_a.status_code == 201 and reg_b.status_code == 201
    alice = reg_a.json()
    bob = reg_b.json()
    alice_h = {"Authorization": f"Bearer {alice['access_token']}"}
    bob_h = {"Authorization": f"Bearer {bob['access_token']}"}

    freq = client.post("/api/v1/friends/requests", json={"aether_id": alice["user"]["aether_id"]}, headers=bob_h)
    assert freq.status_code == 201
    f_id = freq.json()["friendship_id"]
    assert client.post(f"/api/v1/friends/requests/{f_id}/respond", json={"decision": "accepted"}, headers=alice_h).status_code == 200

    stop_event = threading.Event()
    cfg = WorkerConfig(
        api_url=api_url,
        access_token=alice["access_token"],
        email=None,
        password=None,
        worker_name="alice-e2e-rtx3050",
        hostname="e2e-host",
        listen_port=8765,
        heartbeat_interval_seconds=0.4,
        once=False,
        enable_job_execution=True,
        event_flush_interval_seconds=0.25,
    )
    agent_thread = threading.Thread(target=run_agent, args=(cfg,), kwargs={"external_stop_event": stop_event}, daemon=True)
    agent_thread.start()

    # Wait until worker is registered and enable GPU sharing
    worker_id: str | None = None
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        res = client.get("/api/v1/workers/me", headers=alice_h)
        if res.status_code == 200 and res.json()["workers"]:
            worker_id = res.json()["workers"][0]["worker_id"]
            break
        time.sleep(0.15)
    assert worker_id is not None, "Worker agent did not register in time"

    toggle = client.patch(f"/api/v1/workers/{worker_id}/sharing", json={"sharing_enabled": True}, headers=alice_h)
    assert toggle.status_code == 200
    return alice, bob, worker_id, stop_event, agent_thread


async def _collect_ws_until_terminal(ws_url: str, timeout: float = 45.0) -> list[dict[str, object]]:
    frames: list[dict[str, object]] = []
    async with websockets.connect(ws_url, open_timeout=10.0, close_timeout=5.0) as ws:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            remaining = max(0.1, deadline - time.monotonic())
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
            except websockets.ConnectionClosed:
                break
            frame = json.loads(raw)
            frames.append(frame)
            if frame.get("type") == "status" and frame.get("terminal") is True:
                break
    return frames


def test_agent_e2e_cuda_job_websocket_and_rustfs_roundtrip() -> None:
    s3_keys: list[str] = []
    with _live_backend_server() as api_url, httpx.Client(base_url=api_url, timeout=15.0) as client:
        alice, bob, worker_id, stop_event, agent_thread = _setup_friends_and_worker(client, api_url)
        alice_h = {"Authorization": f"Bearer {alice['access_token']}"}
        bob_h = {"Authorization": f"Bearer {bob['access_token']}"}

        try:
            train_script = """
from pathlib import Path
import torch
import torch.nn as nn

assert torch.cuda.is_available(), "CUDA unavailable inside sandbox"
device = torch.device("cuda:0")
torch.manual_seed(7)
net = nn.Sequential(nn.Linear(6, 12), nn.ReLU(), nn.Linear(12, 1)).to(device)
opt = torch.optim.SGD(net.parameters(), lr=0.05)
x = torch.randn(16, 6, device=device)
y = torch.randn(16, 1, device=device)
for step in range(4):
    opt.zero_grad()
    loss = nn.functional.mse_loss(net(x), y)
    loss.backward()
    opt.step()
    print(f"E2E_STEP={step} LOSS={loss.item():.4f}")

torch.save({"weights": net.state_dict()}, Path("/workspace/output/model.pt"))
print("E2E_CUDA_COMPLETE")
""".strip() + "\n"
            zip_bytes, zip_sha256 = _make_zip({"train.py": train_script, "requirements.txt": "torch>=2.0\n"})

            create_res = client.post(
                "/api/v1/jobs",
                json={
                    "job_name": "e2e-rtx3050-mlp",
                    "target_worker_id": worker_id,
                    "entry_file": "train.py",
                    "requirements_file": "requirements.txt",
                    "configuration": {"min_vram_mb": 256, "timeout_seconds": 60},
                    "archive_filename": "e2e_mlp.zip",
                    "archive_sha256": zip_sha256,
                    "archive_size_bytes": len(zip_bytes),
                },
                headers=bob_h,
            )
            assert create_res.status_code == 201, create_res.text
            created = create_res.json()
            job_id = created["job"]["job_id"]
            s3_keys.append(created["storage_key"])

            assert httpx.put(created["upload_url"], content=zip_bytes, timeout=15.0).status_code in {200, 204}
            assert client.post(f"/api/v1/jobs/{job_id}/upload-complete", headers=bob_h).status_code == 200

            ws_url = api_url.replace("http://", "ws://") + f"/api/v1/jobs/{job_id}/ws?token={bob['access_token']}"
            ws_frames: list[dict[str, object]] = []
            ws_exc: list[BaseException] = []

            def _run_ws() -> None:
                try:
                    ws_frames.extend(asyncio.run(_collect_ws_until_terminal(ws_url, timeout=45.0)))
                except BaseException as exc:
                    ws_exc.append(exc)

            ws_thread = threading.Thread(target=_run_ws, daemon=True)
            ws_thread.start()
            time.sleep(0.3)

            # User A approves; worker agent picks up and runs on RTX 3050
            assert client.post(
                f"/api/v1/jobs/{job_id}/respond",
                json={"decision": "approved"},
                headers=alice_h,
            ).status_code == 200

            ws_thread.join(timeout=45.0)
            assert not ws_exc, f"WebSocket error: {ws_exc}"
            assert not ws_thread.is_alive()

            event_msgs = [str(f["message"]) for f in ws_frames if f.get("type") == "event"]
            status_frames = [f for f in ws_frames if f.get("type") == "status"]
            assert any("E2E_CUDA_COMPLETE" in msg for msg in event_msgs), f"Got events: {event_msgs}"
            assert status_frames and status_frames[-1]["status"] == "completed"

            detail = client.get(f"/api/v1/jobs/{job_id}", headers=bob_h).json()
            assert detail["status"] == "completed"
            assert detail["phase_timings"]["t_train"] > 0.0
            assert detail["phase_timings"]["t_upload"] > 0.0
            out_artifacts = [a for a in detail["artifacts"] if a["artifact_type"] == "output_artifact"]
            assert len(out_artifacts) == 1
            ckpt = out_artifacts[0]
            s3_keys.append(ckpt["storage_key"])

            dl = httpx.get(ckpt["download_url"], timeout=15.0)
            assert dl.status_code == 200
            assert hashlib.sha256(dl.content).hexdigest() == ckpt["file_hash"]
            assert ckpt["size_bytes"] == len(dl.content)

            # Verify worker returned GPU status back to available
            time.sleep(0.6)
            me = client.get("/api/v1/workers/me", headers=alice_h).json()
            assert me["workers"][0]["gpus"][0]["status"] == "available"

            # Verify AST pre-flight check catches unsafe script inside agent cleanly
            bad_zip, bad_sha256 = _make_zip({"train.py": "import subprocess\nprint('should not run')\n"})
            bad_res = client.post(
                "/api/v1/jobs",
                json={
                    "job_name": "e2e-ast-reject",
                    "target_worker_id": worker_id,
                    "entry_file": "train.py",
                    "configuration": {},
                    "archive_filename": "bad.zip",
                    "archive_sha256": bad_sha256,
                    "archive_size_bytes": len(bad_zip),
                },
                headers=bob_h,
            ).json()
            bad_job_id = bad_res["job"]["job_id"]
            s3_keys.append(bad_res["storage_key"])
            assert httpx.put(bad_res["upload_url"], content=bad_zip, timeout=15.0).status_code in {200, 204}
            assert client.post(f"/api/v1/jobs/{bad_job_id}/upload-complete", headers=bob_h).status_code == 200
            assert client.post(
                f"/api/v1/jobs/{bad_job_id}/respond",
                json={"decision": "approved"},
                headers=alice_h,
            ).status_code == 200

            deadline = time.monotonic() + 10.0
            bad_detail = None
            while time.monotonic() < deadline:
                bad_detail = client.get(f"/api/v1/jobs/{bad_job_id}", headers=bob_h).json()
                if bad_detail["status"] == "failed":
                    break
                time.sleep(0.25)
            assert bad_detail is not None and bad_detail["status"] == "failed"
            bad_events = client.get(f"/api/v1/jobs/{bad_job_id}/events", headers=bob_h).json()["events"]
            assert any(ev["event_type"] == "preflight_failed" for ev in bad_events)
            assert _list_managed_containers() == []
        finally:
            stop_event.set()
            agent_thread.join(timeout=15.0)
            _cleanup_s3_keys(s3_keys)


def test_agent_e2e_remote_stop_and_sharing_kill_switch_abort_cuda() -> None:
    s3_keys: list[str] = []
    with _live_backend_server() as api_url, httpx.Client(base_url=api_url, timeout=15.0) as client:
        alice, bob, worker_id, stop_event, agent_thread = _setup_friends_and_worker(client, api_url)
        alice_h = {"Authorization": f"Bearer {alice['access_token']}"}
        bob_h = {"Authorization": f"Bearer {bob['access_token']}"}

        try:
            long_script = """
import time
import torch

x = torch.randn(512, 512, device="cuda")
print("CUDA_LOOP_RUNNING")
for i in range(300):
    _ = x @ x
    torch.cuda.synchronize()
    print(f"TICK={i}")
    time.sleep(0.2)
""".strip() + "\n"
            zip_bytes, zip_sha256 = _make_zip({"train.py": long_script})

            # Case 1: Requester stops running job via POST /api/v1/jobs/{id}/stop
            c1 = client.post(
                "/api/v1/jobs",
                json={
                    "job_name": "e2e-remote-stop",
                    "target_worker_id": worker_id,
                    "entry_file": "train.py",
                    "configuration": {"timeout_seconds": 60},
                    "archive_filename": "stop_case.zip",
                    "archive_sha256": zip_sha256,
                    "archive_size_bytes": len(zip_bytes),
                },
                headers=bob_h,
            ).json()
            j1 = c1["job"]["job_id"]
            s3_keys.append(c1["storage_key"])
            assert httpx.put(c1["upload_url"], content=zip_bytes, timeout=15.0).status_code in {200, 204}
            assert client.post(f"/api/v1/jobs/{j1}/upload-complete", headers=bob_h).status_code == 200
            assert client.post(f"/api/v1/jobs/{j1}/respond", json={"decision": "approved"}, headers=alice_h).status_code == 200

            # Wait for CUDA_LOOP_RUNNING log event
            deadline = time.monotonic() + 20.0
            seen_running = False
            while time.monotonic() < deadline:
                feed = client.get(f"/api/v1/jobs/{j1}/events", headers=bob_h).json()["events"]
                if any("CUDA_LOOP_RUNNING" in e["message"] for e in feed):
                    seen_running = True
                    break
                time.sleep(0.2)
            assert seen_running, "Job 1 did not emit CUDA_LOOP_RUNNING"

            assert client.post(f"/api/v1/jobs/{j1}/stop", headers=bob_h).status_code == 200
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                if _list_managed_containers() == [] and client.get(f"/api/v1/jobs/{j1}", headers=bob_h).json()["worker_assignment"]["finished_at"] is not None:
                    break
                time.sleep(0.2)
            j1_detail = client.get(f"/api/v1/jobs/{j1}", headers=bob_h).json()
            assert j1_detail["status"] == "stopped"
            assert j1_detail["worker_assignment"]["finished_at"] is not None
            assert _list_managed_containers() == []

            # Case 2: Provider disables GPU sharing mid-training (kill-switch)
            c2 = client.post(
                "/api/v1/jobs",
                json={
                    "job_name": "e2e-sharing-kill-switch",
                    "target_worker_id": worker_id,
                    "entry_file": "train.py",
                    "configuration": {"timeout_seconds": 60},
                    "archive_filename": "kill_case.zip",
                    "archive_sha256": zip_sha256,
                    "archive_size_bytes": len(zip_bytes),
                },
                headers=bob_h,
            ).json()
            j2 = c2["job"]["job_id"]
            s3_keys.append(c2["storage_key"])
            assert httpx.put(c2["upload_url"], content=zip_bytes, timeout=15.0).status_code in {200, 204}
            assert client.post(f"/api/v1/jobs/{j2}/upload-complete", headers=bob_h).status_code == 200
            assert client.post(f"/api/v1/jobs/{j2}/respond", json={"decision": "approved"}, headers=alice_h).status_code == 200

            deadline = time.monotonic() + 20.0
            seen_running_2 = False
            while time.monotonic() < deadline:
                feed2 = client.get(f"/api/v1/jobs/{j2}/events", headers=bob_h).json()["events"]
                if any("CUDA_LOOP_RUNNING" in e["message"] for e in feed2):
                    seen_running_2 = True
                    break
                time.sleep(0.2)
            assert seen_running_2, "Job 2 did not emit CUDA_LOOP_RUNNING"

            assert client.patch(
                f"/api/v1/workers/{worker_id}/sharing",
                json={"sharing_enabled": False},
                headers=alice_h,
            ).status_code == 200

            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                if _list_managed_containers() == [] and client.get(f"/api/v1/jobs/{j2}", headers=bob_h).json()["worker_assignment"]["finished_at"] is not None:
                    break
                time.sleep(0.2)
            j2_detail = client.get(f"/api/v1/jobs/{j2}", headers=bob_h).json()
            assert j2_detail["status"] == "stopped"
            assert j2_detail["worker_assignment"]["finished_at"] is not None
            assert _list_managed_containers() == []
        finally:
            stop_event.set()
            agent_thread.join(timeout=15.0)
            _cleanup_s3_keys(s3_keys)


def test_agent_corrupt_archive_reports_failed_and_cleans_stage() -> None:
    s3_keys: list[str] = []
    with _live_backend_server() as api_url, httpx.Client(base_url=api_url, timeout=15.0) as client:
        alice, bob, worker_id, stop_event, agent_thread = _setup_friends_and_worker(client, api_url)
        alice_h = {"Authorization": f"Bearer {alice['access_token']}"}
        bob_h = {"Authorization": f"Bearer {bob['access_token']}"}

        try:
            corrupt_bytes = b"not-a-valid-zip-archive-payload"
            corrupt_sha = hashlib.sha256(corrupt_bytes).hexdigest()
            created = client.post(
                "/api/v1/jobs",
                json={
                    "job_name": "e2e-corrupt-zip",
                    "target_worker_id": worker_id,
                    "entry_file": "train.py",
                    "configuration": {"timeout_seconds": 30},
                    "archive_filename": "corrupt.zip",
                    "archive_sha256": corrupt_sha,
                    "archive_size_bytes": len(corrupt_bytes),
                },
                headers=bob_h,
            ).json()
            job_id = created["job"]["job_id"]
            s3_keys.append(created["storage_key"])

            assert httpx.put(created["upload_url"], content=corrupt_bytes, timeout=15.0).status_code in {200, 204}
            assert client.post(f"/api/v1/jobs/{job_id}/upload-complete", headers=bob_h).status_code == 200
            assert client.post(f"/api/v1/jobs/{job_id}/respond", json={"decision": "approved"}, headers=alice_h).status_code == 200

            deadline = time.monotonic() + 20.0
            detail: dict[str, object] = {}
            while time.monotonic() < deadline:
                detail = client.get(f"/api/v1/jobs/{job_id}", headers=bob_h).json()
                if detail["status"] == "failed":
                    break
                time.sleep(0.2)

            assert detail.get("status") == "failed", f"Expected failed status for corrupt zip, got: {detail}"
            assert detail.get("worker_assignment", {}).get("finished_at") is not None
            events = client.get(f"/api/v1/jobs/{job_id}/events", headers=bob_h).json()["events"]
            assert any(ev["event_type"] == "preflight_failed" for ev in events)
        finally:
            stop_event.set()
            agent_thread.join(timeout=15.0)
            _cleanup_s3_keys(s3_keys)
