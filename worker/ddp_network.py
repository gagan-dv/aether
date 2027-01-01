"""Host interface discovery, PyTorch DDP environment construction, and NAT failure diagnostics."""

from __future__ import annotations

import ipaddress
import json
import logging
import re
import socket
import subprocess

logger = logging.getLogger("aether.ddp_network")

_DDP_NETWORK_ERROR_PATTERN = re.compile(
    r"(?:ddp_network_error|tcpstore|init_process_group|connect\s*timeout|"
    r"connection\s+refused|econnrefused|ehostunreach|enetunreach|"
    r"nccl.*(?:connect|socket|unhandled|timeout)|failed\s+to\s+connect\s+to\s+master)",
    re.IGNORECASE,
)
_VIRTUAL_IFACE_PREFIXES = ("docker", "br-", "veth", "virbr", "cni", "flannel", "tunl")


class RunnerError(RuntimeError):
    """Base error raised by the hardened Docker job runner."""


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
