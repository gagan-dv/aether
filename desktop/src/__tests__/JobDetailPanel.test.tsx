import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { JobDetailPanel } from '../components/JobDetailPanel';
import { jobsApi } from '../services/jobsApi';
import type { JobArchivePreview, JobDetail } from '../types/aether';
import { formatJobLogsExport } from '../workflows/jobPreview';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

function buildJob(overrides: Partial<JobDetail> = {}): JobDetail {
  return {
    job_id: 'job-123',
    job_name: 'mnist-ddp-run',
    entry_file: 'train.py',
    training_mode: 'single',
    world_size: 1,
    ddp_backend: 'auto',
    master_addr: null,
    master_port: null,
    status: 'pending',
    sender_user_id: 'user-sender',
    sender_name: 'Bob',
    sender_aether_id: 'AETH-BOB1-1111',
    approver_user_id: 'user-provider',
    approver_name: 'Alice',
    approver_aether_id: 'AETH-ALIC-2222',
    target_worker_id: 'worker-1',
    target_worker_name: 'alice-rtx3050',
    target_gpu_name: 'NVIDIA GeForce RTX 3050 Laptop GPU',
    approval_decision: 'pending',
    upload_verified: true,
    created_at: '2026-12-16T00:00:00Z',
    completed_at: null,
    requirements_file: 'requirements.txt',
    configuration: { epochs: 2 },
    runtime_metadata: { upload_verified: true },
    phase_timings: null,
    cuda_oom_detected: false,
    error_message: null,
    worker_rank: 0,
    approval: {
      approval_id: 'appr-1',
      worker_id: 'worker-1',
      worker_name: 'alice-rtx3050',
      approver_user_id: 'user-provider',
      approver_name: 'Alice',
      approver_aether_id: 'AETH-ALIC-2222',
      decision: 'pending',
      decided_at: null,
    },
    approvals: [
      {
        approval_id: 'appr-1',
        worker_id: 'worker-1',
        worker_name: 'alice-rtx3050',
        approver_user_id: 'user-provider',
        approver_name: 'Alice',
        approver_aether_id: 'AETH-ALIC-2222',
        decision: 'pending',
        decided_at: null,
      },
    ],
    worker_assignment: null,
    workers: [],
    artifacts: [],
    ...overrides,
  };
}

