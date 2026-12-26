import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { JobsView } from '../components/JobsView';
import {
  ClusterSyncProvider,
  type ClusterSyncAdapter,
} from '../context/ClusterSyncContext';
import type {
  JobDetail,
  JobsListSnapshot,
  JobStreamHandlers,
  JobSummary,
  User,
} from '../types/aether';

let capturedStreamCallbacks: JobStreamHandlers | null = null;
let adapter: ClusterSyncAdapter;

const user: User = {
  id: 'user-sender',
  name: 'Bob',
  email: 'bob@aether.dev',
  aether_id: 'AETH-BOB1-1111',
  node_label: 'bob-node',
  created_at: '2026-12-16T00:00:00Z',
};

const summary: JobSummary = {
  job_id: 'job-ddp-1',
  job_name: 'ddp-sync-test',
  entry_file: 'train.py',
  training_mode: 'distributed',
  world_size: 2,
  ddp_backend: 'gloo',
  master_addr: '100.64.0.10',
  master_port: 29500,
  status: 'running',
  sender_user_id: user.id,
  sender_name: 'Bob',
  sender_aether_id: user.aether_id,
  approver_user_id: 'user-a',
  approver_name: 'Alice',
  approver_aether_id: 'AETH-ALIC-2222',
  target_worker_id: 'w-0',
  target_worker_name: 'node-0',
  target_gpu_name: 'RTX 3050',
  approval_decision: 'approved',
  upload_verified: true,
  created_at: '2026-12-16T00:00:00Z',
  completed_at: null,
};

const detail: JobDetail = {
  ...summary,
  requirements_file: null,
  configuration: {},
  runtime_metadata: {},
  phase_timings: null,
  cuda_oom_detected: false,
  error_message: null,
  worker_rank: 0,
  approval: null,
  approvals: [],
  worker_assignment: null,
  workers: [
    {
      job_worker_id: 'jw-0',
      worker_id: 'w-0',
      worker_name: 'node-0',
      owner_user_id: 'user-a',
      owner_name: 'Alice',
      worker_rank: 0,
      status: 'running',
      started_at: '2026-12-16T00:00:02Z',
      finished_at: null,
      advertised_host: '100.64.0.10',
    },
    {
      job_worker_id: 'jw-1',
      worker_id: 'w-1',
      worker_name: 'node-1',
      owner_user_id: 'user-c',
      owner_name: 'Charlie',
      worker_rank: 1,
      status: 'assigned',
      started_at: null,
      finished_at: null,
      advertised_host: '100.64.0.11',
    },
  ],
  artifacts: [],
};

