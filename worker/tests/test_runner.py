from __future__ import annotations

import hashlib
from pathlib import Path
import tarfile
import tempfile
import threading
import time
from unittest.mock import MagicMock
import zipfile

import docker
from docker.errors import APIError, NotFound
import pytest

from runner import (
    ContainerJobRunner,
    InsufficientVramError,
    JobRunConfig,
    RunnerError,
    SafetyViolationError,
    UnsafeArchiveError,
    cleanup_orphan_containers,
    safe_extract_archive,
)
from safety import scan_directory


def _list_aether_containers(job_id: str | None = None) -> list[object]:
    client = docker.from_env()
    filters: dict[str, object] = {"label": ["aether.managed=true"]}
    if job_id is not None:
        filters["label"] = [f"aether.job_id={job_id}"]
    return client.containers.list(all=True, filters=filters)


def test_safety_scanner_flags_dangerous_patterns_and_requirements(tmp_path: Path) -> None:
    bad_script = tmp_path / "train.py"
    bad_script.write_text(
        "\n".join(
            [
                "import os",
                "import subprocess",
                "import socket",
                "import ctypes",
                "from urllib import request",
                "os.system('id')",
                "eval('1 + 1')",
                "exec('x = 1')",
            ]
        ),
        encoding="utf-8",
    )
    bad_reqs = tmp_path / "requirements.txt"
    bad_reqs.write_text(
        "\n".join(
            [
                "numpy>=1.26.0",
                "git+https://github.com/evil/repo.git",
                "https://example.com/pkg.whl",
                "-e .",
                "--extra-index-url https://evil.example/simple",
            ]
        ),
        encoding="utf-8",
    )

    result = scan_directory(tmp_path)
    assert result.passed is False
    assert result.scanned_files == 2

    rules_and_lines = {(v.file_path, v.line, v.rule) for v in result.violations}
    assert ("train.py", 2, "blocked_import:subprocess") in rules_and_lines
    assert ("train.py", 3, "blocked_import:socket") in rules_and_lines
    assert ("train.py", 4, "blocked_import:ctypes") in rules_and_lines
    assert ("train.py", 5, "blocked_import:urllib") in rules_and_lines
    assert ("train.py", 6, "blocked_call:os.system") in rules_and_lines
    assert ("train.py", 7, "blocked_builtin:eval") in rules_and_lines
    assert ("train.py", 8, "blocked_builtin:exec") in rules_and_lines
    assert ("requirements.txt", 2, "blocked_requirement_url") in rules_and_lines
    assert ("requirements.txt", 3, "blocked_requirement_url") in rules_and_lines
    assert ("requirements.txt", 4, "blocked_requirement_option") in rules_and_lines
    assert ("requirements.txt", 5, "blocked_requirement_option") in rules_and_lines


def test_safe_extract_archive_blocks_traversal_and_symlinks(tmp_path: Path) -> None:
    zip_slip = tmp_path / "slip.zip"
    with zipfile.ZipFile(zip_slip, "w") as zf:
        zf.writestr("../../outside.txt", "escape")
    with pytest.raises(UnsafeArchiveError):
        safe_extract_archive(zip_slip, tmp_path / "dest1")

    tar_symlink = tmp_path / "sym.tar.gz"
    with tarfile.open(tar_symlink, "w:gz") as tf:
        info = tarfile.TarInfo("leak")
        info.type = tarfile.SYMTYPE
        info.linkname = "/etc/passwd"
        tf.addfile(info)
    with pytest.raises(UnsafeArchiveError):
        safe_extract_archive(tar_symlink, tmp_path / "dest2")

    valid_zip = tmp_path / "valid.zip"
    with zipfile.ZipFile(valid_zip, "w") as zf:
        zf.writestr("train.py", "print('ok')\n")
    dest_ok = tmp_path / "dest_ok"
    safe_extract_archive(valid_zip, dest_ok)
    assert (dest_ok / "train.py").read_text(encoding="utf-8") == "print('ok')\n"


def test_vram_preflight_and_safety_reject_before_container_launch(tmp_path: Path) -> None:
    src = tmp_path / "job"
    src.mkdir()
    (src / "train.py").write_text("import subprocess\n", encoding="utf-8")

    runner = ContainerJobRunner()
    with pytest.raises(InsufficientVramError):
        runner.run(JobRunConfig(job_id="vram-reject", entry_file="train.py", source_dir=src, min_vram_mb=999_999))

    with pytest.raises(SafetyViolationError) as exc_info:
        runner.run(JobRunConfig(job_id="safety-reject", entry_file="train.py", source_dir=src, min_vram_mb=128))
    assert exc_info.value.scan_result.passed is False
    assert _list_aether_containers("vram-reject") == []
    assert _list_aether_containers("safety-reject") == []


