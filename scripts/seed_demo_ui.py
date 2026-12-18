#!/usr/bin/env python3
"""Dev-only database seeder for previewing Aether's Electron UI under max load.

Seeds:
  - Primary demo account: demo@aether.dev / demo1234 (with local RTX 3050 worker)
  - 10 peer accounts (@demo.aether.dev) with 6 friends, 2 incoming & 2 outgoing requests
  - 19 jobs spanning every tab (All, Needs Approval, Submitted, Hosted) and status

Usage:
    cd /home/gagan/Documents/Projects/Aether
    backend/.venv/bin/python scripts/seed_demo_ui.py
    backend/.venv/bin/python scripts/seed_demo_ui.py --reset
"""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import hashlib
import os
from pathlib import Path
import sys
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from sqlalchemy import delete, or_, select  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.core.security import hash_password  # noqa: E402
from app.models import (  # noqa: E402,F401
    Artifact,
    Friendship,
    GpuDevice,
    Job,
    JobApproval,
    JobEvent,
    JobWorker,
    RevokedToken,
    User,
    Worker,
)

DEMO_LOGIN_EMAIL = "demo@aether.dev"
DEMO_LOGIN_PASSWORD = "demo1234"
DEMO_EMAIL_SUFFIX = "@demo.aether.dev"
_ALLOWED_LOCAL_DB_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "postgres"})


@dataclass(frozen=True, slots=True)
class PeerSpec:
    key: str
    name: str
    email: str
    aether_id: str
    relation: str  # "friend" | "incoming" | "outgoing"
    worker_name: str
    hostname: str
    gpu_name: str
    total_vram_mb: int
    available_vram_mb: int
    utilization_percent: int
    temperature_c: int | None
    gpu_status: str  # "available" | "busy" | "offline"
    worker_status: str  # "online" | "offline"
    sharing_enabled: bool
    advertised_host: str
    ddp_interface: str
    cuda_version: str
    driver_version: str
    pytorch_version: str
    cuda_runtime_version: str
    compute_capability: str
    listen_port: int
    last_seen_offset_minutes: int = 0


PEER_SPECS: tuple[PeerSpec, ...] = (
    # 6 accepted friends (4 Ready, 1 Busy, 1 Offline at worker level)
    PeerSpec(
        "arjun", "Arjun Mehta", "arjun@demo.aether.dev", "AETH-ARJN-4090", "friend",
        "arjun-rtx4090", "atlas-ws", "NVIDIA GeForce RTX 4090",
        24576, 19200, 22, 46, "available", "online", True,
        "192.168.1.42", "eth0", "12.6", "560.35.03", "2.6.0+cu126", "12.6", "8.9", 8765,
    ),
    PeerSpec(
        "priya", "Priya Nair", "priya@demo.aether.dev", "AETH-PRYA-4080", "friend",
        "priya-rtx4080", "nova-rig", "NVIDIA GeForce RTX 4080",
        16384, 14800, 12, 39, "available", "online", True,
        "100.64.0.18", "tailscale0", "12.4", "550.90.07", "2.5.1+cu124", "12.4", "8.9", 8766,
    ),
    PeerSpec(
        "dev", "Dev Kapoor", "dev@demo.aether.dev", "AETH-DEVK-3090", "friend",
        "dev-rtx3090", "orion-box", "NVIDIA GeForce RTX 3090",
        24576, 21400, 18, 44, "available", "online", True,
        "100.64.0.22", "tailscale0", "12.4", "550.54.15", "2.5.0+cu124", "12.4", "8.6", 8767,
    ),
    PeerSpec(
        "maya", "Maya Iyer", "maya@demo.aether.dev", "AETH-MAYA-3080", "friend",
        "maya-3080ti", "vega-dev", "NVIDIA GeForce RTX 3080 Ti",
        12288, 10900, 11, 38, "available", "online", True,
        "192.168.1.58", "wlp3s0", "12.2", "535.183.01", "2.4.1+cu121", "12.1", "8.6", 8768,
    ),
    PeerSpec(
        "rohan", "Rohan Verma", "rohan@demo.aether.dev", "AETH-ROHN-3060", "friend",
        "rohan-rtx3060", "pulse-linux", "NVIDIA GeForce RTX 3060",
        12288, 3200, 87, 74, "busy", "online", True,
        "100.64.0.35", "tailscale0", "12.4", "550.90.07", "2.5.1+cu124", "12.4", "8.6", 8769,
    ),
    PeerSpec(
        "sneha", "Sneha Kulkarni", "sneha@demo.aether.dev", "AETH-SNHA-4070", "friend",
        "sneha-4070lap", "zephyr-g16", "NVIDIA GeForce RTX 4070 Laptop GPU",
        8192, 0, 0, None, "offline", "offline", True,
        "203.0.113.14", "wlan0", "12.4", "550.78", "2.5.0+cu124", "12.4", "8.9", 8770,
        last_seen_offset_minutes=125,
    ),
    # 2 incoming pending friend requests
    PeerSpec(
        "kabir", "Kabir Rao", "kabir@demo.aether.dev", "AETH-KABR-A100", "incoming",
        "kabir-a100", "dgx-lab-01", "NVIDIA A100-SXM4-80GB",
        81920, 78000, 8, 36, "available", "online", True,
        "100.64.0.44", "tailscale0", "12.6", "560.35.03", "2.6.0+cu126", "12.6", "8.0", 8771,
    ),
    PeerSpec(
        "ananya", "Ananya Sen", "ananya@demo.aether.dev", "AETH-ANYA-L400", "incoming",
        "ananya-l4", "cloud-l4-eu", "NVIDIA L4",
        24576, 22400, 6, 35, "available", "online", True,
        "198.51.100.27", "eth0", "12.4", "550.90.07", "2.5.1+cu124", "12.4", "8.9", 8772,
    ),
    # 2 outgoing pending friend requests
    PeerSpec(
        "vikram", "Vikram Das", "vikram@demo.aether.dev", "AETH-VKRM-3050", "outgoing",
        "vikram-3050", "thinkpad-p1", "NVIDIA GeForce RTX 3050",
        4096, 3600, 5, 40, "available", "online", True,
        "192.168.1.91", "wlp0s20f3", "12.1", "530.41.03", "2.3.1+cu121", "12.1", "8.6", 8773,
    ),
    PeerSpec(
        "zara", "Zara Ali", "zara@demo.aether.dev", "AETH-ZARA-T400", "outgoing",
        "zara-t4", "colab-mirror", "Tesla T4",
        16384, 15100, 3, 34, "available", "online", True,
        "203.0.113.88", "eth0", "12.2", "535.104.05", "2.4.0+cu121", "12.1", "7.5", 8774,
    ),
)


