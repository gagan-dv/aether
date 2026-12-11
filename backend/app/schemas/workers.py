from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

WorkerOnlineStatus = Literal["online", "offline"]
GpuDeviceStatus = Literal["available", "busy", "offline"]


class GpuDeviceRegisterInput(BaseModel):
    """GPU telemetry payload supplied during worker registration."""

    gpu_name: str = Field(min_length=1, max_length=160)
    total_vram_mb: int = Field(ge=0)
    available_vram_mb: int = Field(ge=0)
    utilization_percent: int = Field(ge=0, le=100)
    status: GpuDeviceStatus = "available"
    temperature_c: int | None = Field(default=None, ge=-20, le=150)


class WorkerRegisterRequest(BaseModel):
    """Idempotent worker registration payload for the authenticated user."""

    worker_name: str = Field(min_length=1, max_length=120)
    hostname: str = Field(min_length=1, max_length=255)
    gpu_devices: list[GpuDeviceRegisterInput] = Field(default_factory=list)
    cuda_version: str | None = Field(default=None, max_length=64)
    listen_port: int | None = Field(default=None, ge=1, le=65535)


class GpuDeviceHeartbeatInput(BaseModel):
    """Per-GPU live telemetry reported in a worker heartbeat."""

    gpu_id: UUID | None = None
    gpu_name: str | None = Field(default=None, max_length=160)
    available_vram_mb: int = Field(ge=0)
    utilization_percent: int = Field(ge=0, le=100)
    status: GpuDeviceStatus = "available"
    temperature_c: int | None = Field(default=None, ge=-20, le=150)


class WorkerHeartbeatRequest(BaseModel):
    """Periodic worker heartbeat updating online liveness and GPU telemetry."""

    gpu_devices: list[GpuDeviceHeartbeatInput] = Field(default_factory=list)
    status: WorkerOnlineStatus = "online"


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
    listen_port: int | None = None
    gpus: list[GpuDeviceResponse]


class WorkerHeartbeatResponse(BaseModel):
    """Heartbeat confirmation carrying authoritative sharing_enabled state."""

    worker_id: str
    status: WorkerOnlineStatus
    sharing_enabled: bool
    last_seen: datetime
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


class AvailablePeerGpusResponse(BaseModel):
    """Available peer GPUs visible to the authenticated user."""

    gpus: list[AvailablePeerGpuResponse]