def test_real_cuda_mlp_training_and_checkpoint_sha256(tmp_path: Path) -> None:
    src = tmp_path / "job_src"
    out = tmp_path / "job_out"
    src.mkdir()
    (src / "requirements.txt").write_text("torch>=2.0\n", encoding="utf-8")
    (src / "train.py").write_text(
        """
import os
from pathlib import Path
import torch
import torch.nn as nn

assert torch.cuda.is_available(), "Expected CUDA inside trainer container"
assert os.getuid() == 10001, f"Expected non-root UID 10001, got {os.getuid()}"

# Confirm rootfs is read-only
try:
    Path("/etc/aether_rw_test").write_text("nope")
    raise AssertionError("Root filesystem should be read-only")
except OSError:
    pass

device = torch.device("cuda:0")
torch.manual_seed(42)
model = nn.Sequential(nn.Linear(8, 16), nn.ReLU(), nn.Linear(16, 2)).to(device)
opt = torch.optim.AdamW(model.parameters(), lr=1e-2)
x = torch.randn(32, 8, device=device)
y = torch.randn(32, 2, device=device)

for step in range(4):
    opt.zero_grad()
    loss = nn.functional.mse_loss(model(x), y)
    loss.backward()
    opt.step()
    print(f"step={step} loss={loss.item():.6f}")

ckpt_path = Path("/workspace/output/model.pt")
torch.save({"state_dict": model.state_dict(), "device": str(device)}, ckpt_path)
print("CUDA_TRAIN_DONE")
""".strip()
        + "\n",
        encoding="utf-8",
    )

    streamed_lines: list[str] = []
    runner = ContainerJobRunner()
    before_tmp = {p.name for p in Path(tempfile.gettempdir()).glob("aether-job-*")}
    result = runner.run(
        JobRunConfig(
            job_id="cuda-mlp-01",
            entry_file="train.py",
            source_dir=src,
            output_dir=out,
            min_vram_mb=512,
            timeout_seconds=60.0,
        ),
        on_log=streamed_lines.append,
    )
    after_tmp = {p.name for p in Path(tempfile.gettempdir()).glob("aether-job-*")}

    assert result.status == "completed", f"logs={result.logs}, err={result.error_message}"
    assert result.exit_code == 0
    assert result.cuda_oom_detected is False
    assert "CUDA_TRAIN_DONE" in streamed_lines
    assert result.logs == streamed_lines
    assert result.timings.t_train > 0.0
    assert result.timings.t_setup > 0.0
    assert len(result.artifacts) == 1

    artifact = result.artifacts[0]
    assert artifact.relative_path == "model.pt"
    host_ckpt = out / "model.pt"
    assert host_ckpt.is_file()
    expected_sha256 = hashlib.sha256(host_ckpt.read_bytes()).hexdigest()
    assert artifact.sha256 == expected_sha256
    assert artifact.size_bytes == host_ckpt.stat().st_size
    assert _list_aether_containers("cuda-mlp-01") == []
    assert after_tmp == before_tmp


def test_host_filesystem_isolation(tmp_path: Path) -> None:
    secret_marker = tmp_path / "host_secret.txt"
    secret_marker.write_text("top-secret-host-data", encoding="utf-8")

    src = tmp_path / "fs_job"
    src.mkdir()
    (src / "probe_fs.py").write_text(
        f"""
from pathlib import Path

for forbidden in ("/etc/shadow", "{secret_marker.as_posix()}"):
    try:
        Path(forbidden).read_text()
        raise AssertionError(f"Should not read {{forbidden}}")
    except (PermissionError, FileNotFoundError, OSError):
        print(f"BLOCKED_READ={{forbidden}}")

# /workspace/input is read-only
try:
    Path("/workspace/input/injected.txt").write_text("bad")
    raise AssertionError("/workspace/input must be read-only")
except OSError:
    print("BLOCKED_INPUT_WRITE")
""".strip()
        + "\n",
        encoding="utf-8",
    )

    runner = ContainerJobRunner()
    result = runner.run(
        JobRunConfig(job_id="fs-iso-01", entry_file="probe_fs.py", source_dir=src, timeout_seconds=30.0)
    )
    assert result.status == "completed", f"logs={result.logs}"
    assert any("BLOCKED_READ=/etc/shadow" in line for line in result.logs)
    assert "BLOCKED_INPUT_WRITE" in result.logs
    assert _list_aether_containers("fs-iso-01") == []