def _sha256_tag(label: str) -> str:
    return hashlib.sha256(f"aether-demo:{label}".encode("utf-8")).hexdigest()


def _assert_safe_environment(database_url: str, settings_env: str) -> None:
    for env_var in ("APP_ENV", "ENVIRONMENT"):
        if os.environ.get(env_var, "").strip().lower() == "production":
            raise SystemExit(f"Refusing to seed: {env_var}=production.")
    if settings_env.strip().lower() == "production":
        raise SystemExit("Refusing to seed: settings.environment=production.")

    normalized_url = database_url.replace("postgresql+asyncpg://", "postgresql://", 1)
    host = (urlsplit(normalized_url).hostname or "").strip().lower()
    if host not in _ALLOWED_LOCAL_DB_HOSTS:
        raise SystemExit(
            f"Refusing to seed non-local database host '{host or '<empty>'}'. "
            f"Allowed hosts: {sorted(_ALLOWED_LOCAL_DB_HOSTS)}."
        )


async def _delete_demo_data(db: AsyncSession) -> int:
    stmt = delete(User).where(
        or_(
            User.email == DEMO_LOGIN_EMAIL,
            User.email.like(f"%{DEMO_EMAIL_SUFFIX}"),
        )
    )
    result = await db.execute(stmt)
    await db.commit()
    return int(result.rowcount or 0)


