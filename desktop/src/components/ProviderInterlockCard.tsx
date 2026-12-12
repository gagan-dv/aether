import type { LocalGpuTelemetry, WorkerStatus } from '../types/aether';
import { computeVramSegments, formatVramPair } from '../utils/format';
import { trackCardSpotlight } from '../utils/spotlight';

interface ProviderInterlockCardProps {
  telemetry: LocalGpuTelemetry;
  utilizationHistory: number[];
  isToggling: boolean;
  onToggleSharing: () => void;
}

const WORKER_STATUS_LABEL: Record<WorkerStatus, string> = {
  online_ready: 'Online · Ready',
  sharing_paused: 'Paused · Local Only',
  busy: 'Active · Running Job',
  offline: 'Offline',
};

const DIAL_CENTER = 66;
const OUTER_RADIUS = 50;
const OUTER_CIRCUMFERENCE = 2 * Math.PI * OUTER_RADIUS;
const INNER_RADIUS = 40;
const INNER_CIRCUMFERENCE = 2 * Math.PI * INNER_RADIUS;
const DIAL_SWEEP_DEGREES = 240;
const DIAL_START_ANGLE = 150;
const OUTER_ARC_LENGTH = OUTER_CIRCUMFERENCE * (DIAL_SWEEP_DEGREES / 360);
const INNER_ARC_LENGTH = INNER_CIRCUMFERENCE * (DIAL_SWEEP_DEGREES / 360);
const TICK_RATIOS = [0, 0.2, 0.4, 0.6, 0.8, 1];

function polarPoint(radius: number, angleDeg: number): { x: number; y: number } {
  const rad = (angleDeg * Math.PI) / 180;
  return {
    x: Number((DIAL_CENTER + radius * Math.cos(rad)).toFixed(2)),
    y: Number((DIAL_CENTER + radius * Math.sin(rad)).toFixed(2)),
  };
}

function buildSparklinePoints(
  samples: number[],
  width: number,
  height: number,
): {
  hasTrend: boolean;
  linePoints: string;
  areaPoints: string;
  lastX: number;
  lastY: number;
} {
  const hasTrend = samples.length >= 2;
  const minX = 4;
  const maxX = width - 4;
  const minY = 8;
  const maxY = height - 6;
  const spanX = maxX - minX;
  const spanY = maxY - minY;

  if (!hasTrend) {
    const val = samples[0] ?? 0;
    const pct = Math.max(0, Math.min(100, val)) / 100;
    const y = Number((maxY - pct * spanY).toFixed(1));
    const linePoints = `${minX},${y} ${maxX},${y}`;
    return {
      hasTrend: false,
      linePoints,
      areaPoints: `${minX},${height - 2} ${linePoints} ${maxX},${height - 2}`,
      lastX: maxX,
      lastY: y,
    };
  }

  const coords = samples.map((val, idx) => {
    const pct = Math.max(0, Math.min(100, val)) / 100;
    const x = minX + (idx / (samples.length - 1)) * spanX;
    const y = maxY - pct * spanY;
    return { x: Number(x.toFixed(1)), y: Number(y.toFixed(1)) };
  });

  const linePoints = coords.map((p) => `${p.x},${p.y}`).join(' ');
  const first = coords[0];
  const last = coords[coords.length - 1];
  const areaPoints = `${first.x},${height - 2} ${linePoints} ${last.x},${height - 2}`;
  return { hasTrend: true, linePoints, areaPoints, lastX: last.x, lastY: last.y };
}

