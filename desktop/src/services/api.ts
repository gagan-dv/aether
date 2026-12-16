import type { HomeDashboardSnapshot } from '../types/aether';
import { ApiError, setUnauthorizedHandler } from './apiClient';
import { authAndPeersApi } from './authAndPeersApi';
import {
  DEFAULT_API_BASE_URL,
  getApiBaseUrl,
  resetApiBaseUrl,
  setApiBaseUrl,
  testServerHealth,
  type ServerHealthResult,
} from './config';
import {
  countPendingApprovals,
  isTerminalJobStatus,
  jobsApi,
  mergeJobsUnique,
} from './jobsApi';
import { fetchMyWorkersRaw, toLocalGpuTelemetry, workersApi } from './workersApi';

export {
  ApiError,
  DEFAULT_API_BASE_URL,
  countPendingApprovals,
  getApiBaseUrl,
  isTerminalJobStatus,
  mergeJobsUnique,
  resetApiBaseUrl,
  setApiBaseUrl,
  setUnauthorizedHandler,
  testServerHealth,
};
export type { ServerHealthResult };

export const api = {
  ...authAndPeersApi,
  ...workersApi,
  ...jobsApi,

  /**
   * Fetches local worker telemetry, friend GPUs, and live recent jobs for HomeView.
   */
  async getHomeDashboard(): Promise<HomeDashboardSnapshot> {
    const [myWorkers, availablePeers, jobsSnapshot] = await Promise.all([
      fetchMyWorkersRaw(),
      workersApi.getAvailablePeerGpus(),
      jobsApi.listJobs(),
    ]);

    const activeWorker =
      myWorkers.workers.find((worker) => worker.status === 'online') ??
      myWorkers.workers[0] ??
      null;

    return {
      local_gpu: toLocalGpuTelemetry(activeWorker),
      peer_gpus: availablePeers,
      recent_jobs: mergeJobsUnique(jobsSnapshot),
      pending_approval_count: countPendingApprovals(jobsSnapshot),
    };
  },
};
