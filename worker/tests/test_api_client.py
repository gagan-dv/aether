"""Direct unit tests for WorkerControlPlaneClient retry/401 seam and ClaimedJob decoding."""

from __future__ import annotations

import hashlib
from pathlib import Path

import httpx
import pytest

from api_client import (
    ClaimedJob,
    TokenManager,
    WorkerControlPlaneClient,
    download_and_verify_archive,
    parse_claimed_job,
    upload_file_to_presigned_url,
)
from gpu_probe import GpuProbeResult, GpuTelemetry


def _sample_probe() -> GpuProbeResult:
    return GpuProbeResult(
        cuda_version="CUDA 12.4",
        driver_version="570.00",
        pytorch_version="2.6.0",
        cuda_runtime_version="CUDA 12.4",
        gpus=[
            GpuTelemetry(
                index=0,
                gpu_name="RTX 3050",
                total_vram_mb=4096,
                available_vram_mb=3800,
                utilization_percent=5,
                temperature_c=42,
                status="available",
            )
        ],
    )


def test_parse_claimed_job_decodes_typed_payload_and_empty_claim() -> None:
    assert parse_claimed_job({}) is None
    assert parse_claimed_job({"job": None}) is None

    claimed = parse_claimed_job(
        {
            "job": {
                "job_id": "job-ddp-1",
                "entry_file": "src/train.py",
                "requirements_file": "  requirements.txt  ",
                "configuration": {"min_vram_mb": 2048, "timeout_seconds": 120},
                "worker_assignment": {"job_worker_id": "jw-rank-1", "worker_rank": 1},
            },
            "training_mode": "distributed",
            "world_size": 2,
            "master_addr": " 100.64.0.10 ",
            "master_port": 29500,
            "ddp_backend": "gloo",
            "archive_filename": "bundle.zip",
            "input_download_url": "https://s3.local/input",
            "input_sha256": "a" * 64,
            "resume_download_url": "https://s3.local/ckpt",
            "resume_sha256": "b" * 64,
            "resume_filename": "checkpoint_latest.pt",
        }
    )
    assert isinstance(claimed, ClaimedJob)
    assert claimed.job_id == "job-ddp-1"
    assert claimed.job_worker_id == "jw-rank-1"
    assert claimed.requirements_file == "requirements.txt"
    assert claimed.archive_filename == "bundle.zip"
    assert claimed.resume_filename == "checkpoint_latest.pt"
    assert claimed.training_mode == "distributed"
    assert claimed.worker_rank == 1
    assert claimed.world_size == 2
    assert claimed.master_addr == "100.64.0.10"
    assert claimed.master_port == 29500
    assert claimed.ddp_backend == "gloo"
    assert claimed.min_vram_mb == 2048
    assert claimed.timeout_seconds == 120.0