beforeEach(() => {
  capturedStreamCallbacks = null;
  vi.clearAllMocks();
  adapter = {
    listJobs: vi.fn<() => Promise<JobsListSnapshot>>().mockResolvedValue({
      sent_jobs: [summary],
      received_jobs: [],
    }),
    getJob: vi.fn<(jobId: string, signal?: AbortSignal) => Promise<JobDetail>>().mockResolvedValue(detail),
    getAllJobEvents: vi.fn().mockResolvedValue({ events: [] }),
    openJobLogStream: vi.fn((_jobId: string, callbacks: JobStreamHandlers) => {
      capturedStreamCallbacks = callbacks;
      callbacks.onConnectionChange?.('connected');
      return () => {};
    }),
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
});

afterEach(() => {
  cleanup();
});

describe('JobsView live Ranks and Refresh sync via ClusterSyncContext', () => {
  it('coalesces real backend lifecycle events with a trailing debounce, ignores plain logs, and refreshes immediately on click', async () => {
    const getJobMock = vi.mocked(adapter.getJob);
    const listJobsMock = vi.mocked(adapter.listJobs);

    render(
      <ClusterSyncProvider user={user} adapter={adapter} pollIntervalMs={60_000}>
        <JobsView
          user={user}
          requestedJobId="job-ddp-1"
          preselectedWorkerId={null}
          openSubmitOnMount={false}
          onConsumeIntent={vi.fn()}
          onNavigateToPeers={vi.fn()}
        />
      </ClusterSyncProvider>,
    );

    await waitFor(() => {
      expect(adapter.openJobLogStream).toHaveBeenCalledWith('job-ddp-1', expect.any(Object));
    });
    expect(capturedStreamCallbacks).not.toBeNull();
    const initialGetJobCalls = getJobMock.mock.calls.length;
    const initialListCalls = listJobsMock.mock.calls.length;

    // Plain log lines never trigger refreshes.
    act(() => {
      capturedStreamCallbacks?.onEvent?.({
        event_id: 'ev-1',
        seq: 1,
        worker_id: 'w-0',
        worker_rank: 0,
        event_type: 'log',
        message: 'step 1 loss=0.5',
        created_at: '2026-12-16T00:00:03Z',
      });
    });
    await new Promise((resolve) => setTimeout(resolve, 220));
    expect(getJobMock.mock.calls.length).toBe(initialGetJobCalls);
    expect(listJobsMock.mock.calls.length).toBe(initialListCalls);

    // Burst of real backend lifecycle events coalesces into a single debounced refresh.
    act(() => {
      capturedStreamCallbacks?.onEvent?.({
        event_id: 'ev-2',
        seq: 2,
        worker_id: 'w-0',
        worker_rank: 0,
        event_type: 'job_claimed',
        message: 'Rank 0 claimed',
        created_at: '2026-12-16T00:00:04Z',
      });
      capturedStreamCallbacks?.onEvent?.({
        event_id: 'ev-3',
        seq: 3,
        worker_id: 'w-1',
        worker_rank: 1,
        event_type: 'peer_approved',
        message: 'Peer approved',
        created_at: '2026-12-16T00:00:05Z',
      });
      capturedStreamCallbacks?.onEvent?.({
        event_id: 'ev-4',
        seq: 4,
        worker_id: 'w-1',
        worker_rank: 1,
        event_type: 'rank_completed',
        message: 'Rank 1 finished',
        created_at: '2026-12-16T00:00:06Z',
      });
    });
    expect(getJobMock.mock.calls.length).toBe(initialGetJobCalls);
    await waitFor(() => {
      expect(getJobMock.mock.calls.length).toBe(initialGetJobCalls + 1);
      expect(listJobsMock.mock.calls.length).toBe(initialListCalls + 1);
    });

    // Dead event strings previously in DETAIL_REFRESH_EVENT_TYPES do not trigger refreshes.
    act(() => {
      capturedStreamCallbacks?.onEvent?.({
        event_id: 'ev-5',
        seq: 5,
        worker_id: 'w-1',
        worker_rank: 1,
        event_type: 'job_started',
        message: 'Legacy non-existent event',
        created_at: '2026-12-16T00:00:07Z',
      });
    });
    await new Promise((resolve) => setTimeout(resolve, 220));
    expect(getJobMock.mock.calls.length).toBe(initialGetJobCalls + 1);

    // Top-right Refresh triggers both immediately.
    fireEvent.click(screen.getByRole('button', { name: 'Refresh training jobs' }));
    await waitFor(() => {
      expect(getJobMock.mock.calls.length).toBe(initialGetJobCalls + 2);
      expect(listJobsMock.mock.calls.length).toBe(initialListCalls + 2);
    });
  });

  it('filters jobs across All, Approval, Sent, and Hosted tabs with live counts, no duplicate top banner, and clean empty state', async () => {
    const submittedJob: JobSummary = {
      ...summary,
      job_id: 'job-submitted-1',
      job_name: 'my-submitted-run',
      status: 'completed',
      sender_user_id: user.id,
      approval_decision: 'approved',
    };
    const hostedPendingJob: JobSummary = {
      ...summary,
      job_id: 'job-hosted-pending',
      job_name: 'peer-pending-run',
      training_mode: 'single',
      world_size: 1,
      status: 'pending_approval',
      sender_user_id: 'user-a',
      sender_name: 'Alice',
      sender_aether_id: 'AETH-ALIC-2222',
      approver_user_id: user.id,
      approver_name: user.name,
      approver_aether_id: user.aether_id,
      target_worker_id: 'w-local',
      target_worker_name: 'bob-local-gpu',
      approval_decision: 'pending',
    };
    const hostedCompletedJob: JobSummary = {
      ...hostedPendingJob,
      job_id: 'job-hosted-done',
      job_name: 'peer-done-run',
      status: 'completed',
      approval_decision: 'approved',
    };

    const pendingApprovalEntry = {
      approval_id: 'appr-hosted-1',
      worker_id: 'w-local',
      worker_name: 'bob-local-gpu',
      approver_user_id: user.id,
      approver_name: user.name,
      approver_aether_id: user.aether_id,
      decision: 'pending' as const,
      decided_at: null,
    };

    const detailsById: Record<string, JobDetail> = {
      [submittedJob.job_id]: { ...detail, ...submittedJob, workers: [] },
      [hostedPendingJob.job_id]: {
        ...detail,
        ...hostedPendingJob,
        workers: [],
        approval: pendingApprovalEntry,
        approvals: [pendingApprovalEntry],
      },
      [hostedCompletedJob.job_id]: { ...detail, ...hostedCompletedJob, workers: [] },
    };

    adapter.listJobs = vi.fn().mockResolvedValue({
      sent_jobs: [submittedJob],
      received_jobs: [hostedPendingJob, hostedCompletedJob],
    });
    adapter.getJob = vi.fn(async (jobId: string) => detailsById[jobId]);

    render(
      <ClusterSyncProvider user={user} adapter={adapter} pollIntervalMs={60_000}>
        <JobsView
          user={user}
          requestedJobId={null}
          preselectedWorkerId={null}
          openSubmitOnMount={false}
          onConsumeIntent={vi.fn()}
          onNavigateToPeers={vi.fn()}
        />
      </ClusterSyncProvider>,
    );

    const allTab = await screen.findByRole('tab', { name: /All\s*3/ });
    const needsTab = screen.getByRole('tab', { name: /Approval\s*1/ });
    const submittedTab = screen.getByRole('tab', { name: /Sent\s*1/ });
    const hostedTab = screen.getByRole('tab', { name: /Hosted\s*2/ });

    expect(allTab.getAttribute('aria-selected')).toBe('true');
    expect(screen.queryByRole('region', { name: 'Needs approval inbox' })).toBeNull();
    await waitFor(() => {
      expect(screen.getAllByRole('button', { name: 'Approve' })).toHaveLength(1);
      expect(screen.getAllByRole('button', { name: 'Reject' })).toHaveLength(1);
    });

    const ledger = screen.getByRole('region', { name: 'Training job ledger' });

    // Switch to Sent tab -> shows only requester job and selects it.
    fireEvent.click(submittedTab);
    expect(submittedTab.getAttribute('aria-selected')).toBe('true');
    expect(within(ledger).getByRole('button', { name: /my-submitted-run/ })).toBeTruthy();
    expect(within(ledger).queryByRole('button', { name: /peer-done-run/ })).toBeNull();
    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'my-submitted-run' })).toBeTruthy();
    });

    // Switch to Hosted tab -> shows both hosted jobs.
    fireEvent.click(hostedTab);
    expect(hostedTab.getAttribute('aria-selected')).toBe('true');
    expect(within(ledger).getByRole('button', { name: /peer-pending-run/ })).toBeTruthy();
    expect(within(ledger).getByRole('button', { name: /peer-done-run/ })).toBeTruthy();
    expect(within(ledger).queryByRole('button', { name: /my-submitted-run/ })).toBeNull();

    // Switch to Approval tab -> shows only pending approval job without duplicate banner.
    fireEvent.click(needsTab);
    expect(needsTab.getAttribute('aria-selected')).toBe('true');
    expect(within(ledger).getByRole('button', { name: /peer-pending-run/ })).toBeTruthy();
    expect(within(ledger).queryByRole('button', { name: /peer-done-run/ })).toBeNull();
    expect(screen.queryByRole('region', { name: 'Needs approval inbox' })).toBeNull();

    // Empty Hosted tab stays cleanly on empty state without bouncing.
    cleanup();
    adapter.listJobs = vi.fn().mockResolvedValue({
      sent_jobs: [submittedJob],
      received_jobs: [],
    });
    render(
      <ClusterSyncProvider user={user} adapter={adapter} pollIntervalMs={60_000}>
        <JobsView
          user={user}
          requestedJobId={null}
          preselectedWorkerId={null}
          openSubmitOnMount={false}
          onConsumeIntent={vi.fn()}
          onNavigateToPeers={vi.fn()}
        />
      </ClusterSyncProvider>,
    );
    fireEvent.click(await screen.findByRole('tab', { name: /Hosted\s*0/ }));
    expect(screen.getByText('No hosted jobs yet')).toBeTruthy();
    expect(screen.getByText('Select a job')).toBeTruthy();
  });

  it('renders live GPU telemetry strip inside JobDetailPanel only for running/approved jobs', async () => {
    adapter.getLocalWorkerState = vi.fn().mockResolvedValue({
      localGpu: {
        worker_id: 'w-0',
        gpu_name: 'RTX 3050',
        architecture: '4 GB VRAM · host-0',
        worker_name: 'node-0',
        hostname: 'host-0',
        advertised_host: null,
        cuda_version: 'CUDA --',
        available_vram_mb: 2048,
        total_vram_mb: 4096,
        utilization_percent: 78,
        temperature_c: 64,
        sharing_enabled: true,
        worker_status: 'busy',
        listen_port: null,
      },
      localWorker: null,
    });
    adapter.getAvailablePeerGpus = vi.fn().mockResolvedValue([
      {
        id: 'pg-1',
        worker_id: 'w-1',
        worker_name: 'node-1',
        owner_name: 'Charlie',
        owner_aether_id: 'AETH-CHAR-3333',
        gpu_name: 'RTX 4070',
        free_vram_mb: 8192,
        total_vram_mb: 12288,
        utilization_percent: 55,
        availability: 'in_use',
        last_seen: '2026-12-16T00:00:05Z',
      },
    ]);

    render(
      <ClusterSyncProvider user={user} adapter={adapter} pollIntervalMs={60_000}>
        <JobsView
          user={user}
          requestedJobId="job-ddp-1"
          preselectedWorkerId={null}
          openSubmitOnMount={false}
          onConsumeIntent={vi.fn()}
          onNavigateToPeers={vi.fn()}
        />
      </ClusterSyncProvider>,
    );

    const strip = await screen.findByLabelText('Live GPU telemetry');
    expect(strip.textContent).toContain('VRAM 2,048 MB / 4,096 MB');
    expect(strip.textContent).toContain('Load 78%');
    expect(strip.textContent).toContain('Temp 64°C');
    expect(strip.textContent).toContain('VRAM 4,096 MB / 12,288 MB');
    expect(strip.textContent).toContain('Load 55%');

    // Completed jobs do not show the live GPU telemetry strip.
    cleanup();
    adapter.getJob = vi.fn().mockResolvedValue({ ...detail, status: 'completed' });
    render(
      <ClusterSyncProvider user={user} adapter={adapter} pollIntervalMs={60_000}>
        <JobsView
          user={user}
          requestedJobId="job-ddp-1"
          preselectedWorkerId={null}
          openSubmitOnMount={false}
          onConsumeIntent={vi.fn()}
          onNavigateToPeers={vi.fn()}
        />
      </ClusterSyncProvider>,
    );
    await screen.findByRole('heading', { name: 'ddp-sync-test' });
    expect(screen.queryByLabelText('Live GPU telemetry')).toBeNull();
  });
});
