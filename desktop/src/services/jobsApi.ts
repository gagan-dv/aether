import type {
  CreateJobPayload,
  CreateJobResponse,
  JobArchivePreview,
  JobDetail,
  JobEvent,
  JobEventsFeed,
  JobRespondDecision,
  JobsListSnapshot,
  JobStatus,
  JobStreamHandlers,
  JobSummary,
} from '../types/aether';
import { isPendingJobStatus } from '../utils/format';
import {
  ApiError,
  authorizedRequestJson,
  notifyUnauthorized,
  readStoredToken,
} from './apiClient';
import { getApiBaseUrl } from './config';
import { createJobLogStream } from './jobStream';

export function mergeJobsUnique(snapshot: JobsListSnapshot): JobSummary[] {
  const byId = new Map<string, JobSummary>();
  for (const item of [...snapshot.sent_jobs, ...snapshot.received_jobs]) {
    byId.set(item.job_id, item);
  }
  return Array.from(byId.values()).sort(
    (a, b) => Date.parse(b.created_at) - Date.parse(a.created_at),
  );
}

export function countPendingApprovals(snapshot: JobsListSnapshot): number {
  return snapshot.received_jobs.filter(
    (job) =>
      isPendingJobStatus(job.status) && job.approval_decision === 'pending',
  ).length;
}

const TERMINAL_JOB_STATUSES = new Set<JobStatus>([
  'completed',
  'failed',
  'rejected',
  'stopped',
]);

export function isTerminalJobStatus(status: JobStatus): boolean {
  return TERMINAL_JOB_STATUSES.has(status);
}

export const JOB_LIFECYCLE_EVENT_TYPES: ReadonlySet<string> = new Set([
  'job_created',
  'upload_verified',
  'upload_abandoned',
  'peer_approved',
  'approval_expired',
  'job_approved',
  'job_rejected',
  'job_claimed',
  'stop_requested',
  'kill_switch_stopped',
  'worker_lost',
  'rank_completed',
  'job_completed',
  'job_failed',
  'job_stopped',
]);

