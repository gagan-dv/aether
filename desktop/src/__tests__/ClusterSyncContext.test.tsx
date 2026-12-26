import { act, cleanup, render } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  ClusterSyncProvider,
  useClusterSync,
  type ClusterSyncAdapter,
} from '../context/ClusterSyncContext';
import type { FriendsSnapshot, JobDetail, JobEvent, JobsListSnapshot, JobSummary, User } from '../types/aether';

const user: User = {
  id: 'u-bob',
  name: 'Bob',
  email: 'bob@aether.dev',
  aether_id: 'AETH-BOB1-1111',
  node_label: 'bob-node',
  created_at: '2026-12-16T00:00:00Z',
};

function makeJob(overrides: Partial<JobSummary> = {}): JobSummary {
  return {
    job_id: 'job-1',
    job_name: 'mnist-run',
    entry_file: 'train.py',
    training_mode: 'single',
    world_size: 1,
    ddp_backend: 'auto',
    master_addr: null,
    master_port: null,
    status: 'pending_approval',
    sender_user_id: 'u-alice',
    sender_name: 'Alice',
    sender_aether_id: 'AETH-ALIC-2222',
    approver_user_id: user.id,
    approver_name: user.name,
    approver_aether_id: user.aether_id,
    target_worker_id: 'w-bob',
    target_worker_name: 'bob-gpu',
    target_gpu_name: 'RTX 3050',
    approval_decision: 'pending',
    upload_verified: true,
    created_at: '2026-12-16T00:00:00Z',
    completed_at: null,
    ...overrides,
  };
}

let visibilityState: DocumentVisibilityState = 'visible';
const originalVisibility = Object.getOwnPropertyDescriptor(document, 'visibilityState');
const originalNotification = globalThis.Notification;

const createdNotifications: Array<{ title: string; body?: string; tag?: string; onclick: (() => void) | null }> = [];

class FakeNotification {
  static permission: NotificationPermission = 'granted';
  static requestPermission = vi.fn().mockResolvedValue('granted');
  onclick: (() => void) | null = null;
  constructor(title: string, options?: NotificationOptions) {
    const record = {
      title,
      body: options?.body,
      tag: options?.tag,
      onclick: null as (() => void) | null,
    };
    createdNotifications.push(record);
    Object.defineProperty(this, 'onclick', {
      get: () => record.onclick,
      set: (fn) => {
        record.onclick = fn;
      },
    });
  }
}

beforeEach(() => {
  vi.useFakeTimers();
  createdNotifications.length = 0;
  visibilityState = 'visible';
  Object.defineProperty(document, 'visibilityState', {
    configurable: true,
    get: () => visibilityState,
  });
  Object.defineProperty(globalThis, 'Notification', {
    configurable: true,
    writable: true,
    value: FakeNotification,
  });
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  if (originalVisibility) {
    Object.defineProperty(document, 'visibilityState', originalVisibility);
  }
  Object.defineProperty(globalThis, 'Notification', {
    configurable: true,
    writable: true,
    value: originalNotification,
  });
});

