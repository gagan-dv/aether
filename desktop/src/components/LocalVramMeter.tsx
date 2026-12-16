import type { LocalGpuMetrics } from '../utils/format';

const VRAM_RING_RADIUS = 22;
const VRAM_RING_CIRCUMFERENCE = 2 * Math.PI * VRAM_RING_RADIUS;

interface LocalVramMeterProps {
  metrics: LocalGpuMetrics;
}

/**
 * Compact VRAM ring + linear progress bar card showing local GPU memory allocation.
 */
export function LocalVramMeter({ metrics }: LocalVramMeterProps) {
  const vramRingOffset =
    VRAM_RING_CIRCUMFERENCE - (metrics.usedVramPct / 100) * VRAM_RING_CIRCUMFERENCE;

  return (
    <div className="home-vram-panel" aria-label="VRAM memory usage">
      <div className="home-vram-ring-wrap">
        <svg
          width="54"
          height="54"
          viewBox="0 0 54 54"
          className="home-vram-ring-svg"
          aria-hidden="true"
        >
          <circle
            cx="27"
            cy="27"
            r={VRAM_RING_RADIUS}
            className="home-vram-ring-track"
          />
          <circle
            cx="27"
            cy="27"
            r={VRAM_RING_RADIUS}
            className="home-vram-ring-fill"
            strokeDasharray={VRAM_RING_CIRCUMFERENCE}
            strokeDashoffset={vramRingOffset}
            transform="rotate(-90 27 27)"
          />
        </svg>
        <span className="home-vram-ring-label mono-data">
          {metrics.usedVramPct}%
        </span>
      </div>

      <div className="home-vram-details">
        <div className="home-vram-row">
          <span className="home-vram-title">VRAM Memory Usage</span>
          <span className="home-vram-ratio mono-data">
            {metrics.usedVram} MB / {metrics.totalVram} MB
          </span>
        </div>

        <div className="home-vram-track" aria-hidden="true">
          <div
            className="home-vram-fill"
            style={{ width: `${metrics.usedVramPct}%` }}
          />
        </div>

        <div className="home-vram-meta mono-data">
          <span>
            Available VRAM: <strong>{metrics.availableVram} MB</strong>
          </span>
          <span>
            Allocated: <strong>{metrics.usedVram} MB</strong>
          </span>
          <span>
            Core Temp: <strong>{metrics.tempLabel}</strong>
          </span>
          <span>
            Status: <strong>{metrics.statusLabel}</strong>
          </span>
        </div>
      </div>
    </div>
  );
}
