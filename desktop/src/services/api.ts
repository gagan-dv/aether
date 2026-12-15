import type {
  ApiFieldValidation,
  AuthResponse,
  CreateJobPayload,
  CreateJobResponse,
  FriendActionResult,
  FriendListResponse,
  FriendRelationshipStatus,
  FriendRequestDecision,
  FriendRequestRecord,
  FriendSearchResult,
  FriendsSnapshot,
  FriendSummary,
  HomeDashboardSnapshot,
  JobArchivePreview,
  JobDetail,
  JobEvent,
  JobEventsFeed,
  JobRespondDecision,
  JobsListSnapshot,
  JobStatus,
  JobStreamHandlers,
  JobSummary,
  LocalGpuTelemetry,
  LocalWorkerSummary,
  LoginPayload,
  PeerAvailability,
  PeerGpu,
  PeerLookupResult,
  PeerRelationshipStatus,
  RegisterPayload,
  SendFriendRequestPayload,
  TrustedFriend,
  User,
  WorkerStatus,
} from '../types/aether';
import { isPendingJobStatus } from '../utils/format';
import {
  DEFAULT_API_BASE_URL,
  getApiBaseUrl,
  resetApiBaseUrl,
  setApiBaseUrl,
  testServerHealth,
  type ServerHealthResult,
} from './config';
import { createJobLogStream } from './jobStream';

export {
  DEFAULT_API_BASE_URL,
  getApiBaseUrl,
  resetApiBaseUrl,
  setApiBaseUrl,
  testServerHealth,
};
export type { ServerHealthResult };

type FormField = NonNullable<ApiFieldValidation['field']>;

const VALID_FORM_FIELDS = new Set<string>([
  'name',
  'email',
  'password',
  'confirmPassword',
  'aether_id',
  'job_name',
  'target_worker_id',
  'target_worker_ids',
  'training_mode',
  'ddp_backend',
  'entry_file',
  'requirements_file',
  'archive_filename',
]);

/**
 * Typed service error carrying optional field attribution for inline form feedback.
 */
export class ApiError extends Error {
  readonly code: string;
  readonly field?: FormField;
  readonly status?: number;

  constructor(
    message: string,
    code = 'API_ERROR',
    field?: FormField,
    status?: number,
  ) {
    super(message);
    this.name = 'ApiError';
    this.code = code;
    this.field = field;
    this.status = status;
  }
}

interface BackendAuthResponse {
  user: User;
  access_token: string;
  token_type?: string;
}

interface BackendErrorDetailItem {
  loc?: Array<string | number>;
  msg?: string;
}

interface BackendErrorPayload {
  detail?: string | BackendErrorDetailItem[];
  code?: string;
  field?: string;
}

const TOKEN_STORAGE_KEY = 'aether.desktop.token.v1';

let inMemoryToken: string | null = null;
let unauthorizedHandler: (() => void) | null = null;
let unauthorizedNotified = false;

/**
 * Registers a callback triggered when an authenticated API or WS session receives 401/4401.
 */
export function setUnauthorizedHandler(
  handler: (() => void) | null,
): () => void {
  unauthorizedHandler = handler;
  return () => {
    if (unauthorizedHandler === handler) {
      unauthorizedHandler = null;
    }
  };
}

function notifyUnauthorized(): void {
  persistToken(null);
  if (!unauthorizedNotified) {
    unauthorizedNotified = true;
    unauthorizedHandler?.();
  }
}

function readStoredToken(): string | null {
  if (inMemoryToken) {
    return inMemoryToken;
  }
  try {
    const raw = window.localStorage.getItem(TOKEN_STORAGE_KEY);
    if (raw) {
      inMemoryToken = raw;
      return raw;
    }
  } catch {
    // Ignore storage access failures; fall back to in-memory token.
  }
  return null;
}

function persistToken(token: string | null): void {
  inMemoryToken = token;
  if (token) {
    unauthorizedNotified = false;
  }
  try {
    if (token) {
      window.localStorage.setItem(TOKEN_STORAGE_KEY, token);
    } else {
      window.localStorage.removeItem(TOKEN_STORAGE_KEY);
    }
  } catch {
    // Token remains stored in memory when storage is restricted.
  }
}

function toFieldKey(rawField?: string): FormField | undefined {
  return rawField && VALID_FORM_FIELDS.has(rawField)
    ? (rawField as FormField)
    : undefined;
}

