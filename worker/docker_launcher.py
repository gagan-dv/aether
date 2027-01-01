"""Docker container lifecycle executor, isolation specs, DDP env builder, and orphan cleanup."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
import ipaddress
import json
import logging
from pathlib import Path
import re
import socket
import subprocess
import threading
import time
from typing import Any, Literal
from uuid import uuid4

import docker
from docker.errors import APIError, DockerException, ImageNotFound, NotFound
from docker.models.containers import Container
from docker.types import DeviceRequest
from requests.exceptions import RequestException

from config import DEFAULT_TRAINER_IMAGE, pull_image_if_allowed

logger = logging.getLogger("aether.docker_launcher")
DEFAULT_IMAGE = DEFAULT_TRAINER_IMAGE
MAX_RETAINED_LOGS = 5_000
_OOM_PATTERN = re.compile(
    r"(?:cuda\s+out\s+of\s+memory|outofmemoryerror|cublas_status_alloc_failed)",
    re.IGNORECASE,
)
_DDP_NETWORK_ERROR_PATTERN = re.compile(
    r"(?:ddp_network_error|tcpstore|init_process_group|connect\s*timeout|"
    r"connection\s+refused|econnrefused|ehostunreach|enetunreach|"
    r"nccl.*(?:connect|socket|unhandled|timeout)|failed\s+to\s+connect\s+to\s+master)",
    re.IGNORECASE,
)
_VIRTUAL_IFACE_PREFIXES = ("docker", "br-", "veth", "virbr", "cni", "flannel", "tunl")


def _is_virtual_or_loopback_interface(ifname: str) -> bool:
    lowered = ifname.strip().lower()
    if not lowered:
        return True
    return lowered == "lo" or any(lowered.startswith(prefix) for prefix in _VIRTUAL_IFACE_PREFIXES)


def _list_host_interface_ips() -> list[tuple[str, str]]:
    """Return (interface_name, ip_str) pairs reported by `ip -j addr show`."""
    try:
        proc = subprocess.run(
            ["ip", "-j", "addr", "show"],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("Failed to run 'ip -j addr show' for DDP interface discovery: %s", exc)
        return []
    if proc.returncode != 0 or not proc.stdout:
        logger.debug("ip -j addr show exited with rc=%s", proc.returncode)
        return []
    try:
        payload = json.loads(proc.stdout)
    except ValueError as exc:
        logger.debug("Failed to parse JSON from 'ip -j addr show': %s", exc)
        return []
    if not isinstance(payload, list):
        return []

    pairs: list[tuple[str, str]] = []
    for entry in payload:
        if not isinstance(entry, dict):
            continue
        ifname = str(entry.get("ifname") or "").strip()
        if not ifname or _is_virtual_or_loopback_interface(ifname):
            continue
        addr_info = entry.get("addr_info")
        if not isinstance(addr_info, list):
            continue
        for item in addr_info:
            if not isinstance(item, dict):
                continue
            local_ip = str(item.get("local") or "").strip()
            if local_ip:
                pairs.append((ifname, local_ip))
    return pairs


def resolve_interface_for_host(host: str | None) -> str | None:
    """Resolve the physical or overlay host interface matching host (skipping lo/virtual bridges)."""
    raw = (host or "").strip()
    if not raw:
        return None

    target_ips: set[str] = set()
    try:
        addr = ipaddress.ip_address(raw)
    except ValueError:
        try:
            infos = socket.getaddrinfo(raw, None, type=socket.SOCK_STREAM)
        except OSError as exc:
            logger.debug("DNS resolution failed while pinning DDP interface for '%s': %s", raw, exc)
            return None
        for info in infos:
            sockaddr = info[4]
            if sockaddr:
                try:
                    resolved = ipaddress.ip_address(str(sockaddr[0]).split("%", 1)[0])
                except ValueError:
                    continue
                if not resolved.is_loopback:
                    target_ips.add(str(resolved))
    else:
        if addr.is_loopback:
            logger.debug("Skipping loopback host '%s' during DDP interface resolution", raw)
            return None
        target_ips.add(str(addr))

    if not target_ips:
        logger.debug("No non-loopback IPs found for DDP host '%s'", raw)
        return None

    for ifname, local_ip in _list_host_interface_ips():
        try:
            normalized_local = str(ipaddress.ip_address(local_ip.split("%", 1)[0]))
        except ValueError:
            continue
        if normalized_local in target_ips:
            return ifname
    logger.debug("No physical/overlay interface matched DDP host '%s' (%s)", raw, sorted(target_ips))
    return None


class RunnerError(RuntimeError):
    """Base error raised by the hardened Docker job runner."""


@dataclass(frozen=True, slots=True)
class ContainerOutcome:
    """Normalized execution result from a single Docker container lifecycle."""

    status: Literal["completed", "failed", "cancelled", "timed_out"]
    exit_code: int | None
    logs: list[str]
    cuda_oom_detected: bool
    error_message: str | None
    elapsed_seconds: float


def build_container_name(job_id: str, stage: str | None = None) -> str:
    """Build a unique Docker container name for a job stage."""
    safe_id = re.sub(r"[^a-zA-Z0-9_.-]+", "-", job_id).strip("-") or "job"
    suffix = f"-{stage}" if stage else ""
    return f"aether-job-{safe_id[:28]}{suffix}-{uuid4().hex[:8]}"


def build_base_labels(job_id: str, worker_id: str | None = None) -> dict[str, str]:
    """Build standard Docker ownership labels for orphan tracking and sweeps."""
    labels: dict[str, str] = {
        "aether.managed": "true",
        "aether.job_id": job_id,
    }
    if worker_id:
        labels["aether.worker_id"] = worker_id
    return labels


def format_distributed_failure(
    exit_code: int,
    logs: list[str],
    oom_detected: bool,
    *,
    master_addr: str | None = None,
    master_port: int | None = None,
) -> str:
    """Return an actionable diagnostic when 2-node DDP fails due to NAT/firewall blocking."""
    if oom_detected:
        return "CUDA out of memory inside trainer container."
    if any(_DDP_NETWORK_ERROR_PATTERN.search(line) for line in logs):
        addr = (master_addr or "MASTER_ADDR").strip() or "MASTER_ADDR"
        port = str(master_port) if master_port is not None else "MASTER_PORT"
        return (
            f"Direct rank-to-rank TCP to {addr}:{port} appears blocked by NAT or firewall "
            f"(exit code {exit_code}). Open or port-forward TCP {port} between peers for "
            f"multi-node DDP; single-GPU jobs work over HTTPS without direct peer TCP."
        )
    return f"Container exited with status code {exit_code}."


def build_distributed_env(
    *,
    world_size: int,
    worker_rank: int,
    master_addr: str | None,
    master_port: int | None,
    ddp_backend: str,
    ddp_interface: str | None,
    advertise_host: str | None = None,
) -> dict[str, str]:
    """Validate DDP topology and construct PyTorch/NCCL/Gloo rendezvous environment variables."""
    if world_size < 2:
        raise RunnerError(f"Distributed training requires world_size >= 2, got {world_size}.")
    if worker_rank < 0 or worker_rank >= world_size:
        raise RunnerError(
            f"Distributed worker_rank {worker_rank} out of bounds for world_size={world_size}."
        )
    clean_addr = (master_addr or "").strip()
    if not clean_addr:
        raise RunnerError("Distributed training requires a non-empty master_addr.")
    if master_port is None or master_port < 1 or master_port > 65535:
        raise RunnerError(f"Distributed training requires a valid master_port, got {master_port!r}.")

    raw_backend = (ddp_backend or "auto").strip().lower()
    if raw_backend == "auto":
        resolved_backend = "nccl"
    elif raw_backend in {"nccl", "gloo"}:
        resolved_backend = raw_backend
    else:
        raise RunnerError(f"Unsupported DDP backend: {ddp_backend!r}")

    env: dict[str, str] = {
        "MASTER_ADDR": clean_addr,
        "MASTER_PORT": str(master_port),
        "WORLD_SIZE": str(world_size),
        "RANK": str(worker_rank),
        "LOCAL_RANK": "0",
        "AETHER_DDP_BACKEND": resolved_backend,
        "NCCL_IB_DISABLE": "1",
        "NCCL_P2P_DISABLE": "0",
    }
    iface = (ddp_interface or "").strip() or None
    is_loopback = clean_addr in {"127.0.0.1", "localhost", "::1"}
    if iface is None:
        candidates = dict.fromkeys(
            host.strip()
            for host in (advertise_host, None if is_loopback else clean_addr)
            if host and host.strip()
        )
        for candidate in candidates:
            iface = resolve_interface_for_host(candidate)
            if iface is not None:
                break
    if iface is not None:
        env["NCCL_SOCKET_IFNAME"] = iface
        env["GLOO_SOCKET_IFNAME"] = iface
    elif not is_loopback:
        env["NCCL_SOCKET_IFNAME"] = "^docker0,lo"
    else:
        env["GLOO_SOCKET_IFNAME"] = "lo"
    return env


@dataclass(frozen=True, slots=True)
class ContainerLimits:
    """Shared container image, identity, and resource caps for Stage-1 and Stage-2."""

    image: str = DEFAULT_IMAGE
    user: str = "10001:10001"
    tmpfs_size: str = "256m"
    mem_limit: str = "4g"
    nano_cpus: int = 4_000_000_000
    pids_limit: int = 64


@dataclass(frozen=True, slots=True)
class TrainContainerSpec:
    """Typed specification for building a hardened Stage-2 GPU training container."""

    container_name: str
    entry_rel: str
    input_dir: Path
    output_dir: Path
    limits: ContainerLimits
    labels: dict[str, str]
    command_args: tuple[str, ...] = ()
    deps_dir: Path | None = None
    resume_file: Path | None = None
    gpu_index: int = 0
    shm_size: str = "512m"
    training_mode: Literal["single", "distributed"] = "single"
    ddp_env: dict[str, str] = field(default_factory=dict)
    extra_env: dict[str, str] = field(default_factory=dict)


def build_train_container_spec(spec: TrainContainerSpec) -> dict[str, Any]:
    """Construct the hardened Docker create kwargs for Stage-2 GPU training execution."""
    if spec.training_mode == "distributed":
        network_mode = "host"
    elif spec.training_mode == "single":
        network_mode = "none"
    else:
        raise RunnerError(f"Unsupported training_mode: {spec.training_mode!r}")

    env: dict[str, str] = {
        "PYTHONUNBUFFERED": "1",
        "PYTORCH_CUDA_ALLOC_CONF": "expandable_segments:True",
        "AETHER_CHECKPOINT_DIR": "/workspace/output/checkpoints",
        "HOME": "/tmp",
        "XDG_CACHE_HOME": "/tmp/.cache",
        "TORCH_HOME": "/tmp/.cache/torch",
        "TRITON_CACHE_DIR": "/tmp/.cache/triton",
    }
    env.update(spec.ddp_env)
    env.update(spec.extra_env)
    if spec.deps_dir is not None:
        existing_pp = env.get("PYTHONPATH", "").strip()
        env["PYTHONPATH"] = f"/workspace/deps:{existing_pp}" if existing_pp else "/workspace/deps"

    volumes: dict[str, dict[str, str]] = {
        str(spec.input_dir): {"bind": "/workspace/input", "mode": "ro"},
        str(spec.output_dir): {"bind": "/workspace/output", "mode": "rw"},
    }
    if spec.deps_dir is not None:
        volumes[str(spec.deps_dir)] = {"bind": "/workspace/deps", "mode": "ro"}
    if spec.resume_file is not None:
        resume_container_path = f"/workspace/resume/{spec.resume_file.name}"
        volumes[str(spec.resume_file)] = {"bind": resume_container_path, "mode": "ro"}
        env["AETHER_RESUME_FROM"] = resume_container_path

    limits = spec.limits
    return {
        "image": limits.image,
        "name": spec.container_name,
        "command": ["python", spec.entry_rel, *spec.command_args],
        "working_dir": "/workspace/input",
        "user": limits.user,
        "environment": env,
        "network_mode": network_mode,
        "cap_drop": ["ALL"],
        "security_opt": ["no-new-privileges:true"],
        "read_only": True,
        "tmpfs": {"/tmp": f"rw,nosuid,nodev,size={limits.tmpfs_size}"},
        "volumes": volumes,
        "device_requests": [DeviceRequest(device_ids=[str(spec.gpu_index)], capabilities=[["gpu"]])],
        "mem_limit": limits.mem_limit,
        "nano_cpus": limits.nano_cpus,
        "pids_limit": limits.pids_limit,
        "shm_size": spec.shm_size,
        "labels": spec.labels,
    }


def cleanup_orphan_containers(
    docker_client: docker.DockerClient | None = None,
    *,
    worker_id: str | None = None,
) -> int:
    """Best-effort sweep of lingering aether.managed=true containers on worker startup."""
    labels = ["aether.managed=true"]
    if worker_id:
        labels.append(f"aether.worker_id={worker_id}")
    owns_client = docker_client is None
    client: docker.DockerClient | None = None
    try:
        client = docker_client or docker.from_env()
        rows = client.api.containers(all=True, filters={"label": labels})
    except (DockerException, RequestException, OSError) as exc:
        logger.warning("Unable to sweep orphan Aether containers: %s", exc)
        if owns_client and client is not None:
            client.close()
        return 0

    removed = 0
    try:
        for row in rows:
            cid = str(row.get("Id") or "")
            if not cid:
                continue
            try:
                client.api.kill(cid)
            except (APIError, DockerException, RequestException):
                pass
            try:
                client.api.remove_container(cid, force=True)
                removed += 1
            except NotFound:
                pass
            except (APIError, DockerException, RequestException) as exc:
                logger.warning("Failed to remove orphan container %s: %s", cid, exc)
    finally:
        if owns_client and client is not None:
            client.close()
    return removed


class DockerContainerExecutor:
    """Thread-safe container runner handling creation, log streaming, timeouts, and kill-switch cleanup."""

    def __init__(self, docker_client: docker.DockerClient | None = None) -> None:
        try:
            self.client = docker_client or docker.from_env()
        except (DockerException, RequestException, OSError) as exc:
            raise RunnerError(f"Docker daemon is unavailable: {exc}") from exc
        self._lock = threading.Lock()
        self._remove_lock = threading.Lock()
        self._logs_lock = threading.Lock()
        self._cancel_event = threading.Event()
        self._cancel_requested = False
        self._external_stop_event: threading.Event | None = None
        self._active_container: Container | None = None
        self._active_log_stream: Any = None

    def reset_for_run(self, *, external_stop_event: threading.Event | None = None) -> None:
        with self._lock:
            self._cancel_requested = False
            self._cancel_event.clear()
            self._external_stop_event = external_stop_event
            self._active_container = None

    def is_cancelled(self) -> bool:
        return (
            self._cancel_requested
            or self._cancel_event.is_set()
            or (self._external_stop_event is not None and self._external_stop_event.is_set())
        )

    @staticmethod
    def _close_stream(stream: Any) -> None:
        if stream is not None and hasattr(stream, "close"):
            try:
                stream.close()
            except Exception:
                pass

    def _close_active_log_stream(self) -> None:
        with self._lock:
            stream = self._active_log_stream
            self._active_log_stream = None
        self._close_stream(stream)

    def force_kill_and_remove(self, container: Container) -> None:
        """Kill a container and poll inspect_container until Docker finishes overlayfs removal."""
        container_id = container.id
        self._close_active_log_stream()
        with self._remove_lock:
            try:
                container.kill()
            except (APIError, DockerException, RequestException):
                pass
            try:
                container.remove(force=True)
            except NotFound:
                return
            except (APIError, DockerException, RequestException):
                pass

            if not container_id:
                return

            deadline = time.monotonic() + 3.0
            while True:
                try:
                    info = self.client.api.inspect_container(container_id)
                except NotFound:
                    return
                except (APIError, DockerException, RequestException) as exc:
                    raise RunnerError(
                        f"Unable to verify removal of container {container_id}: {exc}"
                    ) from exc

                state = info.get("State") or {}
                if time.monotonic() >= deadline:
                    raise RunnerError(
                        f"Orphaned container still exists after cleanup: {container_id} "
                        f"(status={state.get('Status')})"
                    )
                if state.get("Status") != "removing":
                    try:
                        self.client.api.remove_container(container_id, force=True)
                    except NotFound:
                        return
                    except (APIError, DockerException, RequestException):
                        pass
                time.sleep(0.05)

    def cancel(self) -> bool:
        """Thread-safe kill-switch immediately killing and removing the running container."""
        with self._lock:
            self._cancel_requested = True
            container = self._active_container

        self._close_active_log_stream()
        if container is None:
            self._cancel_event.set()
            return False

        try:
            self.force_kill_and_remove(container)
        finally:
            self._cancel_event.set()
            with self._lock:
                if self._active_container is container:
                    self._active_container = None
        return True

    def _record_log_line(
        self,
        line: str,
        logs: list[str],
        oom_flag: list[bool],
        on_log: Callable[[str], None] | None,
    ) -> None:
        with self._logs_lock:
            if _OOM_PATTERN.search(line):
                oom_flag[0] = True
            if len(logs) < MAX_RETAINED_LOGS:
                logs.append(line)
        if on_log is not None:
            on_log(line)

    def _stream_container_logs(
        self,
        container: Container,
        logs: list[str],
        oom_flag: list[bool],
        on_log: Callable[[str], None] | None,
    ) -> None:
        pending = ""
        stream: Any = None
        try:
            stream = container.logs(stream=True, follow=True, stdout=True, stderr=True)
            with self._lock:
                self._active_log_stream = stream
            for chunk in stream:
                pending += chunk.decode("utf-8", errors="replace").replace("\r\n", "\n")
                while "\n" in pending:
                    line, pending = pending.split("\n", 1)
                    self._record_log_line(line, logs, oom_flag, on_log)
        except (APIError, DockerException, RequestException, OSError, ValueError):
            pass
        finally:
            with self._lock:
                if self._active_log_stream is stream:
                    self._active_log_stream = None
            self._close_stream(stream)
            if pending:
                self._record_log_line(pending, logs, oom_flag, on_log)

    def run_container_lifecycle(
        self,
        *,
        create_kwargs: dict[str, Any],
        container_name: str,
        timeout_seconds: float,
        stage_label: str,
        on_log: Callable[[str], None] | None,
        failure_formatter: Callable[[int, list[str], bool], str] | None = None,
    ) -> ContainerOutcome:
        """Create, start, stream logs, enforce timeout/cancel, and guarantee container removal."""
        logs: list[str] = []
        oom_flag = [False]
        container: Container | None = None

        try:
            try:
                container = self.client.containers.create(**create_kwargs)
            except ImageNotFound:
                image_name = str(create_kwargs.get("image") or DEFAULT_IMAGE)
                pull_image_if_allowed(self.client, image_name, error_factory=RunnerError)
                try:
                    container = self.client.containers.create(**create_kwargs)
                except (DockerException, RequestException, OSError) as exc:
                    raise RunnerError(f"Failed to create Docker {stage_label} container: {exc}") from exc
            except (DockerException, RequestException, OSError) as exc:
                raise RunnerError(f"Failed to create Docker {stage_label} container: {exc}") from exc

            with self._lock:
                if self.is_cancelled():
                    # Return without calling force_kill_and_remove under _lock (non-reentrant);
                    # the outer finally block cleans up container outside _lock.
                    return ContainerOutcome(
                        "cancelled", None, [], False, f"Job cancelled before {stage_label} container start.", 0.0
                    )
                self._active_container = container

            try:
                container.start()
            except NotFound:
                if self.is_cancelled():
                    container = None
                    return ContainerOutcome(
                        "cancelled", None, [], False, f"Job cancelled before {stage_label} container start.", 0.0
                    )
                raise RunnerError(f"Container vanished before start: {container_name}")
            except (DockerException, RequestException, OSError) as exc:
                raise RunnerError(f"Failed to start Docker {stage_label} container: {exc}") from exc

            run_start = time.monotonic()
            log_thread = threading.Thread(
                target=self._stream_container_logs,
                args=(container, logs, oom_flag, on_log),
                daemon=True,
            )
            log_thread.start()

            wait_result: dict[str, object] = {}
            wait_done = threading.Event()

            def _wait_container() -> None:
                try:
                    assert container is not None
                    wait_result["res"] = container.wait()
                except (APIError, DockerException, RequestException) as exc:
                    wait_result["err"] = exc
                finally:
                    wait_done.set()

            wait_thread = threading.Thread(target=_wait_container, daemon=True)
            wait_thread.start()

            deadline = run_start + timeout_seconds
            timed_out = False
            cancelled = False
            while not wait_done.wait(timeout=0.1):
                if self.is_cancelled():
                    cancelled = True
                    break
                if time.monotonic() >= deadline:
                    timed_out = True
                    try:
                        self.force_kill_and_remove(container)
                    except RunnerError:
                        pass
                    break

            wait_thread.join(timeout=5.0)
            self._close_active_log_stream()
            log_thread.join(timeout=5.0)
            elapsed = round(time.monotonic() - run_start, 4)

            with self._logs_lock:
                logs_snapshot = list(logs)
                oom_detected = oom_flag[0]

            if cancelled or self.is_cancelled():
                return ContainerOutcome("cancelled", None, logs_snapshot, oom_detected, "Job terminated by kill-switch.", elapsed)
            if timed_out:
                err_to = f"{stage_label.capitalize()} exceeded execution timeout ({timeout_seconds:.1f}s)."
                return ContainerOutcome("timed_out", None, logs_snapshot, oom_detected, err_to, elapsed)
            if wait_result.get("err") is not None:
                err_wait = f"Docker daemon error while waiting for container: {wait_result['err']}"
                return ContainerOutcome("failed", None, logs_snapshot, oom_detected, err_wait, elapsed)

            res_payload = wait_result.get("res")
            exit_code = int(res_payload.get("StatusCode", -1)) if isinstance(res_payload, dict) else -1
            if exit_code == 0:
                return ContainerOutcome("completed", exit_code, logs_snapshot, oom_detected, None, elapsed)

            if failure_formatter is not None:
                err_msg = failure_formatter(exit_code, logs_snapshot, oom_detected)
            elif oom_detected:
                err_msg = "CUDA out of memory inside trainer container."
            else:
                err_msg = f"Container exited with status code {exit_code}."
            return ContainerOutcome("failed", exit_code, logs_snapshot, oom_detected, err_msg, elapsed)
        finally:
            if container is not None:
                try:
                    self.force_kill_and_remove(container)
                except (RunnerError, DockerException, RequestException, OSError):
                    pass
            with self._lock:
                self._active_container = None
