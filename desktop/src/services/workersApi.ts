import type {
  LocalGpuTelemetry,
  LocalWorkerSummary,
  PeerAvailability,
  PeerGpu,
  WorkerStatus,
} from '../types/aether';
import { authorizedRequestJson } from './apiClient';

interface BackendGpuDevice {
  gpu_id: string;
  worker_id: string;
  gpu_name: string;
  total_vram_mb: number;
  available_vram_mb: number;
  utilization_percent: number;
  temperature_c: number | null;
  status: 'available' | 'busy' | 'offline';
}

export interface BackendWorker {
  worker_id: string;
  owner_user_id: string;
  worker_name: string;
  hostname: string;
  status: 'online' | 'offline';
  sharing_enabled: boolean;
  last_seen: string | null;
  cuda_version: string | null;
  listen_port: number | null;
  advertised_host: string | null;
  ddp_interface: string | null;
  gpus: BackendGpuDevice[];
}

export interface BackendMyWorkersResponse {
  workers: BackendWorker[];
  heartbeat_timeout_seconds: number;
}

interface BackendAvailablePeerGpu {
  owner_name: string;
  owner_aether_id: string;
  worker_id: string;
  worker_name: string;
  gpu_id: string;
  gpu_name: string;
  total_vram_mb: number;
  available_vram_mb: number;
  utilization_percent: number;
  status: 'available' | 'busy' | 'offline';
  last_seen: string;
  advertised_host?: string | null;
}

interface BackendAvailablePeerGpusResponse {
  gpus: BackendAvailablePeerGpu[];
}

function formatTotalVramGb(totalVramMb: number): string {
  const gb = totalVramMb / 1024;
  return Number.isInteger(gb) ? `${gb} GB VRAM` : `${gb.toFixed(1)} GB VRAM`;
}

function mapWorkerStatus(
  workerStatus: BackendWorker['status'],
  sharingEnabled: boolean,
  gpuStatus?: BackendGpuDevice['status'],
): WorkerStatus {
  if (workerStatus === 'offline') {
    return 'offline';
  }
  if (gpuStatus === 'busy') {
    return 'busy';
  }
  return sharingEnabled ? 'online_ready' : 'sharing_paused';
}

export function toLocalGpuTelemetry(worker: BackendWorker | null): LocalGpuTelemetry {
  if (!worker) {
    return {
      worker_id: null,
      gpu_name: 'No Local GPU Worker Registered',
      architecture: 'Start local worker agent for live NVML telemetry',
      worker_name: 'unregistered',
      hostname: null,
      advertised_host: null,
      cuda_version: 'NVML offline',
      available_vram_mb: 0,
      total_vram_mb: 0,
      utilization_percent: 0,
      temperature_c: null,
      sharing_enabled: false,
      worker_status: 'offline',
      listen_port: null,
    };
  }

  const primaryGpu = worker.gpus[0];
  return {
    worker_id: worker.worker_id,
    gpu_name: primaryGpu?.gpu_name ?? 'No NVIDIA GPU Reported',
    architecture: primaryGpu
      ? `${formatTotalVramGb(primaryGpu.total_vram_mb)} · ${worker.hostname}`
      : worker.hostname,
    worker_name: worker.worker_name,
    hostname: worker.hostname,
    advertised_host: worker.advertised_host ?? null,
    cuda_version: worker.cuda_version ?? 'CUDA --',
    available_vram_mb: primaryGpu?.available_vram_mb ?? 0,
    total_vram_mb: primaryGpu?.total_vram_mb ?? 0,
    utilization_percent: primaryGpu?.utilization_percent ?? 0,
    temperature_c: primaryGpu?.temperature_c ?? null,
    sharing_enabled: worker.sharing_enabled,
    worker_status: mapWorkerStatus(
      worker.status,
      worker.sharing_enabled,
      primaryGpu?.status,
    ),
    listen_port: worker.listen_port,
  };
}

export function toLocalWorkerSummary(worker: BackendWorker | null): LocalWorkerSummary | null {
  if (!worker) {
    return null;
  }
  return {
    worker_id: worker.worker_id,
    worker_name: worker.worker_name,
    hostname: worker.hostname,
    status: worker.status,
    sharing_enabled: worker.sharing_enabled,
    advertised_host: worker.advertised_host ?? null,
    ddp_interface: worker.ddp_interface ?? null,
    listen_port: worker.listen_port,
  };
}

function mapPeerAvailability(
  status: BackendAvailablePeerGpu['status'],
): PeerAvailability {
  if (status === 'available') return 'available';
  if (status === 'busy') return 'in_use';
  return 'offline';
}

function toPeerGpu(item: BackendAvailablePeerGpu): PeerGpu {
  return {
    id: item.gpu_id,
    worker_id: item.worker_id,
    worker_name: item.worker_name,
    owner_name: item.owner_name,
    owner_aether_id: item.owner_aether_id,
    gpu_name: item.gpu_name,
    free_vram_mb: item.available_vram_mb,
    total_vram_mb: item.total_vram_mb,
    utilization_percent: item.utilization_percent,
    availability: mapPeerAvailability(item.status),
    last_seen: item.last_seen,
    advertised_host: item.advertised_host ?? null,
  };
}

export function fetchMyWorkersRaw(): Promise<BackendMyWorkersResponse> {
  return authorizedRequestJson<BackendMyWorkersResponse>('/api/v1/workers/me', {
    method: 'GET',
  });
}

export const workersApi = {
  /**
   * Fetches the authenticated operator's active or most recent local worker via GET /api/v1/workers/me.
   */
  async getMyLocalWorker(): Promise<LocalWorkerSummary | null> {
    const myWorkers = await fetchMyWorkersRaw();
    const activeWorker =
      myWorkers.workers.find((worker) => worker.status === 'online') ??
      myWorkers.workers[0] ??
      null;
    return toLocalWorkerSummary(activeWorker);
  },

  /**
   * Lists available online friend GPUs via GET /api/v1/gpus/available.
   */
  async getAvailablePeerGpus(): Promise<PeerGpu[]> {
    const response =
      await authorizedRequestJson<BackendAvailablePeerGpusResponse>(
        '/api/v1/gpus/available',
        { method: 'GET' },
      );
    return response.gpus.map(toPeerGpu);
  },

  /**
   * Toggles the provider GPU sharing kill-switch via PATCH /api/v1/workers/{worker_id}/sharing.
   */
  async toggleGpuSharing(
    workerId: string,
    nextEnabled: boolean,
  ): Promise<LocalGpuTelemetry> {
    const updatedWorker = await authorizedRequestJson<BackendWorker>(
      `/api/v1/workers/${encodeURIComponent(workerId)}/sharing`,
      {
        method: 'PATCH',
        body: JSON.stringify({ sharing_enabled: nextEnabled }),
      },
    );
    return toLocalGpuTelemetry(updatedWorker);
  },
};
