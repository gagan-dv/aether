import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../services/apiClient';
import { createJobNotificationTracker } from '../sync/notifications';
import { appendOrMergeEvents } from '../sync/useSelectedJobStream';
import type { CreateJobResponse, JobDetail, JobEvent, JobSummary, PeerLookupResult } from '../types/aether';
import {
  fetchJobPreview,
  formatJobLogsExport,
  getEventTag,
  mapPreviewError,
} from '../workflows/jobPreview';
import {
  createJobSubmissionRunner,
  selectAvailablePeerDefaults,
  toggleDdpWorkerSelection,
  validateJobSubmission,
  type JobSubmissionInput,
} from '../workflows/jobSubmission';
import {
  createPeerLookupController,
  formatGpuLabel,
  formatPeerReachabilityBadge,
  probePeerReachability,
} from '../workflows/peersWorkflow';

function makeJobSummary(overrides: Partial<JobSummary> = {}): JobSummary {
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
    sender_user_id: 'u-sender',
    sender_name: 'Alice',
    sender_aether_id: 'AETH-ALIC-1111',
    approver_user_id: 'u-bob',
    approver_name: 'Bob',
    approver_aether_id: 'AETH-BOB1-2222',
    target_worker_id: 'w-1',
    target_worker_name: 'bob-gpu',
    target_gpu_name: 'RTX 4070',
    approval_decision: 'pending',
    upload_verified: true,
    created_at: '2026-12-21T00:00:00Z',
    completed_at: null,
    ...overrides,
  };
}

function makeJobDetail(overrides: Partial<JobDetail> = {}): JobDetail {
  return {
    ...makeJobSummary(),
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
    ...overrides,
  };
}

function makeSubmitInput(overrides: Partial<JobSubmissionInput> = {}): JobSubmissionInput {
  const file = new File([new Uint8Array([1, 2, 3])], 'bundle.zip', {
    type: 'application/zip',
  });
  return {
    trainingMode: 'single',
    ddpBackend: 'auto',
    targetWorkerId: 'w-1',
    selectedWorkerIds: [],
    jobName: 'ablation-01',
    entryFile: 'train.py',
    requirementsFile: '',
    datasetReference: '',
    minVramMb: '512',
    timeoutSeconds: '300',
    archiveFile: file,
    archiveSha256: null,
    ...overrides,
  };
}

beforeEach(() => {
  window.localStorage.clear();
});

afterEach(() => {
  window.localStorage.clear();
});