def _add_job_bundle(
    db: AsyncSession,
    *,
    now: datetime,
    job_name: str,
    sender: User,
    target_users_and_workers: list[tuple[User, Worker]],
    entry_file: str,
    status: str,
    created_minutes_ago: int,
    completed_minutes_ago: int | None = None,
    training_mode: str = "single",
    ddp_backend: str = "auto",
    requirements_file: str | None = None,
    configuration: dict[str, Any] | None = None,
    phase_timings: dict[str, float] | None = None,
    cuda_oom_detected: bool = False,
    error_message: str | None = None,
    master_port: int | None = None,
    approval_decisions: list[str] | None = None,
    worker_statuses: list[str] | None = None,
    events: list[tuple[str, str, int | None]] | None = None,
    output_artifacts: list[tuple[str, int]] | None = None,
    include_input_archive: bool = True,
) -> Job:
    created_at = now - timedelta(minutes=created_minutes_ago)
    completed_at = (
        now - timedelta(minutes=completed_minutes_ago)
        if completed_minutes_ago is not None
        else None
    )
    meta: dict[str, Any] = {"upload_verified": True, "demo_seed": True}
    if phase_timings is not None:
        meta["phase_timings"] = phase_timings
    if cuda_oom_detected:
        meta["cuda_oom_detected"] = True
    if error_message is not None:
        meta["error_message"] = error_message
    if training_mode == "distributed":
        meta["ddp"] = {
            "ddp_backend": ddp_backend,
            "master_addr": target_users_and_workers[0][1].advertised_host or "100.64.0.1",
            "master_port": master_port or 29500,
        }

    cfg = dict(configuration or {})
    if training_mode == "distributed":
        cfg.setdefault("ddp_backend", ddp_backend)

    job = Job(
        sender_user_id=sender.user_id,
        job_name=job_name,
        entry_file=entry_file,
        requirements_file=requirements_file,
        configuration=cfg,
        runtime_metadata=meta,
        training_mode=training_mode,
        world_size=len(target_users_and_workers),
        status=status,
        created_at=created_at,
        completed_at=completed_at,
    )
    db.add(job)
    return job


async def _finalize_job_children(
    db: AsyncSession,
    *,
    job: Job,
    now: datetime,
    target_users_and_workers: list[tuple[User, Worker]],
    approval_decisions: list[str],
    worker_statuses: list[str],
    events: list[tuple[str, str, int | None]],
    output_artifacts: list[tuple[str, int]],
    include_input_archive: bool,
) -> tuple[int, int]:
    await db.flush()
    created_at = job.created_at
    for rank, ((owner, worker), decision, w_status) in enumerate(
        zip(target_users_and_workers, approval_decisions, worker_statuses, strict=True)
    ):
        db.add(
            JobApproval(
                job_id=job.job_id,
                worker_id=worker.worker_id,
                approver_user_id=owner.user_id,
                decision=decision,
                decided_at=(
                    created_at + timedelta(minutes=1)
                    if decision != "pending"
                    else None
                ),
            )
        )
        started_at = (
            created_at + timedelta(minutes=2)
            if w_status in {"running", "completed", "failed", "stopped"}
            else None
        )
        finished_at = (
            job.completed_at or (now - timedelta(minutes=1))
            if w_status in {"completed", "failed", "rejected", "stopped"}
            else None
        )
        db.add(
            JobWorker(
                job_id=job.job_id,
                worker_id=worker.worker_id,
                worker_rank=rank,
                status=w_status,
                started_at=started_at,
                finished_at=finished_at,
            )
        )

    event_count = 0
    for idx, (ev_type, message, rank_idx) in enumerate(events):
        worker_id = (
            target_users_and_workers[rank_idx][1].worker_id
            if rank_idx is not None
            else None
        )
        db.add(
            JobEvent(
                job_id=job.job_id,
                worker_id=worker_id,
                event_type=ev_type,
                message=message,
                created_at=created_at + timedelta(seconds=15 * (idx + 1)),
            )
        )
        event_count += 1

    artifact_count = 0
    if include_input_archive:
        db.add(
            Artifact(
                job_id=job.job_id,
                worker_id=None,
                artifact_name=f"{job.job_name}.zip",
                artifact_type="input_archive",
                storage_key=f"jobs/{job.job_id}/input/{job.job_name}.zip",
                file_hash=_sha256_tag(f"{job.job_name}:input"),
                size_bytes=48_200,
                uploaded_at=created_at + timedelta(seconds=10),
            )
        )
        artifact_count += 1

    for name, size_bytes in output_artifacts:
        db.add(
            Artifact(
                job_id=job.job_id,
                worker_id=target_users_and_workers[0][1].worker_id,
                artifact_name=name,
                artifact_type="output_artifact",
                storage_key=f"jobs/{job.job_id}/output/{name}",
                file_hash=_sha256_tag(f"{job.job_name}:{name}"),
                size_bytes=size_bytes,
                uploaded_at=job.completed_at or now,
            )
        )
        artifact_count += 1

    return event_count, artifact_count