function parseErrorPayload(
  payload: BackendErrorPayload | null,
  status: number,
): ApiError {
  if (payload && Array.isArray(payload.detail) && payload.detail.length > 0) {
    const first = payload.detail[0];
    const locField = first.loc?.[first.loc.length - 1];
    return new ApiError(
      first.msg ?? 'Validation failed.',
      'VALIDATION_ERROR',
      typeof locField === 'string' ? toFieldKey(locField) : undefined,
      status,
    );
  }

  if (payload && typeof payload.detail === 'string') {
    return new ApiError(
      payload.detail,
      payload.code ?? `HTTP_${status}`,
      toFieldKey(payload.field),
      status,
    );
  }

  return new ApiError(
    `Request failed with status ${status}.`,
    `HTTP_${status}`,
    undefined,
    status,
  );
}

async function requestJson<T>(
  path: string,
  options: RequestInit = {},
): Promise<T> {
  const headers = new Headers(options.headers);
  if (options.body && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json');
  }

  let response: Response;
  try {
    response = await fetch(`${getApiBaseUrl()}${path}`, {
      ...options,
      headers,
    });
  } catch {
    throw new ApiError(
      'Unable to reach Aether backend. Ensure the API server is running.',
      'NETWORK_ERROR',
    );
  }

  let body: unknown = null;
  const contentType = response.headers.get('content-type') ?? '';
  if (contentType.includes('application/json')) {
    try {
      body = await response.json();
    } catch {
      body = null;
    }
  }

  if (!response.ok) {
    throw parseErrorPayload(
      (body && typeof body === 'object' ? body : null) as BackendErrorPayload | null,
      response.status,
    );
  }

  return body as T;
}

async function authorizedRequestJson<T>(
  path: string,
  options: RequestInit = {},
): Promise<T> {
  const token = readStoredToken();
  if (!token) {
    notifyUnauthorized();
    throw new ApiError('Session expired. Sign in again.', 'NOT_AUTHENTICATED', undefined, 401);
  }

  const headers = new Headers(options.headers);
  headers.set('Authorization', `Bearer ${token}`);
  try {
    return await requestJson<T>(path, {
      ...options,
      headers,
    });
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) {
      notifyUnauthorized();
    }
    throw error;
  }
}

interface BackendGpuDevice {
  gpu_id: string;
  worker_id: string;
  gpu_name: string;
  total_vram_mb: number;
  available_vram_mb: number;
  utilization_percent: number;
  temperature_c: number | null;
  status: 'available' | 'busy' | 'offline';
}

interface BackendWorker {
  worker_id: string;
  owner_user_id: string;
  worker_name: string;
  hostname: string;
  status: 'online' | 'offline';
  sharing_enabled: boolean;
  last_seen: string | null;
  cuda_version: string | null;
  listen_port: number | null;
  advertised_host: string | null;
  ddp_interface: string | null;
  gpus: BackendGpuDevice[];
}

interface BackendMyWorkersResponse {
  workers: BackendWorker[];
  heartbeat_timeout_seconds: number;
}

interface BackendAvailablePeerGpu {
  owner_name: string;
  owner_aether_id: string;
  worker_id: string;
  worker_name: string;
  gpu_id: string;
  gpu_name: string;
  total_vram_mb: number;
  available_vram_mb: number;
  utilization_percent: number;
  status: 'available' | 'busy' | 'offline';
  last_seen: string;
  advertised_host?: string | null;
}

interface BackendAvailablePeerGpusResponse {
  gpus: BackendAvailablePeerGpu[];
}

function formatTotalVramGb(totalVramMb: number): string {
  const gb = totalVramMb / 1024;
  return Number.isInteger(gb) ? `${gb} GB VRAM` : `${gb.toFixed(1)} GB VRAM`;
}

function mapWorkerStatus(
  workerStatus: BackendWorker['status'],
  sharingEnabled: boolean,
  gpuStatus?: BackendGpuDevice['status'],
): WorkerStatus {
  if (workerStatus === 'offline') {
    return 'offline';
  }
  if (gpuStatus === 'busy') {
    return 'busy';
  }
  return sharingEnabled ? 'online_ready' : 'sharing_paused';
}

