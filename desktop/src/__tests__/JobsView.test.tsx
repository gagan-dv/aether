import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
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
    getMyWorkersRaw: vi.fn().mockResolvedValue({
      workers: [],
      heartbeat_timeout_seconds: 30,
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
});
