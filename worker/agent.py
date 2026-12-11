"""Local Aether worker daemon registering NVML GPU telemetry and streaming heartbeats."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import logging
import signal
import socket
import sys
import threading
from types import FrameType
from typing import Sequence

import httpx
from pydantic_settings import BaseSettings, SettingsConfigDict

from gpu_probe import GpuProbeError, GpuProbeResult, probe_gpus

logger = logging.getLogger("aether.worker")


class WorkerSettings(BaseSettings):
    """Runtime configuration resolved from environment variables or .env."""

    model_config = SettingsConfigDict(
        env_prefix="AETHER_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    api_url: str = "http://127.0.0.1:8000"
    access_token: str | None = None
    email: str | None = None
    password: str | None = None
    worker_name: str | None = None
    hostname: str | None = None
    listen_port: int = 8765
    heartbeat_interval_seconds: float = 5.0


@dataclass(slots=True)
class WorkerConfig:
    """Resolved CLI + environment worker configuration."""

    api_url: str
    access_token: str | None
    email: str | None
    password: str | None
    worker_name: str
    hostname: str
    listen_port: int
    heartbeat_interval_seconds: float
    once: bool


def parse_args(argv: Sequence[str] | None = None) -> WorkerConfig:
    """Merge pydantic-settings defaults with CLI flag overrides."""
    defaults = WorkerSettings()
    default_host = defaults.hostname or socket.gethostname()
    default_worker_name = defaults.worker_name or f"{default_host}-gpu"

    parser = argparse.ArgumentParser(description="Aether local GPU worker heartbeat agent")
    parser.add_argument("--api-url", default=defaults.api_url, help="Aether FastAPI base URL")
    parser.add_argument("--token", default=defaults.access_token, help="Aether Bearer JWT")
    parser.add_argument("--email", default=defaults.email, help="Account email for login")
    parser.add_argument("--password", default=defaults.password, help="Account password for login")
    parser.add_argument("--worker-name", default=default_worker_name, help="Registered worker name")
    parser.add_argument("--hostname", default=default_host, help="Machine hostname")
    parser.add_argument("--listen-port", type=int, default=defaults.listen_port, help="Local agent listen port")
    parser.add_argument(
        "--interval",
        type=float,
        default=defaults.heartbeat_interval_seconds,
        help="Heartbeat interval in seconds",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Register and send one heartbeat, leaving the worker online on exit",
    )
    args = parser.parse_args(argv)

    return WorkerConfig(
        api_url=args.api_url.rstrip("/"),
        access_token=args.token,
        email=args.email,
        password=args.password,
        worker_name=args.worker_name,
        hostname=args.hostname,
        listen_port=args.listen_port,
        heartbeat_interval_seconds=max(1.0, float(args.interval)),
        once=bool(args.once),
    )


def _resolve_access_token(client: httpx.Client, config: WorkerConfig) -> str:
    if config.access_token:
        return config.access_token.strip()
    if not config.email or not config.password:
        raise ValueError(
            "Provide either --token / AETHER_ACCESS_TOKEN or both --email and --password."
        )

    response = client.post(
        "/api/v1/auth/login",
        json={"email": config.email, "password": config.password},
    )
    response.raise_for_status()
    payload = response.json()
    token = payload.get("access_token")
    if not isinstance(token, str) or not token:
        raise RuntimeError("Login response did not include an access_token.")
    return token


def _register_worker(
    client: httpx.Client,
    config: WorkerConfig,
    probe: GpuProbeResult,
) -> tuple[str, bool, list[str]]:
    response = client.post(
        "/api/v1/workers/register",
        json={
            "worker_name": config.worker_name,
            "hostname": config.hostname,
            "cuda_version": probe.cuda_version,
            "listen_port": config.listen_port,
            "gpu_devices": [gpu.to_register_payload() for gpu in probe.gpus],
        },
    )
    response.raise_for_status()
    data = response.json()
    gpu_ids = [str(item["gpu_id"]) for item in data.get("gpus", [])]
    return str(data["worker_id"]), bool(data["sharing_enabled"]), gpu_ids


def _send_heartbeat(
    client: httpx.Client,
    worker_id: str,
    probe: GpuProbeResult,
    gpu_ids: list[str],
    *,
    worker_status: str = "online",
) -> bool:
    device_payloads: list[dict[str, object]] = []
    for idx, gpu in enumerate(probe.gpus):
        gpu_id = gpu_ids[idx] if idx < len(gpu_ids) else None
        payload = gpu.to_heartbeat_payload(gpu_id=gpu_id)
        if worker_status == "offline":
            payload["status"] = "offline"
        device_payloads.append(payload)

    response = client.post(
        f"/api/v1/workers/{worker_id}/heartbeat",
        json={"gpu_devices": device_payloads, "status": worker_status},
    )
    response.raise_for_status()
    data = response.json()
    return bool(data["sharing_enabled"])


def run_agent(config: WorkerConfig) -> int:
    """Authenticate, register worker + NVML GPUs, and maintain periodic heartbeats."""
    stop_event = threading.Event()

    def _handle_signal(signum: int, _frame: FrameType | None) -> None:
        logger.info("Received signal %s; shutting down worker gracefully.", signum)
        stop_event.set()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    try:
        initial_probe = probe_gpus()
    except GpuProbeError as exc:
        logger.error("%s", exc)
        return 1

    worker_id: str | None = None
    gpu_ids: list[str] = []
    last_probe = initial_probe

    with httpx.Client(base_url=config.api_url, timeout=10.0) as client:
        try:
            token = _resolve_access_token(client, config)
        except (ValueError, RuntimeError, httpx.HTTPError) as exc:
            logger.error("Authentication failed: %s", exc)
            return 2

        client.headers["Authorization"] = f"Bearer {token}"

        try:
            worker_id, sharing_enabled, gpu_ids = _register_worker(client, config, initial_probe)
        except httpx.HTTPError as exc:
            logger.error("Worker registration failed: %s", exc)
            return 1

        logger.info(
            "Registered worker=%s (%s) with %d GPU(s); sharing_enabled=%s",
            config.worker_name,
            worker_id,
            len(initial_probe.gpus),
            sharing_enabled,
        )

        if config.once:
            try:
                sharing_enabled = _send_heartbeat(client, worker_id, initial_probe, gpu_ids)
                logger.info("Sent single heartbeat; sharing_enabled=%s", sharing_enabled)
                return 0
            except httpx.HTTPError as exc:
                logger.error("Single heartbeat failed: %s", exc)
                return 1

        while not stop_event.wait(timeout=config.heartbeat_interval_seconds):
            try:
                last_probe = probe_gpus()
            except GpuProbeError as exc:
                logger.warning("NVML probe skipped during heartbeat: %s", exc)
                continue

            try:
                next_sharing = _send_heartbeat(client, worker_id, last_probe, gpu_ids)
                if next_sharing != sharing_enabled:
                    sharing_enabled = next_sharing
                    logger.info("Sharing state synced from control plane: sharing_enabled=%s", sharing_enabled)
            except httpx.HTTPError as exc:
                logger.warning("Heartbeat failed: %s", exc)

        try:
            _send_heartbeat(
                client,
                worker_id,
                last_probe,
                gpu_ids,
                worker_status="offline",
            )
            logger.info("Marked worker %s offline cleanly.", worker_id)
        except httpx.HTTPError as exc:
            logger.warning("Could not mark worker %s offline on exit: %s", worker_id, exc)

    return 0


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    config = parse_args(argv)
    return run_agent(config)


if __name__ == "__main__":
    raise SystemExit(main())
