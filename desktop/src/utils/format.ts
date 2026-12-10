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
