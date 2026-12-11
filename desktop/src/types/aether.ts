export type AppScreen = 'login' | 'register' | 'home';

export type SidebarNavId = 'home' | 'peers' | 'jobs' | 'settings';

export type ActiveNavId = 'home' | 'peers';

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

export type FriendRelationshipStatus =
  | 'none'
  | 'pending_outgoing'
  | 'pending_incoming'
  | 'accepted';

export type FriendRequestDecision = 'accepted' | 'rejected';

export type FriendshipRecordStatus = 'pending' | 'accepted' | 'rejected';

export interface FriendSearchResult {
  user_id: string;
  name: string;
  aether_id: string;
  relationship_status: FriendRelationshipStatus;
  friendship_id?: string | null;
}

export interface FriendSummary {
  user_id: string;
  name: string;
  aether_id: string;
  friendship_id: string;
  created_at: string;
}

export interface FriendListResponse {
  friends: FriendSummary[];
  incoming_requests: FriendSummary[];
  outgoing_requests: FriendSummary[];
}

export type SendFriendRequestPayload =
  | { aether_id: string; receiver_id?: never }
  | { receiver_id: string; aether_id?: never };

export interface RespondToFriendRequestPayload {
  decision: FriendRequestDecision;
}

export interface FriendActionResult {
  friendship_id: string;
  user_id: string;
  name: string;
  aether_id: string;
  status: FriendshipRecordStatus;
  created_at: string;
}

export type PeerRelationshipStatus =
  | 'none'
  | 'friends'
  | 'outgoing_pending'
  | 'incoming_pending';

export interface PeerLookupPeer {
  id: string;
  name: string;
  aether_id: string;
  node_label: string;
}

export interface PeerLookupResult {
  peer: PeerLookupPeer;
  relationship_status: PeerRelationshipStatus;
  friendship_id: string | null;
}

export interface TrustedFriend {
  friendship_id: string;
  peer_id: string;
  name: string;
  aether_id: string;
  node_label: string;
  connected_at: string;
}

export interface FriendRequestRecord {
  friendship_id: string;
  peer_id: string;
  name: string;
  aether_id: string;
  node_label: string;
  created_at: string;
}

export interface FriendsSnapshot {
  friends: TrustedFriend[];
  incoming_requests: FriendRequestRecord[];
  outgoing_requests: FriendRequestRecord[];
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
  field?: 'name' | 'email' | 'password' | 'confirmPassword' | 'aether_id';
}