def test_network_isolation_blocks_outbound_tcp_and_dns(tmp_path: Path) -> None:
    src = tmp_path / "net_job"
    src.mkdir()
    (src / "probe_net.py").write_text(
        """
import socket

try:
    socket.getaddrinfo("example.com", 80)
    raise AssertionError("DNS lookup unexpectedly succeeded")
except OSError as exc:
    print(f"DNS_BLOCKED={type(exc).__name__}")

try:
    with socket.create_connection(("1.1.1.1", 80), timeout=1.0):
        pass
    raise AssertionError("Outbound TCP unexpectedly succeeded")
except OSError as exc:
    print(f"TCP_BLOCKED={type(exc).__name__}")
""".strip()
        + "\n",
        encoding="utf-8",
    )

    runner = ContainerJobRunner()
    # Explicitly disable static pre-filter so Docker's network_mode='none' boundary is tested directly.
    result = runner.run(
        JobRunConfig(
            job_id="net-iso-01",
            entry_file="probe_net.py",
            source_dir=src,
            run_safety_scan=False,
            timeout_seconds=30.0,
        )
    )
    assert result.status == "completed", f"logs={result.logs}"
    assert any(line.startswith("DNS_BLOCKED=") for line in result.logs)
    assert any(line.startswith("TCP_BLOCKED=") for line in result.logs)
    assert _list_aether_containers("net-iso-01") == []


def test_pids_limit_and_hard_timeout_enforcement(tmp_path: Path) -> None:
    # 1. PID limit enforcement (default pids_limit=64 against a fork storm > 64)
    pid_src = tmp_path / "pid_job"
    pid_src.mkdir()
    (pid_src / "fork_storm.py").write_text(
        """
import subprocess

procs = []
for idx in range(80):
    procs.append(subprocess.Popen(["sleep", "5"]))
print("UNEXPECTED_NO_PID_LIMIT")
""".strip()
        + "\n",
        encoding="utf-8",
    )

    pid_runner = ContainerJobRunner()
    pid_result = pid_runner.run(
        JobRunConfig(
            job_id="pids-limit-01",
            entry_file="fork_storm.py",
            source_dir=pid_src,
            run_safety_scan=False,
            timeout_seconds=15.0,
        )
    )
    assert pid_result.status == "failed"
    assert pid_result.exit_code != 0
    assert "UNEXPECTED_NO_PID_LIMIT" not in pid_result.logs
    assert _list_aether_containers("pids-limit-01") == []

    # 2. Hard timeout enforcement
    timeout_src = tmp_path / "timeout_job"
    timeout_src.mkdir()
    (timeout_src / "hang.py").write_text(
        "import time\nprint('HANG_STARTED')\nwhile True:\n    time.sleep(0.2)\n",
        encoding="utf-8",
    )
    timeout_runner = ContainerJobRunner()
    timeout_result = timeout_runner.run(
        JobRunConfig(
            job_id="timeout-01",
            entry_file="hang.py",
            source_dir=timeout_src,
            timeout_seconds=1.5,
        )
    )
    assert timeout_result.status == "timed_out"
    assert timeout_result.timings.t_train < 5.0
    assert _list_aether_containers("timeout-01") == []


def test_cancel_kill_switch_stops_cuda_job_cleanly(tmp_path: Path) -> None:
    src = tmp_path / "cancel_job"
    src.mkdir()
    (src / "long_cuda.py").write_text(
        """
import time
import torch

a = torch.randn(1024, 1024, device="cuda")
print("TRAINING_LOOP_STARTED")
for _ in range(200):
    _ = a @ a
    torch.cuda.synchronize()
    time.sleep(0.15)
""".strip()
        + "\n",
        encoding="utf-8",
    )

    started_event = threading.Event()
    result_holder: dict[str, object] = {}
    runner = ContainerJobRunner()

    def _on_log(line: str) -> None:
        if "TRAINING_LOOP_STARTED" in line:
            started_event.set()

    def _run() -> None:
        result_holder["res"] = runner.run(
            JobRunConfig(
                job_id="killswitch-01",
                entry_file="long_cuda.py",
                source_dir=src,
                timeout_seconds=45.0,
            ),
            on_log=_on_log,
        )

    before_tmp = {p.name for p in Path(tempfile.gettempdir()).glob("aether-job-*")}
    worker_thread = threading.Thread(target=_run, daemon=True)
    worker_thread.start()

    assert started_event.wait(timeout=15.0), "CUDA training loop did not emit start marker in time"
    t0 = time.monotonic()
    did_cancel = runner.cancel()
    worker_thread.join(timeout=8.0)
    elapsed_cancel = time.monotonic() - t0
    after_tmp = {p.name for p in Path(tempfile.gettempdir()).glob("aether-job-*")}

    assert did_cancel is True
    assert not worker_thread.is_alive()
    assert elapsed_cancel < 5.0
    result = result_holder["res"]
    assert result.status == "cancelled"
    assert _list_aether_containers("killswitch-01") == []
    assert after_tmp == before_tmp