function toLocalGpuTelemetry(worker: BackendWorker | null): LocalGpuTelemetry {
  if (!worker) {
    return {
      worker_id: null,
      gpu_name: 'No Local GPU Worker Registered',
      architecture: 'Start local worker agent for live NVML telemetry',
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
    };
  }

  const primaryGpu = worker.gpus[0];
  return {
    worker_id: worker.worker_id,
    gpu_name: primaryGpu?.gpu_name ?? 'No NVIDIA GPU Reported',
    architecture: primaryGpu
      ? `${formatTotalVramGb(primaryGpu.total_vram_mb)} · ${worker.hostname}`
      : worker.hostname,
    worker_name: worker.worker_name,
    hostname: worker.hostname,
    advertised_host: worker.advertised_host ?? null,
    cuda_version: worker.cuda_version ?? 'CUDA --',
    available_vram_mb: primaryGpu?.available_vram_mb ?? 0,
    total_vram_mb: primaryGpu?.total_vram_mb ?? 0,
    utilization_percent: primaryGpu?.utilization_percent ?? 0,
    temperature_c: primaryGpu?.temperature_c ?? null,
    sharing_enabled: worker.sharing_enabled,
    worker_status: mapWorkerStatus(
      worker.status,
      worker.sharing_enabled,
      primaryGpu?.status,
    ),
    listen_port: worker.listen_port,
  };
}

function toLocalWorkerSummary(worker: BackendWorker | null): LocalWorkerSummary | null {
  if (!worker) {
    return null;
  }
  return {
    worker_id: worker.worker_id,
    worker_name: worker.worker_name,
    hostname: worker.hostname,
    status: worker.status,
    sharing_enabled: worker.sharing_enabled,
    advertised_host: worker.advertised_host ?? null,
    ddp_interface: worker.ddp_interface ?? null,
    listen_port: worker.listen_port,
  };
}

function mapPeerAvailability(
  status: BackendAvailablePeerGpu['status'],
): PeerAvailability {
  if (status === 'available') return 'available';
  if (status === 'busy') return 'in_use';
  return 'offline';
}

function toPeerGpu(item: BackendAvailablePeerGpu): PeerGpu {
  return {
    id: item.gpu_id,
    worker_id: item.worker_id,
    worker_name: item.worker_name,
    owner_name: item.owner_name,
    owner_aether_id: item.owner_aether_id,
    gpu_name: item.gpu_name,
    free_vram_mb: item.available_vram_mb,
    total_vram_mb: item.total_vram_mb,
    utilization_percent: item.utilization_percent,
    availability: mapPeerAvailability(item.status),
    last_seen: item.last_seen,
    advertised_host: item.advertised_host ?? null,
  };
}

export function mergeJobsUnique(snapshot: JobsListSnapshot): JobSummary[] {
  const byId = new Map<string, JobSummary>();
  for (const item of [...snapshot.sent_jobs, ...snapshot.received_jobs]) {
    byId.set(item.job_id, item);
  }
  return Array.from(byId.values()).sort(
    (a, b) => Date.parse(b.created_at) - Date.parse(a.created_at),
  );
}

function mergeRecentJobs(snapshot: JobsListSnapshot): JobSummary[] {
  return mergeJobsUnique(snapshot);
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

function deriveNodeLabel(name: string): string {
  const slug = name
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '');
  return slug ? `${slug}-node` : 'local-node';
}

function mapFriendRelationshipStatus(
  status: FriendRelationshipStatus,
): PeerRelationshipStatus {
  if (status === 'accepted') return 'friends';
  if (status === 'pending_outgoing') return 'outgoing_pending';
  if (status === 'pending_incoming') return 'incoming_pending';
  return 'none';
}

function toBasePeerSummary(item: FriendSummary) {
  return {
    friendship_id: item.friendship_id,
    peer_id: item.user_id,
    name: item.name,
    aether_id: item.aether_id,
    node_label: deriveNodeLabel(item.name),
  };
}

function toFriendRequestRecord(item: FriendSummary): FriendRequestRecord {
  return {
    ...toBasePeerSummary(item),
    created_at: item.created_at,
  };
}

function toTrustedFriend(item: FriendSummary): TrustedFriend {
  const activeCount = item.active_jobs_count ?? 0;
  return {
    ...toBasePeerSummary(item),
    connected_at: item.created_at,
    active_jobs_count: activeCount,
    has_active_job: Boolean(item.has_active_job || activeCount > 0),
  };
}