describe('JobDetailPanel pre-approval Code & Files inspector', () => {
  it('loads archive preview automatically for pending approval, displays AST Clean, switches files, and renders Approve/Reject below inspector', async () => {
    const cleanPreview: JobArchivePreview = {
      job_id: 'job-123',
      archive_filename: 'bundle.zip',
      total_files: 3,
      files: [
        { path: 'train.py', size_bytes: 512, is_text: true, is_entry_file: true },
        { path: 'requirements.txt', size_bytes: 32, is_text: true, is_entry_file: false },
        { path: 'weights.pt', size_bytes: 4096, is_text: false, is_entry_file: false },
      ],
      previews: {
        'train.py': "import torch\nprint('training started')\n",
        'requirements.txt': 'torch==2.6.0\ntorchvision\n',
      },
      truncated_files: [],
      safety_warnings: [],
    };

    const previewSpy = vi.spyOn(jobsApi, 'getJobPreview').mockResolvedValue(cleanPreview);
    const onApprove = vi.fn();

    render(
      <JobDetailPanel
        currentUserId="user-provider"
        job={buildJob()}
        events={[]}
        streamState="closed"
        isLoading={false}
        actionBusy={false}
        actionError={null}
        onApprove={onApprove}
        onReject={vi.fn()}
        onStop={vi.fn()}
        onDownloadArtifact={vi.fn().mockResolvedValue(undefined)}
      />,
    );

    expect(previewSpy).toHaveBeenCalledWith('job-123', expect.any(AbortSignal));

    await waitFor(() => {
      expect(screen.getByText('AST Clean')).toBeTruthy();
    });

    expect(screen.getByText('import torch')).toBeTruthy();
    expect(screen.getByText("print('training started')")).toBeTruthy();

    fireEvent.click(screen.getByRole('tab', { name: /requirements\.txt/i }));
    expect(screen.getByText('torch==2.6.0')).toBeTruthy();

    fireEvent.click(screen.getByRole('tab', { name: /weights\.pt/i }));
    expect(screen.getByText(/Binary or non-UTF-8 file/i)).toBeTruthy();

    const inspector = screen.getByRole('dialog');
    const approveBtn = screen.getByRole('button', { name: 'Approve' });
    const rejectBtn = screen.getByRole('button', { name: 'Reject' });
    expect(
      inspector.compareDocumentPosition(approveBtn) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    expect(rejectBtn).toBeTruthy();

    fireEvent.click(approveBtn);
    expect(onApprove).toHaveBeenCalledWith('job-123', 'appr-1');
  });

  it('displays amber Warning count and findings when AST warnings are detected', async () => {
    const warnedPreview: JobArchivePreview = {
      job_id: 'job-123',
      archive_filename: 'risk.zip',
      total_files: 1,
      files: [{ path: 'train.py', size_bytes: 120, is_text: true, is_entry_file: true }],
      previews: { 'train.py': 'import subprocess\neval("1+1")\n' },
      truncated_files: [],
      safety_warnings: [
        "train.py:1: Import of 'subprocess' is blocked by pre-flight policy.",
        "train.py:2: Dynamic execution builtin 'eval()' is blocked by pre-flight policy.",
      ],
    };

    vi.spyOn(jobsApi, 'getJobPreview').mockResolvedValue(warnedPreview);

    render(
      <JobDetailPanel
        currentUserId="user-provider"
        job={buildJob()}
        events={[]}
        streamState="closed"
        isLoading={false}
        actionBusy={false}
        actionError={null}
        onApprove={vi.fn()}
        onReject={vi.fn()}
        onStop={vi.fn()}
        onDownloadArtifact={vi.fn().mockResolvedValue(undefined)}
      />,
    );

    await waitFor(() => {
      expect(screen.getByText('2 Warnings')).toBeTruthy();
    });
    expect(
      screen.getByText("train.py:1: Import of 'subprocess' is blocked by pre-flight policy."),
    ).toBeTruthy();
    expect(screen.getByText('import subprocess')).toBeTruthy();
  });

  it('allows sender to open Code & Files inspector on demand via Inspect Code button', async () => {
    const previewSpy = vi.spyOn(jobsApi, 'getJobPreview').mockResolvedValue({
      job_id: 'job-456',
      archive_filename: 'src.zip',
      total_files: 1,
      files: [{ path: 'train.py', size_bytes: 64, is_text: true, is_entry_file: true }],
      previews: { 'train.py': "print('sender inspect')\n" },
      truncated_files: [],
      safety_warnings: [],
    } satisfies JobArchivePreview);

    render(
      <JobDetailPanel
        currentUserId="user-sender"
        job={buildJob({ job_id: 'job-456', status: 'running' })}
        events={[]}
        streamState="connected"
        isLoading={false}
        actionBusy={false}
        actionError={null}
        onApprove={vi.fn()}
        onReject={vi.fn()}
        onStop={vi.fn()}
        onDownloadArtifact={vi.fn().mockResolvedValue(undefined)}
      />,
    );

    expect(previewSpy).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Inspect Code' }));

    await waitFor(() => {
      expect(screen.getByText("print('sender inspect')")).toBeTruthy();
    });
    expect(previewSpy).toHaveBeenCalledWith('job-456', expect.any(AbortSignal));
  });

  it('exports timestamped rank logs via Download Logs (.txt) button', () => {
    const events = [
      {
        event_id: 'ev-2',
        seq: 2,
        worker_id: 'w-1',
        worker_rank: 1,
        event_type: 'log',
        message: 'epoch=2 loss=0.12',
        created_at: '2026-12-16T00:01:02Z',
      },
      {
        event_id: 'ev-1',
        seq: 1,
        worker_id: 'w-0',
        worker_rank: 0,
        event_type: 'job_claimed',
        message: 'Rank 0 started',
        created_at: '2026-12-16T00:01:00Z',
      },
    ];
    const job = buildJob({ job_id: 'job-export-1', status: 'completed' });
    const exported = formatJobLogsExport(job, events);
    expect(exported).toContain('Job: mnist-ddp-run (job-export-1)');
    expect(exported.indexOf('Rank 0 started')).toBeLessThan(
      exported.indexOf('epoch=2 loss=0.12'),
    );
    expect(exported).toContain('[R0] [CLAIMED] Rank 0 started');
    expect(exported).toContain('[R1] [OUT] epoch=2 loss=0.12');

    const createUrl = vi.fn(() => 'blob:mock-logs');
    const revokeUrl = vi.fn();
    vi.stubGlobal('URL', Object.assign(URL, { createObjectURL: createUrl, revokeObjectURL: revokeUrl }));
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});

    const { rerender } = render(
      <JobDetailPanel
        currentUserId="user-sender"
        job={job}
        events={[]}
        streamState="closed"
        isLoading={false}
        actionBusy={false}
        actionError={null}
        onApprove={vi.fn()}
        onReject={vi.fn()}
        onStop={vi.fn()}
        onDownloadArtifact={vi.fn().mockResolvedValue(undefined)}
      />,
    );
    expect(
      (screen.getByRole('button', { name: 'Download Logs (.txt)' }) as HTMLButtonElement).disabled,
    ).toBe(true);

    rerender(
      <JobDetailPanel
        currentUserId="user-sender"
        job={job}
        events={events}
        streamState="closed"
        isLoading={false}
        actionBusy={false}
        actionError={null}
        onApprove={vi.fn()}
        onReject={vi.fn()}
        onStop={vi.fn()}
        onDownloadArtifact={vi.fn().mockResolvedValue(undefined)}
      />,
    );
    fireEvent.click(screen.getByRole('button', { name: 'Download Logs (.txt)' }));
    expect(createUrl).toHaveBeenCalledTimes(1);
    expect(clickSpy).toHaveBeenCalledTimes(1);
    vi.unstubAllGlobals();
    clickSpy.mockRestore();
  });

  it('hides Stop Job from approvers on pending_approval, shows it to senders, and keeps Code & Files collapsed when no archive is uploaded', () => {
    const previewSpy = vi.spyOn(jobsApi, 'getJobPreview');
    render(
      <JobDetailPanel
        currentUserId="user-provider"
        job={buildJob({
          status: 'pending_approval',
          upload_verified: false,
          runtime_metadata: {},
          artifacts: [],
        })}
        events={[]}
        streamState="closed"
        isLoading={false}
        actionBusy={false}
        actionError={null}
        onApprove={vi.fn()}
        onReject={vi.fn()}
        onStop={vi.fn()}
        onDownloadArtifact={vi.fn().mockResolvedValue(undefined)}
      />,
    );

    expect(screen.queryByRole('button', { name: 'Stop Job' })).toBeNull();
    expect(screen.getAllByRole('button', { name: 'Approve' })).toHaveLength(1);
    expect(screen.getAllByRole('button', { name: 'Reject' })).toHaveLength(1);
    expect(screen.queryByLabelText('Pre-approval Code and Files Inspector')).toBeNull();
    expect(previewSpy).not.toHaveBeenCalled();

    // Sender viewing pending_approval can stop the queued job (matching backend STOPPABLE_JOB_STATUSES).
    cleanup();
    render(
      <JobDetailPanel
        currentUserId="user-sender"
        job={buildJob({
          status: 'pending_approval',
          upload_verified: false,
          runtime_metadata: {},
          artifacts: [],
        })}
        events={[]}
        streamState="closed"
        isLoading={false}
        actionBusy={false}
        actionError={null}
        onApprove={vi.fn()}
        onReject={vi.fn()}
        onStop={vi.fn()}
        onDownloadArtifact={vi.fn().mockResolvedValue(undefined)}
      />,
    );
    expect(screen.getByRole('button', { name: 'Stop Job' })).toBeTruthy();
  });

  it('renders full WORKER_LOST, ABANDONED, and EXPIRED event tags with proper failure/warn tones', () => {
    render(
      <JobDetailPanel
        currentUserId="user-sender"
        job={buildJob({ status: 'failed' })}
        events={[
          {
            event_id: 'ev-1',
            seq: 1,
            worker_id: 'w-1',
            worker_rank: 0,
            event_type: 'worker_lost',
            message: 'Worker connection lost mid-execution.',
            created_at: '2026-12-18T01:00:00Z',
          },
          {
            event_id: 'ev-2',
            seq: 2,
            worker_id: null,
            worker_rank: null,
            event_type: 'upload_abandoned',
            message: 'Upload abandoned.',
            created_at: '2026-12-18T01:00:01Z',
          },
          {
            event_id: 'ev-3',
            seq: 3,
            worker_id: null,
            worker_rank: null,
            event_type: 'approval_expired',
            message: 'Approval expired.',
            created_at: '2026-12-18T01:00:02Z',
          },
        ]}
        streamState="closed"
        isLoading={false}
        actionBusy={false}
        actionError={null}
        onApprove={vi.fn()}
        onReject={vi.fn()}
        onStop={vi.fn()}
        onDownloadArtifact={vi.fn().mockResolvedValue(undefined)}
      />,
    );

    const logEl = screen.getByRole('log');
    expect(within(logEl).getByText('Worker connection lost mid-execution.').closest('.console-line')?.className).toContain('is-error');
    expect(within(logEl).getByText('Upload abandoned.').closest('.console-line')?.className).toContain('is-error');
    expect(within(logEl).getByText('Approval expired.').closest('.console-line')?.className).toContain('is-warn');
    const alertBanner = screen.getByRole('alert');
    expect(within(alertBanner).getByText('Worker Connection Lost')).toBeTruthy();
    expect(
      within(alertBanner).getByText('Worker connection lost mid-execution.'),
    ).toBeTruthy();
  });

  it('surfaces clear diagnostic banners for rejected jobs and expired approvals', () => {
    const { rerender } = render(
      <JobDetailPanel
        currentUserId="user-sender"
        job={buildJob({ status: 'rejected', error_message: null })}
        events={[]}
        streamState="closed"
        isLoading={false}
        actionBusy={false}
        actionError={null}
        onApprove={vi.fn()}
        onReject={vi.fn()}
        onStop={vi.fn()}
        onDownloadArtifact={vi.fn().mockResolvedValue(undefined)}
      />,
    );
    const rejectedBanner = screen.getByRole('alert');
    expect(within(rejectedBanner).getByText('Job Rejected')).toBeTruthy();
    expect(
      within(rejectedBanner).getByText('A peer declined this training job.'),
    ).toBeTruthy();

    rerender(
      <JobDetailPanel
        currentUserId="user-sender"
        job={buildJob({ status: 'stopped', error_message: null })}
        events={[
          {
            event_id: 'ev-exp',
            seq: 1,
            worker_id: null,
            worker_rank: null,
            event_type: 'approval_expired',
            message: 'Approval window timed out after 30 minutes.',
            created_at: '2026-12-18T01:00:00Z',
          },
        ]}
        streamState="closed"
        isLoading={false}
        actionBusy={false}
        actionError={null}
        onApprove={vi.fn()}
        onReject={vi.fn()}
        onStop={vi.fn()}
        onDownloadArtifact={vi.fn().mockResolvedValue(undefined)}
      />,
    );
    const expiredBanner = screen.getByRole('alert');
    expect(within(expiredBanner).getByText('Approval Expired')).toBeTruthy();
    expect(
      within(expiredBanner).getByText('Approval window timed out after 30 minutes.'),
    ).toBeTruthy();
  });
});