async def _seed_all(db: AsyncSession) -> dict[str, int]:
    removed = await _delete_demo_data(db)
    now = datetime.now(UTC)

    # 1. Primary demo operator + local RTX 3050 worker on Ryzen-shine
    demo_user = User(
        name="Gagan Demo",
        email=DEMO_LOGIN_EMAIL,
        password_hash=hash_password(DEMO_LOGIN_PASSWORD),
        aether_id="AETH-DEMO-0001",
    )
    db.add(demo_user)
    await db.flush()

    demo_worker = Worker(
        owner_user_id=demo_user.user_id,
        worker_name="Ryzen-shine-gpu",
        hostname="Ryzen-shine",
        status="online",
        sharing_enabled=True,
        last_seen=now,
        cuda_version="12.4",
        driver_version="550.90.07",
        pytorch_version="2.5.1+cu124",
        cuda_runtime_version="12.4",
        listen_port=8765,
        advertised_host="100.64.0.1",
        ddp_interface="tailscale0",
    )
    db.add(demo_worker)
    await db.flush()
    db.add(
        GpuDevice(
            worker_id=demo_worker.worker_id,
            gpu_name="NVIDIA GeForce RTX 3050 Laptop GPU",
            total_vram_mb=4096,
            available_vram_mb=1536,
            utilization_percent=62,
            temperature_c=64,
            compute_capability="8.6",
            status="busy",
        )
    )

    # 2. Peer accounts, workers, GPUs, and friendships
    users: dict[str, User] = {"demo": demo_user}
    workers: dict[str, Worker] = {"demo": demo_worker}
    peer_password_hash = hash_password("peer-demo-password-2026")
    friend_counts = {"accepted": 0, "incoming": 0, "outgoing": 0}

    for spec in PEER_SPECS:
        peer_user = User(
            name=spec.name,
            email=spec.email,
            password_hash=peer_password_hash,
            aether_id=spec.aether_id,
        )
        db.add(peer_user)
        await db.flush()
        users[spec.key] = peer_user

        peer_worker = Worker(
            owner_user_id=peer_user.user_id,
            worker_name=spec.worker_name,
            hostname=spec.hostname,
            status=spec.worker_status,
            sharing_enabled=spec.sharing_enabled,
            last_seen=now - timedelta(minutes=spec.last_seen_offset_minutes),
            cuda_version=spec.cuda_version,
            driver_version=spec.driver_version,
            pytorch_version=spec.pytorch_version,
            cuda_runtime_version=spec.cuda_runtime_version,
            listen_port=spec.listen_port,
            advertised_host=spec.advertised_host,
            ddp_interface=spec.ddp_interface,
        )
        db.add(peer_worker)
        await db.flush()
        workers[spec.key] = peer_worker

        db.add(
            GpuDevice(
                worker_id=peer_worker.worker_id,
                gpu_name=spec.gpu_name,
                total_vram_mb=spec.total_vram_mb,
                available_vram_mb=spec.available_vram_mb,
                utilization_percent=spec.utilization_percent,
                temperature_c=spec.temperature_c,
                compute_capability=spec.compute_capability,
                status=spec.gpu_status,
            )
        )

        if spec.relation == "friend":
            db.add(Friendship(requester_id=demo_user.user_id, receiver_id=peer_user.user_id, status="accepted"))
            friend_counts["accepted"] += 1
        elif spec.relation == "incoming":
            db.add(Friendship(requester_id=peer_user.user_id, receiver_id=demo_user.user_id, status="pending"))
            friend_counts["incoming"] += 1
        else:
            db.add(Friendship(requester_id=demo_user.user_id, receiver_id=peer_user.user_id, status="pending"))
            friend_counts["outgoing"] += 1

    # 3. 19 Jobs spanning Needs Approval, Submitted, Hosted, All, and every valid status
    job_specs: list[dict[str, Any]] = [
        # --- 3 pending_approval awaiting demo ---
        {
            "job_name": "vit-cifar10-finetune",
            "sender": "arjun",
            "targets": ["demo"],
            "entry_file": "train_vit.py",
            "requirements_file": "requirements.txt",
            "status": "pending_approval",
            "created_minutes_ago": 6,
            "configuration": {"epochs": 10, "batch_size": 32, "lr": 3e-4, "min_vram_mb": 2048},
            "approval_decisions": ["pending"],
            "worker_statuses": ["pending"],
            "events": [
                ("job_created", "Submitted single-GPU ViT fine-tuning bundle (train_vit.py).", None),
                ("upload_verified", "Input archive SHA-256 verified in RustFS.", None),
            ],
        },
        {
            "job_name": "lora-tinyllama-adapter",
            "sender": "priya",
            "targets": ["demo"],
            "entry_file": "finetune_lora.py",
            "requirements_file": "requirements.txt",
            "status": "pending_approval",
            "created_minutes_ago": 14,
            "configuration": {"epochs": 3, "lora_r": 16, "dataset_reference": "alpaca-mini-2k"},
            "approval_decisions": ["pending"],
            "worker_statuses": ["pending"],
            "events": [
                ("job_created", "Queued LoRA adapter training targeting Ryzen-shine-gpu.", None),
                ("upload_verified", "Input archive SHA-256 verified in RustFS.", None),
            ],
        },
        {
            "job_name": "ddp-convnext-imagenet",
            "sender": "dev",
            "targets": ["demo", "priya"],
            "training_mode": "distributed",
            "ddp_backend": "gloo",
            "master_port": 29512,
            "entry_file": "train_ddp.py",
            "requirements_file": "requirements.txt",
            "status": "pending_approval",
            "created_minutes_ago": 21,
            "configuration": {"epochs": 8, "min_vram_mb": 2048},
            "approval_decisions": ["pending", "approved"],
            "worker_statuses": ["pending", "assigned"],
            "events": [
                ("job_created", "Queued 2-node Distributed (DDP) ConvNeXt job.", None),
                ("upload_verified", "Input archive SHA-256 verified in RustFS.", None),
                ("peer_approved", "Priya Nair approved Rank 1 (priya-rtx4080).", 1),
            ],
        },
        # --- 2 running ---
        {
            "job_name": "resnet50-food101-amp",
            "sender": "demo",
            "targets": ["arjun"],
            "entry_file": "train_resnet50.py",
            "requirements_file": "requirements.txt",
            "status": "running",
            "created_minutes_ago": 18,
            "configuration": {"epochs": 20, "amp": True, "batch_size": 128},
            "phase_timings": {"t_download": 1.8, "t_setup": 4.2, "t_train": 142.5, "t_upload": 0.0},
            "approval_decisions": ["approved"],
            "worker_statuses": ["running"],
            "events": [
                ("job_approved", "Arjun Mehta approved job on arjun-rtx4090.", 0),
                ("job_claimed", "Worker arjun-rtx4090 claimed job.", 0),
                ("log", "Loaded ResNet-50 AMP pipeline on NVIDIA GeForce RTX 4090", 0),
                ("log", "epoch=1/20 train_loss=2.8412 val_acc=31.4%", 0),
                ("log", "epoch=4/20 train_loss=1.6094 val_acc=58.2%", 0),
                ("log", "epoch=8/20 train_loss=0.9841 val_acc=72.9%", 0),
                ("log", "epoch=12/20 train_loss=0.6120 val_acc=80.6%", 0),
            ],
        },
        {
            "job_name": "ddp-transformer-lm-3node",
            "sender": "dev",
            "targets": ["rohan", "demo", "maya"],
            "training_mode": "distributed",
            "ddp_backend": "gloo",
            "master_port": 29504,
            "entry_file": "train_lm_ddp.py",
            "requirements_file": "requirements.txt",
            "status": "running",
            "created_minutes_ago": 11,
            "configuration": {"epochs": 12, "seq_len": 512, "dataset_reference": "tinystories-v2"},
            "phase_timings": {"t_download": 2.4, "t_setup": 6.1, "t_train": 96.4, "t_upload": 0.0},
            "approval_decisions": ["approved", "approved", "approved"],
            "worker_statuses": ["running", "running", "running"],
            "events": [
                ("job_approved", "DDP quorum (3/3) reached; master 100.64.0.35:29504.", None),
                ("job_claimed", "Rank 0 claimed on rohan-rtx3060.", 0),
                ("job_claimed", "Rank 1 claimed on Ryzen-shine-gpu.", 1),
                ("job_claimed", "Rank 2 claimed on maya-3080ti.", 2),
                ("log", "[Rank 0/3] init_process_group backend=gloo device=cuda:0", 0),
                ("log", "[Rank 1/3] init_process_group backend=gloo device=cuda:0", 1),
                ("log", "[Rank 2/3] init_process_group backend=gloo device=cuda:0", 2),
                ("log", "[Rank 0/3] epoch=3 loss=2.4128 tok/s=18420", 0),
                ("log", "[Rank 1/3] epoch=3 loss=2.4091 tok/s=16290", 1),
                ("log", "[Rank 2/3] epoch=3 loss=2.4150 tok/s=21010", 2),
                ("log", "[Rank 0/3] all_reduce sync_verified=True max_diff=1.19e-07", 0),
            ],
        },
        # --- 1 approved queued ---
        {
            "job_name": "diffusion-unet-distill",
            "sender": "demo",
            "targets": ["priya"],
            "entry_file": "distill_unet.py",
            "requirements_file": "requirements.txt",
            "status": "approved",
            "created_minutes_ago": 5,
            "configuration": {"steps": 1500, "cfg_scale": 3.5},
            "approval_decisions": ["approved"],
            "worker_statuses": ["assigned"],
            "events": [
                ("job_created", "Submitted UNet distillation job to priya-rtx4080.", None),
                ("job_approved", "Priya Nair approved job; awaiting worker claim.", 0),
            ],
        },
        # --- 8 completed (4 Submitted, 4 Hosted) ---
        {
            "job_name": "bert-sst2-sentiment",
            "sender": "demo", "targets": ["arjun"], "entry_file": "train_bert.py",
            "status": "completed", "created_minutes_ago": 95, "completed_minutes_ago": 82,
            "phase_timings": {"t_download": 1.2, "t_setup": 3.5, "t_train": 188.4, "t_upload": 2.9},
            "approval_decisions": ["approved"], "worker_statuses": ["completed"],
            "output_artifacts": [("model.pt", 438_201_100), ("metrics.json", 2_840)],
            "events": [
                ("log", "epoch=3/3 val_acc=93.8% f1=0.937", 0),
                ("job_completed", "Completed cleanly; uploaded model.pt and metrics.json.", 0),
            ],
        },
        {
            "job_name": "yolov8-campus-detect",
            "sender": "demo", "targets": ["maya"], "entry_file": "train_yolo.py",
            "status": "completed", "created_minutes_ago": 240, "completed_minutes_ago": 212,
            "phase_timings": {"t_download": 3.1, "t_setup": 5.8, "t_train": 412.0, "t_upload": 4.1},
            "approval_decisions": ["approved"], "worker_statuses": ["completed"],
            "output_artifacts": [("best.pt", 52_428_800), ("metrics.json", 4_120)],
            "events": [
                ("log", "mAP50=0.884 mAP50-95=0.641", 0),
                ("job_completed", "Saved best.pt and metrics.json.", 0),
            ],
        },
        {
            "job_name": "gnn-molecule-props",
            "sender": "demo", "targets": ["dev", "priya"],
            "training_mode": "distributed", "ddp_backend": "nccl", "master_port": 29520,
            "entry_file": "train_gnn_ddp.py", "status": "completed",
            "created_minutes_ago": 420, "completed_minutes_ago": 395,
            "phase_timings": {"t_download": 2.0, "t_setup": 7.4, "t_train": 284.7, "t_upload": 3.3},
            "approval_decisions": ["approved", "approved"], "worker_statuses": ["completed", "completed"],
            "output_artifacts": [("model.pt", 18_874_368), ("metrics.json", 3_190)],
            "events": [
                ("log", "[Rank 0/2] sync_verified=True val_mae=0.0412", 0),
                ("log", "[Rank 1/2] sync_verified=True val_mae=0.0412", 1),
                ("rank_completed", "Rank 1 exited with code 0.", 1),
                ("job_completed", "DDP job completed across 2 workers.", 0),
            ],
        },
        {
            "job_name": "wav2vec-asr-hindi",
            "sender": "demo", "targets": ["rohan"], "entry_file": "train_asr.py",
            "status": "completed", "created_minutes_ago": 680, "completed_minutes_ago": 640,
            "phase_timings": {"t_download": 2.8, "t_setup": 6.0, "t_train": 530.2, "t_upload": 5.5},
            "approval_decisions": ["approved"], "worker_statuses": ["completed"],
            "output_artifacts": [("checkpoint.pt", 312_475_648), ("metrics.json", 3_620)],
            "events": [
                ("log", "eval_wer=0.142 cer=0.068", 0),
                ("job_completed", "Checkpoint uploaded successfully.", 0),
            ],
        },
        {
            "job_name": "mlp-tabular-credit",
            "sender": "arjun", "targets": ["demo"], "entry_file": "train_mlp.py",
            "status": "completed", "created_minutes_ago": 150, "completed_minutes_ago": 144,
            "phase_timings": {"t_download": 0.6, "t_setup": 2.1, "t_train": 48.3, "t_upload": 0.8},
            "approval_decisions": ["approved"], "worker_statuses": ["completed"],
            "output_artifacts": [("model.pt", 1_450_000), ("metrics.json", 1_420)],
            "events": [
                ("log", "epoch=10/10 roc_auc=0.914", 0),
                ("job_completed", "Completed on Ryzen-shine-gpu.", 0),
            ],
        },
        {
            "job_name": "dcgan-fashion-mnist",
            "sender": "maya", "targets": ["demo"], "entry_file": "train_dcgan.py",
            "status": "completed", "created_minutes_ago": 510, "completed_minutes_ago": 488,
            "phase_timings": {"t_download": 0.9, "t_setup": 3.1, "t_train": 215.9, "t_upload": 2.0},
            "approval_decisions": ["approved"], "worker_statuses": ["completed"],
            "output_artifacts": [("generator.pt", 14_680_064), ("metrics.json", 2_110)],
            "events": [
                ("log", "epoch=25/25 d_loss=0.612 g_loss=1.084", 0),
                ("job_completed", "Uploaded generator.pt and metrics.json.", 0),
            ],
        },
        {
            "job_name": "ddp-bert-squad",
            "sender": "priya", "targets": ["demo", "dev"],
            "training_mode": "distributed", "ddp_backend": "gloo", "master_port": 29531,
            "entry_file": "train_squad_ddp.py", "status": "completed",
            "created_minutes_ago": 860, "completed_minutes_ago": 825,
            "phase_timings": {"t_download": 1.7, "t_setup": 5.3, "t_train": 362.0, "t_upload": 3.9},
            "approval_decisions": ["approved", "approved"], "worker_statuses": ["completed", "completed"],
            "output_artifacts": [("model.pt", 268_435_456), ("metrics.json", 2_980)],
            "events": [
                ("log", "[Rank 0/2] em=80.4 f1=88.1 sync_verified=True", 0),
                ("log", "[Rank 1/2] em=80.4 f1=88.1 sync_verified=True", 1),
                ("job_completed", "DDP run completed.", 0),
            ],
        },
        {
            "job_name": "unet-retina-seg",
            "sender": "sneha", "targets": ["demo"], "entry_file": "train_unet.py",
            "status": "completed", "created_minutes_ago": 1120, "completed_minutes_ago": 1090,
            "phase_timings": {"t_download": 1.4, "t_setup": 2.9, "t_train": 198.6, "t_upload": 1.9},
            "approval_decisions": ["approved"], "worker_statuses": ["completed"],
            "output_artifacts": [("unet_best.pt", 94_371_840), ("metrics.json", 1_980)],
            "events": [
                ("log", "epoch=15/15 dice_score=0.847", 0),
                ("job_completed", "Uploaded unet_best.pt.", 0),
            ],
        },
        # --- 3 failed ---
        {
            "job_name": "sdxl-lora-batch64",
            "sender": "demo", "targets": ["sneha"], "entry_file": "train_sdxl_lora.py",
            "status": "failed", "created_minutes_ago": 70, "completed_minutes_ago": 66,
            "cuda_oom_detected": True,
            "error_message": "CUDA out of memory. Tried to allocate 2.40 GiB on NVIDIA GeForce RTX 4070 Laptop GPU.",
            "phase_timings": {"t_download": 1.5, "t_setup": 4.9, "t_train": 19.2, "t_upload": 0.0},
            "approval_decisions": ["approved"], "worker_statuses": ["failed"],
            "events": [
                ("log", "Allocating batch_size=64 at 1024x1024 resolution...", 0),
                ("job_failed", "torch.OutOfMemoryError: CUDA out of memory. Tried to allocate 2.40 GiB.", 0),
            ],
        },
        {
            "job_name": "ppo-cartpole-custom",
            "sender": "dev", "targets": ["demo"], "entry_file": "train_ppo.py",
            "status": "failed", "created_minutes_ago": 180, "completed_minutes_ago": 171,
            "error_message": "Training script exited with code 1: ValueError: NaN policy gradient at step 1420.",
            "phase_timings": {"t_download": 0.8, "t_setup": 2.4, "t_train": 64.1, "t_upload": 0.0},
            "approval_decisions": ["approved"], "worker_statuses": ["failed"],
            "events": [
                ("log", "step=1400 mean_reward=182.4 kl=0.019", 0),
                ("runner_error", "ValueError: NaN policy gradient detected at step 1420", 0),
                ("job_failed", "Container exited with status 1.", 0),
            ],
        },
        {
            "job_name": "unsafe-shell-probe",
            "sender": "rohan", "targets": ["demo"], "entry_file": "probe.py",
            "requirements_file": "requirements.txt",
            "status": "failed", "created_minutes_ago": 310, "completed_minutes_ago": 309,
            "error_message": "Pre-flight safety policy blocked subprocess.Popen and git+https requirement.",
            "approval_decisions": ["approved"], "worker_statuses": ["failed"],
            "events": [
                ("preflight_failed", "AST blocked call 'subprocess.Popen' at probe.py:14", 0),
                ("preflight_failed", "PEP 508 blocked URL/VCS requirement 'git+https://example.com/pkg.git'", 0),
                ("job_failed", "Rejected before container launch by static safety scanner.", 0),
            ],
        },
        # --- 2 stopped / rejected ---
        {
            "job_name": "clip-flickr-eval",
            "sender": "demo", "targets": ["dev"], "entry_file": "eval_clip.py",
            "status": "stopped", "created_minutes_ago": 55, "completed_minutes_ago": 49,
            "phase_timings": {"t_download": 1.1, "t_setup": 3.0, "t_train": 52.0, "t_upload": 0.0},
            "approval_decisions": ["approved"], "worker_statuses": ["stopped"],
            "events": [
                ("stop_requested", "Gagan Demo requested remote job stop.", None),
                ("kill_switch_stopped", "Worker dev-rtx3090 terminated container cleanly.", 0),
            ],
        },
        {
            "job_name": "unverified-crypto-script",
            "sender": "maya", "targets": ["demo"], "entry_file": "run_bench.py",
            "status": "rejected", "created_minutes_ago": 460, "completed_minutes_ago": 452,
            "approval_decisions": ["rejected"], "worker_statuses": ["rejected"],
            "events": [
                ("job_rejected", "Gagan Demo rejected job during pre-approval code review.", 0),
            ],
        },
    ]

    total_events = 0
    total_artifacts = 0
    for spec in job_specs:
        target_pairs = [(users[k], workers[k]) for k in spec["targets"]]
        job = _add_job_bundle(
            db,
            now=now,
            job_name=spec["job_name"],
            sender=users[spec["sender"]],
            target_users_and_workers=target_pairs,
            entry_file=spec["entry_file"],
            status=spec["status"],
            created_minutes_ago=spec["created_minutes_ago"],
            completed_minutes_ago=spec.get("completed_minutes_ago"),
            training_mode=spec.get("training_mode", "single"),
            ddp_backend=spec.get("ddp_backend", "auto"),
            requirements_file=spec.get("requirements_file"),
            configuration=spec.get("configuration"),
            phase_timings=spec.get("phase_timings"),
            cuda_oom_detected=spec.get("cuda_oom_detected", False),
            error_message=spec.get("error_message"),
            master_port=spec.get("master_port"),
        )
        ev_n, art_n = await _finalize_job_children(
            db,
            job=job,
            now=now,
            target_users_and_workers=target_pairs,
            approval_decisions=spec["approval_decisions"],
            worker_statuses=spec["worker_statuses"],
            events=spec.get("events", []),
            output_artifacts=spec.get("output_artifacts", []),
            include_input_archive=True,
        )
        total_events += ev_n
        total_artifacts += art_n

    await db.commit()
    return {
        "previous_demo_users_removed": removed,
        "users": len(users),
        "workers": len(workers),
        "friends_accepted": friend_counts["accepted"],
        "requests_incoming": friend_counts["incoming"],
        "requests_outgoing": friend_counts["outgoing"],
        "jobs": len(job_specs),
        "events": total_events,
        "artifacts": total_artifacts,
    }


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Seed or reset dev-only Aether UI demo data.")
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Remove only seeded demo@aether.dev and @demo.aether.dev records.",
    )
    return parser.parse_args()


