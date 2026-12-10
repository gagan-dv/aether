export type AppScreen = 'login' | 'register' | 'home';

export type SidebarNavId = 'home' | 'peers' | 'jobs' | 'settings';

export interface User {
  id: string;
  name: string;
  email: string;
  aether_id: string;
  node_label: string;
  created_at: string;
}

export interface RegisterPayload {
  name: string;
  email: string;
  password: string;
}

export interface LoginPayload {
  email: string;
  password: string;
}

export interface AuthResponse {
  user: User;
  token: string;
}

export type WorkerStatus = 'online_ready' | 'sharing_paused' | 'busy' | 'offline';

export interface LocalGpuTelemetry {
  gpu_name: string;
  architecture: string;
  worker_name: string;
  cuda_version: string;
  available_vram_mb: number;
  total_vram_mb: number;
  utilization_percent: number;
  temperature_c: number;
  sharing_enabled: boolean;
  worker_status: WorkerStatus;
  listen_port: number;
}

export type PeerAvailability = 'available' | 'in_use' | 'offline';

export interface PeerGpu {
  id: string;
  worker_name: string;
  owner_name: string;
  owner_aether_id: string;
  gpu_name: string;
  free_vram_mb: number;
  total_vram_mb: number;
  utilization_percent: number;
  availability: PeerAvailability;
  latency_ms: number;
}

export type TrainingMode = 'single' | 'ddp';

export type JobStatus = 'running' | 'completed' | 'stopped' | 'failed';

export interface TrainingJob {
  id: string;
  job_name: string;
  training_mode: TrainingMode;
  status: JobStatus;
  timestamp: string;
  gpu_summary: string;
}

export interface HomeDashboardSnapshot {
  local_gpu: LocalGpuTelemetry;
  peer_gpus: PeerGpu[];
  recent_jobs: TrainingJob[];
  peers_empty_preview: boolean;
  jobs_empty_preview: boolean;
}

export interface ApiFieldValidation {
  field?: 'name' | 'email' | 'password' | 'confirmPassword';
}