describe('ClusterSyncContext', () => {
  it('pauses polling while hidden, refreshes immediately on visible, and deduplicates native notifications', async () => {
    let snapshot: JobsListSnapshot = {
      sent_jobs: [
        makeJob({
          job_id: 'sent-old-done',
          job_name: 'already-done',
          status: 'completed',
          sender_user_id: user.id,
          approver_user_id: 'u-alice',
          approval_decision: 'approved',
        }),
        makeJob({
          job_id: 'sent-live',
          job_name: 'live-run',
          status: 'running',
          sender_user_id: user.id,
          approver_user_id: 'u-alice',
          approval_decision: 'approved',
        }),
      ],
      received_jobs: [
        makeJob({
          job_id: 'recv-initial',
          job_name: 'initial-pending',
          status: 'pending_approval',
        }),
      ],
    };

    let wsHandlers: { onEvent: (ev: JobEvent) => void } | null = null;

    const adapter: ClusterSyncAdapter = {
      listJobs: vi.fn(async () => snapshot),
      getJob: vi.fn(
        async (jobId: string): Promise<JobDetail> => ({
          ...makeJob({
            job_id: jobId,
            job_name: 'live-run',
            status: 'running',
            sender_user_id: user.id,
            approver_user_id: 'u-alice',
            approval_decision: 'approved',
          }),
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
          workers: [],
          artifacts: [],
        }),
      ),
      getAllJobEvents: vi.fn().mockResolvedValue({ events: [] }),
      openJobLogStream: vi.fn((_jobId, handlers) => {
        wsHandlers = handlers;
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

    const onOpenJob = vi.fn();
    let apiHandle: ReturnType<typeof useClusterSync> | null = null;

    function Probe() {
      apiHandle = useClusterSync();
      return null;
    }

    render(
      <ClusterSyncProvider
        user={user}
        adapter={adapter}
        onOpenJob={onOpenJob}
        pollIntervalMs={5000}
      >
        <Probe />
      </ClusterSyncProvider>,
    );

    // Flush initial load — existing pending and completed jobs must NOT notify.
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(createdNotifications).toHaveLength(0);
    const listCallsAfterInit = vi.mocked(adapter.listJobs).mock.calls.length;

    // Select running submitted job to connect WS.
    act(() => {
      apiHandle?.selectJob('sent-live');
    });
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(wsHandlers).not.toBeNull();

    // Hidden tab pauses background polling.
    visibilityState = 'hidden';
    act(() => {
      document.dispatchEvent(new Event('visibilitychange'));
    });
    await act(async () => {
      vi.advanceTimersByTime(15_000);
      await Promise.resolve();
    });
    expect(vi.mocked(adapter.listJobs).mock.calls.length).toBe(listCallsAfterInit);

    // New incoming approval + completed sent job arriving on visibility resume notify once each.
    snapshot = {
      sent_jobs: [
        snapshot.sent_jobs[0],
        makeJob({
          job_id: 'sent-live',
          job_name: 'live-run',
          status: 'completed',
          sender_user_id: user.id,
          approver_user_id: 'u-alice',
          approval_decision: 'approved',
        }),
      ],
      received_jobs: [
        snapshot.received_jobs[0],
        makeJob({
          job_id: 'recv-new',
          job_name: 'fresh-incoming',
          status: 'pending_approval',
        }),
      ],
    };

    // WS fires job_completed first, then replay of same event_id, then poll returns completed.
    act(() => {
      wsHandlers?.onEvent({
        event_id: 'ev-done-1',
        seq: 1,
        worker_id: 'w-a',
        worker_rank: 0,
        event_type: 'job_completed',
        message: 'Done',
        created_at: '2026-12-16T00:01:00Z',
      });
      wsHandlers?.onEvent({
        event_id: 'ev-done-1',
        seq: 1,
        worker_id: 'w-a',
        worker_rank: 0,
        event_type: 'job_completed',
        message: 'Done replay',
        created_at: '2026-12-16T00:01:00Z',
      });
    });

    expect(createdNotifications).toHaveLength(1);
    expect(createdNotifications[0].title).toBe('Job Completed');

    visibilityState = 'visible';
    await act(async () => {
      document.dispatchEvent(new Event('visibilitychange'));
      await Promise.resolve();
      await Promise.resolve();
    });

    // Only the new incoming approval notifies; sent-live completion is already deduped!
    expect(createdNotifications).toHaveLength(2);
    expect(createdNotifications[1].title).toBe('Job Awaiting Approval');
    expect(createdNotifications[1].body).toContain('fresh-incoming');

    // Clicking notification opens that job.
    createdNotifications[1].onclick?.();
    expect(onOpenJob).toHaveBeenCalledWith('recv-new');

    // Subsequent poll tick produces zero duplicate notifications.
    await act(async () => {
      vi.advanceTimersByTime(5000);
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(createdNotifications).toHaveLength(2);
  });

  it('clears isRefreshing on overlapping refreshPeers and surfaces GPU rejections', async () => {
    let resolveFirst!: () => void;
    let resolveSecond!: () => void;
    let friendsCall = 0;

    const adapter: ClusterSyncAdapter = {
      listJobs: vi.fn().mockResolvedValue({ sent_jobs: [], received_jobs: [] }),
      getJob: vi.fn().mockResolvedValue({} as JobDetail),
      getAllJobEvents: vi.fn().mockResolvedValue({ events: [] }),
      openJobLogStream: vi.fn(() => () => {}),
      respondToJob: vi.fn(),
      stopJob: vi.fn(),
      getAvailablePeerGpus: vi.fn().mockRejectedValue(new Error('GPU API down')),
      getFriendsSnapshot: vi.fn(
        () =>
          new Promise<FriendsSnapshot>((resolve) => {
            friendsCall += 1;
            const value: FriendsSnapshot = { friends: [], incoming_requests: [], outgoing_requests: [] };
            if (friendsCall === 2) resolveFirst = () => resolve(value);
            else if (friendsCall === 3) resolveSecond = () => resolve(value);
            else resolve(value);
          }),
      ),
      getLocalWorkerState: vi.fn().mockResolvedValue({
        localGpu: {
          worker_id: null,
          gpu_name: 'No GPU',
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

    let ctx!: ReturnType<typeof useClusterSync>;
    function Probe() {
      ctx = useClusterSync();
      return null;
    }

    render(
      <ClusterSyncProvider user={user} adapter={adapter} pollIntervalMs={60_000}>
        <Probe />
      </ClusterSyncProvider>,
    );

    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(ctx.peersError).toContain('GPU API down');

    // Overlapping manual refreshPeers (shows spinner) superseded by background refreshPeers.
    let manualPromise!: Promise<void>;
    let bgPromise!: Promise<void>;
    act(() => {
      manualPromise = ctx.refreshPeers({ showRefreshing: true });
      bgPromise = ctx.refreshPeers({ showRefreshing: false });
    });
    expect(ctx.isRefreshing).toBe(true);

    await act(async () => {
      resolveFirst();
      await manualPromise;
    });
    expect(ctx.isRefreshing).toBe(false);

    await act(async () => {
      resolveSecond();
      await bgPromise;
    });
    expect(ctx.isRefreshing).toBe(false);
  });

  it('prevents slow getJob poll from overwriting newer mutation or clearing jobActionError', async () => {
    let resolveSlowPoll!: (detail: JobDetail) => void;
    const baseDetail = (status: JobDetail['status']): JobDetail => ({
      ...makeJob({ job_id: 'job-race', status, sender_user_id: user.id }),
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
      workers: [],
      artifacts: [],
    });

    let getJobCall = 0;
    const adapter: ClusterSyncAdapter = {
      listJobs: vi.fn().mockResolvedValue({ sent_jobs: [makeJob({ job_id: 'job-race', status: 'running' })], received_jobs: [] }),
      getJob: vi.fn(() => {
        getJobCall += 1;
        if (getJobCall === 1) return Promise.resolve(baseDetail('running'));
        return new Promise<JobDetail>((resolve) => {
          resolveSlowPoll = resolve;
        });
      }),
      getAllJobEvents: vi.fn().mockResolvedValue({ events: [] }),
      openJobLogStream: vi.fn(() => () => {}),
      respondToJob: vi.fn(),
      stopJob: vi.fn()
        .mockResolvedValueOnce(baseDetail('stopped'))
        .mockRejectedValueOnce(new Error('Stop error persisted')),
      getAvailablePeerGpus: vi.fn().mockResolvedValue([]),
      getFriendsSnapshot: vi.fn().mockResolvedValue({ friends: [], incoming_requests: [], outgoing_requests: [] }),
      getLocalWorkerState: vi.fn().mockResolvedValue({
        localGpu: {
          worker_id: null,
          gpu_name: 'No GPU',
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

    let ctx!: ReturnType<typeof useClusterSync>;
    function Probe() {
      ctx = useClusterSync();
      return null;
    }

    render(
      <ClusterSyncProvider user={user} adapter={adapter} pollIntervalMs={60_000}>
        <Probe />
      </ClusterSyncProvider>,
    );

    act(() => ctx.selectJob('job-race'));
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(ctx.jobDetail?.status).toBe('running');

    // Start slow poll returning 'running', then stopJob succeeds -> 'stopped'.
    let slowPoll!: Promise<void>;
    act(() => {
      slowPoll = ctx.refreshSelectedJob();
    });
    await act(async () => {
      await ctx.stopJob('job-race');
    });
    expect(ctx.jobDetail?.status).toBe('stopped');

    // Slow poll resolves late; it MUST NOT regress status back to 'running'.
    await act(async () => {
      resolveSlowPoll(baseDetail('running'));
      await slowPoll;
    });
    expect(ctx.jobDetail?.status).toBe('stopped');

    // Trigger jobActionError, then run background refreshSelectedJob -> MUST NOT clear error.
    await act(async () => {
      await ctx.stopJob('job-race');
    });
    expect(ctx.jobActionError).toBe('Stop error persisted');

    act(() => {
      slowPoll = ctx.refreshSelectedJob();
    });
    await act(async () => {
      resolveSlowPoll(baseDetail('stopped'));
      await slowPoll;
    });
    expect(ctx.jobActionError).toBe('Stop error persisted');
  });
});
