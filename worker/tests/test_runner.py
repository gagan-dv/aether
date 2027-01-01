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

from config import DEFAULT_LOCAL_TRAINER_IMAGE
import ddp_network
from ddp_network import (
    build_distributed_env,
    format_distributed_failure,
    resolve_interface_for_host,
)
from deps_staging import DepsContainerSpec, build_deps_container_spec, ensure_pip_wheel_cache_dir
from docker_launcher import ContainerLimits, TrainContainerSpec, build_train_container_spec
from runner import (
    ContainerJobRunner,
    InsufficientVramError,
    JobRunConfig,
    RequirementsValidationError,
    RunnerConfig,
    RunnerError,
    SafetyViolationError,
    UnsafeArchiveError,
    cleanup_orphan_containers,
    safe_extract_archive,
    validate_requirements_file,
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
    runner = ContainerJobRunner(config=RunnerConfig(image=DEFAULT_LOCAL_TRAINER_IMAGE))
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

    runner = ContainerJobRunner(config=RunnerConfig(image=DEFAULT_LOCAL_TRAINER_IMAGE))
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

    runner = ContainerJobRunner(config=RunnerConfig(image=DEFAULT_LOCAL_TRAINER_IMAGE))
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

    pid_runner = ContainerJobRunner(config=RunnerConfig(image=DEFAULT_LOCAL_TRAINER_IMAGE))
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
    timeout_runner = ContainerJobRunner(config=RunnerConfig(image=DEFAULT_LOCAL_TRAINER_IMAGE))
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
    runner = ContainerJobRunner(config=RunnerConfig(image=DEFAULT_LOCAL_TRAINER_IMAGE))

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

    runner = ContainerJobRunner(config=RunnerConfig(image=DEFAULT_LOCAL_TRAINER_IMAGE))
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

    runner = ContainerJobRunner(config=RunnerConfig(image=DEFAULT_LOCAL_TRAINER_IMAGE))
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
    ContainerJobRunner.remove_tree_safe(tmp_path / "stage_root", RunnerConfig(image=DEFAULT_LOCAL_TRAINER_IMAGE))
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
        runner2.cancel()
        raise NotFound("removed concurrently")

    cancel_container.start.side_effect = _simulate_cancel_during_start
    mock_client.containers.create.return_value = cancel_container
    res2 = runner2.run(JobRunConfig(job_id="prestart-cancel-01", entry_file="train.py", source_dir=src))
    assert res2.status == "cancelled"

    # 3. Orphan container cleanup helper kills and removes dangling managed containers
    mock_client.api.containers.return_value = [{"Id": "orphan1"}, {"Id": "orphan2"}]
    assert cleanup_orphan_containers(mock_client) == 2


def test_requirements_validator_rejects_unsafe_directives(tmp_path: Path) -> None:
    good_req = tmp_path / "requirements.txt"
    good_req.write_text(
        "# Valid ML deps\n\neinops==0.8.0\ntqdm>=4.66,<5 # progress\nscikit-learn\n",
        encoding="utf-8",
    )
    assert validate_requirements_file(good_req, project_root=tmp_path) == [
        "einops==0.8.0",
        "tqdm>=4.66,<5",
        "scikit-learn",
    ]

    bad_directives = [
        "--index-url https://evil.example/simple",
        "--extra-index-url https://evil.example/simple",
        "-i https://evil.example/simple",
        "-f ./wheels",
        "-e .",
        "--editable git+https://github.com/evil/repo.git",
        "-r other.txt",
        "-c constraints.txt",
        "--trusted-host evil.example",
        "--config-settings foo=bar",
        "--global-option=--bad",
        "--install-option=--bad",
        "git+https://github.com/evil/repo.git",
        "hg+https://example.com/repo",
        "https://evil.example/pkg-1.0-py3-none-any.whl",
        "http://evil.example/pkg.whl",
        "file:///etc/passwd",
        "evilpkg @ https://evil.example/pkg.whl",
        "../secret",
        "./local_pkg",
        "~/home_pkg",
        "a" * 201,
    ]

    mock_client = MagicMock()
    runner = ContainerJobRunner(docker_client=mock_client)
    runner._check_vram_headroom = lambda *_args: None  # type: ignore[method-assign]

    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "train.py").write_text("print('hi')\n", encoding="utf-8")

    for directive in bad_directives:
        req_file = proj / "requirements.txt"
        req_file.write_text(f"{directive}\n", encoding="utf-8")
        with pytest.raises(RequirementsValidationError):
            validate_requirements_file(req_file, project_root=proj)
        with pytest.raises(RequirementsValidationError):
            runner.run(
                JobRunConfig(
                    job_id="req-reject",
                    entry_file="train.py",
                    source_dir=proj,
                    requirements_file="requirements.txt",
                    run_safety_scan=False,
                )
            )

    # > 50 package entries rejected
    (proj / "requirements.txt").write_text(
        "\n".join(f"pkg{i}==1.0.0" for i in range(51)) + "\n",
        encoding="utf-8",
    )
    with pytest.raises(RequirementsValidationError):
        validate_requirements_file(proj / "requirements.txt", project_root=proj)

    # Path traversal and symlink escape rejected before any container runs
    secret_req = tmp_path / "secret.txt"
    secret_req.write_text("einops==0.8.0\n", encoding="utf-8")
    with pytest.raises(RequirementsValidationError):
        runner.run(
            JobRunConfig(
                job_id="req-traversal",
                entry_file="train.py",
                source_dir=proj,
                requirements_file="../secret.txt",
                run_safety_scan=False,
            )
        )

    sym_req = proj / "escape_req.txt"
    sym_req.symlink_to(secret_req)
    with pytest.raises(RequirementsValidationError):
        validate_requirements_file(sym_req, project_root=proj)
    mock_client.containers.create.assert_not_called()


