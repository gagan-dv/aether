"""Regression tests for execute_claimed_job -> ContainerJobRunner, stop races, and event flushing."""

from __future__ import annotations

import hashlib
from pathlib import Path
import threading
import zipfile

import pytest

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


def _sample_claimed(job_id: str, sha256: str) -> ClaimedJob:
    return ClaimedJob(
        job_id=job_id,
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

    claimed = _sample_claimed("job-cap-test-0001", sha256)
    controller = job_executor.ActiveJobController()
    controller.begin_job("job-cap-test-0001")
    job_executor.execute_claimed_job(
        job_executor.TokenManager(access_token="tok"),
        "worker-1",
        claimed,
        controller,
        threading.Event(),
        api_url="http://127.0.0.1:8000",
        event_flush_interval_seconds=0.6,
        runner_config=runner_config,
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


def test_executor_honors_stop_between_set_runner_and_run(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    source_zip = tmp_path / "source.zip"
    sha256 = _build_zip(source_zip, {"train.py": b"print('ok')\n"})
    completed: list[dict[str, object]] = []
    run_called = False

    class FakeApi:
        def __init__(self, **_kwargs: object) -> None:
            pass

        def __enter__(self) -> "FakeApi":
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def complete_job(self, job_id: str, **kwargs: object) -> None:
            completed.append({"job_id": job_id, **kwargs})

    class FakeEventStream:
        def __init__(self, **_kwargs: object) -> None:
            pass

        def start(self) -> None:
            pass

        def enqueue(self, *_args: object) -> None:
            pass

        def stop_and_drain(self, *_args: object, **_kwargs: object) -> None:
            pass

    class FakeRunner:
        def __init__(self, **_kwargs: object) -> None:
            pass

        def cancel(self) -> bool:
            return True

        def run(self, *_args: object, **_kwargs: object) -> object:
            nonlocal run_called
            run_called = True
            raise AssertionError("runner.run() must not execute after stop fired post-set_runner")

    controller = job_executor.ActiveJobController()
    controller.begin_job("job-stop-race")
    orig_set_runner = controller.set_runner

    def _race_set_runner(runner: object, *, job_id: str | None = None) -> None:
        orig_set_runner(runner, job_id=job_id)  # type: ignore[arg-type]
        if runner is not None:
            controller.request_remote_stop(expected_job_id=job_id)

    monkeypatch.setattr(controller, "set_runner", _race_set_runner)
    monkeypatch.setattr(job_executor, "WorkerControlPlaneClient", FakeApi)
    monkeypatch.setattr(job_executor, "JobEventStream", FakeEventStream)
    monkeypatch.setattr(
        job_executor,
        "download_and_verify_archive",
        lambda _u, _s, dest, **_kw: dest.write_bytes(source_zip.read_bytes()),
    )
    monkeypatch.setattr(job_executor, "ContainerJobRunner", FakeRunner)

    job_executor.execute_claimed_job(
        job_executor.TokenManager(access_token="tok"),
        "worker-1",
        _sample_claimed("job-stop-race", sha256),
        controller,
        threading.Event(),
        api_url="http://127.0.0.1:8000",
        event_flush_interval_seconds=0.6,
        runner_config=RunnerConfig(),
        gpu_probe=_fake_probe,
    )
    assert run_called is False
    assert len(completed) == 1
    assert completed[0]["status"] == "stopped"


def test_event_stream_flush_once_serializes_and_tracks_dropped_front() -> None:
    stream = job_executor.JobEventStream(
        api_url="http://127.0.0.1:8000",
        token_mgr=job_executor.TokenManager(access_token="tok"),
        job_id="job-ev-1",
        worker_id="w-1",
        controller=job_executor.ActiveJobController(),
        shutdown_event=threading.Event(),
        flush_interval_seconds=0.5,
    )
    for i in range(job_executor.MAX_EVENT_BUFFER):
        stream.enqueue("status", f"ev-{i}")

    posted_batches: list[list[str]] = []
    entered = threading.Event()
    release = threading.Event()

    class FakeResp:
        status_code = 200

        def raise_for_status(self) -> None:
            pass

        def json(self) -> dict[str, object]:
            return {"should_stop": False}

    class FakeApi:
        def post_job_events(self, _j: str, _w: str, batch: list[dict[str, str]]) -> FakeResp:
            posted_batches.append([item["message"] for item in batch])
            if len(posted_batches) == 1:
                entered.set()
                release.wait(timeout=3.0)
            return FakeResp()

        def get_job_status(self, _j: str) -> str | None:
            return None

    t1 = threading.Thread(target=stream.flush_once, args=(FakeApi(),))
    t2 = threading.Thread(target=stream.flush_once, args=(FakeApi(),))
    t1.start()
    assert entered.wait(timeout=2.0)
    t2.start()
    # Two non-log enqueues while buffer is full pop ev-0 and ev-1 from the front.
    stream.enqueue("status", "overflow-1")
    stream.enqueue("status", "overflow-2")
    release.set()
    t1.join(timeout=3.0)
    t2.join(timeout=3.0)

    assert len(posted_batches) == 2
    assert posted_batches[0][0] == "ev-0"
    assert posted_batches[0][-1] == "ev-199"
    # Second flush starts right at ev-200 (zero dropped unsent events, zero duplicates).
    assert posted_batches[1][0] == "ev-200"


def test_executor_cleans_up_when_execution_and_event_drain_raise(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    drain_calls: list[bool] = []
    client_open = {"value": False}
    removed_paths: list[object] = []

    class FakeApi:
        def __init__(self, **_kwargs: object) -> None:
            pass

        def __enter__(self) -> "FakeApi":
            client_open["value"] = True
            return self

        def __exit__(self, *_args: object) -> None:
            client_open["value"] = False

        def complete_job(self, *_args: object, **_kwargs: object) -> None:
            assert client_open["value"] is True

    class RaisingEventStream:
        def __init__(self, **_kwargs: object) -> None:
            pass

        def start(self) -> None:
            pass

        def enqueue(self, *_args: object) -> None:
            pass

        def stop_and_drain(self, *_args: object, **_kwargs: object) -> None:
            drain_calls.append(client_open["value"])
            raise RuntimeError("drain boom")

    def boom_download(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("unexpected execution boom")

    monkeypatch.setattr(job_executor, "WorkerControlPlaneClient", FakeApi)
    monkeypatch.setattr(job_executor, "JobEventStream", RaisingEventStream)
    monkeypatch.setattr(job_executor, "download_and_verify_archive", boom_download)
    monkeypatch.setattr(
        job_executor,
        "remove_tree_safe",
        lambda path, **_kw: removed_paths.append(path),
    )

    controller = job_executor.ActiveJobController()
    controller.begin_job("job-drain-boom")
    job_executor.execute_claimed_job(
        job_executor.TokenManager(access_token="tok"),
        "worker-1",
        _sample_claimed("job-drain-boom", "a" * 64),
        controller,
        threading.Event(),
        api_url="http://127.0.0.1:8000",
        event_flush_interval_seconds=0.6,
        runner_config=RunnerConfig(),
        gpu_probe=_fake_probe,
    )

    assert drain_calls and all(is_open is True for is_open in drain_calls)
    assert controller.busy_event.is_set() is False
    assert controller.active_identifiers() == (None, None)
    assert len(removed_paths) == 1 and removed_paths[0] is not None
