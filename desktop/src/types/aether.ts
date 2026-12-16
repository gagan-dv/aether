export type AppScreen = 'login' | 'register' | 'home';

export type ActiveNavId = 'home' | 'peers' | 'jobs' | 'settings';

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
  active_jobs_count?: number;
  has_active_job?: boolean;
}

export interface FriendListResponse {
  friends: FriendSummary[];
  incoming_requests: FriendSummary[];
  outgoing_requests: FriendSummary[];
}

export type SendFriendRequestPayload =
  | { aether_id: string; receiver_id?: never }
  | { receiver_id: string; aether_id?: never };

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
  active_jobs_count: number;
  has_active_job: boolean;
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

export interface LocalWorkerSummary {
  worker_id: string;
  worker_name: string;
  hostname: string;
  status: 'online' | 'offline';
  sharing_enabled: boolean;
  advertised_host: string | null;
  ddp_interface: string | null;
  listen_port: number | null;
  gpu_name?: string | null;
  total_vram_mb?: number | null;
  available_vram_mb?: number | null;
  cuda_version?: string | null;
  driver_version?: string | null;
  pytorch_version?: string | null;
  cuda_runtime_version?: string | null;
  compute_capability?: string | null;
}

export interface LocalGpuTelemetry {
  worker_id: string | null;
  gpu_name: string;
  architecture: string;
  worker_name: string;
  hostname: string | null;
  advertised_host: string | null;
  cuda_version: string;
  driver_version?: string | null;
  pytorch_version?: string | null;
  cuda_runtime_version?: string | null;
  compute_capability?: string | null;
  available_vram_mb: number;
  total_vram_mb: number;
  utilization_percent: number;
  temperature_c: number | null;
  sharing_enabled: boolean;
  worker_status: WorkerStatus;
  listen_port: number | null;
}

export type PeerAvailability = 'available' | 'in_use' | 'offline';

export interface PeerGpu {
  id: string;
  worker_id: string;
  worker_name: string;
  owner_name: string;
  owner_aether_id: string;
  gpu_name: string;
  free_vram_mb: number;
  total_vram_mb: number;
  utilization_percent: number;
  availability: PeerAvailability;
  last_seen: string;
  advertised_host?: string | null;
  listen_port?: number | null;
  cuda_version?: string | null;
  driver_version?: string | null;
  pytorch_version?: string | null;
  cuda_runtime_version?: string | null;
  compute_capability?: string | null;
}

export type PeerNetworkClass = 'lan' | 'tailscale' | 'wan';

export interface PeerReachabilityResult {
  worker_id: string;
  advertised_host: string | null;
  listen_port: number | null;
  network_class: PeerNetworkClass;
  reachable: boolean;
  latency_ms: number | null;
  probe_mode: 'tcp_connect' | 'tcp_rst' | 'unreachable' | 'missing_host';
  control_plane_rtt_ms?: number;
}

export type TrainingMode = 'single' | 'distributed';

export type DdpBackend = 'auto' | 'nccl' | 'gloo';

export type JobStatus =
  | 'pending'
  | 'pending_approval'
  | 'approved'
  | 'running'
  | 'completed'
  | 'failed'
  | 'rejected'
  | 'stopped';

export type ApprovalDecision = 'pending' | 'approved' | 'rejected';

export type JobRespondDecision = 'approved' | 'rejected';

export interface PhaseTimings {
  t_download: number;
  t_setup: number;
  t_train: number;
  t_upload: number;
}

export interface JobArtifact {
  artifact_id: string;
  artifact_name: string;
  artifact_type: string;
  storage_key: string;
  file_hash: string;
  size_bytes: number;
  uploaded_at: string;
  download_url: string | null;
}

export interface JobApproval {
  approval_id: string;
  worker_id: string;
  worker_name: string | null;
  approver_user_id: string;
  approver_name: string | null;
  approver_aether_id: string | null;
  decision: ApprovalDecision;
  decided_at: string | null;
}