def test_requirements_two_stage_ro_mount_and_cleanup(tmp_path: Path) -> None:
    src = tmp_path / "deps_job"
    out = tmp_path / "deps_out"
    src.mkdir()
    # Combine pre-installed torch with a tiny pure wheel (einops) to exercise Stage 1 -> Stage 2.
    (src / "requirements.txt").write_text("torch>=2.0\neinops==0.8.0\n", encoding="utf-8")
    (src / "train.py").write_text(
        """
import os
import socket
from pathlib import Path
import einops
import torch

print(f"PYTHONPATH={os.environ.get('PYTHONPATH', '')}")
print(f"EINOPS_FILE={einops.__file__}")
assert einops.__file__.startswith("/workspace/deps/"), f"Expected /workspace/deps import, got {einops.__file__}"

# /workspace/deps must be read-only in Stage 2
try:
    Path("/workspace/deps/tamper.txt").write_text("nope")
    raise AssertionError("/workspace/deps should be read-only")
except OSError:
    print("DEPS_RO_OK")

# Single-GPU Stage 2 container remains strictly network-isolated (network_mode="none")
try:
    socket.create_connection(("1.1.1.1", 80), timeout=0.8)
    raise AssertionError("Expected outbound TCP blocked in Stage 2")
except OSError:
    print("STAGE2_NET_NONE_OK")

t = torch.arange(6, dtype=torch.float32).reshape(2, 3)
reshaped = einops.rearrange(t, "b c -> c b")
Path("/workspace/output/shape.txt").write_text(f"{tuple(reshaped.shape)}")
print("TWO_STAGE_DEPS_OK")
""".strip()
        + "\n",
        encoding="utf-8",
    )

    setup_logs: list[str] = []
    train_logs: list[str] = []
    before_tmp = {p.name for p in Path(tempfile.gettempdir()).glob("aether-job-*")}
    runner = ContainerJobRunner(config=RunnerConfig(image=DEFAULT_LOCAL_TRAINER_IMAGE))
    result = runner.run(
        JobRunConfig(
            job_id="deps-two-stage-01",
            entry_file="train.py",
            source_dir=src,
            output_dir=out,
            requirements_file="requirements.txt",
            run_safety_scan=False,
            extra_env={"PYTHONPATH": "/workspace/custom"},
            timeout_seconds=90.0,
        ),
        on_log=train_logs.append,
        on_setup_log=setup_logs.append,
    )
    after_tmp = {p.name for p in Path(tempfile.gettempdir()).glob("aether-job-*")}

    assert result.status == "completed", f"err={result.error_message} setup={setup_logs} logs={result.logs}"
    assert result.timings.t_setup > 0.0
    assert any("einops" in line for line in setup_logs), f"Expected einops install log, got: {setup_logs}"
    assert any("PYTHONPATH=/workspace/deps:/workspace/custom" in line for line in train_logs)
    assert "DEPS_RO_OK" in train_logs
    assert "STAGE2_NET_NONE_OK" in train_logs
    assert "TWO_STAGE_DEPS_OK" in train_logs
    assert (out / "shape.txt").read_text(encoding="utf-8") == "(3, 2)"
    assert _list_aether_containers("deps-two-stage-01") == []
    assert after_tmp == before_tmp


