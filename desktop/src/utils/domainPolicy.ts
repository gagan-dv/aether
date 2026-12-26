import type { JobApproval, JobDetail, JobStatus, JobSummary } from '../types/aether';
import { isPendingJobStatus } from './format';

export const AETHER_ID_REGEX = /^AETH-[A-Z0-9]{4}-[A-Z0-9]{4}$/;

export const MAX_DDP_WORKERS = 8;

export const STOPPABLE_JOB_STATUSES: ReadonlySet<JobStatus> = new Set([
  'pending',
  'pending_approval',
  'approved',
  'running',
]);

export function normalizeDatasetReference(raw: string | null | undefined): string {
  return typeof raw === 'string' ? raw.trim() : '';
}

export function isPendingIncomingApproval(job: JobSummary): boolean {
  return isPendingJobStatus(job.status) && job.approval_decision === 'pending';
}

export function getUserPendingApprovals(
  job: JobDetail | null | undefined,
  userId: string,
): { list: JobApproval[]; fallback: JobApproval | null } {
  if (!job || !isPendingJobStatus(job.status)) {
    return { list: [], fallback: null };
  }
  const list = (job.approvals ?? []).filter(
    (approval) =>
      approval.approver_user_id === userId && approval.decision === 'pending',
  );
  const fallback =
    list.length === 0 &&
    job.approver_user_id === userId &&
    job.approval?.decision === 'pending'
      ? job.approval
      : null;
  return { list, fallback };
}

export function isAwaitingUserApproval(
  job: JobDetail | null | undefined,
  userId: string,
): boolean {
  const { list, fallback } = getUserPendingApprovals(job, userId);
  return list.length > 0 || fallback !== null;
}
