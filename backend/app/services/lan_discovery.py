"""Zero-dependency LAN UDP discovery responder plus optional zeroconf mDNS announcement."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
import ipaddress
import json
import logging
import socket

logger = logging.getLogger("aether.lan_discovery")

DISCOVERY_REQUEST_PREFIX = b"AETHER_DISCOVER"


class _UdpDiscoveryProtocol(asyncio.DatagramProtocol):
    """Reply to LAN broadcast probes with Aether control-plane metadata."""

    def __init__(self, *, api_port: int) -> None:
        self.api_port = api_port
        self.transport: asyncio.DatagramTransport | None = None
        self.hostname = socket.gethostname()

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if self.transport is None:
            return
        if not data.strip().startswith(DISCOVERY_REQUEST_PREFIX):
            return
        payload = json.dumps(
            {
                "service": "aether-control-plane",
                "port": self.api_port,
                "hostname": self.hostname,
                "version": "0.1.0",
            }
        ).encode("utf-8")
        with suppress(OSError):
            self.transport.sendto(payload, addr)


def _detect_local_ipv4_addresses() -> list[str]:
    ips: list[str] = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("192.0.2.1", 80))
            ip_str = sock.getsockname()[0]
            addr = ipaddress.ip_address(ip_str)
            if not addr.is_loopback:
                ips.append(str(addr))
    except OSError:
        pass
    if not ips:
        ips.append("127.0.0.1")
    return ips


async def start_lan_discovery(
    *,
    api_port: int,
    discovery_port: int,
) -> Callable[[], Awaitable[None]]:
    """Start non-blocking UDP broadcast responder (and optional zeroconf mDNS service)."""
    loop = asyncio.get_running_loop()
    udp_transport: asyncio.DatagramTransport | None = None

    sock: socket.socket | None = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            with suppress(OSError):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.bind(("0.0.0.0", discovery_port))
        sock.setblocking(False)
        udp_transport, _protocol = await loop.create_datagram_endpoint(
            lambda: _UdpDiscoveryProtocol(api_port=api_port),
            sock=sock,
        )
        logger.info("LAN UDP discovery responder active on udp://0.0.0.0:%s", discovery_port)
    except OSError as exc:
        if sock is not None and udp_transport is None:
            with suppress(OSError):
                sock.close()
        logger.debug("LAN UDP discovery responder unavailable on port %s: %s", discovery_port, exc)

    azc = None
    zc_info = None
    try:
        from zeroconf import ServiceInfo  # type: ignore[import-not-found]
        from zeroconf.asyncio import AsyncZeroconf  # type: ignore[import-not-found]

        local_ips = [socket.inet_aton(ip) for ip in _detect_local_ipv4_addresses()]
        safe_host = socket.gethostname().split(".")[0] or "aether"
        zc_info = ServiceInfo(
            "_aether._tcp.local.",
            f"Aether-{safe_host}._aether._tcp.local.",
            addresses=local_ips,
            port=api_port,
            properties={"service": "aether-control-plane", "version": "0.1.0"},
        )
        azc = AsyncZeroconf()
        await azc.async_register_service(zc_info)
        logger.info("Registered zeroconf mDNS service on port %s", api_port)
    except ImportError:
        pass
    except Exception as exc:  # noqa: BLE001 - optional LAN announcement must never crash startup
        logger.debug("Zeroconf registration skipped: %s", exc)
        azc = None
        zc_info = None

    async def _stop() -> None:
        if udp_transport is not None:
            udp_transport.close()
        if azc is not None and zc_info is not None:
            with suppress(Exception):
                await azc.async_unregister_service(zc_info)
            with suppress(Exception):
                await azc.async_close()

    return _stop
