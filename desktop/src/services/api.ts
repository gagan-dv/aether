import type {
  AuthResponse,
  HomeDashboardSnapshot,
  LocalGpuTelemetry,
  LoginPayload,
  PeerGpu,
  RegisterPayload,
  TrainingJob,
  User,
} from '../types/aether';

/**
 * Typed service error carrying optional field attribution for inline form feedback.
 */
export class ApiError extends Error {
  readonly code: string;
  readonly field?: 'name' | 'email' | 'password' | 'confirmPassword';

  constructor(
    message: string,
    code = 'API_ERROR',
    field?: 'name' | 'email' | 'password' | 'confirmPassword',
  ) {
    super(message);
    this.name = 'ApiError';
    this.code = code;
    this.field = field;
  }
}

interface StoredAccount {
  user: User;
  password: string;
}

const SESSION_STORAGE_KEY = 'aether.desktop.session.v1';
const AETHER_ID_ALPHABET = '23456789ABCDEFGHJKLMNPQRSTUVWXYZ';

function delay(ms: number): Promise<void> {
  return new Promise((resolve) => {
    window.setTimeout(resolve, ms);
  });
}

function randomChunk(length: number): string {
  let out = '';
  for (let i = 0; i < length; i += 1) {
    const idx = Math.floor(Math.random() * AETHER_ID_ALPHABET.length);
    out += AETHER_ID_ALPHABET[idx];
  }
  return out;
}

function generateAetherId(): string {
  return `AETH-${randomChunk(4)}-${randomChunk(4)}`;
}

function normalizeEmail(email: string): string {
  return email.trim().toLowerCase();
}

function deriveNodeLabel(name: string): string {
  const slug = name
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '');
  return slug ? `${slug}-node` : 'local-node';
}

const DEMO_CREDENTIALS: LoginPayload = {
  email: 'aarav@aether.dev',
  password: 'aether-local',
};

const SEEDED_USER: User = {
  id: 'usr_aarav_01',
  name: 'Aarav Mehta',
  email: DEMO_CREDENTIALS.email,
  aether_id: 'AETH-7K2P-9M4X',
  node_label: 'aarav-workstation',
  created_at: '2026-12-08T14:20:00Z',
};

const accountStore = new Map<string, StoredAccount>([
  [
    normalizeEmail(DEMO_CREDENTIALS.email),
    {
      user: SEEDED_USER,
      password: DEMO_CREDENTIALS.password,
    },
  ],
]);

let currentSession: AuthResponse | null = null;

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

let peersEmptyPreview = false;
let jobsEmptyPreview = false;

function readPersistedSession(): AuthResponse | null {
  if (currentSession) {
    return currentSession;
  }
  try {
    const raw = window.sessionStorage.getItem(SESSION_STORAGE_KEY);
    if (!raw) {
      return null;
    }
    const parsed = JSON.parse(raw) as AuthResponse;
    if (parsed?.user?.aether_id && parsed?.token) {
      currentSession = parsed;
      if (!accountStore.has(normalizeEmail(parsed.user.email))) {
        accountStore.set(normalizeEmail(parsed.user.email), {
          user: parsed.user,
          password: DEMO_CREDENTIALS.password,
        });
      }
      return parsed;
    }
  } catch {
    // Ignore corrupt or unavailable session storage.
  }
  return null;
}

function persistSession(session: AuthResponse | null): void {
  currentSession = session;
  try {
    if (session) {
      window.sessionStorage.setItem(SESSION_STORAGE_KEY, JSON.stringify(session));
    } else {
      window.sessionStorage.removeItem(SESSION_STORAGE_KEY);
    }
  } catch {
    // Session remains active in memory when storage is restricted.
  }
}

export const api = {
  /**
   * Returns seeded demo account credentials so login UI can populate them without hardcoding strings.
   */
  getDemoCredentials(): LoginPayload {
    return { ...DEMO_CREDENTIALS };
  },

  /**
   * Restores an active desktop session if the user has already signed in during this window session.
   */
  async getSession(): Promise<AuthResponse | null> {
    return readPersistedSession();
  },

  /**
   * Registers a new local Aether operator and issues a human-readable Aether ID.
   */
  async register(payload: RegisterPayload): Promise<AuthResponse> {
    await delay(340);

    const normalized = normalizeEmail(payload.email);
    if (!payload.name.trim()) {
      throw new ApiError('Display name is required.', 'VALIDATION_ERROR', 'name');
    }
    if (!normalized || !normalized.includes('@')) {
      throw new ApiError('Enter a valid email address.', 'VALIDATION_ERROR', 'email');
    }
    if (payload.password.length < 8) {
      throw new ApiError('Password must be at least 8 characters.', 'VALIDATION_ERROR', 'password');
    }
    if (accountStore.has(normalized)) {
      throw new ApiError(
        'Email already registered. Sign in instead.',
        'EMAIL_EXISTS',
        'email',
      );
    }

    const user: User = {
      id: `usr_${Date.now().toString(36)}`,
      name: payload.name.trim(),
      email: normalized,
      aether_id: generateAetherId(),
      node_label: deriveNodeLabel(payload.name),
      created_at: new Date().toISOString(),
    };

    accountStore.set(normalized, {
      user,
      password: payload.password,
    });

    const response: AuthResponse = {
      user,
      token: `aeth_tok_${randomChunk(16).toLowerCase()}`,
    };
    persistSession(response);
    return response;
  },

  /**
   * Authenticates an existing operator against the service store.
   */
  async login(payload: LoginPayload): Promise<AuthResponse> {
    await delay(280);

    const normalized = normalizeEmail(payload.email);
    if (!normalized || !normalized.includes('@')) {
      throw new ApiError('Enter the email address for your node.', 'VALIDATION_ERROR', 'email');
    }
    if (!payload.password) {
      throw new ApiError('Enter your password.', 'VALIDATION_ERROR', 'password');
    }

    const account = accountStore.get(normalized);
    if (!account || account.password !== payload.password) {
      throw new ApiError(
        'Invalid email or password.',
        'INVALID_CREDENTIALS',
      );
    }

    const response: AuthResponse = {
      user: account.user,
      token: `aeth_tok_${randomChunk(16).toLowerCase()}`,
    };
    persistSession(response);
    return response;
  },

  /**
   * Ends the current desktop session.
   */
  async logout(): Promise<void> {
    await delay(120);
    persistSession(null);
  },

  /**
   * Fetches the authenticated Home dashboard state (provider telemetry, peer GPUs, recent jobs).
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
   * Immediately toggles local GPU sharing (Provider kill-switch) and updates worker readiness.
   */
  async toggleGpuSharing(nextEnabled?: boolean): Promise<LocalGpuTelemetry> {
    await delay(35);

    const enabled = typeof nextEnabled === 'boolean' ? nextEnabled : !localGpuState.sharing_enabled;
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
   * Toggles the empty state preview for trusted peer GPUs through the service layer.
   */
  async setPeerGpusEmptyPreview(empty: boolean): Promise<PeerGpu[]> {
    await delay(120);
    peersEmptyPreview = empty;
    return peersEmptyPreview ? [] : SEEDED_PEER_GPUS.map((peer) => ({ ...peer }));
  },

  /**
   * Toggles the empty state preview for recent training jobs through the service layer.
   */
  async setRecentJobsEmptyPreview(empty: boolean): Promise<TrainingJob[]> {
    await delay(120);
    jobsEmptyPreview = empty;
    return jobsEmptyPreview ? [] : SEEDED_RECENT_JOBS.map((job) => ({ ...job }));
  },
};