describe('jobSubmission workflow', () => {
  it('reuses draft job on upload retry without calling createJob twice', async () => {
    const created: CreateJobResponse = {
      job: makeJobDetail({ job_id: 'draft-1' }),
      upload_url: 'http://127.0.0.1:9000/upload-1',
      storage_key: 'jobs/draft-1/input/bundle.zip',
    };
    const createJob = vi.fn().mockResolvedValue(created);
    const uploadJobArchive = vi
      .fn()
      .mockRejectedValueOnce(new Error('transient upload failure'))
      .mockResolvedValueOnce(undefined);
    const completeJobUpload = vi.fn().mockResolvedValue(makeJobDetail({ job_id: 'draft-1', status: 'pending_approval' }));
    const hashBlob = vi.fn().mockResolvedValue('ab'.repeat(32));

    const runner = createJobSubmissionRunner(
      { createJob, uploadJobArchive, completeJobUpload },
      hashBlob,
    );

    const stages: string[] = [];
    const input = makeSubmitInput();

    await expect(
      runner.submit(input, {
        onStage: (s) => stages.push(s),
        onSha256: (sha) => {
          input.archiveSha256 = sha;
        },
      }),
    ).rejects.toThrow('transient upload failure');

    expect(stages).toEqual(['hashing', 'creating', 'uploading']);
    expect(createJob).toHaveBeenCalledTimes(1);
    expect(runner.getDraft()?.created.job.job_id).toBe('draft-1');

    // Retry reuses draft-1 without rehashing or recreating.
    stages.length = 0;
    const verified = await runner.submit(input, {
      onStage: (s) => stages.push(s),
      onSha256: () => {},
    });

    expect(verified.job_id).toBe('draft-1');
    expect(stages).toEqual(['uploading', 'verifying']);
    expect(hashBlob).toHaveBeenCalledTimes(1);
    expect(createJob).toHaveBeenCalledTimes(1);
    expect(uploadJobArchive).toHaveBeenCalledTimes(2);
    expect(completeJobUpload).toHaveBeenCalledWith('draft-1');
    expect(runner.getDraft()).toBeNull();
  });

  it('validates DDP worker bounds and defaults', () => {
    expect(
      validateJobSubmission(
        makeSubmitInput({ trainingMode: 'distributed', selectedWorkerIds: ['w-1'] }),
      ),
    ).toContain('at least 2');
    expect(
      validateJobSubmission(
        makeSubmitInput({
          trainingMode: 'distributed',
          selectedWorkerIds: Array.from({ length: 9 }, (_, i) => `w-${i}`),
        }),
      ),
    ).toContain('at most 8');
    expect(
      toggleDdpWorkerSelection(
        Array.from({ length: 8 }, (_, i) => `w-${i}`),
        'w-9',
      ).error,
    ).toContain('at most 8');
    expect(
      validateJobSubmission(makeSubmitInput({ entryFile: 'train.sh' })),
    ).toContain('.py');

    const defaults = selectAvailablePeerDefaults(
      [
        {
          id: 'g-1',
          worker_id: 'w-1',
          worker_name: 'gpu-1',
          owner_name: 'Alice',
          owner_aether_id: 'AETH-ALIC-1111',
          gpu_name: 'RTX 4070',
          free_vram_mb: 10000,
          total_vram_mb: 12288,
          utilization_percent: 0,
          availability: 'available',
          last_seen: '2026-12-21T00:00:00Z',
        },
        {
          id: 'g-2',
          worker_id: 'w-off',
          worker_name: 'gpu-off',
          owner_name: 'Bob',
          owner_aether_id: 'AETH-BOB1-2222',
          gpu_name: 'RTX 3050',
          free_vram_mb: 0,
          total_vram_mb: 4096,
          utilization_percent: 0,
          availability: 'offline',
          last_seen: '2026-12-21T00:00:00Z',
        },
      ],
      'w-1',
      '',
      [],
    );
    expect(defaults.available).toHaveLength(1);
    expect(defaults.targetWorkerId).toBe('w-1');
    expect(defaults.selectedWorkerIds).toEqual(['w-1']);
  });
});

describe('peersWorkflow', () => {
  it('discards stale lookup responses and rejects invalid or self IDs', async () => {
    let resolveFirst!: (val: PeerLookupResult) => void;
    let resolveSecond!: (val: PeerLookupResult) => void;

    const lookupPeerByAetherId = vi
      .fn()
      .mockImplementationOnce(
        () => new Promise<PeerLookupResult>((r) => { resolveFirst = r; }),
      )
      .mockImplementationOnce(
        () => new Promise<PeerLookupResult>((r) => { resolveSecond = r; }),
      );

    const controller = createPeerLookupController({ lookupPeerByAetherId });

    expect((await controller.lookup('bad-id', 'AETH-SELF-0001')).kind).toBe('invalid');
    expect((await controller.lookup('aeth-self-0001', 'AETH-SELF-0001')).kind).toBe('invalid');

    const p1 = controller.lookup('AETH-AAAA-1111', 'AETH-SELF-0001');
    const p2 = controller.lookup('AETH-BBBB-2222', 'AETH-SELF-0001');

    resolveSecond({
      peer: { id: '2', name: 'Bob', aether_id: 'AETH-BBBB-2222', node_label: 'bob-node' },
      relationship_status: 'none',
      friendship_id: null,
    });
    resolveFirst({
      peer: { id: '1', name: 'Alice', aether_id: 'AETH-AAAA-1111', node_label: 'alice-node' },
      relationship_status: 'friends',
      friendship_id: 'fr-1',
    });

    expect(await p1).toEqual({ kind: 'stale' });
    const secondOutcome = await p2;
    expect(secondOutcome.kind).toBe('ok');
    if (secondOutcome.kind === 'ok') {
      expect(secondOutcome.result.peer.aether_id).toBe('AETH-BBBB-2222');
    }
  });

  it('converts reachability probe failures to wan unreachable result and formats control-plane status', async () => {
    const failed = await probePeerReachability(
      { checkPeerReachability: vi.fn().mockRejectedValue(new Error('timeout')) },
      'w-99',
    );
    expect(failed).toMatchObject({
      worker_id: 'w-99',
      network_class: 'wan',
      reachable: false,
      probe_mode: 'unreachable',
    });

    expect(formatPeerReachabilityBadge(failed, 'ready', 'Direct')).toMatchObject({
      label: 'Control plane · Online',
      tone: 'info',
    });
    expect(formatPeerReachabilityBadge(failed, 'offline', 'Direct')).toMatchObject({
      label: 'Offline · No heartbeat',
      tone: 'fail',
    });
  });

  it('formats compact GPU labels with consistent GB VRAM availability', () => {
    expect(formatGpuLabel('NVIDIA GeForce RTX 4050 Laptop GPU', 6144, 5530)).toBe(
      'RTX 4050 Laptop · 5.4 / 6.0 GB free',
    );
    expect(formatGpuLabel('NVIDIA A100-SXM4-40GB GPU', 40960, 32768)).toBe(
      'A100-SXM4-40GB · 32.0 / 40.0 GB free',
    );
    expect(formatGpuLabel('AMD Radeon RX 7900 XTX GPU', 24576, 16384)).toBe(
      'RX 7900 XTX · 16.0 / 24.0 GB free',
    );
    expect(formatGpuLabel('NVIDIA GeForce RTX 3060', 12288, null)).toBe(
      'RTX 3060 · 12.0 GB',
    );
    expect(formatGpuLabel('NVIDIA GeForce RTX 4070', 0)).toBe('RTX 4070');
  });
});

