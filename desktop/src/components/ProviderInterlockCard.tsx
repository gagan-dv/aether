import { Power, ShieldCheck, ShieldOff } from 'lucide-react';
import type { LocalGpuTelemetry, WorkerStatus } from '../types/aether';
import { computeVramSegments, formatVramPair } from '../utils/format';

interface ProviderInterlockCardProps {
  telemetry: LocalGpuTelemetry;
  isToggling: boolean;
  onToggleSharing: () => void;
}

const WORKER_STATUS_LABEL: Record<WorkerStatus, string> = {
  online_ready: 'Online · Ready',
  sharing_paused: 'Paused · Local Only',
  busy: 'Active · Running Job',
  offline: 'Offline',
};

export function ProviderInterlockCard({
  telemetry,
  isToggling,
  onToggleSharing,
}: ProviderInterlockCardProps) {
  const { mbLabel, gbLabel } = formatVramPair(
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

  return (
    <section
      className="interlock-card"
      aria-label="Local GPU provider status and kill-switch"
    >
      <div className="interlock-header">
        <div className="interlock-identity">
          <span
            className={`sharing-tally ${
              isEnabled ? 'is-enabled' : 'is-paused'
            }`}
          >
            {isEnabled ? (
              <ShieldCheck size={13} strokeWidth={2} aria-hidden="true" />
            ) : (
              <ShieldOff size={13} strokeWidth={2} aria-hidden="true" />
            )}
            <span>{isEnabled ? 'SHARING ENABLED' : 'SHARING PAUSED'}</span>
          </span>

          <span className="gpu-device-name">{telemetry.gpu_name}</span>
          <span className="gpu-arch-spec">
            {telemetry.architecture} · {telemetry.cuda_version}
          </span>
        </div>

        <button
          type="button"
          aria-pressed={isEnabled}
          aria-busy={isToggling}
          disabled={isToggling || !hasRegisteredWorker}
          title={
            hasRegisteredWorker
              ? undefined
              : 'Start a local worker agent to toggle GPU sharing'
          }
          onClick={onToggleSharing}
          className={`kill-switch-btn ${
            isEnabled ? 'is-enabled' : 'is-paused'
          }`}
        >
          <Power size={14} strokeWidth={2.1} aria-hidden="true" />
          <span>
            {isEnabled ? 'Disable GPU Sharing' : 'Enable GPU Sharing'}
          </span>
        </button>
      </div>

      <div className="vram-meter">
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
            return <div key={idx} className={`vram-segment ${segmentClass}`} />;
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

      <div className="interlock-metrics">
        <div className="metric-cell">
          <span className="metric-label">Available / Total VRAM</span>
          <span className="metric-value mono-data">{mbLabel}</span>
          <span className="metric-sub mono-data">{gbLabel}</span>
        </div>

        <div className="metric-cell">
          <span className="metric-label">GPU Utilization</span>
          <span className="metric-value mono-data">
            {telemetry.utilization_percent}%
          </span>
          <span className="metric-sub mono-data">
            {telemetry.temperature_c !== null
              ? `${telemetry.temperature_c}°C core temp`
              : 'Thermal sensor offline'}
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