def test_distributed_container_env_and_network_policy(tmp_path: Path) -> None:
    src = tmp_path / "ddp_src"
    src.mkdir()
    (src / "train.py").write_text("print('ok')\n", encoding="utf-8")

    mock_container = MagicMock()
    mock_container.id = "ddp-mock-id"
    mock_container.wait.return_value = {"StatusCode": 0}
    mock_container.logs.return_value = iter(())

    mock_client = MagicMock()
    mock_client.containers.create.return_value = mock_container
    mock_client.api.inspect_container.side_effect = NotFound("gone")

    runner = ContainerJobRunner(docker_client=mock_client)
    runner._check_vram_headroom = lambda *_args: None  # type: ignore[method-assign]

    # 1. Distributed mode with explicit --ddp-interface (Tailscale)
    res_iface = runner.run(
        JobRunConfig(
            job_id="ddp-policy-1",
            entry_file="train.py",
            source_dir=src,
            training_mode="distributed",
            worker_rank=1,
            world_size=2,
            master_addr="100.64.0.10",
            master_port=29512,
            ddp_backend="auto",
            ddp_interface="tailscale0",
        )
    )
    assert res_iface.status == "completed"
    kwargs1 = mock_client.containers.create.call_args.kwargs
    assert kwargs1["network_mode"] == "host"
    assert kwargs1["user"] == "10001:10001"
    assert kwargs1["cap_drop"] == ["ALL"]
    assert kwargs1["security_opt"] == ["no-new-privileges:true"]
    assert kwargs1["read_only"] is True
    assert kwargs1["mem_limit"] == RunnerConfig().mem_limit
    assert kwargs1["nano_cpus"] == RunnerConfig().nano_cpus
    assert kwargs1["pids_limit"] == RunnerConfig().pids_limit
    env1 = kwargs1["environment"]
    assert env1["MASTER_ADDR"] == "100.64.0.10"
    assert env1["MASTER_PORT"] == "29512"
    assert env1["WORLD_SIZE"] == "2"
    assert env1["RANK"] == "1"
    assert env1["LOCAL_RANK"] == "0"
    assert env1["AETHER_DDP_BACKEND"] == "nccl"
    assert env1["NCCL_IB_DISABLE"] == "1"
    assert env1["NCCL_P2P_DISABLE"] == "0"
    assert env1["NCCL_SOCKET_IFNAME"] == "tailscale0"
    assert env1["GLOO_SOCKET_IFNAME"] == "tailscale0"

    # 2. Distributed mode without interface on remote IP -> NCCL_SOCKET_IFNAME=^docker0,lo
    runner.run(
        JobRunConfig(
            job_id="ddp-policy-2",
            entry_file="train.py",
            source_dir=src,
            training_mode="distributed",
            worker_rank=0,
            world_size=2,
            master_addr="100.64.0.10",
            master_port=29513,
            ddp_backend="nccl",
            ddp_interface=None,
        )
    )
    env2 = mock_client.containers.create.call_args.kwargs["environment"]
    assert env2["NCCL_SOCKET_IFNAME"] == "^docker0,lo"
    assert "GLOO_SOCKET_IFNAME" not in env2

    # 3. Distributed mode without interface on localhost -> GLOO_SOCKET_IFNAME=lo
    runner.run(
        JobRunConfig(
            job_id="ddp-policy-3",
            entry_file="train.py",
            source_dir=src,
            training_mode="distributed",
            worker_rank=0,
            world_size=2,
            master_addr="127.0.0.1",
            master_port=29514,
            ddp_backend="gloo",
            ddp_interface=None,
        )
    )
    env3 = mock_client.containers.create.call_args.kwargs["environment"]
    assert env3["AETHER_DDP_BACKEND"] == "gloo"
    assert env3["GLOO_SOCKET_IFNAME"] == "lo"
    assert "NCCL_SOCKET_IFNAME" not in env3

    # 4. Single-GPU mode strictly enforces network_mode="none"
    runner.run(
        JobRunConfig(
            job_id="single-policy",
            entry_file="train.py",
            source_dir=src,
            training_mode="single",
        )
    )
    kwargs_single = mock_client.containers.create.call_args.kwargs
    assert kwargs_single["network_mode"] == "none"

    # 5. Bundled examples pass static AST pre-flight safety scanner cleanly
    repo_root = Path(__file__).resolve().parents[2]
    assert scan_directory(repo_root / "examples" / "tiny_mlp_cuda").passed is True
    assert scan_directory(repo_root / "examples" / "ddp_mlp").passed is True

    # 6. Agent CLI preserves --api-url and resolves --advertise-host / --ddp-interface
    from agent import parse_args

    parsed = parse_args(
        [
            "--api-url",
            "http://10.0.0.2:8000/",
            "--token",
            "jwt-tok",
            "--advertise-host",
            "100.64.0.10",
            "--ddp-interface",
            "tailscale0",
        ]
    )
    assert parsed.api_url == "http://10.0.0.2:8000"
    assert parsed.advertised_host == "100.64.0.10"
    assert parsed.ddp_interface == "tailscale0"


