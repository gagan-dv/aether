"""Unit tests for kernel-TUN-first Tailscale/Headscale mesh lifecycle and secret file authkeys."""

from __future__ import annotations

import os
from pathlib import Path
import stat
import subprocess

import pytest

import agent
import mesh_manager
from shared.aether_policy import TAILSCALE_IPV4_NET


def _make_fake_binaries(bin_dir: Path) -> tuple[Path, Path]:
    bin_dir.mkdir(parents=True, exist_ok=True)
    ts_daemon = bin_dir / "tailscaled"
    ts_cli = bin_dir / "tailscale"
    ts_daemon.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    ts_cli.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    os.chmod(ts_daemon, 0o755)
    os.chmod(ts_cli, 0o755)
    return ts_daemon, ts_cli


def test_tun_resolution_command_builders_and_shared_cidr(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert mesh_manager.TAILSCALE_IPV4_NET is TAILSCALE_IPV4_NET

    bin_dir = tmp_path / "bin"
    ts_daemon, ts_cli = _make_fake_binaries(bin_dir)
    monkeypatch.delenv("AETHER_MESH_TUN", raising=False)
    monkeypatch.setattr(mesh_manager, "has_tun_device", lambda: True)
    assert mesh_manager.resolve_mesh_runtime(bin_dir) == (str(ts_daemon), str(ts_cli), "tailscale0")
    assert mesh_manager.resolve_mesh_runtime(bin_dir, "customtun0") == (str(ts_daemon), str(ts_cli), "customtun0")
    assert mesh_manager.resolve_mesh_runtime(bin_dir, "userspace-networking") is None
    monkeypatch.setattr(mesh_manager, "has_tun_device", lambda: False)
    assert mesh_manager.resolve_mesh_runtime(bin_dir) is None
    assert mesh_manager.resolve_mesh_runtime(bin_dir, "tailscale0") is None

    state_dir = tmp_path / "state"
    sock = tmp_path / "tailscaled.sock"
    key_file = tmp_path / ".authkey-test"
    daemon_cmd = mesh_manager.build_tailscaled_cmd(
        "/opt/ts/tailscaled",
        state_dir=state_dir,
        socket_path=sock,
        tun="tailscale0",
    )
    assert daemon_cmd == [
        "/opt/ts/tailscaled",
        "--tun=tailscale0",
        f"--statedir={state_dir}",
        f"--socket={sock}",
    ]

    up_cmd = mesh_manager.build_tailscale_up_cmd(
        "/opt/ts/tailscale",
        socket_path=sock,
        login_server="https://mesh.aether.example.com/",
        auth_key_file=key_file,
        worker_id="W_1234/ABCD",
    )
    assert up_cmd == [
        "/opt/ts/tailscale",
        f"--socket={sock}",
        "up",
        "--login-server=https://mesh.aether.example.com",
        f"--authkey=file:{key_file}",
        "--hostname=aether-w-1234-abcd",
    ]
    assert len(mesh_manager.sanitize_mesh_hostname("x" * 120)) <= 63

    ip_cmd = mesh_manager.build_tailscale_ip_cmd("/opt/ts/tailscale", socket_path=sock)
    assert ip_cmd == ["/opt/ts/tailscale", f"--socket={sock}", "ip", "-4"]

    assert mesh_manager.parse_mesh_ipv4("192.168.1.5\n100.64.12.34\n") == "100.64.12.34"
    assert mesh_manager.parse_mesh_ipv4("192.168.1.5\n127.0.0.1\n") is None
    assert mesh_manager.parse_mesh_ipv4("not-an-ip\n") is None


def test_mesh_manager_noops_when_key_missing_or_binaries_absent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mgr = mesh_manager.MeshManager(bin_dir=tmp_path / "missing", base_dir=tmp_path / "rt")
    monkeypatch.setattr(mesh_manager.shutil, "which", lambda _name: None)
    assert mesh_manager.is_mesh_capable(tmp_path / "missing") is False
    assert mgr.start(worker_id="w-1", login_server=None, auth_key=None) is None
    assert (
        mgr.start(
            worker_id="w-1",
            login_server="https://mesh.aether.example.com",
            auth_key="hskey-123",
        )
        is None
    )
    assert mgr.is_running is False


def test_mesh_manager_skips_userspace_spawn_when_tun_unavailable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bin_dir = tmp_path / "bin"
    _make_fake_binaries(bin_dir)
    monkeypatch.delenv("AETHER_MESH_TUN", raising=False)
    monkeypatch.setattr(mesh_manager, "has_tun_device", lambda: False)

    def fail_if_spawned(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("tailscaled must not spawn in userspace-networking mode")

    monkeypatch.setattr(mesh_manager.subprocess, "Popen", fail_if_spawned)
    assert mesh_manager.is_mesh_capable(bin_dir) is False
    mgr = mesh_manager.MeshManager(bin_dir=bin_dir, base_dir=tmp_path / "rt")
    assert (
        mgr.start(
            worker_id="w-userspace",
            login_server="https://mesh.aether.example.com",
            auth_key="hskey-123",
        )
        is None
    )
    assert mgr.is_running is False


def test_mesh_manager_uses_kernel_tun_file_authkey_and_cleans_up(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bin_dir = tmp_path / "bin"
    ts_daemon, ts_cli = _make_fake_binaries(bin_dir)
    base_dir = tmp_path / "mesh"
    events: list[str] = []
    seen_daemon_cmds: list[list[str]] = []
    seen_key_files: list[tuple[Path, int, str]] = []

    class FakeProc:
        def __init__(self, cmd: list[str], **_kwargs: object) -> None:
            seen_daemon_cmds.append(cmd)
            self.returncode: int | None = None
            sock_arg = next(a for a in cmd if a.startswith("--socket="))
            Path(sock_arg.split("=", 1)[1]).write_text("", encoding="utf-8")
            events.append("popen")

        def poll(self) -> int | None:
            return self.returncode

        def terminate(self) -> None:
            events.append("terminate")
            self.returncode = 0

        def kill(self) -> None:
            events.append("kill")
            self.returncode = -9

        def wait(self, timeout: float | None = None) -> int:
            del timeout
            events.append("wait")
            return self.returncode or 0

    run_calls: list[list[str]] = []

    def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        run_calls.append(cmd)
        if "up" in cmd:
            auth_arg = next(a for a in cmd if a.startswith("--authkey="))
            assert auth_arg.startswith("--authkey=file:")
            assert "hskey-secret-value" not in auth_arg
            key_path = Path(auth_arg.removeprefix("--authkey=file:"))
            mode = stat.S_IMODE(key_path.stat().st_mode)
            seen_key_files.append((key_path, mode, key_path.read_text(encoding="utf-8")))
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="100.64.0.42\n", stderr="")

    monkeypatch.setattr(mesh_manager, "has_tun_device", lambda: True)
    monkeypatch.setattr(mesh_manager.subprocess, "Popen", FakeProc)
    monkeypatch.setattr(mesh_manager.subprocess, "run", fake_run)

    mgr = mesh_manager.MeshManager(bin_dir=bin_dir, base_dir=base_dir)
    ip = mgr.start(
        worker_id="worker-uuid-1",
        login_server="https://mesh.aether.example.com",
        auth_key="hskey-secret-value",
    )
    assert ip == "100.64.0.42"
    assert "--tun=tailscale0" in seen_daemon_cmds[0]
    assert len(seen_key_files) == 1
    key_path, mode, contents = seen_key_files[0]
    assert mode == 0o600
    assert contents == "hskey-secret-value"
    assert not key_path.exists()  # Immediately unlinked after `tailscale up`.
    assert run_calls[0][0] == str(ts_cli)
    assert run_calls[1][-2:] == ["ip", "-4"]
    sock_path = base_dir / "aether-worker-uuid-1" / "tailscaled.sock"
    assert sock_path.exists()
    assert str(ts_daemon) not in run_calls[0]

    mgr.stop()
    assert mgr.is_running is False
    assert mgr.mesh_ip is None
    assert not sock_path.exists()
    assert events == ["popen", "terminate", "wait"]


def test_mesh_manager_cleans_up_on_join_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bin_dir = tmp_path / "bin"
    _make_fake_binaries(bin_dir)
    base_dir = tmp_path / "mesh"
    terminated: list[bool] = []
    leaked_key_paths: list[Path] = []

    class FakeProc:
        def __init__(self, cmd: list[str], **_kwargs: object) -> None:
            sock_arg = next(a for a in cmd if a.startswith("--socket="))
            Path(sock_arg.split("=", 1)[1]).write_text("", encoding="utf-8")
            self.returncode: int | None = None

        def poll(self) -> int | None:
            return self.returncode

        def terminate(self) -> None:
            terminated.append(True)
            self.returncode = 0

        def kill(self) -> None:
            self.returncode = -9

        def wait(self, timeout: float | None = None) -> int:
            del timeout
            return 0

    def fake_fail_run(cmd: list[str], **_kw: object) -> subprocess.CompletedProcess[str]:
        auth_arg = next(a for a in cmd if a.startswith("--authkey="))
        leaked_key_paths.append(Path(auth_arg.removeprefix("--authkey=file:")))
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="invalid auth key")

    monkeypatch.setattr(mesh_manager, "has_tun_device", lambda: True)
    monkeypatch.setattr(mesh_manager.subprocess, "Popen", FakeProc)
    monkeypatch.setattr(mesh_manager.subprocess, "run", fake_fail_run)

    mgr = mesh_manager.MeshManager(bin_dir=bin_dir, base_dir=base_dir)
    assert (
        mgr.start(
            worker_id="w-fail",
            login_server="https://mesh.aether.example.com",
            auth_key="bad-key",
        )
        is None
    )
    assert terminated == [True]
    assert mgr.is_running is False
    assert leaked_key_paths and not leaked_key_paths[0].exists()
    assert not (base_dir / "aether-w-fail" / "tailscaled.sock").exists()


def test_detect_active_tailscale_ipv4_and_preferred_advertise_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert mesh_manager.is_tailscale_ipv4("100.64.0.12") is True
    assert mesh_manager.is_tailscale_ipv4("192.168.1.12") is False
    assert mesh_manager.is_tailscale_ipv4("not-an-ip") is False

    # Prefers `tailscale ip -4` when connected.
    monkeypatch.setattr(mesh_manager.shutil, "which", lambda _name: "/usr/bin/tailscale")

    def fake_ts_ip(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        assert cmd == ["/usr/bin/tailscale", "ip", "-4"]
        return subprocess.CompletedProcess(cmd, 0, stdout="100.64.0.7\n", stderr="")

    monkeypatch.setattr(mesh_manager.subprocess, "run", fake_ts_ip)
    assert mesh_manager.detect_active_tailscale_ipv4() == "100.64.0.7"
    monkeypatch.setattr(agent, "resolve_outbound_ipv4", lambda _url: "192.168.1.50")
    assert agent.resolve_preferred_advertise_host("https://api.65.2.80.12.sslip.io") == "100.64.0.7"

    # Falls back to `ip -j addr show` when `tailscale` CLI is absent or fails.
    monkeypatch.setattr(mesh_manager.shutil, "which", lambda _name: None)

    def fake_ip_addr(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        assert cmd == ["ip", "-j", "addr", "show"]
        return subprocess.CompletedProcess(
            cmd,
            0,
            stdout=(
                '[{"ifname":"wlp3s0","addr_info":[{"local":"192.168.1.50"}]},'
                '{"ifname":"tailscale0","addr_info":[{"local":"100.64.1.25"}]}]'
            ),
            stderr="",
        )

    monkeypatch.setattr(mesh_manager.subprocess, "run", fake_ip_addr)
    assert mesh_manager.detect_active_tailscale_ipv4() == "100.64.1.25"

    # Falls back to outbound LAN IPv4 when no Tailscale interface exists.
    def fake_no_ts(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            cmd,
            0,
            stdout='[{"ifname":"wlp3s0","addr_info":[{"local":"192.168.1.50"}]}]',
            stderr="",
        )

    monkeypatch.setattr(mesh_manager.subprocess, "run", fake_no_ts)
    assert mesh_manager.detect_active_tailscale_ipv4() is None
    assert agent.resolve_preferred_advertise_host("https://api.65.2.80.12.sslip.io") == "192.168.1.50"


def test_agent_heartbeat_exits_immediately_on_stop_event() -> None:
    import threading
    import time
    from unittest.mock import MagicMock
    from gpu_probe import GpuProbeResult

    stop_event = threading.Event()
    cfg = agent.WorkerConfig(
        api_url="http://127.0.0.1:8000",
        access_token="tok",
        email=None,
        password=None,
        worker_name="w-test",
        hostname="host-test",
        listen_port=8765,
        heartbeat_interval_seconds=60.0,
        once=False,
    )
    controller = agent.ActiveJobController()
    fake_api = MagicMock()
    probe = GpuProbeResult(cuda_version="13.0", gpus=[])

    timer = threading.Timer(0.05, stop_event.set)
    timer.start()
    started = time.monotonic()
    try:
        agent._run_heartbeat_loop(
            cfg,
            fake_api,
            agent.TokenManager(access_token="tok"),
            controller,
            stop_event,
            worker_id="w-1",
            sharing_enabled=False,
            gpu_ids=[],
            initial_probe=probe,
            active_advertised_host="127.0.0.1",
            active_ddp_interface=None,
            gpu_probe=lambda: probe,
        )
    finally:
        timer.cancel()
    elapsed = time.monotonic() - started
    assert elapsed < 1.0
    fake_api.send_heartbeat.assert_called_once()
    assert fake_api.send_heartbeat.call_args.kwargs["worker_status"] == "offline"
