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
  PeerGpu,
  PeerLookupResult,
  PeerRelationshipStatus,
  RegisterPayload,
  SendFriendRequestPayload,
  TrainingJob,
  TrustedFriend,
  User,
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

function delay(ms: number): Promise<void> {
  return new Promise((resolve) => {
    window.setTimeout(resolve, ms);
  });
}

let localGpuState: LocalGpuTelemetry = {
  gpu_name: 'NVIDIA GeForce RTX 4090',
  architecture: '24 GB GDDR6X · PCIe 4.0',
  worker_name: 'worker-aarav-01',
  cuda_version: 'CUDA 12.4',
  available_vram_mb: 19456,
  total_vram_mb: 24576,
  utilization_percent: 12,
  temperature_c: 41,
  sharing_enabled: true,
  worker_status: 'online_ready',
  listen_port: 8443,
};

const SEEDED_PEER_GPUS: PeerGpu[] = [
  {
    id: 'peer_rohan_3090ti',
    worker_name: 'rohan-rig',
    owner_name: 'Rohan Kulkarni',
    owner_aether_id: 'AETH-4V8N-2C6Q',
    gpu_name: 'RTX 3090 Ti',
    free_vram_mb: 21120,
    total_vram_mb: 24576,
    utilization_percent: 4,
    availability: 'available',
    latency_ms: 14,
  },
  {
    id: 'peer_maya_4080s',
    worker_name: 'maya-lab',
    owner_name: 'Maya Lin',
    owner_aether_id: 'AETH-9H3M-5X8W',
    gpu_name: 'RTX 4080 Super',
    free_vram_mb: 14980,
    total_vram_mb: 16384,
    utilization_percent: 18,
    availability: 'available',
    latency_ms: 21,
  },
  {
    id: 'peer_dev_a100',
    worker_name: 'dev-tower',
    owner_name: 'Dev Patel',
    owner_aether_id: 'AETH-6P5D-8R2T',
    gpu_name: 'A100 PCIe 40GB',
    free_vram_mb: 11200,
    total_vram_mb: 40960,
    utilization_percent: 74,
    availability: 'in_use',
    latency_ms: 29,
  },
  {
    id: 'peer_kiran_4070ti',
    worker_name: 'kiran-box',
    owner_name: 'Kiran Rao',
    owner_aether_id: 'AETH-3J7K-4B9L',
    gpu_name: 'RTX 4070 Ti Super',
    free_vram_mb: 15104,
    total_vram_mb: 16384,
    utilization_percent: 7,
    availability: 'available',
    latency_ms: 18,
  },
];

const SEEDED_RECENT_JOBS: TrainingJob[] = [
  {
    id: 'job_llama3_lora_v2',
    job_name: 'llama3-8b-lora-v2',
    training_mode: 'ddp',
    status: 'running',
    timestamp: '2m ago',
    gpu_summary: '2 nodes · rohan-rig + maya-lab',
  },
  {
    id: 'job_vit_tiny_abl',
    job_name: 'vit-tiny-ablation-09',
    training_mode: 'single',
    status: 'completed',
    timestamp: '1h ago',
    gpu_summary: '1 node · rohan-rig',
  },
  {
    id: 'job_clip_embed_04',
    job_name: 'clip-embed-finetune',
    training_mode: 'ddp',
    status: 'stopped',
    timestamp: '4h ago',
    gpu_summary: '2 nodes · dev-tower + kiran-box',
  },
  {
    id: 'job_whisper_eval',
    job_name: 'whisper-small-ctc',
    training_mode: 'single',
    status: 'failed',
    timestamp: 'Yesterday',
    gpu_summary: '1 node · maya-lab',
  },
];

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

let peersEmptyPreview = false;
let jobsEmptyPreview = false;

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
   * Fetches the authenticated Home dashboard state (mocked until Phase 2 worker & job routes).
   */
  async getHomeDashboard(): Promise<HomeDashboardSnapshot> {
    await delay(180);
    return {
      local_gpu: { ...localGpuState },
      peer_gpus: peersEmptyPreview ? [] : SEEDED_PEER_GPUS.map((peer) => ({ ...peer })),
      recent_jobs: jobsEmptyPreview ? [] : SEEDED_RECENT_JOBS.map((job) => ({ ...job })),
      peers_empty_preview: peersEmptyPreview,
      jobs_empty_preview: jobsEmptyPreview,
    };
  },

  /**
   * Toggles local GPU sharing state (mocked until worker daemon integration).
   */
  async toggleGpuSharing(nextEnabled?: boolean): Promise<LocalGpuTelemetry> {
    await delay(35);

    const enabled =
      typeof nextEnabled === 'boolean' ? nextEnabled : !localGpuState.sharing_enabled;
    localGpuState = {
      ...localGpuState,
      sharing_enabled: enabled,
      worker_status: enabled ? 'online_ready' : 'sharing_paused',
      utilization_percent: enabled ? 12 : 3,
      temperature_c: enabled ? 41 : 35,
      available_vram_mb: enabled ? 19456 : 22528,
    };

    return { ...localGpuState };
  },

  /**
   * Toggles the empty state preview for trusted peer GPUs.
   */
  async setPeerGpusEmptyPreview(empty: boolean): Promise<PeerGpu[]> {
    await delay(120);
    peersEmptyPreview = empty;
    return peersEmptyPreview ? [] : SEEDED_PEER_GPUS.map((peer) => ({ ...peer }));
  },

  /**
   * Toggles the empty state preview for recent training jobs.
   */
  async setRecentJobsEmptyPreview(empty: boolean): Promise<TrainingJob[]> {
    await delay(120);
    jobsEmptyPreview = empty;
    return jobsEmptyPreview ? [] : SEEDED_RECENT_JOBS.map((job) => ({ ...job }));
  },
};