@pytest.mark.parametrize(
    "bad_payload",
    [
        {"job": {}},
        {"job": {"job_id": "j1"}, "input_download_url": "https://s3/in", "input_sha256": "a" * 64},
        {"job": {"job_id": "j1", "entry_file": "train.py"}, "input_sha256": "a" * 64},
        {"job": {"job_id": "j1", "entry_file": "train.py"}, "input_download_url": None, "input_sha256": "a" * 64},
        {"job": {"job_id": "j1", "entry_file": "train.py"}, "input_download_url": "https://s3/in"},
        {"job": {"job_id": "j1", "entry_file": "../evil.py"}, "input_download_url": "https://s3/in", "input_sha256": "a" * 64},
        {"job": {"job_id": "j1", "entry_file": "src\\train.py"}, "input_download_url": "https://s3/in", "input_sha256": "a" * 64},
        {"job": {"job_id": "j1", "entry_file": "train.py"}, "input_download_url": "https://s3/in", "input_sha256": "a" * 64, "archive_filename": "../evil/bundle.zip"},
        {"job": {"job_id": "j1", "entry_file": "train.py"}, "input_download_url": "https://s3/in", "input_sha256": "a" * 64, "archive_filename": "a\\b.zip"},
        {"job": {"job_id": "j1", "entry_file": "train.py"}, "input_download_url": "https://s3/in", "input_sha256": "a" * 64, "resume_filename": "checkpoints/checkpoint_latest.pt"},
        {"job": {"job_id": "j1", "entry_file": "train.py"}, "input_download_url": "https://s3/in", "input_sha256": "a" * 64, "resume_filename": ".."},
        {"job": {"job_id": "j1", "entry_file": "train.py"}, "input_download_url": "https://s3/in", "input_sha256": "a" * 64, "training_mode": "swarm"},
        {"job": {"job_id": "j1", "entry_file": "train.py"}, "input_download_url": "https://s3/in", "input_sha256": "a" * 64, "ddp_backend": "mpi"},
        {"job": {"job_id": "j1", "entry_file": "train.py"}, "input_download_url": "https://s3/in", "input_sha256": "a" * 64, "worker_rank": True},
        {"job": {"job_id": "j1", "entry_file": "train.py"}, "input_download_url": "https://s3/in", "input_sha256": "a" * 64, "world_size": False},
        {"job": {"job_id": "j1", "entry_file": "train.py", "configuration": {"min_vram_mb": True}}, "input_download_url": "https://s3/in", "input_sha256": "a" * 64},
        {"job": {"job_id": "j1", "entry_file": "train.py", "configuration": {"timeout_seconds": True}}, "input_download_url": "https://s3/in", "input_sha256": "a" * 64},
        {"job": {"job_id": "j1", "entry_file": "train.py", "configuration": {"timeout_seconds": "60"}}, "input_download_url": "https://s3/in", "input_sha256": "a" * 64},
        {"job": {"job_id": "j1", "entry_file": "train.py", "configuration": {"timeout_seconds": 0}}, "input_download_url": "https://s3/in", "input_sha256": "a" * 64},
        {"job": {"job_id": "j1", "entry_file": "train.py", "configuration": {"timeout_seconds": -1}}, "input_download_url": "https://s3/in", "input_sha256": "a" * 64},
        {"job": {"job_id": "j1", "entry_file": "train.py", "configuration": {"timeout_seconds": float("nan")}}, "input_download_url": "https://s3/in", "input_sha256": "a" * 64},
        {"job": {"job_id": "j1", "entry_file": "train.py", "configuration": {"timeout_seconds": float("inf")}}, "input_download_url": "https://s3/in", "input_sha256": "a" * 64},
        {"job": {"job_id": "   ", "entry_file": "train.py"}, "input_download_url": "https://s3/in", "input_sha256": "a" * 64},
        {"job": {"job_id": "j1", "entry_file": "train.py"}, "input_download_url": "   ", "input_sha256": "a" * 64},
        {"job": {"job_id": "j1", "entry_file": "train.py"}, "input_download_url": "https://s3/in", "input_sha256": "   "},
        {"job": {"job_id": "j1", "entry_file": "train.py"}, "input_download_url": "https://s3/in", "input_sha256": "a" * 64, "resume_download_url": "https://s3/ckpt"},
    ],
)
def test_parse_claimed_job_rejects_malformed_payloads(bad_payload: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        parse_claimed_job(bad_payload)


def test_control_plane_client_unified_retry_and_401_refresh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("api_client.time.sleep", lambda _s: None)
    calls: list[tuple[str, str, str | None]] = []
    state = {"register": 0, "heartbeat": 0, "claim": 0, "events": 0, "status": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        auth = request.headers.get("Authorization")
        calls.append((request.method, request.url.path, auth))
        path = request.url.path

        if path == "/api/v1/auth/login":
            return httpx.Response(200, json={"access_token": "tok-fresh"})
        if path == "/api/v1/workers/register":
            state["register"] += 1
            if state["register"] == 1:
                return httpx.Response(401)
            return httpx.Response(
                200,
                json={"worker_id": "w-1", "sharing_enabled": True, "gpus": [{"gpu_id": "g-1"}]},
            )
        if path == "/api/v1/workers/w-1/heartbeat":
            state["heartbeat"] += 1
            if state["heartbeat"] == 1:
                return httpx.Response(401)
            if state["heartbeat"] == 2:
                return httpx.Response(503)
            return httpx.Response(
                200,
                json={"sharing_enabled": True, "cancelling_job_ids": [], "cancelling_job_worker_ids": []},
            )
        if path == "/api/v1/workers/w-1/jobs/claim":
            state["claim"] += 1
            return httpx.Response(503)
        if path == "/api/v1/jobs/j-1/events" and request.method == "POST":
            state["events"] += 1
            return httpx.Response(502)
        if path == "/api/v1/jobs/j-1/events" and request.method == "GET":
            state["status"] += 1
            if state["status"] == 1:
                return httpx.Response(500)
            return httpx.Response(200, json={"job_status": "stopped"})
        raise AssertionError(f"Unexpected request: {request.method} {path}")

    token_mgr = TokenManager(access_token="tok-stale", email="a@aether.dev", password="pw")
    with WorkerControlPlaneClient(api_url="https://api.test", token_mgr=token_mgr) as api:
        api._client = httpx.Client(
            base_url="https://api.test",
            headers={"Authorization": "Bearer tok-stale"},
            transport=httpx.MockTransport(handler),
        )
        reg = api.register_worker_with_mesh(
            worker_name="node",
            hostname="host",
            listen_port=8765,
            advertised_host="127.0.0.1",
            ddp_interface=None,
            probe=_sample_probe(),
        )
        assert reg.worker_id == "w-1"
        hb = api.send_heartbeat("w-1", _sample_probe(), ["g-1"])
        assert hb.sharing_enabled is True
        with pytest.raises(httpx.HTTPStatusError):
            api.claim_next_job("w-1")
        ev_resp = api.post_job_events("j-1", "w-1", [{"event_type": "log", "message": "hi"}])
        assert ev_resp.status_code == 502
        assert api.get_job_status("j-1") == "stopped"

    assert any(path == "/api/v1/auth/login" for _m, path, _a in calls)
    assert state == {"register": 2, "heartbeat": 3, "claim": 1, "events": 1, "status": 2}


def test_download_and_upload_reuse_caller_s3_client(tmp_path: Path) -> None:
    payload = b"aether-archive-bytes"
    digest = hashlib.sha256(payload).hexdigest()
    seen: list[str] = []

    def s3_handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.method)
        if request.method == "GET":
            return httpx.Response(200, content=payload)
        assert request.method == "PUT"
        assert request.read() == payload
        return httpx.Response(200)

    target = tmp_path / "downloaded.zip"
    with httpx.Client(transport=httpx.MockTransport(s3_handler)) as s3:
        download_and_verify_archive(
            "https://s3.local/in.zip", digest, target, s3_client=s3
        )
        upload_file_to_presigned_url("https://s3.local/out.pt", target, s3_client=s3)

    assert target.read_bytes() == payload
    assert seen == ["GET", "PUT"]
