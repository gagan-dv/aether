import type { JobStatus, JobSummary, LocalGpuTelemetry, WorkerStatus } from '../types/aether';

export const WORKER_STATUS_META: Record<
  WorkerStatus,
  { label: string; dotTone: 'is-ready' | 'is-busy' | 'is-paused' | 'is-offline' }
> = {
  online_ready: { label: 'Online', dotTone: 'is-ready' },
  busy: { label: 'Busy', dotTone: 'is-busy' },
  sharing_paused: { label: 'Paused', dotTone: 'is-paused' },
  offline: { label: 'Offline', dotTone: 'is-offline' },
};

export interface JobCountsSummary {
  pending: number;
  running: number;
  done: number;
}

export function summarizeJobCounts(jobs: JobSummary[]): JobCountsSummary {
  let pending = 0;
  let running = 0;
  let done = 0;
  for (const job of jobs) {
    if (isPendingJobStatus(job.status)) pending += 1;
    else if (job.status === 'running') running += 1;
    else if (job.status === 'completed') done += 1;
  }
  return { pending, running, done };
}

export interface LocalGpuMetrics {
  hasWorker: boolean;
  totalVram: number;
  availableVram: number;
  usedVram: number;
  usedVramPct: number;
  utilPct: number;
  tempLabel: string;
  gpuLabel: string;
  workerStatus: WorkerStatus;
  statusLabel: string;
  statusDotTone: 'is-ready' | 'is-busy' | 'is-paused' | 'is-offline';
  isOffline: boolean;
  isSharingEnabled: boolean;
}

export function deriveLocalGpuMetrics(telemetry: LocalGpuTelemetry | null): LocalGpuMetrics {
  const hasWorker = Boolean(telemetry?.worker_id);
  const totalVram = telemetry?.total_vram_mb ?? 0;
  const availableVram = telemetry?.available_vram_mb ?? 0;
  const usedVram = hasWorker && totalVram > 0 ? Math.max(0, totalVram - availableVram) : 0;
  const usedVramPct =
    hasWorker && totalVram > 0
      ? Math.max(0, Math.min(100, Math.round((usedVram / totalVram) * 100)))
      : 0;
  const utilPct = hasWorker
    ? Math.max(0, Math.min(100, telemetry?.utilization_percent ?? 0))
    : 0;
  const tempLabel =
    telemetry?.temperature_c !== null && telemetry?.temperature_c !== undefined
      ? `${telemetry.temperature_c}°C`
      : '--°C';
  const gpuLabel = hasWorker
    ? formatCompactGpuName(telemetry?.gpu_name ?? 'GPU')
    : 'No GPU';
  const workerStatus: WorkerStatus = telemetry?.worker_status ?? 'offline';
  const statusMeta = WORKER_STATUS_META[workerStatus];
  return {
    hasWorker,
    totalVram,
    availableVram,
    usedVram,
    usedVramPct,
    utilPct,
    tempLabel,
    gpuLabel,
    workerStatus,
    statusLabel: statusMeta.label,
    statusDotTone: statusMeta.dotTone,
    isOffline: workerStatus === 'offline',
    isSharingEnabled: Boolean(telemetry?.sharing_enabled),
  };
}

export const JOB_STATUS_META: Record<
  JobStatus,
  {
    label: string;
    tone: 'is-sage' | 'is-indigo' | 'is-amber' | 'is-crimson' | 'is-neutral';
  }
> = {
  pending: { label: 'Pending Approval', tone: 'is-amber' },
  pending_approval: { label: 'Pending Approval', tone: 'is-amber' },
  approved: { label: 'Approved', tone: 'is-sage' },
  running: { label: 'Running', tone: 'is-indigo' },
  completed: { label: 'Completed', tone: 'is-neutral' },
  failed: { label: 'Failed', tone: 'is-crimson' },
  rejected: { label: 'Rejected', tone: 'is-crimson' },
  stopped: { label: 'Stopped', tone: 'is-amber' },
};

export function isPendingJobStatus(status: JobStatus): boolean {
  return status === 'pending' || status === 'pending_approval';
}

export function formatVramMb(mb: number): string {
  return `${mb.toLocaleString('en-US')} MB`;
}

export function formatVramGb(mb: number): string {
  const gb = mb / 1024;
  return Number.isInteger(gb) ? `${gb} GB` : `${gb.toFixed(1)} GB`;
}