describe('jobPreview workflow and sync helpers', () => {
  it('maps preview errors, handles abort, and formats logs', async () => {
    expect(mapPreviewError(new DOMException('aborted', 'AbortError'))).toBeNull();
    expect(
      mapPreviewError(new ApiError('missing', 'INPUT_ARCHIVE_NOT_READY', undefined, 409)),
    ).toContain('not uploaded yet');

    const controller = new AbortController();
    const outcome = await fetchJobPreview(
      async () => {
        controller.abort();
        throw new DOMException('aborted', 'AbortError');
      },
      'job-1',
      controller.signal,
    );
    expect(outcome).toEqual({ kind: 'aborted' });

    expect(getEventTag('worker_lost')).toEqual({ label: 'WORKER_LOST', tone: 'is-error' });
    const events: JobEvent[] = [
      {
        event_id: 'e-2',
        seq: 2,
        worker_id: 'w-0',
        worker_rank: 0,
        event_type: 'log',
        message: 'line 2',
        created_at: '2026-12-21T00:00:02Z',
      },
      {
        event_id: 'e-1',
        seq: 1,
        worker_id: 'w-0',
        worker_rank: 0,
        event_type: 'job_claimed',
        message: 'line 1',
        created_at: '2026-12-21T00:00:01Z',
      },
    ];
    expect(appendOrMergeEvents([events[1]], [events[0], events[1]]).map((e) => e.seq)).toEqual([1, 2]);
    const text = formatJobLogsExport(makeJobDetail(), events);
    expect(text.indexOf('line 1')).toBeLessThan(text.indexOf('line 2'));
  });

  it('seeds notification tracker on first snapshot and notifies only on new completions', () => {
    const sent: string[] = [];
    const tracker = createJobNotificationTracker('u-sender', vi.fn(), (title, body) => {
      sent.push(`${title}: ${body}`);
    });

    tracker.notifyForSnapshot({
      sent_jobs: [makeJobSummary({ job_id: 'done-0', status: 'completed' })],
      received_jobs: [makeJobSummary({ job_id: 'pend-0', status: 'pending_approval' })],
    });
    expect(sent).toEqual([]);

    tracker.notifyForSnapshot({
      sent_jobs: [makeJobSummary({ job_id: 'done-1', job_name: 'new-done', status: 'completed' })],
      received_jobs: [makeJobSummary({ job_id: 'pend-0', status: 'pending_approval' })],
    });
    expect(sent).toHaveLength(1);
    expect(sent[0]).toContain('new-done');
  });
});