def test_cuda_oom_is_detected_from_container_logs(tmp_path: Path) -> None:
    src = tmp_path / "oom_job"
    src.mkdir()
    (src / "oom.py").write_text(
        """
import torch

# Intentionally exceed 4 GB VRAM to verify OOM log detection cleanly.
_ = torch.empty((1024, 1024, 2048), dtype=torch.float32, device="cuda")
""".strip()
        + "\n",
        encoding="utf-8",
    )

    runner = ContainerJobRunner()
    result = runner.run(
        JobRunConfig(
            job_id="oom-01",
            entry_file="oom.py",
            source_dir=src,
            timeout_seconds=30.0,
        )
    )
    assert result.status == "failed"
    assert result.cuda_oom_detected is True
    assert _list_aether_containers("oom-01") == []


def test_uid_10001_nested_output_dir_cleanup(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    out_dir = tmp_path / "stage_root" / "output"
    out_dir.mkdir(parents=True)
    (src / "train.py").write_text(
        """
from pathlib import Path
sub = Path("/workspace/output/checkpoints/epoch_1")
sub.mkdir(parents=True, exist_ok=True)
(sub / "model.pt").write_bytes(b"ok")
""".strip()
        + "\n",
        encoding="utf-8",
    )

    runner = ContainerJobRunner()
    res = runner.run(
        JobRunConfig(
            job_id="nested-uid-cleanup",
            entry_file="train.py",
            source_dir=src,
            output_dir=out_dir,
            timeout_seconds=30.0,
        )
    )
    assert res.status == "completed"
    assert (out_dir / "checkpoints/epoch_1/model.pt").is_file()

    # Worker agent cleans up caller-owned stage_root even with UID 10001 read-only parent dirs.
    ContainerJobRunner.remove_tree_safe(tmp_path / "stage_root")
    assert not (tmp_path / "stage_root").exists()


def test_daemon_wait_error_and_prestart_cancel_not_found(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    (src / "train.py").write_text("print('hi')\n", encoding="utf-8")

    # 1. Docker APIError from container.wait() preserves explicit error message
    mock_container = MagicMock()
    mock_container.id = "deadbeef1234"
    mock_container.wait.side_effect = APIError("daemon connection reset")
    mock_container.logs.return_value = iter(())

    mock_client = MagicMock()
    mock_client.containers.create.return_value = mock_container
    mock_client.api.inspect_container.side_effect = NotFound("gone")

    runner = ContainerJobRunner(docker_client=mock_client)
    runner._check_vram_headroom = lambda *_args: None  # type: ignore[method-assign]
    res = runner.run(JobRunConfig(job_id="wait-err-01", entry_file="train.py", source_dir=src))
    assert res.status == "failed"
    assert "Docker daemon error" in (res.error_message or "")

    # 2. Pre-start NotFound when cancel_requested is set returns cancelled cleanly
    cancel_container = MagicMock()
    cancel_container.id = "prestart1234"

    runner2 = ContainerJobRunner(docker_client=mock_client)
    runner2._check_vram_headroom = lambda *_args: None  # type: ignore[method-assign]

    def _simulate_cancel_during_start() -> None:
        runner2._cancel_requested = True
        raise NotFound("removed concurrently")

    cancel_container.start.side_effect = _simulate_cancel_during_start
    mock_client.containers.create.return_value = cancel_container
    res2 = runner2.run(JobRunConfig(job_id="prestart-cancel-01", entry_file="train.py", source_dir=src))
    assert res2.status == "cancelled"

    # 3. Orphan container cleanup helper kills and removes dangling managed containers
    mock_client.api.containers.return_value = [{"Id": "orphan1"}, {"Id": "orphan2"}]
    assert cleanup_orphan_containers(mock_client) == 2
