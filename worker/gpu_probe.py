"""NVML GPU telemetry probe using nvidia-ml-py (pynvml)."""

from dataclasses import asdict, dataclass
import json
import sys
from typing import Literal

import pynvml

MIB_BYTES = 1024 * 1024
BUSY_UTILIZATION_THRESHOLD = 80


class GpuProbeError(RuntimeError):
    """Raised when NVML initialization fails or no NVIDIA GPU is available."""


@dataclass(frozen=True, slots=True)
class GpuTelemetry:
    """Point-in-time NVML telemetry snapshot for one physical NVIDIA GPU."""

    index: int
    gpu_name: str
    total_vram_mb: int
    available_vram_mb: int
    utilization_percent: int
    temperature_c: int | None
    status: Literal["available", "busy"]

    def to_register_payload(self) -> dict[str, object]:
        """Serialize GPU metrics for POST /api/v1/workers/register."""
        return {
            "gpu_name": self.gpu_name,
            "total_vram_mb": self.total_vram_mb,
            "available_vram_mb": self.available_vram_mb,
            "utilization_percent": self.utilization_percent,
            "temperature_c": self.temperature_c,
            "status": self.status,
        }

    def to_heartbeat_payload(self, gpu_id: str | None = None) -> dict[str, object]:
        """Serialize GPU metrics for POST /api/v1/workers/{worker_id}/heartbeat."""
        payload: dict[str, object] = {
            "gpu_name": self.gpu_name,
            "available_vram_mb": self.available_vram_mb,
            "utilization_percent": self.utilization_percent,
            "temperature_c": self.temperature_c,
            "status": self.status,
        }
        if gpu_id is not None:
            payload["gpu_id"] = gpu_id
        return payload


@dataclass(frozen=True, slots=True)
class GpuProbeResult:
    """Host CUDA driver string and all detected NVIDIA GPU telemetry snapshots."""

    cuda_version: str | None
    gpus: list[GpuTelemetry]


def _format_cuda_version(raw_version: int) -> str:
    major = raw_version // 1000
    minor = (raw_version % 1000) // 10
    return f"CUDA {major}.{minor}"


def _read_cuda_version() -> str | None:
    try:
        raw_version = int(pynvml.nvmlSystemGetCudaDriverVersion_v2())
    except pynvml.NVMLError:
        return None
    return _format_cuda_version(raw_version)


def _read_gpu_device(index: int) -> GpuTelemetry:
    handle = pynvml.nvmlDeviceGetHandleByIndex(index)
    raw_name = pynvml.nvmlDeviceGetName(handle)
    gpu_name = raw_name.decode("utf-8", errors="replace") if isinstance(raw_name, bytes) else str(raw_name)

    memory = pynvml.nvmlDeviceGetMemoryInfo(handle)
    total_vram_mb = max(0, int(memory.total // MIB_BYTES))
    available_vram_mb = max(0, min(total_vram_mb, int(memory.free // MIB_BYTES)))

    try:
        util = pynvml.nvmlDeviceGetUtilizationRates(handle)
        utilization_percent = max(0, min(100, int(util.gpu)))
    except pynvml.NVMLError:
        utilization_percent = 0

    try:
        temperature_c: int | None = int(pynvml.nvmlDeviceGetTemperature(handle, pynvml.NVML_TEMPERATURE_GPU))
    except pynvml.NVMLError:
        temperature_c = None

    status: Literal["available", "busy"] = (
        "busy" if utilization_percent >= BUSY_UTILIZATION_THRESHOLD else "available"
    )
    return GpuTelemetry(
        index=index,
        gpu_name=gpu_name.strip(),
        total_vram_mb=total_vram_mb,
        available_vram_mb=available_vram_mb,
        utilization_percent=utilization_percent,
        temperature_c=temperature_c,
        status=status,
    )


def probe_gpus() -> GpuProbeResult:
    """Read live GPU telemetry from NVML and cleanly shut down the NVML handle."""
    try:
        pynvml.nvmlInit()
    except pynvml.NVMLError as exc:
        raise GpuProbeError(
            f"No NVIDIA GPU or NVML driver detected ({exc}). "
            "Ensure NVIDIA drivers are installed and accessible."
        ) from exc

    try:
        device_count = int(pynvml.nvmlDeviceGetCount())
        if device_count <= 0:
            raise GpuProbeError("NVML initialized, but no NVIDIA GPU devices were found.")

        gpus = [_read_gpu_device(index) for index in range(device_count)]
        return GpuProbeResult(cuda_version=_read_cuda_version(), gpus=gpus)
    except pynvml.NVMLError as exc:
        raise GpuProbeError(f"Failed while reading NVIDIA GPU telemetry via NVML ({exc}).") from exc
    finally:
        try:
            pynvml.nvmlShutdown()
        except pynvml.NVMLError:
            pass


def main() -> int:
    """Print live NVML probe JSON to stdout or report an actionable error."""
    try:
        result = probe_gpus()
    except GpuProbeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(asdict(result), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
