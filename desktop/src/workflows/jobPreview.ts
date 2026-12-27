import { ApiError } from '../services/apiClient';
import type {
  JobApproval,
  JobArchivePreview,
  JobDetail,
  JobEvent,
} from '../types/aether';
import { triggerBlobDownload } from '../utils/download';
import { getErrorMessage, isAbortError } from '../utils/errors';

const EVENT_TAG_LABELS: Record<string, string> = {
  log: 'OUT',
  job_created: 'CREATED',
  upload_verified: 'VERIFIED',
  peer_approved: 'PEER_OK',
  job_approved: 'APPROVED',
  job_rejected: 'REJECTED',
  job_claimed: 'CLAIMED',
  job_running: 'RUNNING',
  rank_completed: 'RANK_OK',
  job_completed: 'DONE',
  job_failed: 'FAILED',
  preflight_failed: 'PREFLIGHT',
  download_failed: 'DL_FAIL',
  upload_failed: 'UL_FAIL',
  runner_error: 'ERR',
  stop_requested: 'STOP_REQ',
  kill_switch_stopped: 'KILLSW',
  job_stopped: 'STOPPED',
  job_timed_out: 'TIMEOUT',
  worker_lost: 'WORKER_LOST',
  upload_abandoned: 'ABANDONED',
  approval_expired: 'EXPIRED',
};

const ERROR_EVENT_TYPES = new Set([
  'preflight_failed',
  'download_failed',
  'upload_failed',
  'runner_error',
  'job_failed',
  'job_rejected',
  'worker_lost',
  'upload_abandoned',
]);

const WARN_EVENT_TYPES = new Set([
  'stop_requested',
  'kill_switch_stopped',
  'job_stopped',
  'job_timed_out',
  'approval_expired',
]);

export function getEventTag(eventType: string): {
  label: string;
  tone: 'is-log' | 'is-lifecycle' | 'is-warn' | 'is-error';
} {
  const label = EVENT_TAG_LABELS[eventType] ?? eventType.toUpperCase();
  if (eventType === 'log') {
    return { label, tone: 'is-log' };
  }
  if (ERROR_EVENT_TYPES.has(eventType)) {
    return { label, tone: 'is-error' };
  }
  if (WARN_EVENT_TYPES.has(eventType)) {
    return { label, tone: 'is-warn' };
  }
  return { label, tone: 'is-lifecycle' };
}

export function getRankStatusMeta(
  workerStatus: string,
  approval?: JobApproval,
): {
  label: string;
  tone: 'is-sage' | 'is-indigo' | 'is-amber' | 'is-crimson' | 'is-neutral';
} {
  if (workerStatus === 'pending' && approval?.decision === 'approved') {
    return { label: 'Approved', tone: 'is-sage' };
  }
  switch (workerStatus) {
    case 'running':
      return { label: 'Running', tone: 'is-indigo' };
    case 'assigned':
      return { label: 'Assigned', tone: 'is-sage' };
    case 'completed':
      return { label: 'Completed', tone: 'is-sage' };
    case 'failed':
      return { label: 'Failed', tone: 'is-crimson' };
    case 'rejected':
      return { label: 'Rejected', tone: 'is-crimson' };
    case 'stopped':
      return { label: 'Stopped', tone: 'is-amber' };
    case 'cancelling':
      return { label: 'Stopping', tone: 'is-amber' };
    default:
      return { label: 'Pending', tone: 'is-amber' };
  }
}

export function sanitizeLogFilename(jobName: string, jobId: string): string {
  const slug =
    jobName
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, '-')
      .replace(/^-+|-+$/g, '')
      .slice(0, 48) || 'job';
  return `${slug}-${jobId.slice(0, 8)}-logs.txt`;
}

export function formatJobLogsExport(job: JobDetail, events: JobEvent[]): string {
  const headerLines = [
    'Aether Training Log Export',
    `Job: ${job.job_name} (${job.job_id})`,
    `Status: ${job.status}`,
    `Mode: ${job.training_mode}${
      job.training_mode === 'distributed'
        ? ` (world_size=${job.world_size}, backend=${job.ddp_backend})`
        : ''
    }`,
    `Entry File: ${job.entry_file}`,
    `Sender: ${job.sender_name} (${job.sender_aether_id})`,
    `Target: ${
      job.training_mode === 'distributed'
        ? `${job.world_size} workers`
        : `${job.target_worker_name ?? 'worker'} (${job.target_gpu_name ?? 'GPU'})`
    }`,
    `Exported At: ${new Date().toISOString()}`,
    `Events: ${events.length}`,
    '------------------------------------------------------------------------',
  ];

  const ordered = [...events].sort((a, b) => a.seq - b.seq);
  const bodyLines = ordered.map((ev) => {
    const rankTag =
      ev.worker_rank !== null && ev.worker_rank !== undefined
        ? `[R${ev.worker_rank}]`
        : '[SYS]';
    const tag = getEventTag(ev.event_type).label;
    return `${ev.created_at} ${rankTag} [${tag}] ${ev.message}`;
  });

  return [...headerLines, ...bodyLines].join('\n') + '\n';
}

