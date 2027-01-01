import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HomeView } from '../components/HomeView';
import {
  ClusterSyncProvider,
  type ClusterSyncAdapter,
} from '../context/ClusterSyncContext';
import type { JobDetail, User } from '../types/aether';
import type { GpuSetupStatus } from '../vite-env';

const TEST_USER: User = {
  id: 'u-1',
  name: 'Alice',
  email: 'alice@aether.dev',
  aether_id: 'AETH-ALIC-1234',
  node_label: 'alice-node',
  created_at: '2026-12-16T00:00:00Z',
};

const BASE_SETUP: GpuSetupStatus = {
  supported: true,
  running: false,
  state: 'idle',
  step: 0,
  totalSteps: 5,
  percent: 0,
  label: '',
  noGpuDetected: false,
  missingItems: [],
  checkOnly: false,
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

describe('HomeView Enable GPU Sharing bootstrap progress UI', () => {
  it('shows Enable GPU Sharing button, progress bar with cancel, retry on pkexec dismissal, and no-GPU warning', async () => {
    const onRun = vi.fn().mockResolvedValue(undefined);
    const onCancel = vi.fn().mockResolvedValue(undefined);

    const { rerender } = render(
      <ClusterSyncProvider user={TEST_USER} adapter={makeAdapter()} pollIntervalMs={60_000}>
        <HomeView
          user={TEST_USER}
          gpuSetupStatus={BASE_SETUP}
          onRunGpuSetup={onRun}
          onCancelGpuSetup={onCancel}
          onSelectJob={vi.fn()}
          onNewJob={vi.fn()}
          onSubmitJobToWorker={vi.fn()}
          onOpenPeers={vi.fn()}
        />
      </ClusterSyncProvider>,
    );

    fireEvent.click(await screen.findByRole('button', { name: 'Enable GPU Sharing' }));
    expect(onRun).toHaveBeenCalledTimes(1);

    rerender(
      <ClusterSyncProvider user={TEST_USER} adapter={makeAdapter()} pollIntervalMs={60_000}>
        <HomeView
          user={TEST_USER}
          gpuSetupStatus={{
            ...BASE_SETUP,
            running: true,
            state: 'running',
            step: 3,
            percent: 72,
            label: 'Configuring Docker NVIDIA runtime...',
          }}
          gpuSetupBusy
          onRunGpuSetup={onRun}
          onCancelGpuSetup={onCancel}
          onSelectJob={vi.fn()}
          onNewJob={vi.fn()}
          onSubmitJobToWorker={vi.fn()}
          onOpenPeers={vi.fn()}
        />
      </ClusterSyncProvider>,
    );

    const bar = screen.getByRole('progressbar', { name: 'GPU worker setup progress bar' });
    expect(bar.getAttribute('aria-valuenow')).toBe('72');
    expect(screen.getByText('Step 3/5 · Configuring Docker NVIDIA runtime...')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(onCancel).toHaveBeenCalledTimes(1);

    rerender(
      <ClusterSyncProvider user={TEST_USER} adapter={makeAdapter()} pollIntervalMs={60_000}>
        <HomeView
          user={TEST_USER}
          gpuSetupStatus={{
            ...BASE_SETUP,
            state: 'cancelled',
            percent: 0,
            label: 'Administrator authentication cancelled.',
            error: 'Administrator authentication was dismissed before setup could run.',
          }}
          onRunGpuSetup={onRun}
          onCancelGpuSetup={onCancel}
          onSelectJob={vi.fn()}
          onNewJob={vi.fn()}
          onSubmitJobToWorker={vi.fn()}
          onOpenPeers={vi.fn()}
        />
      </ClusterSyncProvider>,
    );

    expect(
      screen.getByText('Administrator authentication was dismissed before setup could run.'),
    ).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(onRun).toHaveBeenCalledTimes(2);

    rerender(
      <ClusterSyncProvider user={TEST_USER} adapter={makeAdapter()} pollIntervalMs={60_000}>
        <HomeView
          user={TEST_USER}
          gpuSetupStatus={{
            ...BASE_SETUP,
            state: 'skipped_no_gpu',
            percent: 100,
            noGpuDetected: true,
            label: 'No NVIDIA GPU detected; setup skipped cleanly.',
          }}
          onRunGpuSetup={onRun}
          onCancelGpuSetup={onCancel}
          onSelectJob={vi.fn()}
          onNewJob={vi.fn()}
          onSubmitJobToWorker={vi.fn()}
          onOpenPeers={vi.fn()}
        />
      </ClusterSyncProvider>,
    );

    expect(screen.getByText('No NVIDIA GPU detected')).toBeTruthy();
  });
});
