import type {
  LocalGpuTelemetry,
  LocalWorkerSummary,
  PeerAvailability,
  PeerGpu,
  PeerReachabilityResult,
  WorkerStatus,
} from '../types/aether';
import { formatVramGb } from '../utils/format';
import { authorizedRequestJson } from './apiClient';

interface BackendGpuDevice {
  gpu_id: string;
  worker_id: string;
  gpu_name: string;
  total_vram_mb: number;
  available_vram_mb: number;
  utilization_percent: number;
  temperature_c: number | null;
  compute_capability?: string | null;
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
  driver_version?: string | null;
  pytorch_version?: string | null;
  cuda_runtime_version?: string | null;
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
  listen_port?: number | null;
  cuda_version?: string | null;
  driver_version?: string | null;
  pytorch_version?: string | null;
  cuda_runtime_version?: string | null;
  compute_capability?: string | null;
}

interface BackendAvailablePeerGpusResponse {
  gpus: BackendAvailablePeerGpu[];
}

export interface LocalWorkerState {
  localGpu: LocalGpuTelemetry;
  localWorker: LocalWorkerSummary | null;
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
      ? `${formatVramGb(primaryGpu.total_vram_mb)} VRAM · ${worker.hostname}`
      : worker.hostname,
    worker_name: worker.worker_name,
    hostname: worker.hostname,
    advertised_host: worker.advertised_host ?? null,
    cuda_version: worker.cuda_version ?? 'CUDA --',
    driver_version: worker.driver_version ?? null,
    pytorch_version: worker.pytorch_version ?? null,
    cuda_runtime_version: worker.cuda_runtime_version ?? null,
    compute_capability: primaryGpu?.compute_capability ?? null,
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
  const primaryGpu = worker.gpus[0];
  return {
    worker_id: worker.worker_id,
    worker_name: worker.worker_name,
    hostname: worker.hostname,
    status: worker.status,
    sharing_enabled: worker.sharing_enabled,
    advertised_host: worker.advertised_host ?? null,
    ddp_interface: worker.ddp_interface ?? null,
    listen_port: worker.listen_port,
    gpu_name: primaryGpu?.gpu_name ?? null,
    total_vram_mb: primaryGpu?.total_vram_mb ?? null,
    available_vram_mb: primaryGpu?.available_vram_mb ?? null,
    cuda_version: worker.cuda_version ?? null,
    driver_version: worker.driver_version ?? null,
    pytorch_version: worker.pytorch_version ?? null,
    cuda_runtime_version: worker.cuda_runtime_version ?? null,
    compute_capability: primaryGpu?.compute_capability ?? null,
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
    listen_port: item.listen_port ?? null,
    cuda_version: item.cuda_version ?? null,
    driver_version: item.driver_version ?? null,
    pytorch_version: item.pytorch_version ?? null,
    cuda_runtime_version: item.cuda_runtime_version ?? null,
    compute_capability: item.compute_capability ?? null,
  };
}

function pickActiveWorker(response: BackendMyWorkersResponse): BackendWorker | null {
  return (
    response.workers.find((worker) => worker.status === 'online') ??
    response.workers[0] ??
    null
  );
}

function fetchMyWorkersRaw(): Promise<BackendMyWorkersResponse> {
  return authorizedRequestJson<BackendMyWorkersResponse>('/api/v1/workers/me', {
    method: 'GET',
  });
}

export interface MeshAuthKeyResponse {
  login_server: string;
  auth_key: string;
  expires_at: string;
}

export const workersApi = {
  /**
   * Requests a short-lived, single-use Headscale pre-auth key for silent mesh enrollment.
   */
  requestMeshAuthKey(): Promise<MeshAuthKeyResponse> {
    return authorizedRequestJson<MeshAuthKeyResponse>('/api/v1/mesh/auth-key', {
      method: 'POST',
    });
  },

  /**
   * Fetches the authenticated operator's active worker mapped to domain telemetry + summary.
   */
  async getLocalWorkerState(): Promise<LocalWorkerState> {
    const myWorkers = await fetchMyWorkersRaw();
    const activeWorker = pickActiveWorker(myWorkers);
    return {
      localGpu: toLocalGpuTelemetry(activeWorker),
      localWorker: toLocalWorkerSummary(activeWorker),
    };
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
   * Runs a pre-flight DDP TCP reachability probe against an authorized peer worker.
   */
  async checkPeerReachability(workerId: string): Promise<PeerReachabilityResult> {
    const startedAt = performance.now();
    const result = await authorizedRequestJson<PeerReachabilityResult>(
      `/api/v1/gpus/${encodeURIComponent(workerId)}/reachability`,
      { method: 'GET' },
    );
    const controlPlaneRttMs = Math.max(1, Math.round(performance.now() - startedAt));
    return {
      ...result,
      control_plane_rtt_ms: controlPlaneRttMs,
    };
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