def test_resolve_interface_for_host_and_ddp_pinning(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        ddp_network.subprocess,
        "run",
        lambda *_args, **_kwargs: MagicMock(
            returncode=0,
            stdout=(
                '[{"ifname":"lo","addr_info":[{"local":"127.0.0.1"}]},'
                '{"ifname":"docker0","addr_info":[{"local":"172.17.0.1"}]},'
                '{"ifname":"br-abc123","addr_info":[{"local":"172.18.0.1"}]},'
                '{"ifname":"wlp3s0","addr_info":[{"local":"192.168.1.42"}]},'
                '{"ifname":"tailscale0","addr_info":[{"local":"100.64.0.10"}]}]'
            ),
        ),
    )
    assert resolve_interface_for_host("100.64.0.10") == "tailscale0"
    assert resolve_interface_for_host("192.168.1.42") == "wlp3s0"
    assert resolve_interface_for_host("127.0.0.1") is None
    assert resolve_interface_for_host("172.17.0.1") is None
    assert resolve_interface_for_host("172.18.0.1") is None

    # Auto-resolved interface pins both GLOO and NCCL alongside NCCL_IB_DISABLE=1.
    env = build_distributed_env(
        world_size=2,
        worker_rank=0,
        master_addr="100.64.0.10",
        master_port=29500,
        ddp_backend="auto",
        ddp_interface=None,
        advertise_host="100.64.0.10",
    )
    assert env["NCCL_SOCKET_IFNAME"] == "tailscale0"
    assert env["GLOO_SOCKET_IFNAME"] == "tailscale0"
    assert env["NCCL_IB_DISABLE"] == "1"

    nat_msg = format_distributed_failure(
        1,
        ["[DDP_NETWORK_ERROR] TCPStore connect timed out"],
        False,
        master_addr="203.0.113.10",
        master_port=29500,
    )
    assert "203.0.113.10:29500" in nat_msg
    assert "NAT or firewall" in nat_msg
    assert "single-GPU jobs work over HTTPS" in nat_msg
    assert format_distributed_failure(1, ["plain error"], False) == (
        "Container exited with status code 1."
    )
    assert format_distributed_failure(1, ["boom"], True) == (
        "CUDA out of memory inside trainer container."
    )

    from agent import parse_args

    parsed_auto = parse_args(["--api-url", "http://100.64.0.1:8000", "--advertise-host", "100.64.0.10"])
    assert parsed_auto.ddp_interface == "tailscale0"

    parsed_override = parse_args(
        ["--api-url", "http://100.64.0.1:8000", "--advertise-host", "100.64.0.10", "--ddp-interface", "eth0"]
    )
    assert parsed_override.ddp_interface == "eth0"

    # Real _list_host_interface_ips skips lo and docker/bridge/veth entries.
    monkeypatch.undo()
    real_ifaces = ddp_network._list_host_interface_ips()
    assert all(not ddp_network._is_virtual_or_loopback_interface(name) for name, _ in real_ifaces)


