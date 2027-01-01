from __future__ import annotations

import threading
from unittest.mock import MagicMock

from docker.errors import DockerException

from agent import WorkerConfig, run_agent
from docker_launcher import DOCKER_PERMISSION_ERROR_MESSAGE, check_docker_socket_access
from gpu_probe import GpuProbeResult, GpuTelemetry


def _fake_probe() -> GpuProbeResult:
    return GpuProbeResult(
        driver_version="570.0",
        cuda_version="12.8",
        gpus=[
            GpuTelemetry(
                index=0,
                gpu_name="RTX 3050 Laptop",
                total_vram_mb=4096,
                available_vram_mb=3500,
                utilization_percent=0,
                temperature_c=45,
                status="available",
            )
        ],
    )


def test_check_docker_socket_access_reports_ok_on_ping() -> None:
    client = MagicMock()
    client.ping.return_value = True

    ok, err = check_docker_socket_access(docker_client=client)

    assert ok is True
    assert err is None
    client.ping.assert_called_once()


def test_check_docker_socket_access_translates_permission_error() -> None:
    client = MagicMock()
    client.ping.side_effect = DockerException(
        "Error while fetching server API version: ('Connection aborted.', PermissionError(13, 'Permission denied'))"
    )

    ok, err = check_docker_socket_access(docker_client=client)

    assert ok is False
    assert err == DOCKER_PERMISSION_ERROR_MESSAGE


def test_check_docker_socket_access_reports_other_daemon_failure() -> None:
    client = MagicMock()
    client.ping.side_effect = DockerException("socket missing")

    ok, err = check_docker_socket_access(docker_client=client)

    assert ok is False
    assert err is not None
    assert "Docker daemon is unavailable" in err


def test_run_agent_exits_before_registration_when_docker_permission_denied(monkeypatch) -> None:
    cfg = WorkerConfig(
        api_url="http://127.0.0.1:8000",
        access_token="tok",
        email=None,
        password=None,
        worker_name="w1",
        hostname="h1",
        listen_port=8765,
        heartbeat_interval_seconds=1.0,
        once=False,
        enable_job_execution=True,
    )

    def _boom_client(*args, **kwargs):
        raise AssertionError("Control plane client must not be initialized when Docker check fails")

    monkeypatch.setattr("agent.WorkerControlPlaneClient", _boom_client)

    code = run_agent(
        cfg,
        external_stop_event=threading.Event(),
        gpu_probe=_fake_probe,
        docker_check=lambda: (False, DOCKER_PERMISSION_ERROR_MESSAGE),
    )

    assert code == 3
