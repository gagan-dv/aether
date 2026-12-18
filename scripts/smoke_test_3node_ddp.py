#!/usr/bin/env python3
"""End-to-end 3-worker single-machine Distributed (DDP) smoke test for Aether.

Simulates 3 independent peer GPU laptops (`node_a`, `node_b`, `node_c`) on this
host using isolated worker subprocesses (`advertised_host=127.0.0.1`,
`ddp_interface=lo`), plus a separate `requester` account because Aether's
backend enforces `SELF_TARGET_FORBIDDEN` (users cannot target their own worker).

Usage:
    cd /home/gagan/Documents/Projects/Aether
    backend/.venv/bin/python scripts/smoke_test_3node_ddp.py
"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
import hashlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from typing import Any
import zipfile

import httpx

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKER_DIR = REPO_ROOT / "worker"
WORKER_PYTHON = WORKER_DIR / ".venv" / "bin" / "python"
EXAMPLE_TRAIN_FILE = REPO_ROOT / "examples" / "ddp_mlp" / "train.py"

TERMINAL_STATUSES = frozenset({"completed", "failed", "rejected", "stopped"})
DEFAULT_PASSWORD = "SmokeTest-Password-2026!"


@dataclass(slots=True)
class TestAccount:
    label: str
    name: str
    email: str
    password: str
    user_id: str = ""
    aether_id: str = ""
    token: str = ""

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}


@dataclass(slots=True)
class WorkerSpec:
    account: TestAccount
    worker_name: str
    hostname: str
    listen_port: int
    worker_id: str = ""
    proc: subprocess.Popen[bytes] | None = None
    log_path: Path | None = None
    log_handle: Any = None


def _print_step(message: str) -> None:
    print(f"[smoke-3node-ddp] {message}", flush=True)


def _startup_help(api_url: str) -> str:
    return (
        f"Control plane at {api_url} is unreachable.\n"
        "Start local Postgres, RustFS, and the FastAPI backend first:\n"
        "  docker compose -f infra/docker-compose.yml up -d\n"
        "  cd backend && .venv/bin/alembic upgrade head\n"
        "  cd backend && .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000\n"
    )


def _check_health(client: httpx.Client, api_url: str) -> None:
    try:
        resp = client.get(f"{api_url}/health", timeout=5.0)
        resp.raise_for_status()
    except httpx.HTTPError as exc:
        print(_startup_help(api_url), file=sys.stderr)
        raise SystemExit(f"Health check failed: {exc}") from exc
    _print_step(f"Control plane healthy: {resp.json()}")


def _register_or_login(client: httpx.Client, api_url: str, account: TestAccount) -> None:
    reg = client.post(
        f"{api_url}/api/v1/auth/register",
        json={
            "name": account.name,
            "email": account.email,
            "password": account.password,
        },
    )
    if reg.status_code == 201:
        payload = reg.json()
    elif reg.status_code == 409:
        login = client.post(
            f"{api_url}/api/v1/auth/login",
            json={"email": account.email, "password": account.password},
        )
        login.raise_for_status()
        payload = login.json()
    else:
        reg.raise_for_status()
        raise AssertionError("Unreachable")

    account.user_id = payload["user"]["id"]
    account.aether_id = payload["user"]["aether_id"]
    account.token = payload["access_token"]
    _print_step(f"Account ready: {account.label} ({account.email}, {account.aether_id})")


def _ensure_friendship(
    client: httpx.Client,
    api_url: str,
    sender: TestAccount,
    receiver: TestAccount,
) -> None:
    friends_resp = client.get(f"{api_url}/api/v1/friends", headers=sender.headers)
    friends_resp.raise_for_status()
    data = friends_resp.json()

    if any(f["user_id"] == receiver.user_id for f in data["friends"]):
        _print_step(f"Friendship already accepted: {sender.label} <-> {receiver.label}")
        return

    incoming = next(
        (r for r in data["incoming_requests"] if r["user_id"] == receiver.user_id),
        None,
    )
    if incoming is not None:
        resp = client.post(
            f"{api_url}/api/v1/friends/requests/{incoming['friendship_id']}/respond",
            json={"decision": "accepted"},
            headers=sender.headers,
        )
        resp.raise_for_status()
        _print_step(f"Accepted incoming friendship: {receiver.label} -> {sender.label}")
        return

    outgoing = next(
        (r for r in data["outgoing_requests"] if r["user_id"] == receiver.user_id),
        None,
    )
    if outgoing is not None:
        friendship_id = outgoing["friendship_id"]
    else:
        created = client.post(
            f"{api_url}/api/v1/friends/requests",
            json={"aether_id": receiver.aether_id},
            headers=sender.headers,
        )
        created.raise_for_status()
        friendship_id = created.json()["friendship_id"]

    accepted = client.post(
        f"{api_url}/api/v1/friends/requests/{friendship_id}/respond",
        json={"decision": "accepted"},
        headers=receiver.headers,
    )
    accepted.raise_for_status()
    _print_step(f"Friendship accepted: {sender.label} <-> {receiver.label}")


def _build_ddp_archive() -> tuple[bytes, str]:
    if not EXAMPLE_TRAIN_FILE.is_file():
        raise FileNotFoundError(f"Missing example script: {EXAMPLE_TRAIN_FILE}")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.write(EXAMPLE_TRAIN_FILE, arcname="train.py")
    data = buf.getvalue()
    return data, hashlib.sha256(data).hexdigest()


def _spawn_worker(
    api_url: str,
    spec: WorkerSpec,
    run_root: Path,
    heartbeat_interval: float,
) -> None:
    node_dir = run_root / spec.account.label
    node_home = node_dir / "home"
    node_tmp = node_dir / "tmp"
    node_home.mkdir(parents=True, exist_ok=True)
    node_tmp.mkdir(parents=True, exist_ok=True)
    os.chmod(node_dir, 0o755)
    os.chmod(node_home, 0o755)
    os.chmod(node_tmp, 0o755)

    spec.log_path = node_dir / "worker.log"
    spec.log_handle = spec.log_path.open("wb")

    env = dict(os.environ)
    env["HOME"] = str(node_home)
    env["TMPDIR"] = str(node_tmp)
    env["PYTHONUNBUFFERED"] = "1"
    env.pop("AETHER_ACCESS_TOKEN", None)
    env.pop("AETHER_EMAIL", None)
    env.pop("AETHER_PASSWORD", None)
    env.pop("AETHER_WORKER_NAME", None)
    env.pop("AETHER_HOSTNAME", None)

    cmd = [
        str(WORKER_PYTHON),
        "agent.py",
        "--api-url",
        api_url,
        "--token",
        spec.account.token,
        "--worker-name",
        spec.worker_name,
        "--hostname",
        spec.hostname,
        "--listen-port",
        str(spec.listen_port),
        "--advertise-host",
        "127.0.0.1",
        "--ddp-interface",
        "lo",
        "--interval",
        f"{heartbeat_interval:.2f}",
    ]
    spec.proc = subprocess.Popen(
        cmd,
        cwd=str(WORKER_DIR),
        env=env,
        stdout=spec.log_handle,
        stderr=subprocess.STDOUT,
    )
    _print_step(
        f"Spawned worker {spec.worker_name} (pid={spec.proc.pid}, port={spec.listen_port}, log={spec.log_path})"
    )


def _dump_worker_logs(workers: list[WorkerSpec], *, tail_lines: int = 80) -> None:
    for spec in workers:
        print(f"\n--- Worker Log: {spec.worker_name} ({spec.account.label}) ---", file=sys.stderr)
        if spec.log_path is None or not spec.log_path.is_file():
            print("<no log file>", file=sys.stderr)
            continue
        text = spec.log_path.read_text(encoding="utf-8", errors="replace")
        lines = text.splitlines()
        for line in lines[-tail_lines:]:
            print(line, file=sys.stderr)


def _wait_for_workers_ready(
    client: httpx.Client,
    api_url: str,
    requester: TestAccount,
    workers: list[WorkerSpec],
    *,
    timeout_seconds: float,
) -> None:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        for spec in workers:
            if spec.proc is not None and spec.proc.poll() is not None:
                raise RuntimeError(
                    f"Worker {spec.worker_name} exited early with code {spec.proc.returncode}"
                )
            me_resp = client.get(f"{api_url}/api/v1/workers/me", headers=spec.account.headers)
            me_resp.raise_for_status()
            match = next(
                (w for w in me_resp.json()["workers"] if w["worker_name"] == spec.worker_name),
                None,
            )
            if match is None or match["status"] != "online":
                continue
            spec.worker_id = match["worker_id"]
            if not match["sharing_enabled"]:
                patch_resp = client.patch(
                    f"{api_url}/api/v1/workers/{spec.worker_id}/sharing",
                    json={"sharing_enabled": True},
                    headers=spec.account.headers,
                )
                patch_resp.raise_for_status()
                _print_step(f"Enabled GPU sharing on {spec.worker_name} ({spec.worker_id})")

        if all(spec.worker_id for spec in workers):
            avail_resp = client.get(f"{api_url}/api/v1/gpus/available", headers=requester.headers)
            avail_resp.raise_for_status()
            available_ids = {g["worker_id"] for g in avail_resp.json()["gpus"]}
            expected_ids = {spec.worker_id for spec in workers}
            if expected_ids.issubset(available_ids):
                _print_step(
                    f"All {len(workers)} peer workers online and sharing in /api/v1/gpus/available"
                )
                return

        time.sleep(0.5)

    raise TimeoutError(f"Workers did not become online + shared within {timeout_seconds:.0f}s")


def _fetch_all_events(
    client: httpx.Client,
    api_url: str,
    account: TestAccount,
    job_id: str,
) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    after_event_id: str | None = None
    while True:
        params: dict[str, Any] = {"limit": 500}
        if after_event_id is not None:
            params["after_event_id"] = after_event_id
        resp = client.get(
            f"{api_url}/api/v1/jobs/{job_id}/events",
            params=params,
            headers=account.headers,
        )
        resp.raise_for_status()
        body = resp.json()
        events.extend(body["events"])
        if not body["has_more"] or not body["next_after_event_id"]:
            break
        after_event_id = body["next_after_event_id"]
    return events


def _print_rank_events(events: list[dict[str, Any]]) -> None:
    print("\n--- Per-Rank Job Events ---", file=sys.stderr)
    for ev in events:
        rank = ev.get("worker_rank")
        rank_label = f"rank={rank}" if rank is not None else "ctrl"
        print(
            f"[{ev['seq']:04d}] [{rank_label}] {ev['event_type']}: {ev['message']}",
            file=sys.stderr,
        )


def _terminate_workers(workers: list[WorkerSpec]) -> None:
    for spec in workers:
        if spec.proc is not None and spec.proc.poll() is None:
            spec.proc.terminate()
    deadline = time.monotonic() + 10.0
    for spec in workers:
        if spec.proc is None or spec.proc.poll() is not None:
            continue
        remaining = max(0.2, deadline - time.monotonic())
        try:
            spec.proc.wait(timeout=remaining)
        except subprocess.TimeoutExpired:
            _print_step(f"Force-killing unresponsive worker {spec.worker_name} (pid={spec.proc.pid})")
            spec.proc.kill()
            spec.proc.wait(timeout=5.0)
    for spec in workers:
        if spec.log_handle is not None:
            spec.log_handle.close()
            spec.log_handle = None
    _print_step("All worker subprocesses stopped.")


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="3-worker single-machine DDP smoke test")
    parser.add_argument("--api-url", default="http://127.0.0.1:8000", help="FastAPI control plane URL")
    parser.add_argument("--backend", choices=("gloo", "nccl"), default="gloo", help="DDP backend")
    parser.add_argument("--job-timeout", type=float, default=180.0, help="Job completion timeout (s)")
    parser.add_argument("--worker-timeout", type=float, default=45.0, help="Worker startup timeout (s)")
    parser.add_argument("--heartbeat-interval", type=float, default=1.0, help="Worker heartbeat interval (s)")
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    api_url = args.api_url.rstrip("/")

    if not WORKER_PYTHON.is_file():
        raise SystemExit(f"Worker virtualenv Python not found: {WORKER_PYTHON}")

    requester = TestAccount(
        label="requester",
        name="Smoke DDP Requester",
        email="smoke-ddp-requester@aether.dev",
        password=DEFAULT_PASSWORD,
    )
    node_accounts = [
        TestAccount("node_a", "Smoke Node A", "smoke-node-a@aether.dev", DEFAULT_PASSWORD),
        TestAccount("node_b", "Smoke Node B", "smoke-node-b@aether.dev", DEFAULT_PASSWORD),
        TestAccount("node_c", "Smoke Node C", "smoke-node-c@aether.dev", DEFAULT_PASSWORD),
    ]
    account_by_user_id: dict[str, TestAccount] = {}
    workers = [
        WorkerSpec(node_accounts[0], "smoke-node-a", "smoke-host-a", 8771),
        WorkerSpec(node_accounts[1], "smoke-node-b", "smoke-host-b", 8772),
        WorkerSpec(node_accounts[2], "smoke-node-c", "smoke-host-c", 8773),
    ]

    with httpx.Client(timeout=30.0, follow_redirects=True) as client:
        _check_health(client, api_url)
        _register_or_login(client, api_url, requester)
        for account in node_accounts:
            _register_or_login(client, api_url, account)
            account_by_user_id[account.user_id] = account
            _ensure_friendship(client, api_url, requester, account)

        archive_bytes, archive_sha256 = _build_ddp_archive()
        _print_step(f"Packed examples/ddp_mlp/train.py ({len(archive_bytes)} bytes, sha256={archive_sha256[:12]}...)")

        with tempfile.TemporaryDirectory(prefix="aether-smoke-3node-") as tmp_str:
            run_root = Path(tmp_str)
            os.chmod(run_root, 0o755)
            job_id: str | None = None
            try:
                for spec in workers:
                    _spawn_worker(api_url, spec, run_root, args.heartbeat_interval)

                _wait_for_workers_ready(
                    client,
                    api_url,
                    requester,
                    workers,
                    timeout_seconds=args.worker_timeout,
                )

                target_worker_ids = [spec.worker_id for spec in workers]
                create_resp = client.post(
                    f"{api_url}/api/v1/jobs",
                    json={
                        "job_name": "smoke-3node-ddp-gloo",
                        "training_mode": "distributed",
                        "target_worker_ids": target_worker_ids,
                        "ddp_backend": args.backend,
                        "entry_file": "train.py",
                        "configuration": {
                            "min_vram_mb": 128,
                            "timeout_seconds": int(args.job_timeout),
                        },
                        "archive_filename": "ddp_mlp.zip",
                        "archive_sha256": archive_sha256,
                        "archive_size_bytes": len(archive_bytes),
                    },
                    headers=requester.headers,
                )
                create_resp.raise_for_status()
                created_body = create_resp.json()
                job_id = created_body["job"]["job_id"]
                _print_step(f"Created DDP job {job_id} (world_size=3, backend={args.backend})")

                put_resp = client.put(created_body["upload_url"], content=archive_bytes, timeout=30.0)
                if put_resp.status_code not in {200, 204}:
                    raise RuntimeError(f"Archive upload failed: HTTP {put_resp.status_code} {put_resp.text}")

                verify_resp = client.post(
                    f"{api_url}/api/v1/jobs/{job_id}/upload-complete",
                    headers=requester.headers,
                )
                verify_resp.raise_for_status()
                _print_step("Uploaded and verified input archive in RustFS.")

                detail_resp = client.get(
                    f"{api_url}/api/v1/jobs/{job_id}",
                    headers=requester.headers,
                )
                detail_resp.raise_for_status()
                approvals = detail_resp.json()["approvals"]
                if len(approvals) != 3:
                    raise RuntimeError(f"Expected 3 approval rows, got {len(approvals)}")

                for approval in approvals:
                    if approval["decision"] != "pending":
                        continue
                    approver = account_by_user_id[approval["approver_user_id"]]
                    resp = client.post(
                        f"{api_url}/api/v1/jobs/{job_id}/respond",
                        json={
                            "decision": "approved",
                            "approval_id": approval["approval_id"],
                        },
                        headers=approver.headers,
                    )
                    resp.raise_for_status()
                    _print_step(
                        f"Approved job on {approver.label} (worker={approval['worker_name']}, job_status={resp.json()['status']})"
                    )

                deadline = time.monotonic() + args.job_timeout
                last_status: str | None = None
                job_detail: dict[str, Any] = {}
                while time.monotonic() < deadline:
                    poll = client.get(
                        f"{api_url}/api/v1/jobs/{job_id}",
                        headers=requester.headers,
                    )
                    poll.raise_for_status()
                    job_detail = poll.json()
                    status = job_detail["status"]
                    if status != last_status:
                        rank_states = {
                            w["worker_rank"]: w["status"] for w in job_detail.get("workers", [])
                        }
                        _print_step(
                            f"Job status={status} master={job_detail.get('master_addr')}:{job_detail.get('master_port')} ranks={rank_states}"
                        )
                        last_status = status
                    if status in TERMINAL_STATUSES:
                        break
                    for spec in workers:
                        if spec.proc is not None and spec.proc.poll() is not None:
                            raise RuntimeError(
                                f"Worker {spec.worker_name} exited mid-job with code {spec.proc.returncode}"
                            )
                    time.sleep(1.0)
                else:
                    raise TimeoutError(f"Job {job_id} did not reach terminal state within {args.job_timeout:.0f}s")

                events = _fetch_all_events(client, api_url, requester, job_id)
                rank_event_counts = Counter(
                    ev["worker_rank"] for ev in events if ev.get("worker_rank") is not None
                )
                sync_ranks = sorted(
                    {
                        int(ev["worker_rank"])
                        for ev in events
                        if ev.get("worker_rank") is not None and "sync_verified=True" in ev.get("message", "")
                    }
                )

                if job_detail["status"] != "completed":
                    _print_rank_events(events)
                    _dump_worker_logs(workers)
                    raise RuntimeError(
                        f"Job {job_id} ended with status={job_detail['status']} error={job_detail.get('error_message')}"
                    )

                worker_rows = sorted(job_detail.get("workers", []), key=lambda w: w["worker_rank"])
                if [w["worker_rank"] for w in worker_rows] != [0, 1, 2]:
                    raise RuntimeError(f"Unexpected worker ranks: {worker_rows}")
                incomplete_ranks = [w for w in worker_rows if w["status"] != "completed"]
                if incomplete_ranks:
                    _print_rank_events(events)
                    _dump_worker_logs(workers)
                    raise RuntimeError(f"Not all ranks completed cleanly: {incomplete_ranks}")

                missing_logs = [rank for rank in (0, 1, 2) if rank_event_counts[rank] == 0]
                if missing_logs:
                    _print_rank_events(events)
                    _dump_worker_logs(workers)
                    raise RuntimeError(f"Missing log events for ranks: {missing_logs}")

                if sync_ranks != [0, 1, 2]:
                    _print_rank_events(events)
                    _dump_worker_logs(workers)
                    raise RuntimeError(f"Expected sync_verified=True on ranks [0, 1, 2], got {sync_ranks}")

                pt_artifacts = [
                    a
                    for a in job_detail.get("artifacts", [])
                    if a.get("artifact_name", "").endswith(".pt") and a.get("download_url")
                ]
                if not pt_artifacts:
                    _print_rank_events(events)
                    _dump_worker_logs(workers)
                    raise RuntimeError(f"No downloadable .pt artifact found: {job_detail.get('artifacts')}")

                artifact = pt_artifacts[0]
                dl_resp = client.get(artifact["download_url"], timeout=30.0)
                dl_resp.raise_for_status()
                downloaded_bytes = dl_resp.content
                downloaded_sha256 = hashlib.sha256(downloaded_bytes).hexdigest()
                if not downloaded_bytes:
                    raise RuntimeError(f"Downloaded artifact {artifact['artifact_name']} is empty")
                if downloaded_sha256 != artifact["file_hash"]:
                    raise RuntimeError(
                        f"Artifact checksum mismatch: expected {artifact['file_hash']}, got {downloaded_sha256}"
                    )

                _print_step("PASS: 3-node DDP smoke test succeeded.")
                _print_step(f"  job_id:          {job_id}")
                _print_step(f"  status:          {job_detail['status']}")
                _print_step(f"  backend:         {job_detail['ddp_backend']}")
                _print_step(f"  master:          {job_detail['master_addr']}:{job_detail['master_port']}")
                _print_step(
                    f"  ranks:           {[(w['worker_rank'], w['worker_name'], w['status']) for w in worker_rows]}"
                )
                _print_step(f"  event_counts:    {dict(sorted(rank_event_counts.items()))}")
                _print_step(f"  sync_verified:   ranks {sync_ranks}")
                _print_step(
                    f"  artifact:        {artifact['artifact_name']} ({len(downloaded_bytes)} bytes, sha256={downloaded_sha256})"
                )
                return 0
            except Exception:
                if job_id is not None:
                    try:
                        _print_rank_events(_fetch_all_events(client, api_url, requester, job_id))
                    except Exception as fetch_exc:  # noqa: BLE001
                        print(f"Could not fetch job events on failure: {fetch_exc}", file=sys.stderr)
                _dump_worker_logs(workers)
                raise
            finally:
                _terminate_workers(workers)


if __name__ == "__main__":
    raise SystemExit(main())