export function exportJobLogs(job: JobDetail, events: JobEvent[]): void {
  const content = formatJobLogsExport(job, events);
  const blob = new Blob([content], { type: 'text/plain;charset=utf-8' });
  triggerBlobDownload(blob, sanitizeLogFilename(job.job_name, job.job_id));
}

export function mapPreviewError(error: unknown): string | null {
  if (isAbortError(error)) {
    return null;
  }
  if (error instanceof ApiError && error.code === 'INPUT_ARCHIVE_NOT_READY') {
    return 'Archive is not uploaded yet or was cleaned up.';
  }
  return getErrorMessage(error, 'Unable to load code preview.');
}

const FAILURE_EVENT_TYPES = new Set([
  'worker_lost',
  'download_failed',
  'upload_failed',
  'job_timed_out',
  'runner_error',
  'job_failed',
  'upload_abandoned',
]);

const REJECTION_EVENT_TYPES = new Set(['job_rejected', 'upload_abandoned']);

const STOP_EVENT_TYPES = new Set([
  'approval_expired',
  'worker_lost',
  'kill_switch_stopped',
  'stop_requested',
  'job_stopped',
]);

function findLatestEventMessage(
  events: JobEvent[],
  allowedTypes: ReadonlySet<string>,
): JobEvent | null {
  let match: JobEvent | null = null;
  for (const ev of events) {
    if (!allowedTypes.has(ev.event_type)) {
      continue;
    }
    if (!match || ev.seq >= match.seq) {
      match = ev;
    }
  }
  return match;
}

export function resolveJobDiagnostic(
  job: JobDetail,
  events: JobEvent[],
): { title: string; message: string } | null {
  const preflight = findLatestEventMessage(events, new Set(['preflight_failed']));
  if (job.cuda_oom_detected) {
    return {
      title: 'CUDA Out of Memory on Target GPU',
      message: job.error_message || 'GPU memory exhausted during training.',
    };
  }
  if (preflight) {
    return {
      title: 'Pre-flight AST Safety Filter Rejected Job',
      message: job.error_message || preflight.message,
    };
  }
  if (job.status === 'failed') {
    const workerLost = findLatestEventMessage(events, new Set(['worker_lost']));
    const timedOut = findLatestEventMessage(events, new Set(['job_timed_out']));
    const failureEvent =
      workerLost ?? timedOut ?? findLatestEventMessage(events, FAILURE_EVENT_TYPES);
    return {
      title: workerLost
        ? 'Worker Connection Lost'
        : timedOut
          ? 'Execution Timed Out'
          : 'Execution Failed',
      message:
        job.error_message || failureEvent?.message || 'Job exited with an error.',
    };
  }
  if (job.status === 'rejected') {
    const rejectEvent = findLatestEventMessage(events, REJECTION_EVENT_TYPES);
    return {
      title: 'Job Rejected',
      message:
        job.error_message ||
        rejectEvent?.message ||
        'A peer declined this training job.',
    };
  }
  if (job.status === 'stopped') {
    const expired = findLatestEventMessage(events, new Set(['approval_expired']));
    const workerLost = findLatestEventMessage(events, new Set(['worker_lost']));
    const stopEvent =
      expired ?? workerLost ?? findLatestEventMessage(events, STOP_EVENT_TYPES);
    const message = job.error_message || stopEvent?.message;
    if (message) {
      const title = expired
        ? 'Approval Expired'
        : workerLost
          ? 'Worker Connection Lost'
          : 'Job Stopped';
      return { title, message };
    }
  }
  return null;
}

export async function fetchJobPreview(
  fetcher: (jobId: string, signal?: AbortSignal) => Promise<JobArchivePreview>,
  jobId: string,
  signal: AbortSignal,
): Promise<{ kind: 'aborted' } | { kind: 'ok'; data: JobArchivePreview } | { kind: 'error'; message: string }> {
  try {
    const data = await fetcher(jobId, signal);
    if (signal.aborted) {
      return { kind: 'aborted' };
    }
    return { kind: 'ok', data };
  } catch (error) {
    if (signal.aborted) {
      return { kind: 'aborted' };
    }
    const message = mapPreviewError(error);
    return message === null ? { kind: 'aborted' } : { kind: 'error', message };
  }
}