export interface JobWorkerSummary {
  job_worker_id: string;
  worker_id: string;
  worker_name: string | null;
  owner_user_id: string | null;
  owner_name: string | null;
  worker_rank: number;
  status: string;
  started_at: string | null;
  finished_at: string | null;
  advertised_host: string | null;
}

export type JobWorkerAssignment = JobWorkerSummary;

export interface JobSummary {
  job_id: string;
  job_name: string;
  entry_file: string;
  training_mode: TrainingMode;
  world_size: number;
  ddp_backend: DdpBackend;
  master_addr: string | null;
  master_port: number | null;
  status: JobStatus;
  sender_user_id: string;
  sender_name: string;
  sender_aether_id: string;
  approver_user_id: string | null;
  approver_name: string | null;
  approver_aether_id: string | null;
  target_worker_id: string | null;
  target_worker_name: string | null;
  target_gpu_name: string | null;
  approval_decision: ApprovalDecision | null;
  upload_verified: boolean;
  created_at: string;
  completed_at: string | null;
}

export interface JobDetail extends JobSummary {
  requirements_file: string | null;
  configuration: Record<string, unknown>;
  runtime_metadata: Record<string, unknown>;
  phase_timings: PhaseTimings | null;
  cuda_oom_detected: boolean;
  error_message: string | null;
  worker_rank: number | null;
  approval: JobApproval | null;
  approvals: JobApproval[];
  worker_assignment: JobWorkerSummary | null;
  workers: JobWorkerSummary[];
  artifacts: JobArtifact[];
}

export interface JobsListSnapshot {
  sent_jobs: JobSummary[];
  received_jobs: JobSummary[];
}

export interface CreateJobPayload {
  job_name: string;
  target_worker_id?: string | null;
  target_worker_ids?: string[] | null;
  training_mode?: TrainingMode;
  ddp_backend?: DdpBackend;
  entry_file: string;
  requirements_file?: string | null;
  dataset_reference?: string | null;
  configuration: Record<string, unknown>;
  archive_filename: string;
  archive_sha256: string;
  archive_size_bytes: number;
}

export interface CreateJobResponse {
  job: JobDetail;
  upload_url: string;
  storage_key: string;
}

export interface JobEvent {
  event_id: string;
  seq: number;
  worker_id: string | null;
  worker_rank: number | null;
  event_type: string;
  message: string;
  created_at: string;
}

export interface JobEventsFeed {
  job_id: string;
  job_status: JobStatus;
  events: JobEvent[];
  has_more: boolean;
  next_after_event_id: string | null;
}

export interface ArchiveFileEntry {
  path: string;
  size_bytes: number;
  is_text: boolean;
  is_entry_file: boolean;
}

export interface JobArchivePreview {
  job_id: string;
  archive_filename: string;
  total_files: number;
  files: ArchiveFileEntry[];
  previews: Record<string, string>;
  truncated_files: string[];
  safety_warnings: string[];
}

export type JobStreamConnectionState =
  | 'connected'
  | 'reconnecting'
  | 'stale'
  | 'closed';

export interface JobStreamStatusUpdate {
  status: JobStatus;
  terminal: boolean;
  completed_at: string | null;
}

export interface JobStreamHandlers {
  onEvent?: (event: JobEvent) => void;
  onStatus?: (update: JobStreamStatusUpdate) => void;
  onConnectionChange?: (state: JobStreamConnectionState) => void;
  onError?: (message: string) => void;
}

export interface HomeDashboardSnapshot {
  local_gpu: LocalGpuTelemetry;
  peer_gpus: PeerGpu[];
  recent_jobs: JobSummary[];
  pending_approval_count: number;
}

export interface ApiFieldValidation {
  field?:
    | 'name'
    | 'email'
    | 'password'
    | 'confirmPassword'
    | 'aether_id'
    | 'job_name'
    | 'target_worker_id'
    | 'target_worker_ids'
    | 'training_mode'
    | 'ddp_backend'
    | 'entry_file'
    | 'requirements_file'
    | 'archive_filename';
}
