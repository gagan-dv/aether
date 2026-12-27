import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HomeView } from '../components/HomeView';
import {
  ClusterSyncProvider,
  type ClusterSyncAdapter,
} from '../context/ClusterSyncContext';
import type { JobDetail, User } from '../types/aether';
import type { ManagedWorkerStatus } from '../vite-env';

const TEST_USER: User = {
  id: 'u-1',
  name: 'Alice',
  email: 'alice@aether.dev',
  aether_id: 'AETH-ALIC-1234',
  node_label: 'alice-node',
  created_at: '2026-12-16T00:00:00Z',
};

const STOPPED_WORKER: ManagedWorkerStatus = {
  supported: true,
  running: false,
  state: 'stopped',
  pid: null,
  apiUrl: null,
  startedAt: null,
  exitCode: null,
  error: null,
  recentLogs: [],
};

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

function makeAdapter(): ClusterSyncAdapter {
  return {
    listJobs: vi.fn().mockResolvedValue({ sent_jobs: [], received_jobs: [] }),
    getJob: vi.fn().mockResolvedValue({} as JobDetail),
    getAllJobEvents: vi.fn().mockResolvedValue({ events: [] }),
    openJobLogStream: vi.fn(() => () => {}),
    respondToJob: vi.fn(),
    stopJob: vi.fn(),
    getAvailablePeerGpus: vi.fn().mockResolvedValue([]),
    getFriendsSnapshot: vi.fn().mockResolvedValue({
      friends: [],
      incoming_requests: [],
      outgoing_requests: [],
    }),
    getLocalWorkerState: vi.fn().mockResolvedValue({
      localGpu: {
        worker_id: null,
        gpu_name: 'No Local GPU Worker Registered',
        architecture: 'offline',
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
      },
      localWorker: null,
    }),
    toggleGpuSharing: vi.fn(),
  };
}

describe('HomeView managed worker toggle', () => {
  it('exposes Start Worker and Stop Worker buttons directly in HomeView', async () => {
    const onStart = vi.fn().mockResolvedValue(undefined);
    const onStop = vi.fn().mockResolvedValue(undefined);

    const { rerender } = render(
      <ClusterSyncProvider user={TEST_USER} adapter={makeAdapter()} pollIntervalMs={60_000}>
        <HomeView
          user={TEST_USER}
          managedWorkerStatus={STOPPED_WORKER}
          workerActionBusy={false}
          onStartManagedWorker={onStart}
          onStopManagedWorker={onStop}
          onSelectJob={vi.fn()}
          onNewJob={vi.fn()}
          onSubmitJobToWorker={vi.fn()}
          onOpenPeers={vi.fn()}
        />
      </ClusterSyncProvider>,
    );

    fireEvent.click(await screen.findByRole('button', { name: 'Start Worker' }));
    expect(onStart).toHaveBeenCalledTimes(1);

    rerender(
      <ClusterSyncProvider user={TEST_USER} adapter={makeAdapter()} pollIntervalMs={60_000}>
        <HomeView
          user={TEST_USER}
          managedWorkerStatus={{
            ...STOPPED_WORKER,
            running: true,
            state: 'running',
            pid: 4242,
            apiUrl: 'https://api.65.2.80.12.sslip.io',
          }}
          workerActionBusy={false}
          onStartManagedWorker={onStart}
          onStopManagedWorker={onStop}
          onSelectJob={vi.fn()}
          onNewJob={vi.fn()}
          onSubmitJobToWorker={vi.fn()}
          onOpenPeers={vi.fn()}
        />
      </ClusterSyncProvider>,
    );

    fireEvent.click(await screen.findByRole('button', { name: 'Stop Worker' }));
    expect(onStop).toHaveBeenCalledTimes(1);
  });
});
