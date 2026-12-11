import type {
  ApiFieldValidation,
  AuthResponse,
  FriendActionResult,
  FriendListResponse,
  FriendRelationshipStatus,
  FriendRequestDecision,
  FriendRequestRecord,
  FriendSearchResult,
  FriendsSnapshot,
  FriendSummary,
  HomeDashboardSnapshot,
  LocalGpuTelemetry,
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

type FormField = NonNullable<ApiFieldValidation['field']>;

const VALID_FORM_FIELDS = new Set<string>([
  'name',
  'email',
  'password',
  'confirmPassword',
  'aether_id',
]);

/**
 * Typed service error carrying optional field attribution for inline form feedback.
 */
export class ApiError extends Error {
  readonly code: string;
  readonly field?: FormField;

  constructor(message: string, code = 'API_ERROR', field?: FormField) {
    super(message);
    this.name = 'ApiError';
    this.code = code;
    this.field = field;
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
const API_BASE_URL = (
  import.meta.env.VITE_API_BASE_URL ?? 'http://127.0.0.1:8000'
).replace(/\/+$/, '');

let inMemoryToken: string | null = null;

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
    );
  }

  if (payload && typeof payload.detail === 'string') {
    return new ApiError(
      payload.detail,
      payload.code ?? `HTTP_${status}`,
      toFieldKey(payload.field),
    );
  }

  return new ApiError(`Request failed with status ${status}.`, `HTTP_${status}`);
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
    response = await fetch(`${API_BASE_URL}${path}`, {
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
    throw new ApiError('Session expired. Sign in again.', 'NOT_AUTHENTICATED');
  }

  const headers = new Headers(options.headers);
  headers.set('Authorization', `Bearer ${token}`);
  return requestJson<T>(path, {
    ...options,
    headers,
  });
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
    worker_name: item.worker_name,
    owner_name: item.owner_name,
    owner_aether_id: item.owner_aether_id,
    gpu_name: item.gpu_name,
    free_vram_mb: item.available_vram_mb,
    total_vram_mb: item.total_vram_mb,
    utilization_percent: item.utilization_percent,
    availability: mapPeerAvailability(item.status),
    last_seen: item.last_seen,
  };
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
  return {
    ...toBasePeerSummary(item),
    connected_at: item.created_at,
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

export const api = {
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
   * Invalidates the active Bearer JWT on the backend and clears local token storage.
   */
  async logout(): Promise<void> {
    const token = readStoredToken();
    persistToken(null);
    if (!token) {
      return;
    }
    try {
      await requestJson<{ detail: string }>('/api/v1/auth/logout', {
        method: 'POST',
        headers: {
          Authorization: `Bearer ${token}`,
        },
      });
    } catch {
      // Token is already cleared locally even if server revocation fails or token expired.
    }
  },

  /**
   * Exact-match peer search via GET /api/v1/friends/search?aether_id=...
   */
  async searchPeerByAetherId(aetherId: string): Promise<FriendSearchResult> {
    const query = encodeURIComponent(aetherId.trim().toUpperCase());
    return authorizedRequestJson<FriendSearchResult>(
      `/api/v1/friends/search?aether_id=${query}`,
      { method: 'GET' },
    );
  },

  /**
   * Lists bidirectional friends and pending requests via GET /api/v1/friends.
   */
  async listFriends(): Promise<FriendListResponse> {
    return authorizedRequestJson<FriendListResponse>('/api/v1/friends', {
      method: 'GET',
    });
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
   * Accepts or rejects an incoming friend request via POST /api/v1/friends/requests/{id}/respond.
   */
  async respondToFriendRequest(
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
  },

  /**
   * Unfriends an accepted peer or cancels a pending outgoing request via DELETE /api/v1/friends/{id}.
   */
  async removeFriend(friendshipId: string): Promise<{ detail: string }> {
    return authorizedRequestJson<{ detail: string }>(
      `/api/v1/friends/${encodeURIComponent(friendshipId)}`,
      { method: 'DELETE' },
    );
  },

  /**
   * Legacy UI adapter mapping listFriends() into the PeersView snapshot shape.
   */
  async getFriendsSnapshot(): Promise<FriendsSnapshot> {
    const data = await this.listFriends();
    return {
      friends: data.friends.map(toTrustedFriend),
      incoming_requests: data.incoming_requests.map(toFriendRequestRecord),
      outgoing_requests: data.outgoing_requests.map(toFriendRequestRecord),
    };
  },

  /**
   * Legacy UI adapter mapping searchPeerByAetherId() into the PeersView lookup shape.
   */
  async lookupPeerByAetherId(aetherId: string): Promise<PeerLookupResult> {
    const result = await this.searchPeerByAetherId(aetherId);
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
   * Legacy UI adapter accepting an incoming friend request.
   */
  async acceptFriendRequest(friendshipId: string): Promise<TrustedFriend> {
    const result = await this.respondToFriendRequest(friendshipId, 'accepted');
    return {
      friendship_id: result.friendship_id,
      peer_id: result.user_id,
      name: result.name,
      aether_id: result.aether_id,
      node_label: deriveNodeLabel(result.name),
      connected_at: result.created_at,
    };
  },

  /**
   * Legacy UI adapter rejecting an incoming friend request.
   */
  async rejectFriendRequest(friendshipId: string): Promise<void> {
    await this.respondToFriendRequest(friendshipId, 'rejected');
  },

  /**
   * Legacy UI adapter cancelling an outgoing pending request.
   */
  async cancelFriendRequest(friendshipId: string): Promise<void> {
    await this.removeFriend(friendshipId);
  },

  /**
   * Legacy UI adapter unfriending an accepted peer.
   */
  async unfriend(friendshipId: string): Promise<void> {
    await this.removeFriend(friendshipId);
  },

  /**
   * Fetches local worker telemetry and online friend GPUs for HomeView.
   */
  async getHomeDashboard(): Promise<HomeDashboardSnapshot> {
    const [myWorkers, availablePeers] = await Promise.all([
      authorizedRequestJson<BackendMyWorkersResponse>('/api/v1/workers/me', {
        method: 'GET',
      }),
      authorizedRequestJson<BackendAvailablePeerGpusResponse>(
        '/api/v1/gpus/available',
        { method: 'GET' },
      ),
    ]);

    const activeWorker =
      myWorkers.workers.find((worker) => worker.status === 'online') ??
      myWorkers.workers[0] ??
      null;

    return {
      local_gpu: toLocalGpuTelemetry(activeWorker),
      peer_gpus: availablePeers.gpus.map(toPeerGpu),
      recent_jobs: [],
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
};
