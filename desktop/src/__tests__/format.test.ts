import { describe, expect, it } from 'vitest';
import type { JobStatus } from '../types/aether';
import {
  JOB_STATUS_META,
  formatBytes,
  formatCompactGpuName,
  formatOwnerGpuLabel,
  formatSeconds,
  formatVramAvailabilityGb,
  isPendingJobStatus,
} from '../utils/format';

describe('format helpers and unified job status metadata', () => {
  it('unifies pending and pending_approval status badges consistently', () => {
    expect(JOB_STATUS_META.pending).toEqual({
      label: 'Pending Approval',
      tone: 'is-amber',
    });
    expect(JOB_STATUS_META.pending_approval).toEqual(JOB_STATUS_META.pending);

    expect(isPendingJobStatus('pending')).toBe(true);
    expect(isPendingJobStatus('pending_approval')).toBe(true);

    const nonPending: JobStatus[] = [
      'approved',
      'running',
      'completed',
      'failed',
      'rejected',
      'stopped',
    ];
    for (const status of nonPending) {
      expect(isPendingJobStatus(status)).toBe(false);
    }
  });

  it('formats phase durations clearly across sub-10s and longer intervals', () => {
    expect(formatSeconds(0)).toBe('0.00s');
    expect(formatSeconds(4.26)).toBe('4.26s');
    expect(formatSeconds(12.34)).toBe('12.3s');
    expect(formatSeconds(-1)).toBe('--');
  });

  it('formats artifact byte sizes across B, KB, MB, and GB', () => {
    expect(formatBytes(0)).toBe('0 B');
    expect(formatBytes(512)).toBe('512 B');
    expect(formatBytes(1024)).toBe('1.0 KB');
    expect(formatBytes(1024 * 1024)).toBe('1.0 MB');
  });

  it('strips vendor prefixes and trailing GPU suffix cleanly for GPU and owner titles', () => {
    expect(formatCompactGpuName('NVIDIA GeForce RTX 4050 Laptop GPU')).toBe('RTX 4050 Laptop');
    expect(formatCompactGpuName('NVIDIA RTX A4000 GPU')).toBe('RTX A4000');
    expect(formatCompactGpuName('AMD Radeon RX 7900 XTX GPU')).toBe('RX 7900 XTX');
    expect(formatOwnerGpuLabel('jibin', 'NVIDIA GeForce RTX 4050 Laptop GPU')).toBe(
      "jibin's RTX 4050 Laptop",
    );
    expect(formatVramAvailabilityGb(6144, 5530)).toBe('5.4 / 6.0 GB free');
    expect(formatVramAvailabilityGb(12288, null)).toBe('12.0 GB');
    expect(formatVramAvailabilityGb(0)).toBeNull();
  });
});
