"""Unit tests for Stage-1 deps_prep, fail-closed cache permissions, and interface deduplication."""

from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import subprocess
import tarfile
import zipfile

import pytest

import archive_utils
import deps_prep
import deps_staging
from deps_staging import RequirementsValidationError, ensure_pip_wheel_cache_dir
import docker_launcher
import gpu_probe
import safety
from shared import aether_policy


def test_deps_prep_helpers_and_offline_hit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    req_file = tmp_path / "requirements.txt"
    req_file.write_text("einops==0.8.0\n", encoding="utf-8")
    report_path = tmp_path / "pip-report.json"
    resolved_path = tmp_path / "resolved.txt"
    cache_root = tmp_path / "cache"
    target_dir = tmp_path / "deps"

    report_path.write_text(
        json.dumps({"install": [{"metadata": {"name": "einops", "version": "0.8.0"}}]}),
        encoding="utf-8",
    )
    assert deps_prep.extract_pins(str(report_path)) == ["einops==0.8.0"]
    assert deps_prep.has_wheel_error_marker("No matching distribution found for foo")
    assert not deps_prep.has_wheel_error_marker("SyntaxError: invalid syntax")

    offline_cmd = deps_prep.build_pip_dry_run_cmd(
        str(req_file), wheel_dir=str(cache_root / "wheels"), offline=True, report_path=str(report_path)
    )
    assert "--no-index" in offline_cmd
    online_cmd = deps_prep.build_pip_dry_run_cmd(
        str(req_file), wheel_dir=str(cache_root / "wheels"), offline=False, report_path=str(report_path)
    )
    assert "--no-index" not in online_cmd

    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(deps_prep.subprocess, "run", fake_run)
    rc = deps_prep.run_deps_prep(
        str(req_file),
        cache_root=str(cache_root),
        target_dir=str(target_dir),
        report_path=str(report_path),
        resolved_path=str(resolved_path),
    )
    assert rc == 0
    assert len(calls) == 2
    assert "--dry-run" in calls[0] and "--no-index" in calls[0]
    assert "install" in calls[1] and "--no-index" in calls[1]
    assert resolved_path.read_text(encoding="utf-8") == "einops==0.8.0\n"