export function ProviderInterlockCard({
  telemetry,
  utilizationHistory,
  isToggling,
  onToggleSharing,
}: ProviderInterlockCardProps) {
  const { mbLabel } = formatVramPair(
    telemetry.available_vram_mb,
    telemetry.total_vram_mb,
  );
  const { usedSegments } = computeVramSegments(
    telemetry.available_vram_mb,
    telemetry.total_vram_mb,
    24,
  );

  const isEnabled = telemetry.sharing_enabled;
  const hasRegisteredWorker = telemetry.worker_id !== null;
  const hasVramTelemetry =
    telemetry.total_vram_mb > 0 && telemetry.worker_status !== 'offline';
  const workerBadgeReady =
    telemetry.worker_status === 'online_ready' ||
    telemetry.worker_status === 'busy';
  const usedSegmentTone = isEnabled ? 'is-used-live' : 'is-used-local';

  const utilClamped = Math.max(0, Math.min(100, telemetry.utilization_percent));
  const vramUsedPercent = hasVramTelemetry
    ? Math.round(
        ((telemetry.total_vram_mb - telemetry.available_vram_mb) /
          telemetry.total_vram_mb) *
          100,
      )
    : 0;
  const utilStrokeLength = (utilClamped / 100) * OUTER_ARC_LENGTH;
  const utilStrokeDashoffset = OUTER_ARC_LENGTH - utilStrokeLength;
  const vramStrokeLength = (vramUsedPercent / 100) * INNER_ARC_LENGTH;
  const vramStrokeDashoffset = INNER_ARC_LENGTH - vramStrokeLength;
  const needleAngle = DIAL_START_ANGLE + (utilClamped / 100) * DIAL_SWEEP_DEGREES;
  const needleTip = polarPoint(OUTER_RADIUS, needleAngle);

  const dialToneClass =
    telemetry.worker_status === 'offline'
      ? 'is-muted'
      : isEnabled || telemetry.worker_status === 'busy'
        ? telemetry.worker_status === 'busy'
          ? 'is-indigo'
          : 'is-sage'
        : 'is-indigo';

  const outerStrokeUrl =
    dialToneClass === 'is-sage'
      ? 'url(#dial-grad-emerald)'
      : dialToneClass === 'is-indigo'
        ? 'url(#dial-grad-indigo)'
        : 'url(#dial-grad-muted)';

  const sparkAreaUrl =
    dialToneClass === 'is-sage'
      ? 'url(#spark-grad-emerald)'
      : dialToneClass === 'is-indigo'
        ? 'url(#spark-grad-indigo)'
        : 'url(#spark-grad-muted)';

  const washClass =
    telemetry.worker_status === 'busy'
      ? 'is-wash-indigo'
      : isEnabled && telemetry.worker_status !== 'offline'
        ? 'is-wash-emerald'
        : '';

  const spark = buildSparklinePoints(
    utilizationHistory.length > 0 ? utilizationHistory : [utilClamped],
    260,
    56,
  );

  const availVramShort = `${telemetry.available_vram_mb.toLocaleString('en-US')} MB`;
  const availGb = (telemetry.available_vram_mb / 1024).toFixed(1);
  const totalGb = (telemetry.total_vram_mb / 1024).toFixed(1);

  const isWorkerOffline =
    hasRegisteredWorker && telemetry.worker_status === 'offline';
  const capsuleStateClass = isWorkerOffline
    ? 'is-offline'
    : isEnabled
      ? 'is-enabled'
      : 'is-paused';
  const statusLabel = isWorkerOffline
    ? 'WORKER OFFLINE'
    : isEnabled
      ? 'SHARING ENABLED'
      : 'SHARING PAUSED';
  const actionLabel = isEnabled
    ? 'Disable GPU Sharing'
    : 'Enable GPU Sharing';

  return (
    <section
      className={`interlock-card bento-card ${washClass}`}
      onMouseMove={trackCardSpotlight}
      aria-label="Local GPU provider status and kill-switch"
    >
      <div className="interlock-header">
        <div className="gpu-identity-text">
          <span className="gpu-device-name">{telemetry.gpu_name}</span>
          <span className="gpu-arch-spec">
            {telemetry.architecture} · {telemetry.cuda_version}
          </span>
        </div>

        <div
          className={`interlock-capsule ${capsuleStateClass}`}
          title={
            hasRegisteredWorker
              ? actionLabel
              : 'Start a local worker agent to toggle GPU sharing'
          }
        >
          <button
            type="button"
            aria-pressed={isEnabled}
            aria-busy={isToggling}
            aria-label={actionLabel}
            disabled={isToggling || !hasRegisteredWorker}
            onClick={onToggleSharing}
            className="interlock-capsule-btn"
          >
            <span
              className={`interlock-status-dot ${capsuleStateClass}`}
              aria-hidden="true"
            />
            <span className="interlock-status-stack">
              <span className="interlock-status-primary">{statusLabel}</span>
              <span className="interlock-status-action" aria-hidden="true">
                {actionLabel}
              </span>
            </span>
            <span className="interlock-capsule-divider" aria-hidden="true" />
            <span
              className={`interlock-switch-track ${
                isEnabled ? 'is-armed' : 'is-paused'
              }`}
              aria-hidden="true"
            >
              <span className="interlock-switch-thumb" />
            </span>
          </button>
        </div>
      </div>

      <div className="interlock-visual-grid">
        <div
          className="dial-well"
          role="img"
          aria-label={`GPU utilization ${utilClamped}% and VRAM used ${vramUsedPercent}%`}
        >
          <svg
            className="telemetry-dial-svg"
            viewBox="0 0 132 132"
            aria-hidden="true"
          >
            <defs>
              <linearGradient
                id="dial-grad-emerald"
                x1="0%"
                y1="100%"
                x2="100%"
                y2="0%"
              >
                <stop offset="0%" stopColor="#059669" />
                <stop offset="55%" stopColor="#10B981" />
                <stop offset="100%" stopColor="#6EE7B7" />
              </linearGradient>
              <linearGradient
                id="dial-grad-indigo"
                x1="0%"
                y1="100%"
                x2="100%"
                y2="0%"
              >
                <stop offset="0%" stopColor="#4F46E5" />
                <stop offset="55%" stopColor="#6366F1" />
                <stop offset="100%" stopColor="#A5B4FC" />
              </linearGradient>
              <linearGradient
                id="dial-grad-muted"
                x1="0%"
                y1="0%"
                x2="100%"
                y2="0%"
              >
                <stop offset="0%" stopColor="#475569" />
                <stop offset="100%" stopColor="#64748B" />
              </linearGradient>
              <linearGradient
                id="dial-vram-grad"
                x1="0%"
                y1="100%"
                x2="100%"
                y2="0%"
              >
                <stop offset="0%" stopColor="#4F46E5" />
                <stop offset="100%" stopColor="#A5B4FC" />
              </linearGradient>
              <filter id="dial-arc-glow" x="-25%" y="-25%" width="150%" height="150%">
                <feDropShadow
                  dx="0"
                  dy="0"
                  stdDeviation="2.8"
                  floodColor={dialToneClass === 'is-sage' ? '#10B981' : '#6366F1'}
                  floodOpacity="0.55"
                />
              </filter>
            </defs>

            {TICK_RATIOS.map((ratio) => {
              const angle = DIAL_START_ANGLE + ratio * DIAL_SWEEP_DEGREES;
              const p1 = polarPoint(57.5, angle);
              const p2 = polarPoint(61.5, angle);
              return (
                <line
                  key={ratio}
                  x1={p1.x}
                  y1={p1.y}
                  x2={p2.x}
                  y2={p2.y}
                  className={`dial-tick${ratio === 0 || ratio === 0.6 || ratio === 1 ? ' is-major' : ''}`}
                />
              );
            })}

            <circle
              cx={DIAL_CENTER}
              cy={DIAL_CENTER}
              r={OUTER_RADIUS}
              className="dial-track-arc"
              strokeDasharray={`${OUTER_ARC_LENGTH} ${OUTER_CIRCUMFERENCE}`}
              transform={`rotate(${DIAL_START_ANGLE} ${DIAL_CENTER} ${DIAL_CENTER})`}
            />
            <circle
              cx={DIAL_CENTER}
              cy={DIAL_CENTER}
              r={OUTER_RADIUS}
              className={`dial-active-arc ${dialToneClass}`}
              stroke={outerStrokeUrl}
              filter={utilClamped > 0 ? 'url(#dial-arc-glow)' : undefined}
              strokeDasharray={`${OUTER_ARC_LENGTH} ${OUTER_CIRCUMFERENCE}`}
              strokeDashoffset={utilStrokeDashoffset}
              transform={`rotate(${DIAL_START_ANGLE} ${DIAL_CENTER} ${DIAL_CENTER})`}
            />
            <circle
              cx={DIAL_CENTER}
              cy={DIAL_CENTER}
              r={INNER_RADIUS}
              className="dial-vram-track"
              strokeDasharray={`${INNER_ARC_LENGTH} ${INNER_CIRCUMFERENCE}`}
              transform={`rotate(${DIAL_START_ANGLE} ${DIAL_CENTER} ${DIAL_CENTER})`}
            />
            <circle
              cx={DIAL_CENTER}
              cy={DIAL_CENTER}
              r={INNER_RADIUS}
              className="dial-vram-active"
              stroke="url(#dial-vram-grad)"
              strokeDasharray={`${INNER_ARC_LENGTH} ${INNER_CIRCUMFERENCE}`}
              strokeDashoffset={vramStrokeDashoffset}
              transform={`rotate(${DIAL_START_ANGLE} ${DIAL_CENTER} ${DIAL_CENTER})`}
            />
            <circle
              cx={needleTip.x}
              cy={needleTip.y}
              r="3.5"
              className={`dial-tip-dot ${dialToneClass}`}
            />
          </svg>
          <div className="dial-center-readout">
            <span className="dial-value mono-data">{utilClamped}%</span>
            <span className="dial-caption">GPU Load</span>
          </div>
        </div>

        <div className="vram-spark-column">
          <div className="vram-meter">
            <div className="vram-meter-top">
              <span className="metric-label">VRAM Allocation</span>
              <span className="mono-data vram-readout-inline">
                {mbLabel} · {vramUsedPercent}% used
              </span>
            </div>

            <div
              className="vram-segments"
              role="img"
              aria-label={`Local VRAM allocation: ${mbLabel}`}
            >
              {Array.from({ length: 24 }, (_, idx) => {
                if (!hasVramTelemetry) {
                  return <div key={idx} className="vram-segment is-idle" />;
                }
                const isUsed = idx < usedSegments;
                const segmentClass = isUsed ? usedSegmentTone : 'is-free';
                return (
                  <div key={idx} className={`vram-segment ${segmentClass}`} />
                );
              })}
            </div>

            <div className="vram-legend" aria-hidden="true">
              <span className="vram-legend-item">
                <span
                  className={`vram-legend-swatch ${
                    hasVramTelemetry ? usedSegmentTone : 'is-idle'
                  }`}
                />
                <span>Used</span>
              </span>
              <span className="vram-legend-item">
                <span
                  className={`vram-legend-swatch ${
                    hasVramTelemetry ? 'is-free' : 'is-idle'
                  }`}
                />
                <span>Free</span>
              </span>
            </div>
          </div>

          <div className="sparkline-well">
            <div className="sparkline-header">
              <span className="metric-label">5s Utilization Trend</span>
              <span className="mono-data sparkline-meta">
                {utilizationHistory.length} poll
                {utilizationHistory.length === 1 ? '' : 's'}
              </span>
            </div>
            <svg
              className="sparkline-svg"
              viewBox="0 0 260 56"
              preserveAspectRatio="none"
              aria-hidden="true"
            >
              <defs>
                <linearGradient id="spark-grad-emerald" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor="rgba(16, 185, 129, 0.34)" />
                  <stop offset="100%" stopColor="rgba(16, 185, 129, 0.01)" />
                </linearGradient>
                <linearGradient id="spark-grad-indigo" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor="rgba(99, 102, 241, 0.36)" />
                  <stop offset="100%" stopColor="rgba(99, 102, 241, 0.02)" />
                </linearGradient>
                <linearGradient id="spark-grad-muted" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor="rgba(132, 146, 168, 0.2)" />
                  <stop offset="100%" stopColor="rgba(132, 146, 168, 0.0)" />
                </linearGradient>
              </defs>

              <line x1="4" y1="10" x2="256" y2="10" className="sparkline-grid-line" />
              <line x1="4" y1="28" x2="256" y2="28" className="sparkline-grid-line" />
              <line x1="4" y1="48" x2="256" y2="48" className="sparkline-grid-line" />

              <polygon points={spark.areaPoints} fill={sparkAreaUrl} />
              <polyline
                points={spark.linePoints}
                className={`sparkline-line ${dialToneClass}`}
              />
              <circle
                cx={spark.lastX}
                cy={spark.lastY}
                r="5.5"
                className={`sparkline-dot-halo ${dialToneClass}`}
              />
              <circle
                cx={spark.lastX}
                cy={spark.lastY}
                r="2.7"
                className={`sparkline-dot ${dialToneClass}`}
              />
            </svg>
          </div>
        </div>
      </div>

      <div className="interlock-metrics">
        <div className="metric-cell">
          <span className="metric-label">Available VRAM</span>
          <span className="metric-value is-hero mono-data">{availVramShort}</span>
          <span className="metric-sub mono-data">
            {availGb} / {totalGb} GB free
          </span>
        </div>

        <div className="metric-cell">
          <span className="metric-label">Core Temp</span>
          <span className="metric-value is-hero mono-data">
            {telemetry.temperature_c !== null
              ? `${telemetry.temperature_c}°C`
              : '--'}
          </span>
          <span className="metric-sub">
            {telemetry.temperature_c !== null
              ? 'NVML sensor'
              : 'Sensor offline'}
          </span>
        </div>

        <div className="metric-cell">
          <span className="metric-label">Worker Status</span>
          <span
            className={`worker-badge ${
              workerBadgeReady ? 'is-ready' : 'is-paused'
            }`}
          >
            {WORKER_STATUS_LABEL[telemetry.worker_status]}
          </span>
          <span className="metric-sub">
            {!hasRegisteredWorker
              ? 'No daemon registered'
              : isEnabled
                ? 'Accepting trusted peers'
                : 'Kill-switch disengaged'}
          </span>
        </div>

        <div className="metric-cell">
          <span className="metric-label">Local Worker</span>
          <span className="metric-value mono-data">
            {telemetry.worker_name}
          </span>
          <span className="metric-sub mono-data">
            {!hasRegisteredWorker
              ? 'Run worker/agent.py'
              : isEnabled
                ? telemetry.listen_port
                  ? `Peer listen :${telemetry.listen_port}`
                  : 'Sharing enabled'
                : 'Mesh port closed'}
          </span>
        </div>
      </div>
    </section>
  );
}
