import type { JobStatus, JobSummary } from '../types/aether';
import { isPendingJobStatus } from './format';

export const AETHER_ID_REGEX = /^AETH-[A-Z0-9]{4}-[A-Z0-9]{4}$/;

export const MAX_DDP_WORKERS = 8;

export const STOPPABLE_JOB_STATUSES: ReadonlySet<JobStatus> = new Set([
  'pending',
  'pending_approval',
  'approved',
  'running',
]);

export function isPendingIncomingApproval(job: JobSummary): boolean {
  return isPendingJobStatus(job.status) && job.approval_decision === 'pending';
}

export function formatVramGb(mb: number): string {
  const gb = mb / 1024;
  return Number.isInteger(gb) ? `${gb} GB` : `${gb.toFixed(1)} GB`;
}

/**
 * Triggers a browser/Electron download from an in-memory Blob using a temporary object URL.
 */
export function triggerBlobDownload(blob: Blob, filename: string): void {
  const objectUrl = URL.createObjectURL(blob);
  try {
    const anchor = document.createElement('a');
    anchor.href = objectUrl;
    anchor.download = filename;
    anchor.style.display = 'none';
    document.body.appendChild(anchor);
    anchor.click();
    document.body.removeChild(anchor);
  } finally {
    window.setTimeout(() => URL.revokeObjectURL(objectUrl), 60_000);
  }
}