def test_deps_prep_miss_downloads_then_installs_and_reports_wheel_hint(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    req_file = tmp_path / "requirements.txt"
    req_file.write_text("einops==0.8.0\n", encoding="utf-8")
    report_path = tmp_path / "pip-report.json"
    resolved_path = tmp_path / "resolved.txt"
    report_path.write_text(
        json.dumps({"install": [{"metadata": {"name": "einops", "version": "0.8.0"}}]}),
        encoding="utf-8",
    )

    calls: list[list[str]] = []

    def fake_miss_then_ok(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        if len(calls) == 1:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="not in cache")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(deps_prep.subprocess, "run", fake_miss_then_ok)
    rc = deps_prep.run_deps_prep(
        str(req_file),
        cache_root=str(tmp_path / "cache"),
        target_dir=str(tmp_path / "deps"),
        report_path=str(report_path),
        resolved_path=str(resolved_path),
    )
    assert rc == 0
    assert len(calls) == 4
    assert "wheel" in calls[2]
    assert "install" in calls[3] and "--no-index" in calls[3]

    def fake_both_fail(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="ERROR: No matching distribution found")

    monkeypatch.setattr(deps_prep.subprocess, "run", fake_both_fail)
    rc_fail = deps_prep.run_deps_prep(
        str(req_file),
        cache_root=str(tmp_path / "cache2"),
        target_dir=str(tmp_path / "deps2"),
        report_path=str(report_path),
        resolved_path=str(resolved_path),
    )
    assert rc_fail == 1
    assert "AETHER_HINT" in capsys.readouterr().err


def test_pip_wheel_cache_fail_closed_permissions_and_custom_parent(tmp_path: Path) -> None:
    # Refuses creating cache directly under shared /tmp root.
    with pytest.raises(docker_launcher.RunnerError, match="shared directory"):
        ensure_pip_wheel_cache_dir(Path("/tmp/aether-forbidden-direct-cache"), user="10001:10001")

    # Custom parent with open mode gets hardened to 0o700 and cache has zero world bits.
    custom_parent = tmp_path / "custom-parent"
    custom_parent.mkdir(mode=0o755)
    os.chmod(custom_parent, 0o755)
    cache_dir = custom_parent / "wheels-root"
    ensured = ensure_pip_wheel_cache_dir(cache_dir, user="10001:10001")
    assert ensured == cache_dir.resolve()
    assert (stat.S_IMODE(custom_parent.stat().st_mode) & 0o077) == 0
    assert (stat.S_IMODE(ensured.stat().st_mode) & 0o007) == 0


def test_virtual_interface_filter_and_deduplicated_resolution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert docker_launcher._is_virtual_or_loopback_interface("lo")
    assert docker_launcher._is_virtual_or_loopback_interface("docker0")
    assert not docker_launcher._is_virtual_or_loopback_interface("local0")
    assert not docker_launcher._is_virtual_or_loopback_interface("tailscale0")

    calls: list[str] = []

    def fake_resolve(host: str | None) -> str | None:
        calls.append(host or "")
        return None

    monkeypatch.setattr(docker_launcher, "resolve_interface_for_host", fake_resolve)
    env = docker_launcher.build_distributed_env(
        world_size=2,
        worker_rank=0,
        master_addr="100.64.0.10",
        master_port=29500,
        ddp_backend="auto",
        ddp_interface=None,
        advertise_host="100.64.0.10",
    )
    assert calls == ["100.64.0.10"]
    assert env["NCCL_SOCKET_IFNAME"] == "^docker0,lo"


def test_worker_policy_parity_with_shared_module(tmp_path: Path) -> None:
    assert safety.BLOCKED_MODULES is aether_policy.BLOCKED_MODULES
    assert safety.BLOCKED_BUILTINS is aether_policy.BLOCKED_BUILTINS
    assert safety.BLOCKED_OS_ATTRS is aether_policy.BLOCKED_OS_ATTRS
    assert safety.SafetyViolation is aether_policy.PolicyViolation
    assert deps_staging.validate_relative_posix_path is aether_policy.validate_relative_posix_path
    assert archive_utils.validate_relative_posix_path is aether_policy.validate_relative_posix_path

    # Requirements parity across safety.scan_requirements_text and deps_staging.validate_requirements_file
    for bad_line in [
        "--trusted-host evil.example",
        "--no-binary :all:",
        "https://evil.example/pkg.whl",
        "not a valid spec !!!",
    ]:
        assert safety.scan_requirements_text(bad_line, "requirements.txt")
        req = tmp_path / "requirements.txt"
        req.write_text(f"{bad_line}\n", encoding="utf-8")
        with pytest.raises(RequirementsValidationError):
            deps_staging.validate_requirements_file(req, project_root=tmp_path)

    # Zip symlink & tar FIFO blocked identically via shared archive validators
    sym_zip = tmp_path / "sym.zip"
    with zipfile.ZipFile(sym_zip, "w") as zf:
        zinfo = zipfile.ZipInfo("link.py")
        zinfo.external_attr = (0o120777) << 16
        zf.writestr(zinfo, "/etc/passwd")
    with pytest.raises(archive_utils.UnsafeArchiveError):
        archive_utils.safe_extract_archive(sym_zip, tmp_path / "out_zip")

    fifo_tar = tmp_path / "pipe.tar.gz"
    with tarfile.open(fifo_tar, "w:gz") as tf:
        tinfo = tarfile.TarInfo("pipe")
        tinfo.type = tarfile.FIFOTYPE
        tf.addfile(tinfo)
    with pytest.raises(archive_utils.UnsafeArchiveError):
        archive_utils.safe_extract_archive(fifo_tar, tmp_path / "out_tar")


def test_gpu_probe_rich_telemetry_and_runtime_fallbacks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gpu_probe._read_pytorch_runtime.cache_clear()

    class FakeMem:
        total = 8 * 1024 * 1024 * 1024
        free = 6 * 1024 * 1024 * 1024

    class FakeUtil:
        gpu = 12

    monkeypatch.setattr(gpu_probe.pynvml, "nvmlInit", lambda: None)
    monkeypatch.setattr(gpu_probe.pynvml, "nvmlShutdown", lambda: None)
    monkeypatch.setattr(gpu_probe.pynvml, "nvmlDeviceGetCount", lambda: 1)
    monkeypatch.setattr(gpu_probe.pynvml, "nvmlDeviceGetHandleByIndex", lambda _i: object())
    monkeypatch.setattr(gpu_probe.pynvml, "nvmlDeviceGetName", lambda _h: b"NVIDIA RTX 4060")
    monkeypatch.setattr(gpu_probe.pynvml, "nvmlDeviceGetMemoryInfo", lambda _h: FakeMem())
    monkeypatch.setattr(gpu_probe.pynvml, "nvmlDeviceGetUtilizationRates", lambda _h: FakeUtil())
    monkeypatch.setattr(gpu_probe.pynvml, "nvmlDeviceGetTemperature", lambda _h, _s: 44)
    monkeypatch.setattr(gpu_probe.pynvml, "nvmlSystemGetCudaDriverVersion_v2", lambda: 12080)
    monkeypatch.setattr(gpu_probe.pynvml, "nvmlSystemGetDriverVersion", lambda: b"570.133.20")
    monkeypatch.setattr(gpu_probe.pynvml, "nvmlDeviceGetCudaComputeCapability", lambda _h: (8, 9))

    # Even if torch is absent, probe returns NVML driver + CC cleanly.
    monkeypatch.setattr(gpu_probe, "_read_pytorch_runtime", lambda: (None, None))
    result = gpu_probe.probe_gpus()
    assert result.cuda_version == "CUDA 12.8"
    assert result.driver_version == "570.133.20"
    assert result.pytorch_version is None
    assert result.gpus[0].compute_capability == "8.9"
    reg_payload = result.gpus[0].to_register_payload()
    assert reg_payload["compute_capability"] == "8.9"
    hb_payload = result.gpus[0].to_heartbeat_payload(gpu_id="gpu-1")
    assert hb_payload["compute_capability"] == "8.9"
