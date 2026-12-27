from datetime import datetime
import ipaddress
import re
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

WorkerOnlineStatus = Literal["online", "offline"]
GpuDeviceStatus = Literal["available", "busy", "offline"]

_RFC1123_LABEL_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
_DDP_INTERFACE_RE = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")


def _validate_advertised_host(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("advertised_host must be a string.")
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("advertised_host cannot be blank.")
    if len(cleaned) > 255:
        raise ValueError("advertised_host must be at most 255 characters.")
    if "://" in cleaned or "%" in cleaned or any(ch.isspace() for ch in cleaned):
        raise ValueError(
            "advertised_host must be a bare IP address or RFC-1123 hostname without scheme, zone, or spaces."
        )
    try:
        ipaddress.ip_address(cleaned)
        return cleaned
    except ValueError:
        pass

    if len(cleaned) > 253 or ":" in cleaned or "/" in cleaned or "\\" in cleaned:
        raise ValueError("advertised_host must be a valid IPv4/IPv6 address or hostname without port or path.")
    labels = cleaned.split(".")
    if any(not _RFC1123_LABEL_RE.match(label) for label in labels):
        raise ValueError("advertised_host is not a valid IP address or RFC-1123 hostname.")
    if all(label.isdigit() for label in labels):
        raise ValueError("Invalid numeric host; expected valid IPv4 address or RFC-1123 hostname.")
    return cleaned


def _validate_ddp_interface(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("ddp_interface must be a string.")
    cleaned = value.strip()
    if not cleaned:
        return None
    if not _DDP_INTERFACE_RE.match(cleaned):
        raise ValueError(
            "ddp_interface may contain only alphanumeric characters and '._-:' (max 64 characters)."
        )
    return cleaned


class GpuDeviceRegisterInput(BaseModel):
    """GPU telemetry payload supplied during worker registration."""

    gpu_name: str = Field(min_length=1, max_length=160)
    total_vram_mb: int = Field(ge=0)
    available_vram_mb: int = Field(ge=0)
    utilization_percent: int = Field(ge=0, le=100)
    status: GpuDeviceStatus = "available"
    temperature_c: int | None = Field(default=None, ge=-20, le=150)
    compute_capability: str | None = Field(default=None, max_length=32)


class WorkerRegisterRequest(BaseModel):
    """Idempotent worker registration payload for the authenticated user."""

    worker_name: str = Field(min_length=1, max_length=120)
    hostname: str = Field(min_length=1, max_length=255)
    gpu_devices: list[GpuDeviceRegisterInput] = Field(default_factory=list)
    cuda_version: str | None = Field(default=None, max_length=64)
    driver_version: str | None = Field(default=None, max_length=64)
    pytorch_version: str | None = Field(default=None, max_length=64)
    cuda_runtime_version: str | None = Field(default=None, max_length=64)
    listen_port: int | None = Field(default=None, ge=1, le=65535)
    advertised_host: str | None = Field(default=None, max_length=255)
    ddp_interface: str | None = Field(default=None, max_length=64)
    mesh_capable: bool = False

    @field_validator("advertised_host", mode="before")
    @classmethod
    def validate_advertised_host(cls, value: object) -> str | None:
        return _validate_advertised_host(value)

    @field_validator("ddp_interface", mode="before")
    @classmethod
    def validate_ddp_interface(cls, value: object) -> str | None:
        return _validate_ddp_interface(value)


class GpuDeviceHeartbeatInput(BaseModel):
    """Per-GPU live telemetry reported in a worker heartbeat."""

    gpu_id: UUID | None = None
    gpu_name: str | None = Field(default=None, max_length=160)
    available_vram_mb: int = Field(ge=0)
    utilization_percent: int = Field(ge=0, le=100)
    status: GpuDeviceStatus = "available"
    temperature_c: int | None = Field(default=None, ge=-20, le=150)
    compute_capability: str | None = Field(default=None, max_length=32)


class WorkerHeartbeatRequest(BaseModel):
    """Periodic worker heartbeat updating online liveness and GPU telemetry."""

    gpu_devices: list[GpuDeviceHeartbeatInput] = Field(default_factory=list)
    status: WorkerOnlineStatus = "online"
    driver_version: str | None = Field(default=None, max_length=64)
    pytorch_version: str | None = Field(default=None, max_length=64)
    cuda_runtime_version: str | None = Field(default=None, max_length=64)
    advertised_host: str | None = Field(default=None, max_length=255)
    ddp_interface: str | None = Field(default=None, max_length=64)
    active_job_id: UUID | None = None

    @field_validator("advertised_host", mode="before")
    @classmethod
    def validate_advertised_host(cls, value: object) -> str | None:
        return _validate_advertised_host(value)

    @field_validator("ddp_interface", mode="before")
    @classmethod
    def validate_ddp_interface(cls, value: object) -> str | None:
        return _validate_ddp_interface(value)


class WorkerSharingUpdate(BaseModel):
    """Toggle payload for the provider GPU sharing kill-switch."""

    sharing_enabled: bool


class GpuDeviceResponse(BaseModel):
    """Serialized GPU device attached to a worker."""

    gpu_id: str
    worker_id: str
    gpu_name: str
    total_vram_mb: int
    available_vram_mb: int
    utilization_percent: int
    temperature_c: int | None = None
    compute_capability: str | None = None
    status: GpuDeviceStatus


class WorkerResponse(BaseModel):
    """Serialized worker record with computed liveness status and GPU devices."""

    worker_id: str
    owner_user_id: str
    worker_name: str
    hostname: str
    status: WorkerOnlineStatus
    sharing_enabled: bool
    last_seen: datetime | None
    cuda_version: str | None = None
    driver_version: str | None = None
    pytorch_version: str | None = None
    cuda_runtime_version: str | None = None
    listen_port: int | None = None
    advertised_host: str | None = None
    ddp_interface: str | None = None
    gpus: list[GpuDeviceResponse]


class WorkerRegisterResponse(WorkerResponse):
    """Worker registration response with optional ephemeral Headscale mesh credentials."""

    mesh_login_server: str | None = None
    mesh_auth_key: str | None = None


class WorkerHeartbeatResponse(BaseModel):
    """Heartbeat confirmation carrying authoritative sharing_enabled state."""

    worker_id: str
    status: WorkerOnlineStatus
    sharing_enabled: bool
    last_seen: datetime
    advertised_host: str | None = None
    ddp_interface: str | None = None
    cancelling_job_worker_ids: list[str] = Field(default_factory=list)
    cancelling_job_ids: list[str] = Field(default_factory=list)
    gpus: list[GpuDeviceResponse]


class MyWorkersResponse(BaseModel):
    """Workers owned by the authenticated user plus active timeout policy."""

    workers: list[WorkerResponse]
    heartbeat_timeout_seconds: int


class AvailablePeerGpuResponse(BaseModel):
    """Online, sharing-enabled GPU owned by an accepted trusted friend."""

    owner_name: str
    owner_aether_id: str
    worker_id: str
    worker_name: str
    gpu_id: str
    gpu_name: str
    total_vram_mb: int
    available_vram_mb: int
    utilization_percent: int
    status: GpuDeviceStatus
    last_seen: datetime
    advertised_host: str | None = None
    listen_port: int | None = None
    cuda_version: str | None = None
    driver_version: str | None = None
    pytorch_version: str | None = None
    cuda_runtime_version: str | None = None
    compute_capability: str | None = None


class AvailablePeerGpusResponse(BaseModel):
    """Available peer GPUs visible to the authenticated user."""

    gpus: list[AvailablePeerGpuResponse]


PeerNetworkClass = Literal["lan", "tailscale", "wan"]
PeerProbeMode = Literal["tcp_connect", "tcp_rst", "unreachable", "missing_host"]


class PeerReachabilityResponse(BaseModel):
    """Pre-flight TCP reachability and network classification for a trusted peer worker."""

    worker_id: str
    advertised_host: str | None = None
    listen_port: int | None = None
    network_class: PeerNetworkClass
    reachable: bool
    latency_ms: int | None = None
    probe_mode: PeerProbeMode
