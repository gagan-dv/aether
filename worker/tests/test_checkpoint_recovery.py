"""Unit tests for worker checkpoint discovery and AETHER_RESUME_FROM container wiring."""

from __future__ import annotations

from pathlib import Path

from docker_launcher import build_train_container_spec
from runner import collect_checkpoint_artifacts, is_checkpoint_artifact_path


def test_build_train_container_spec_sets_checkpoint_env_and_resume_mount(tmp_path: Path) -> None:
    input_dir = tmp_path / "input"
    output_dir = tmp_path / "output"
    resume_dir = tmp_path / "resume"
    input_dir.mkdir()
    output_dir.mkdir()
    resume_dir.mkdir()
    resume_file = resume_dir / "checkpoint_latest.pt"
    resume_file.write_bytes(b"ckpt")

    spec = build_train_container_spec(
        image="aether-trainer:latest",
        container_name="aether-test",
        entry_rel="train.py",
        command_args=(),
        input_dir=input_dir,
        output_dir=output_dir,
        deps_dir=None,
        resume_file=resume_file,
        gpu_index=0,
        training_mode="single",
        ddp_env={},
        extra_env={},
        user="10001:10001",
        tmpfs_size="256m",
        mem_limit="4g",
        nano_cpus=1_000_000_000,
        pids_limit=64,
        shm_size="512m",
        labels={"aether.managed": "true"},
    )
    assert spec["environment"]["AETHER_CHECKPOINT_DIR"] == "/workspace/output/checkpoints"
    assert spec["environment"]["AETHER_RESUME_FROM"] == "/workspace/resume/checkpoint_latest.pt"
    assert spec["volumes"][str(resume_dir)] == {"bind": "/workspace/resume", "mode": "ro"}
    assert spec["command"] == ["python", "train.py"]


def test_collect_checkpoint_artifacts_finds_latest_pt(tmp_path: Path) -> None:
    ckpt_dir = tmp_path / "checkpoints"
    ckpt_dir.mkdir()
    latest = ckpt_dir / "checkpoint_latest.pt"
    latest.write_bytes(b"epoch-2-state")
    (tmp_path / "metrics.json").write_text("{}", encoding="utf-8")

    found = collect_checkpoint_artifacts(tmp_path)
    assert [a.relative_path for a in found] == ["checkpoints/checkpoint_latest.pt"]
    assert found[0].size_bytes == len(b"epoch-2-state")
    assert is_checkpoint_artifact_path("checkpoints/checkpoint_latest.pt") is True
    assert is_checkpoint_artifact_path("metrics.json") is False