export const jobsApi = {
  /**
   * Lists sent and received training jobs via GET /api/v1/jobs.
   */
  async listJobs(): Promise<JobsListSnapshot> {
    return authorizedRequestJson<JobsListSnapshot>('/api/v1/jobs', {
      method: 'GET',
    });
  },

  /**
   * Fetches full job details, timings, and presigned output URLs via GET /api/v1/jobs/{id}.
   */
  async getJob(jobId: string, signal?: AbortSignal): Promise<JobDetail> {
    return authorizedRequestJson<JobDetail>(
      `/api/v1/jobs/${encodeURIComponent(jobId)}`,
      { method: 'GET', signal },
    );
  },

  /**
   * Inspects uploaded archive files, bounded text previews, and AST safety findings via GET /api/v1/jobs/{id}/preview.
   */
  async getJobPreview(
    jobId: string,
    signal?: AbortSignal,
  ): Promise<JobArchivePreview> {
    return authorizedRequestJson<JobArchivePreview>(
      `/api/v1/jobs/${encodeURIComponent(jobId)}/preview`,
      { method: 'GET', signal },
    );
  },

  /**
   * Creates a pending job and requests a presigned RustFS PUT upload URL via POST /api/v1/jobs.
   */
  async createJob(payload: CreateJobPayload): Promise<CreateJobResponse> {
    const cleanDatasetRef =
      typeof payload.dataset_reference === 'string'
        ? payload.dataset_reference.trim()
        : '';
    const mergedConfiguration: Record<string, unknown> = {
      ...payload.configuration,
      ...(cleanDatasetRef ? { dataset_reference: cleanDatasetRef } : {}),
    };
    const { dataset_reference: _omitTopLevel, ...rest } = payload;
    return authorizedRequestJson<CreateJobResponse>('/api/v1/jobs', {
      method: 'POST',
      body: JSON.stringify({
        ...rest,
        configuration: mergedConfiguration,
        ...(cleanDatasetRef ? { dataset_reference: cleanDatasetRef } : {}),
      }),
    });
  },

  /**
   * Uploads the job archive directly to RustFS via its presigned PUT URL (without Bearer headers).
   */
  async uploadJobArchive(uploadUrl: string, file: File | Blob): Promise<void> {
    let response: Response;
    try {
      response = await fetch(uploadUrl, {
        method: 'PUT',
        body: file,
      });
    } catch {
      throw new ApiError(
        'Direct upload to RustFS object storage failed. Verify RustFS CORS and network connectivity.',
        'STORAGE_UPLOAD_ERROR',
      );
    }

    if (!response.ok) {
      throw new ApiError(
        `Archive upload failed with storage status ${response.status}.`,
        `STORAGE_HTTP_${response.status}`,
      );
    }
  },

  /**
   * Verifies the uploaded archive SHA-256 on the backend via POST /api/v1/jobs/{id}/upload-complete.
   */
  async completeJobUpload(jobId: string): Promise<JobDetail> {
    return authorizedRequestJson<JobDetail>(
      `/api/v1/jobs/${encodeURIComponent(jobId)}/upload-complete`,
      { method: 'POST' },
    );
  },

  /**
   * Approves or rejects a pending incoming job (optionally scoped to one approval_id) via POST /api/v1/jobs/{id}/respond.
   */
  async respondToJob(
    jobId: string,
    decision: JobRespondDecision,
    options?: { approval_id?: string; worker_id?: string },
  ): Promise<JobDetail> {
    const body: Record<string, string> = { decision };
    if (options?.approval_id) {
      body.approval_id = options.approval_id;
    }
    if (options?.worker_id) {
      body.worker_id = options.worker_id;
    }
    return authorizedRequestJson<JobDetail>(
      `/api/v1/jobs/${encodeURIComponent(jobId)}/respond`,
      {
        method: 'POST',
        body: JSON.stringify(body),
      },
    );
  },

  /**
   * Stops a pending, approved, or running job via POST /api/v1/jobs/{id}/stop.
   */
  async stopJob(jobId: string): Promise<JobDetail> {
    return authorizedRequestJson<JobDetail>(
      `/api/v1/jobs/${encodeURIComponent(jobId)}/stop`,
      { method: 'POST' },
    );
  },

  /**
   * Fetches cursor-paginated log and lifecycle events via GET /api/v1/jobs/{id}/events.
   */
  async getJobEvents(
    jobId: string,
    afterEventId?: string,
    limit = 200,
    signal?: AbortSignal,
  ): Promise<JobEventsFeed> {
    const params = new URLSearchParams({ limit: String(limit) });
    if (afterEventId) {
      params.set('after_event_id', afterEventId);
    }
    return authorizedRequestJson<JobEventsFeed>(
      `/api/v1/jobs/${encodeURIComponent(jobId)}/events?${params.toString()}`,
      { method: 'GET', signal },
    );
  },

  /**
   * Pages cleanly through all available events beyond a cursor without dropping tail pages.
   */
  async getAllJobEvents(
    jobId: string,
    initialAfterEventId?: string,
    signal?: AbortSignal,
  ): Promise<{
    events: JobEvent[];
    job_status: JobStatus;
    next_after_event_id: string | null;
  }> {
    let cursor = initialAfterEventId;
    const collected: JobEvent[] = [];
    let latestStatus: JobStatus = 'pending';

    for (let page = 0; page < 40; page++) {
      const feed = await jobsApi.getJobEvents(jobId, cursor, 500, signal);
      latestStatus = feed.job_status;
      if (feed.events.length > 0) {
        collected.push(...feed.events);
      }
      cursor = feed.next_after_event_id ?? cursor;
      if (!feed.has_more || feed.events.length === 0 || signal?.aborted) {
        break;
      }
    }

    return {
      events: collected,
      job_status: latestStatus,
      next_after_event_id: cursor ?? null,
    };
  },

  /**
   * Downloads an artifact safely inside Electron via presigned GET fetch + temporary object URL.
   */
  async downloadJobArtifact(
    downloadUrl: string,
    filename: string,
    signal?: AbortSignal,
  ): Promise<void> {
    let response: Response;
    try {
      response = await fetch(downloadUrl, { method: 'GET', signal });
    } catch (error) {
      if (error instanceof DOMException && error.name === 'AbortError') {
        throw error;
      }
      throw new ApiError(
        'Unable to download artifact from RustFS storage.',
        'STORAGE_DOWNLOAD_ERROR',
      );
    }
    if (!response.ok) {
      throw new ApiError(
        `Artifact download failed with status ${response.status}.`,
        `STORAGE_HTTP_${response.status}`,
      );
    }

    const blob = await response.blob();
    if (signal?.aborted) {
      return;
    }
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
  },

  /**
   * Opens an authenticated WebSocket stream for live job events and status transitions
   * with paginated cursor backfill, auth close handling, and bounded exponential backoff.
   */
  openJobLogStream(
    jobId: string,
    handlers: JobStreamHandlers,
  ): () => void {
    return createJobLogStream(
      {
        getApiBaseUrl,
        readToken: readStoredToken,
        notifyUnauthorized,
        isTerminalStatus: isTerminalJobStatus,
        fetchAllEvents: (id, cursor, signal) =>
          jobsApi.getAllJobEvents(id, cursor, signal),
        isHttpAuthOrAccessError: (error) =>
          error instanceof ApiError
            ? { status: error.status, message: error.message }
            : null,
      },
      jobId,
      handlers,
    );
  },
};
