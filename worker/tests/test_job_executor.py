"""Regression tests for execute_claimed_job -> ContainerJobRunner archive limits and probe injection."""

from __future__ import annotations

import hashlib
from pathlib import Path
import threading
import zipfile

import pytest

from agent import WorkerConfig
from api_client import ClaimedJob
from gpu_probe import GpuProbeResult, GpuTelemetry
import job_executor
from runner import ContainerJobRunner, RunnerConfig


def _build_zip(path: Path, files: dict[str, bytes]) -> str:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _fake_probe() -> GpuProbeResult:
    return GpuProbeResult(
        cuda_version="CUDA 12.4",
        driver_version="570.00",
        pytorch_version="2.6.0",
        cuda_runtime_version="CUDA 12.4",
        gpus=[
            GpuTelemetry(
                index=0,
                gpu_name="Fake RTX",
                total_vram_mb=8192,
                available_vram_mb=8192,
                utilization_percent=0,
                temperature_c=40,
                status="available",
            )
        ],
    )


def _run_executor_with_zip(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    files: dict[str, bytes],
    runner_config: RunnerConfig,
) -> tuple[list[dict[str, object]], list[tuple[str, str]]]:
    source_zip = tmp_path / "source.zip"
    sha256 = _build_zip(source_zip, files)
    completed: list[dict[str, object]] = []
    emitted_events: list[tuple[str, str]] = []

    class FakeApi:
        def __init__(self, **_kwargs: object) -> None:
            pass

        def __enter__(self) -> "FakeApi":
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def sync_auth_header(self) -> None:
            pass

        def complete_job(self, job_id: str, **kwargs: object) -> None:
            completed.append({"job_id": job_id, **kwargs})

    class FakeEventStream:
        def __init__(self, **_kwargs: object) -> None:
            pass

        def start(self) -> None:
            pass

        def enqueue(self, event_type: str, message: str) -> None:
            emitted_events.append((event_type, message))

        def stop_and_drain(self, *_args: object, **_kwargs: object) -> None:
            pass

    class FakeContainers:
        def create(self, **_kwargs: object) -> object:
            raise AssertionError("Docker container must not be created for an over-limit archive")

    class FakeDockerClient:
        containers = FakeContainers()

    def fake_download(_url: str, _expected_sha: str, dest: Path, **_kwargs: object) -> None:
        dest.write_bytes(source_zip.read_bytes())

    real_remove_tree_safe = ContainerJobRunner.remove_tree_safe

    class InstrumentedRunner(ContainerJobRunner):
        def __init__(self, config: RunnerConfig | None = None, **_kwargs: object) -> None:
            super().__init__(
                config=config,
                docker_client=FakeDockerClient(),  # type: ignore[arg-type]
                gpu_probe=_fake_probe,
            )

        remove_tree_safe = staticmethod(real_remove_tree_safe)

    monkeypatch.setattr(job_executor, "WorkerControlPlaneClient", FakeApi)
    monkeypatch.setattr(job_executor, "JobEventStream", FakeEventStream)
    monkeypatch.setattr(job_executor, "download_and_verify_archive", fake_download)
    monkeypatch.setattr(job_executor, "ContainerJobRunner", InstrumentedRunner)

    config = WorkerConfig(
        api_url="http://127.0.0.1:8000",
        access_token="tok",
        email=None,
        password=None,
        worker_name="test-worker",
        hostname="test-host",
        listen_port=8765,
        heartbeat_interval_seconds=5.0,
        once=False,
        runner_config=runner_config,
    )
    claimed = ClaimedJob(
        job_id="job-cap-test-0001",
        job_worker_id="jw-1",
        entry_file="train.py",
        requirements_file=None,
        archive_filename="bundle.zip",
        input_download_url="https://s3.local/bundle.zip",
        input_sha256=sha256,
        resume_download_url=None,
        resume_sha256=None,
        resume_filename="checkpoint_latest.pt",
        training_mode="single",
        worker_rank=0,
        world_size=1,
        master_addr=None,
        master_port=None,
        ddp_backend="auto",
        min_vram_mb=0,
        timeout_seconds=None,
    )
    controller = job_executor.ActiveJobController()
    controller.begin_job("job-cap-test-0001")
    job_executor.execute_claimed_job(
        config,
        job_executor.TokenManager(access_token="tok"),
        "worker-1",
        claimed,
        controller,
        threading.Event(),
        gpu_probe=_fake_probe,
    )
    return completed, emitted_events


def test_executor_rejects_archive_exceeding_max_bytes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    completed, events = _run_executor_with_zip(
        monkeypatch,
        tmp_path,
        files={"train.py": b"print('hi')\n" + b"x" * 2048},
        runner_config=RunnerConfig(max_archive_bytes=512, max_archive_files=10),
    )
    assert len(completed) == 1
    assert completed[0]["status"] == "failed"
    assert "maximum uncompressed size limit" in str(completed[0]["error_message"])
    assert any(ev_type == "preflight_failed" for ev_type, _msg in events)


def test_executor_rejects_archive_exceeding_max_files(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    completed, events = _run_executor_with_zip(
        monkeypatch,
        tmp_path,
        files={
            "train.py": b"print('1')\n",
            "a.py": b"x = 1\n",
            "b.py": b"x = 2\n",
        },
        runner_config=RunnerConfig(max_archive_bytes=1024 * 1024, max_archive_files=2),
    )
    assert len(completed) == 1
    assert completed[0]["status"] == "failed"
    assert "maximum file limit" in str(completed[0]["error_message"])
    assert any(ev_type == "preflight_failed" for ev_type, _msg in events)