async def _run() -> int:
    args = _parse_args()
    settings = get_settings()
    _assert_safe_environment(settings.database_url, settings.environment)

    engine = create_async_engine(settings.database_url)
    session_factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    try:
        async with session_factory() as db:
            if args.reset:
                removed = await _delete_demo_data(db)
                print(f"[seed-demo-ui] Reset complete. Removed {removed} demo user(s) and cascaded rows.")
                return 0
            counts = await _seed_all(db)
    finally:
        await engine.dispose()

    print("[seed-demo-ui] Seed complete.")
    print(f"  Login:              {DEMO_LOGIN_EMAIL} / {DEMO_LOGIN_PASSWORD}")
    print(f"  Aether ID:          AETH-DEMO-0001")
    print(f"  Users seeded:       {counts['users']} (1 primary + 10 peers)")
    print(f"  Workers / GPUs:     {counts['workers']}")
    print(f"  Accepted friends:   {counts['friends_accepted']}")
    print(f"  Incoming requests:  {counts['requests_incoming']}")
    print(f"  Outgoing requests:  {counts['requests_outgoing']}")
    print(f"  Jobs seeded:        {counts['jobs']} (3 pending_approval, 2 running, 1 approved, 8 completed, 3 failed, 1 stopped, 1 rejected)")
    print(f"  Job events seeded:  {counts['events']}")
    print(f"  Artifacts seeded:   {counts['artifacts']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_run()))
