import type { JobStatus } from '../types/aether';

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

export function formatVramPair(availableMb: number, totalMb: number): {
  mbLabel: string;
  gbLabel: string;
} {
  const availGb = (availableMb / 1024).toFixed(1);
  const totalGb = (totalMb / 1024).toFixed(1);
  return {
    mbLabel: `${availableMb.toLocaleString('en-US')} / ${totalMb.toLocaleString('en-US')} MB`,
    gbLabel: `${availGb} / ${totalGb} GB free`,
  };
}

export function computeVramSegments(
  availableMb: number,
  totalMb: number,
  segmentCount = 24,
): { usedSegments: number; freeSegments: number } {
  if (totalMb <= 0) {
    return { usedSegments: 0, freeSegments: segmentCount };
  }
  const usedRatio = Math.max(0, Math.min(1, (totalMb - availableMb) / totalMb));
  const usedSegments = Math.round(usedRatio * segmentCount);
  return {
    usedSegments,
    freeSegments: Math.max(0, segmentCount - usedSegments),
  };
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
    .trim();
}

export async function computeBlobSha256(blob: Blob): Promise<string> {
  const buffer = await blob.arrayBuffer();
  const digest = await crypto.subtle.digest('SHA-256', buffer);
  const bytes = new Uint8Array(digest);
  return Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
}