def test_persistent_pip_wheel_cache_spec_and_offline_reuse(tmp_path: Path) -> None:
    cache_dir = tmp_path / "pip-wheels"
    ensured = ensure_pip_wheel_cache_dir(cache_dir, user="10001:10001")
    assert ensured == cache_dir.resolve()
    assert ensured.is_dir()

    symlink_cache = tmp_path / "pip-wheels-link"
    symlink_cache.symlink_to(cache_dir)
    with pytest.raises(RunnerError, match="symlink"):
        ensure_pip_wheel_cache_dir(symlink_cache, user="10001:10001")

    input_dir = tmp_path / "in"
    deps_dir = tmp_path / "deps"
    out_dir = tmp_path / "out"
    input_dir.mkdir()
    deps_dir.mkdir()
    out_dir.mkdir()

    stage1 = build_deps_container_spec(
        DepsContainerSpec(
            container_name="deps-spec-check",
            req_rel="requirements.txt",
            input_dir=input_dir,
            deps_dir=deps_dir,
            pip_cache_dir=ensured,
            limits=ContainerLimits(mem_limit="2g", nano_cpus=2_000_000_000, pids_limit=128),
            labels={"aether.managed": "true"},
        )
    )
    assert stage1["environment"]["PIP_CACHE_DIR"] == "/pip-cache"
    assert "PIP_NO_CACHE_DIR" not in stage1["environment"]
    assert stage1["volumes"][str(ensured)] == {"bind": "/pip-cache", "mode": "rw"}

    stage2 = build_train_container_spec(
        TrainContainerSpec(
            container_name="train-spec-check",
            entry_rel="train.py",
            input_dir=input_dir,
            output_dir=out_dir,
            deps_dir=deps_dir,
            limits=ContainerLimits(),
            labels={"aether.managed": "true"},
        )
    )
    assert stage2["network_mode"] == "none"
    assert stage2["volumes"][str(deps_dir)] == {"bind": "/workspace/deps", "mode": "ro"}
    assert str(ensured) not in stage2["volumes"]

    # Real 2-run cache warm -> offline cache hit verification
    src = tmp_path / "job_src"
    src.mkdir()
    (src / "requirements.txt").write_text("einops==0.8.0\n", encoding="utf-8")
    (src / "train.py").write_text("import einops\nprint(f'EINOPS_OK={einops.__version__}')\n", encoding="utf-8")

    runner = ContainerJobRunner(
        config=RunnerConfig(image=DEFAULT_LOCAL_TRAINER_IMAGE, pip_cache_dir=cache_dir)
    )
    first_setup: list[str] = []
    res1 = runner.run(
        JobRunConfig(
            job_id="wheel-cache-warm",
            entry_file="train.py",
            source_dir=src,
            requirements_file="requirements.txt",
            run_safety_scan=False,
            timeout_seconds=90.0,
        ),
        on_setup_log=first_setup.append,
    )
    assert res1.status == "completed", f"err={res1.error_message} setup={first_setup} logs={res1.logs}"
    assert any("Downloading" in line for line in first_setup), f"Expected initial download, got: {first_setup}"
    assert list((cache_dir / "wheels").glob("einops-*.whl"))

    second_setup: list[str] = []
    res2 = runner.run(
        JobRunConfig(
            job_id="wheel-cache-hit",
            entry_file="train.py",
            source_dir=src,
            requirements_file="requirements.txt",
            run_safety_scan=False,
            timeout_seconds=90.0,
        ),
        on_setup_log=second_setup.append,
    )
    assert res2.status == "completed", f"err={res2.error_message} setup={second_setup} logs={res2.logs}"
    assert any("Cache hit: installing" in line and "offline" in line for line in second_setup), (
        f"Expected offline cache hit log, got: {second_setup}"
    )
    assert _list_aether_containers("wheel-cache-warm") == []
    assert _list_aether_containers("wheel-cache-hit") == []
    # Clean UID-10001 files created inside tmp_path cache dir so pytest tmp cleanup succeeds.
    ContainerJobRunner.remove_tree_safe(cache_dir, RunnerConfig(image=DEFAULT_LOCAL_TRAINER_IMAGE))