export function formatRelativeTime(isoTimestamp: string): string {
  const parsed = Date.parse(isoTimestamp);
  if (Number.isNaN(parsed)) {
    return isoTimestamp;
  }
  const diffSeconds = Math.max(0, Math.floor((Date.now() - parsed) / 1000));
  if (diffSeconds < 45) return 'Just now';
  const diffMinutes = Math.floor(diffSeconds / 60);
  if (diffMinutes < 60) return `${diffMinutes}m ago`;
  const diffHours = Math.floor(diffMinutes / 60);
  if (diffHours < 24) return `${diffHours}h ago`;
  const diffDays = Math.floor(diffHours / 24);
  if (diffDays === 1) return 'Yesterday';
  if (diffDays < 7) return `${diffDays}d ago`;
  return new Date(parsed).toLocaleDateString('en-US', {
    month: 'short',
    day: 'numeric',
  });
}

export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return '0 B';
  if (bytes < 1024) return `${bytes} B`;
  const units = ['KB', 'MB', 'GB', 'TB'];
  let value = bytes / 1024;
  let idx = 0;
  while (value >= 1024 && idx < units.length - 1) {
    value /= 1024;
    idx += 1;
  }
  return `${value >= 100 ? value.toFixed(0) : value.toFixed(1)} ${units[idx]}`;
}

export function formatSeconds(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) return '--';
  if (seconds < 10) return `${seconds.toFixed(2)}s`;
  return `${seconds.toFixed(1)}s`;
}

export function truncateSha256(hash: string): string {
  const clean = hash.trim();
  if (clean.length <= 16) return clean;
  return `${clean.slice(0, 8)}...${clean.slice(-8)}`;
}

export function formatCompactGpuName(gpuName: string): string {
  return gpuName
    .replace(/^NVIDIA\s+GeForce\s+/i, '')
    .replace(/^NVIDIA\s+/i, '')
    .replace(/^AMD\s+Radeon\s+/i, '')
    .replace(/\s+GPU$/i, '')
    .trim();
}

export function formatOwnerGpuLabel(ownerName: string, gpuName: string): string {
  const shortGpu = formatCompactGpuName(gpuName) || gpuName.trim() || 'GPU';
  const owner = ownerName.trim();
  return owner ? `${owner}'s ${shortGpu}` : shortGpu;
}

export function formatVramAvailabilityGb(
  totalVramMb: number,
  freeVramMb?: number | null,
): string | null {
  if (!Number.isFinite(totalVramMb) || totalVramMb <= 0) {
    return null;
  }
  const totalGb = (totalVramMb / 1024).toFixed(1);
  if (
    freeVramMb !== null &&
    freeVramMb !== undefined &&
    Number.isFinite(freeVramMb)
  ) {
    const clampedFree = Math.max(0, Math.min(totalVramMb, freeVramMb));
    const freeGb = (clampedFree / 1024).toFixed(1);
    return `${freeGb} / ${totalGb} GB free`;
  }
  return `${totalGb} GB`;
}

export interface HardwareTelemetryFields {
  gpu_name?: string | null;
  total_vram_mb?: number | null;
  available_vram_mb?: number | null;
  compute_capability?: string | null;
  driver_version?: string | null;
  cuda_version?: string | null;
  pytorch_version?: string | null;
}

/**
 * Formats GPU hardware and runtime metadata pills consistently across peer views.
 */
export function buildHardwarePills(
  source: HardwareTelemetryFields | null | undefined,
  options: { includeGpuAndVram?: boolean } = {},
): string[] {
  if (!source) {
    return [];
  }
  const pills: string[] = [];
  if (options.includeGpuAndVram) {
    if (source.gpu_name) {
      pills.push(source.gpu_name);
    }
    if (source.total_vram_mb && source.total_vram_mb > 0) {
      const freeText =
        source.available_vram_mb !== null &&
        source.available_vram_mb !== undefined
          ? `${formatVramMb(source.available_vram_mb)} free / `
          : '';
      pills.push(`${freeText}${formatVramMb(source.total_vram_mb)}`);
    }
  }
  if (source.compute_capability) {
    pills.push(`CC ${source.compute_capability}`);
  }
  if (source.driver_version) {
    pills.push(`Driver ${source.driver_version}`);
  }
  if (source.cuda_version) {
    pills.push(source.cuda_version);
  }
  if (source.pytorch_version) {
    pills.push(`PyTorch ${source.pytorch_version}`);
  }
  return pills;
}

export async function computeBlobSha256(blob: Blob): Promise<string> {
  const buffer = await blob.arrayBuffer();
  const digest = await crypto.subtle.digest('SHA-256', buffer);
  const bytes = new Uint8Array(digest);
  return Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
}