function normalizeFriendRequestBody(
  target: string | SendFriendRequestPayload,
): Record<string, string> {
  if (typeof target === 'string') {
    return { aether_id: target.trim().toUpperCase() };
  }
  if ('aether_id' in target && typeof target.aether_id === 'string') {
    return { aether_id: target.aether_id.trim().toUpperCase() };
  }
  return { receiver_id: target.receiver_id };
}

async function requestRespondToFriend(
  friendshipId: string,
  decision: FriendRequestDecision,
): Promise<FriendActionResult> {
  return authorizedRequestJson<FriendActionResult>(
    `/api/v1/friends/requests/${encodeURIComponent(friendshipId)}/respond`,
    {
      method: 'POST',
      body: JSON.stringify({ decision }),
    },
  );
}

async function requestDeleteFriendship(friendshipId: string): Promise<void> {
  await authorizedRequestJson<{ detail: string }>(
    `/api/v1/friends/${encodeURIComponent(friendshipId)}`,
    { method: 'DELETE' },
  );
}

export const api = {
  /**
   * Returns the active in-memory/persisted Bearer JWT if signed in.
   */
  getAccessToken(): string | null {
    return readStoredToken();
  },

  /**
   * Restores an active session by validating the stored Bearer JWT with GET /api/v1/auth/me.
   */
  async getSession(): Promise<AuthResponse | null> {
    const token = readStoredToken();
    if (!token) {
      return null;
    }

    try {
      const user = await requestJson<User>('/api/v1/auth/me', {
        method: 'GET',
        headers: {
          Authorization: `Bearer ${token}`,
        },
      });
      return { user, token };
    } catch (error) {
      if (error instanceof ApiError && error.code !== 'NETWORK_ERROR') {
        persistToken(null);
      }
      return null;
    }
  },

  /**
   * Registers a new Aether user through POST /api/v1/auth/register and stores the returned JWT.
   */
  async register(payload: RegisterPayload): Promise<AuthResponse> {
    const data = await requestJson<BackendAuthResponse>('/api/v1/auth/register', {
      method: 'POST',
      body: JSON.stringify({
        name: payload.name.trim(),
        email: payload.email.trim(),
        password: payload.password,
      }),
    });
    persistToken(data.access_token);
    return {
      user: data.user,
      token: data.access_token,
    };
  },

  /**
   * Authenticates an operator through POST /api/v1/auth/login and stores the returned JWT.
   */
  async login(payload: LoginPayload): Promise<AuthResponse> {
    const data = await requestJson<BackendAuthResponse>('/api/v1/auth/login', {
      method: 'POST',
      body: JSON.stringify({
        email: payload.email.trim(),
        password: payload.password,
      }),
    });
    persistToken(data.access_token);
    return {
      user: data.user,
      token: data.access_token,
    };
  },

  /**
   * Updates the signed-in operator's display name via PATCH /api/v1/auth/me.
   */
  async updateProfileName(name: string): Promise<User> {
    return authorizedRequestJson<User>('/api/v1/auth/me', {
      method: 'PATCH',
      body: JSON.stringify({ name: name.trim() }),
    });
  },

  /**
   * Invalidates the active Bearer JWT on the backend and clears local token storage.
   */
  async logout(): Promise<void> {
    const token = readStoredToken();
    persistToken(null);
    if (!token) {
      return;
    }
    const controller = new AbortController();
    const timeoutId = window.setTimeout(() => controller.abort(), 2500);
    try {
      await requestJson<{ detail: string }>('/api/v1/auth/logout', {
        method: 'POST',
        signal: controller.signal,
        headers: {
          Authorization: `Bearer ${token}`,
        },
      });
    } catch {
      // Token is already cleared locally even if server revocation fails or token expired.
    } finally {
      window.clearTimeout(timeoutId);
    }
  },

  /**
   * Lists accepted friends and pending requests via GET /api/v1/friends.
   */
  async getFriendsSnapshot(): Promise<FriendsSnapshot> {
    const data = await authorizedRequestJson<FriendListResponse>('/api/v1/friends', {
      method: 'GET',
    });
    return {
      friends: data.friends.map(toTrustedFriend),
      incoming_requests: data.incoming_requests.map(toFriendRequestRecord),
      outgoing_requests: data.outgoing_requests.map(toFriendRequestRecord),
    };
  },

  /**
   * Exact-match peer search via GET /api/v1/friends/search?aether_id=...
   */
  async lookupPeerByAetherId(aetherId: string): Promise<PeerLookupResult> {
    const query = encodeURIComponent(aetherId.trim().toUpperCase());
    const result = await authorizedRequestJson<FriendSearchResult>(
      `/api/v1/friends/search?aether_id=${query}`,
      { method: 'GET' },
    );
    return {
      peer: {
        id: result.user_id,
        name: result.name,
        aether_id: result.aether_id,
        node_label: deriveNodeLabel(result.name),
      },
      relationship_status: mapFriendRelationshipStatus(result.relationship_status),
      friendship_id: result.friendship_id ?? null,
    };
  },

  /**
   * Sends a friend request to an exact Aether ID or receiver user ID via POST /api/v1/friends/requests.
   */
  async sendFriendRequest(
    target: string | SendFriendRequestPayload,
  ): Promise<FriendActionResult> {
    return authorizedRequestJson<FriendActionResult>('/api/v1/friends/requests', {
      method: 'POST',
      body: JSON.stringify(normalizeFriendRequestBody(target)),
    });
  },

  /**
   * Accepts an incoming friend request via POST /api/v1/friends/requests/{id}/respond.
   */
  async acceptFriendRequest(friendshipId: string): Promise<void> {
    await requestRespondToFriend(friendshipId, 'accepted');
  },

  /**
   * Rejects an incoming friend request via POST /api/v1/friends/requests/{id}/respond.
   */
  async rejectFriendRequest(friendshipId: string): Promise<void> {
    await requestRespondToFriend(friendshipId, 'rejected');
  },

  /**
   * Cancels an outgoing pending request via DELETE /api/v1/friends/{id}.
   */
  async cancelFriendRequest(friendshipId: string): Promise<void> {
    await requestDeleteFriendship(friendshipId);
  },

  /**
   * Unfriends an accepted peer via DELETE /api/v1/friends/{id}.
   */
  async unfriend(friendshipId: string): Promise<void> {
    await requestDeleteFriendship(friendshipId);
  },

  /**
   * Fetches the authenticated operator's active or most recent local worker via GET /api/v1/workers/me.
   */
  async getMyLocalWorker(): Promise<LocalWorkerSummary | null> {
    const myWorkers = await authorizedRequestJson<BackendMyWorkersResponse>(
      '/api/v1/workers/me',
      { method: 'GET' },
    );
    const activeWorker =
      myWorkers.workers.find((worker) => worker.status === 'online') ??
      myWorkers.workers[0] ??
      null;
    return toLocalWorkerSummary(activeWorker);
  },

  /**
   * Lists available online friend GPUs via GET /api/v1/gpus/available.
   */
  async getAvailablePeerGpus(): Promise<PeerGpu[]> {
    const response =
      await authorizedRequestJson<BackendAvailablePeerGpusResponse>(
        '/api/v1/gpus/available',
        { method: 'GET' },
      );
    return response.gpus.map(toPeerGpu);
  },

  /**
   * Fetches local worker telemetry, friend GPUs, and live recent jobs for HomeView.
   */
  async getHomeDashboard(): Promise<HomeDashboardSnapshot> {
    const [myWorkers, availablePeers, jobsSnapshot] = await Promise.all([
      authorizedRequestJson<BackendMyWorkersResponse>('/api/v1/workers/me', {
        method: 'GET',
      }),
      this.getAvailablePeerGpus(),
      this.listJobs(),
    ]);

    const activeWorker =
      myWorkers.workers.find((worker) => worker.status === 'online') ??
      myWorkers.workers[0] ??
      null;

    return {
      local_gpu: toLocalGpuTelemetry(activeWorker),
      peer_gpus: availablePeers,
      recent_jobs: mergeRecentJobs(jobsSnapshot),
      pending_approval_count: countPendingApprovals(jobsSnapshot),
    };
  },

  /**
   * Toggles the provider GPU sharing kill-switch via PATCH /api/v1/workers/{worker_id}/sharing.
   */
  async toggleGpuSharing(
    workerId: string,
    nextEnabled: boolean,
  ): Promise<LocalGpuTelemetry> {
    const updatedWorker = await authorizedRequestJson<BackendWorker>(
      `/api/v1/workers/${encodeURIComponent(workerId)}/sharing`,
      {
        method: 'PATCH',
        body: JSON.stringify({ sharing_enabled: nextEnabled }),
      },
    );
    return toLocalGpuTelemetry(updatedWorker);
  },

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
      const feed = await api.getJobEvents(jobId, cursor, 500, signal);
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
          api.getAllJobEvents(id, cursor, signal),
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