def test_prestart_cancel_during_create_does_not_deadlock(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    (src / "train.py").write_text("print('hi')\n", encoding="utf-8")

    mock_container = MagicMock()
    mock_container.id = "deadlock-check-1"
    mock_client = MagicMock()
    mock_client.api.inspect_container.side_effect = NotFound("removed")

    runner = ContainerJobRunner(docker_client=mock_client)
    runner._check_vram_headroom = lambda *_args: None  # type: ignore[method-assign]

    def _create_and_cancel(**_kwargs: object) -> MagicMock:
        runner.cancel()
        return mock_container

    mock_client.containers.create.side_effect = _create_and_cancel

    result_box: list[object] = []

    def _target() -> None:
        result_box.append(runner.run(JobRunConfig(job_id="prestart-deadlock", entry_file="train.py", source_dir=src)))

    worker = threading.Thread(target=_target, daemon=True)
    worker.start()
    worker.join(timeout=5.0)
    assert not worker.is_alive(), "Deadlock detected when cancel() fires during containers.create()"
    res = result_box[0]
    assert getattr(res, "status") == "cancelled"
    assert mock_container.remove.called


def test_source_dir_permissions_preserved_and_symlinks_rejected(tmp_path: Path) -> None:
    import os
    import stat
    from archive_utils import ensure_world_readable_tree

    secret = tmp_path / "secret.py"
    secret.write_text("import subprocess\n", encoding="utf-8")

    src = tmp_path / "proj"
    src.mkdir()
    train = src / "train.py"
    train.write_text("print('ok')\n", encoding="utf-8")
    os.chmod(src, 0o700)
    os.chmod(train, 0o600)

    captured_input_dirs: list[Path] = []
    mock_container = MagicMock()
    mock_container.id = "copy-check-1"
    mock_container.wait.return_value = {"StatusCode": 0}
    mock_container.logs.return_value = iter(())
    mock_client = MagicMock()
    mock_client.api.inspect_container.side_effect = NotFound("gone")

    def _capture_create(**kwargs: object) -> MagicMock:
        volumes = kwargs["volumes"]
        assert isinstance(volumes, dict)
        for host_path, spec in volumes.items():
            if spec["bind"] == "/workspace/input":
                captured_input_dirs.append(Path(host_path))
        return mock_container

    mock_client.containers.create.side_effect = _capture_create
    runner = ContainerJobRunner(docker_client=mock_client)
    runner._check_vram_headroom = lambda *_args: None  # type: ignore[method-assign]
    res = runner.run(JobRunConfig(job_id="src-copy-01", entry_file="train.py", source_dir=src))
    assert res.status == "completed"
    assert captured_input_dirs and captured_input_dirs[0] != src.resolve()
    assert stat.S_IMODE(src.stat().st_mode) == 0o700
    assert stat.S_IMODE(train.stat().st_mode) == 0o600

    # Adding a symlink inside source_dir must be skipped by scan_directory and rejected by runner/chmod.
    link = src / "leak.py"
    link.symlink_to(secret)
    assert scan_directory(src).passed is True
    with pytest.raises(UnsafeArchiveError):
        ensure_world_readable_tree(src)
    with pytest.raises(UnsafeArchiveError):
        runner.run(JobRunConfig(job_id="src-sym-01", entry_file="train.py", source_dir=src))


def test_dangling_symlink_dir_max_files_and_non_utf8_requirements(tmp_path: Path) -> None:
    from pathlib import PurePosixPath
    from archive_utils import ensure_safe_destination

    dest = tmp_path / "dest"
    dest.mkdir()
    dangling = dest / "sub"
    dangling.symlink_to(tmp_path / "nonexistent-target")
    with pytest.raises(UnsafeArchiveError):
        ensure_safe_destination(dest, PurePosixPath("sub/train.py"))

    dir_zip = tmp_path / "dirs.zip"
    with zipfile.ZipFile(dir_zip, "w") as zf:
        zf.writestr("d1/", "")
        zf.writestr("d2/", "")
        zf.writestr("d3/", "")
    with pytest.raises(UnsafeArchiveError):
        safe_extract_archive(dir_zip, tmp_path / "out_dirs", max_files=2)

    bad_utf8 = tmp_path / "requirements.txt"
    bad_utf8.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(RequirementsValidationError, match="UTF-8"):
        validate_requirements_file(bad_utf8, project_root=tmp_path)


def test_remove_tree_safe_skips_container_pull_when_image_absent_locally(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import archive_utils
    from docker.errors import ImageNotFound

    locked_dir = tmp_path / "locked_stage"
    locked_dir.mkdir()
    mock_client = MagicMock()
    mock_client.images.get.side_effect = ImageNotFound("missing locally")

    def fake_rmtree(path: Path, ignore_errors: bool = False) -> None:
        del path
        if not ignore_errors:
            raise PermissionError("uid 10001")

    monkeypatch.setattr(archive_utils.shutil, "rmtree", fake_rmtree)
    archive_utils.remove_tree_safe(
        locked_dir,
        image="ghcr.io/gagan-dv/aether-trainer:latest",
        docker_client=mock_client,
    )
    mock_client.images.get.assert_called_once_with("ghcr.io/gagan-dv/aether-trainer:latest")
    mock_client.containers.run.assert_not_called()
