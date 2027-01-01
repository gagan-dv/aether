"""Local Aether GPU worker daemon: CLI entrypoint, heartbeat polling loop, and kill-switch coordinator."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
from contextlib import ExitStack
from dataclasses import dataclass, field
import ipaddress
import logging
import signal
import socket
import threading
from types import FrameType
from urllib.parse import urlparse

import httpx
from pydantic_settings import BaseSettings, SettingsConfigDict

from api_client import TokenManager, WorkerControlPlaneClient
from config import DEFAULT_TRAINER_IMAGE, resolve_trainer_image
from docker_launcher import resolve_interface_for_host
from gpu_probe import GpuProbeError, GpuProbeResult, probe_gpus
from job_executor import ActiveJobController, execute_claimed_job
from mesh_manager import (
    MeshManager,
    detect_active_tailscale_ipv4,
    is_mesh_capable,
    is_tailscale_ipv4,
)
from runner import RunnerConfig, cleanup_orphan_containers

__all__ = [
    "TokenManager",
    "WorkerConfig",
    "WorkerSettings",
    "main",
    "parse_args",
    "resolve_outbound_ipv4",
    "resolve_preferred_advertise_host",
    "run_agent",
]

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
    advertise_host: str | None = None
    ddp_interface: str | None = None
    mesh_bin_dir: str | None = None
    mesh_tun: str | None = None
    trainer_image: str = DEFAULT_TRAINER_IMAGE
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
    enable_job_execution: bool = True
    event_flush_interval_seconds: float = 0.6
    shutdown_grace_seconds: float = 45.0
    runner_config: RunnerConfig = field(default_factory=RunnerConfig)
    advertised_host: str = "127.0.0.1"
    advertise_host_auto_detected: bool = False
    ddp_interface: str | None = None
    mesh_bin_dir: str | None = None
    mesh_tun: str | None = None


def resolve_outbound_ipv4(api_url: str) -> str:
    """Resolve the local outbound IPv4 address used to reach api_url, falling back to 127.0.0.1."""
    parsed = urlparse(api_url)
    host = (parsed.hostname or "").strip()
    if not host:
        return "127.0.0.1"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect((host, port))
            local_ip = str(sock.getsockname()[0])
    except OSError:
        return "127.0.0.1"
    try:
        addr = ipaddress.ip_address(local_ip)
    except ValueError:
        return "127.0.0.1"
    if addr.is_loopback:
        return "127.0.0.1"
    return str(addr)


def resolve_preferred_advertise_host(api_url: str) -> str:
    """Prefer an active Tailscale/Headscale 100.x.y.z IP over LAN/outbound IPv4."""
    return detect_active_tailscale_ipv4() or resolve_outbound_ipv4(api_url)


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
        "--advertise-host",
        default=defaults.advertise_host,
        help="IP or hostname sent as advertised_host for PyTorch DDP MASTER_ADDR",
    )
    parser.add_argument(
        "--ddp-interface",
        default=defaults.ddp_interface,
        help="Optional network interface (e.g. tailscale0, wlan0, eth0) for DDP sockets",
    )
    parser.add_argument(
        "--trainer-image",
        default=defaults.trainer_image,
        help="Trainer container image (defaults to GHCR; pass 'local' for aether-trainer:latest)",
    )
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
    parser.add_argument(
        "--no-jobs",
        action="store_true",
        help="Report telemetry heartbeats only without polling or executing training jobs",
    )
    args = parser.parse_args(argv)

    normalized_api_url = args.api_url.rstrip("/")
    raw_advertise = (args.advertise_host or "").strip()
    auto_detected = not raw_advertise or raw_advertise.lower() == "auto"
    advertised_host = (
        resolve_preferred_advertise_host(normalized_api_url) if auto_detected else raw_advertise
    )
    ddp_interface = (args.ddp_interface or "").strip() or None if args.ddp_interface else None
    if ddp_interface is None:
        ddp_interface = resolve_interface_for_host(advertised_host)

    resolved_image = resolve_trainer_image(args.trainer_image)
    return WorkerConfig(
        api_url=normalized_api_url,
        access_token=args.token,
        email=args.email,
        password=args.password,
        worker_name=args.worker_name,
        hostname=args.hostname,
        listen_port=args.listen_port,
        heartbeat_interval_seconds=max(0.25, float(args.interval)),
        once=bool(args.once),
        enable_job_execution=not bool(args.no_jobs),
        runner_config=RunnerConfig(image=resolved_image),
        advertised_host=advertised_host,
        advertise_host_auto_detected=auto_detected,
        ddp_interface=ddp_interface,
        mesh_bin_dir=defaults.mesh_bin_dir,
        mesh_tun=defaults.mesh_tun,
    )


def _resolve_mesh_endpoint(
    *,
    mesh_ip: str | None,
    fallback_host: str,
    fallback_interface: str | None,
    resolve_iface=resolve_interface_for_host,
) -> tuple[str, str | None, bool]:
    """Return `(advertised_host, ddp_interface, updated)` for a kernel-TUN mesh IP."""
    if mesh_ip is None:
        return fallback_host, fallback_interface, False
    mesh_iface = resolve_iface(mesh_ip)
    return mesh_ip, mesh_iface, True


def _run_heartbeat_loop(
    config: WorkerConfig,
    api: WorkerControlPlaneClient,
    token_mgr: TokenManager,
    controller: ActiveJobController,
    stop_event: threading.Event,
    *,
    worker_id: str,
    sharing_enabled: bool,
    gpu_ids: list[str],
    initial_probe: GpuProbeResult,
    active_advertised_host: str,
    active_ddp_interface: str | None,
    endpoint_state: dict[str, str | None] | None = None,
    endpoint_lock: threading.Lock | None = None,
    endpoint_updated_event: threading.Event | None = None,
    gpu_probe: Callable[[], GpuProbeResult] = probe_gpus,
) -> None:
    last_probe = initial_probe
    while not stop_event.is_set():
        if endpoint_updated_event is not None:
            endpoint_updated_event.wait(timeout=config.heartbeat_interval_seconds)
            endpoint_updated_event.clear()
        else:
            stop_event.wait(timeout=config.heartbeat_interval_seconds)
        if stop_event.is_set():
            break

        if endpoint_state is not None and endpoint_lock is not None:
            with endpoint_lock:
                active_advertised_host = str(endpoint_state.get("host") or active_advertised_host)
                active_ddp_interface = endpoint_state.get("iface")

        if config.advertise_host_auto_detected and not is_tailscale_ipv4(active_advertised_host):
            detected_ts_ip = detect_active_tailscale_ipv4()
            if detected_ts_ip is not None:
                detected_ts_iface = resolve_interface_for_host(detected_ts_ip)
                active_advertised_host = detected_ts_ip
                active_ddp_interface = detected_ts_iface
                if endpoint_state is not None and endpoint_lock is not None:
                    with endpoint_lock:
                        endpoint_state["host"] = detected_ts_ip
                        endpoint_state["iface"] = detected_ts_iface
                logger.info(
                    "Detected active Tailscale mesh IP; promoted advertised_host=%s ddp_interface=%s",
                    detected_ts_ip,
                    detected_ts_iface,
                )

        try:
            last_probe = gpu_probe()
        except GpuProbeError as exc:
            logger.warning("NVML probe skipped during heartbeat; reusing last snapshot: %s", exc)

        try:
            hb_result = api.send_heartbeat(
                worker_id,
                last_probe,
                gpu_ids,
                force_gpu_busy=controller.busy_event.is_set(),
                advertised_host=active_advertised_host,
                ddp_interface=active_ddp_interface,
                active_job_id=controller.active_identifiers()[0],
            )
            if hb_result.sharing_enabled != sharing_enabled:
                sharing_enabled = hb_result.sharing_enabled
                logger.info("Sharing state synced from control plane: sharing_enabled=%s", sharing_enabled)
        except httpx.HTTPError as exc:
            logger.warning("Heartbeat failed: %s", exc)
            continue

        active_job_id, active_job_worker_id = controller.active_identifiers()
        is_cancelling = (
            (active_job_id is not None and active_job_id in hb_result.cancelling_job_ids)
            or (
                active_job_worker_id is not None
                and active_job_worker_id in hb_result.cancelling_job_worker_ids
            )
        )
        if not sharing_enabled:
            if controller.busy_event.is_set():
                logger.info("Sharing disabled while executing job; firing local kill-switch.")
                controller.request_remote_stop_async()
            continue
        if is_cancelling and controller.busy_event.is_set():
            logger.info("Control plane marked active job %s as cancelling; firing local kill-switch.", active_job_id)
            controller.request_remote_stop_async(expected_job_id=active_job_id)
            continue

        if config.enable_job_execution and not controller.busy_event.is_set():
            try:
                claimed_job = api.claim_next_job(worker_id)
            except (httpx.HTTPError, ValueError) as exc:
                logger.warning("Job claim poll failed: %s", exc)
                continue

            if claimed_job is not None:
                controller.begin_job(claimed_job.job_id, job_worker_id=claimed_job.job_worker_id)
                try:
                    api.send_heartbeat(
                        worker_id,
                        last_probe,
                        gpu_ids,
                        force_gpu_busy=True,
                        advertised_host=active_advertised_host,
                        ddp_interface=active_ddp_interface,
                        active_job_id=claimed_job.job_id,
                    )
                except httpx.HTTPError:
                    pass

                job_thread = threading.Thread(
                    target=execute_claimed_job,
                    args=(token_mgr, worker_id, claimed_job, controller, stop_event),
                    kwargs={
                        "api_url": config.api_url,
                        "event_flush_interval_seconds": config.event_flush_interval_seconds,
                        "runner_config": config.runner_config,
                        "ddp_interface": active_ddp_interface,
                        "advertised_host": active_advertised_host,
                        "gpu_probe": gpu_probe,
                    },
                    daemon=True,
                )
                controller.set_thread(job_thread)
                job_thread.start()

    if controller.busy_event.is_set():
        controller.request_remote_stop_async()
        controller.wait_current_job(timeout=config.shutdown_grace_seconds)

    try:
        api.send_heartbeat(
            worker_id,
            last_probe,
            gpu_ids,
            worker_status="offline",
            advertised_host=active_advertised_host,
            ddp_interface=active_ddp_interface,
        )
        logger.info("Marked worker %s offline cleanly.", worker_id)
    except httpx.HTTPError as exc:
        logger.warning("Could not mark worker %s offline on exit: %s", worker_id, exc)


def run_agent(
    config: WorkerConfig,
    *,
    external_stop_event: threading.Event | None = None,
    gpu_probe: Callable[[], GpuProbeResult] = probe_gpus,
) -> int:
    """Authenticate, register worker + NVML GPUs, stream heartbeats, and dispatch claimed jobs."""
    stop_event = external_stop_event or threading.Event()

    def _handle_signal(signum: int, _frame: FrameType | None) -> None:
        logger.info("Received signal %s; shutting down worker gracefully.", signum)
        stop_event.set()

    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGINT, _handle_signal)
        signal.signal(signal.SIGTERM, _handle_signal)

    if config.advertise_host_auto_detected:
        logger.info(
            "Auto-detected advertise_host=%s (ddp_interface=%s) for api_url=%s",
            config.advertised_host,
            config.ddp_interface,
            config.api_url,
        )

    try:
        initial_probe = gpu_probe()
    except GpuProbeError as exc:
        logger.error("%s", exc)
        return 1

    controller = ActiveJobController()
    token_mgr = TokenManager(
        access_token=config.access_token,
        email=config.email,
        password=config.password,
    )

    with WorkerControlPlaneClient(api_url=config.api_url, token_mgr=token_mgr, timeout=10.0) as api:
        try:
            api.initialize_auth()
        except (ValueError, RuntimeError, httpx.HTTPError) as exc:
            logger.error("Authentication failed: %s", exc)
            return 2

        using_system_mesh = config.advertise_host_auto_detected and is_tailscale_ipv4(
            config.advertised_host
        )
        mesh_capable = (
            (not config.once)
            and (not using_system_mesh)
            and is_mesh_capable(config.mesh_bin_dir, config.mesh_tun)
        )
        try:
            reg = api.register_worker_with_mesh(
                worker_name=config.worker_name,
                hostname=config.hostname,
                listen_port=config.listen_port,
                advertised_host=config.advertised_host,
                ddp_interface=config.ddp_interface,
                probe=initial_probe,
                mesh_capable=mesh_capable,
            )
        except httpx.HTTPError as exc:
            logger.error("Worker registration failed: %s", exc)
            return 1

        worker_id = reg.worker_id
        sharing_enabled = reg.sharing_enabled
        gpu_ids = reg.gpu_ids

        removed_orphans = cleanup_orphan_containers(worker_id=worker_id)
        if removed_orphans:
            logger.info("Cleaned %d orphaned trainer container(s) for worker %s.", removed_orphans, worker_id)

        if config.once:
            try:
                hb_once = api.send_heartbeat(
                    worker_id,
                    initial_probe,
                    gpu_ids,
                    advertised_host=config.advertised_host,
                    ddp_interface=config.ddp_interface,
                )
                logger.info("Sent single heartbeat; sharing_enabled=%s", hb_once.sharing_enabled)
                return 0
            except httpx.HTTPError as exc:
                logger.error("Single heartbeat failed: %s", exc)
                return 1

        active_advertised_host = config.advertised_host
        active_ddp_interface = config.ddp_interface
        endpoint_state: dict[str, str | None] = {
            "host": active_advertised_host,
            "iface": active_ddp_interface,
        }
        endpoint_lock = threading.Lock()
        endpoint_updated_event = threading.Event()
        mesh_thread: threading.Thread | None = None

        with ExitStack() as stack:
            if mesh_capable and reg.mesh_login_server and reg.mesh_auth_key:
                mesh_mgr = stack.enter_context(
                    MeshManager(bin_dir=config.mesh_bin_dir, tun=config.mesh_tun)
                )
                login_server = reg.mesh_login_server
                auth_key = reg.mesh_auth_key

                def _start_mesh_async() -> None:
                    mesh_ip = mesh_mgr.start(
                        worker_id=worker_id,
                        login_server=login_server,
                        auth_key=auth_key,
                    )
                    if stop_event.is_set():
                        return
                    next_host, next_iface, mesh_updated = _resolve_mesh_endpoint(
                        mesh_ip=mesh_ip,
                        fallback_host=config.advertised_host,
                        fallback_interface=config.ddp_interface,
                    )
                    if mesh_updated:
                        with endpoint_lock:
                            endpoint_state["host"] = next_host
                            endpoint_state["iface"] = next_iface
                        endpoint_updated_event.set()
                        logger.info(
                            "Mesh connected asynchronously; updated advertised_host=%s ddp_interface=%s",
                            next_host,
                            next_iface,
                        )

                mesh_thread = threading.Thread(target=_start_mesh_async, daemon=True)
                mesh_thread.start()

            logger.info(
                "Registered worker=%s (%s) trainer_image=%s advertised_host=%s ddp_interface=%s with %d GPU(s); sharing_enabled=%s",
                config.worker_name,
                worker_id,
                config.runner_config.image,
                active_advertised_host,
                active_ddp_interface,
                len(initial_probe.gpus),
                sharing_enabled,
            )
            try:
                _run_heartbeat_loop(
                    config,
                    api,
                    token_mgr,
                    controller,
                    stop_event,
                    worker_id=worker_id,
                    sharing_enabled=sharing_enabled,
                    gpu_ids=gpu_ids,
                    initial_probe=initial_probe,
                    active_advertised_host=active_advertised_host,
                    active_ddp_interface=active_ddp_interface,
                    endpoint_state=endpoint_state,
                    endpoint_lock=endpoint_lock,
                    endpoint_updated_event=endpoint_updated_event,
                    gpu_probe=gpu_probe,
                )
            finally:
                if mesh_thread is not None and mesh_thread.is_alive():
                    mesh_thread.join(timeout=2.0)

    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint parsing config and running the worker heartbeat/execution loop."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    return run_agent(parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
