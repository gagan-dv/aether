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
  const workerBadgeReady =
    telemetry.worker_status === 'online_ready' ||
    telemetry.worker_status === 'busy';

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

      <div
        className="vram-segments"
        role="img"
        aria-label={`Local VRAM allocation: ${mbLabel}`}
      >
        {Array.from({ length: 24 }, (_, idx) => {
          const isUsed = idx < usedSegments;
          const segmentClass = isUsed
            ? isEnabled
              ? 'is-used-live'
              : 'is-used-local'
            : 'is-free';
          return <div key={idx} className={`vram-segment ${segmentClass}`} />;
        })}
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
            {telemetry.temperature_c}°C core temp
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
            {isEnabled ? 'Accepting trusted peers' : 'Kill-switch disengaged'}
          </span>
        </div>

        <div className="metric-cell">
          <span className="metric-label">Local Worker</span>
          <span className="metric-value mono-data">
            {telemetry.worker_name}
          </span>
          <span className="metric-sub mono-data">
            {isEnabled
              ? `Peer listen :${telemetry.listen_port}`
              : 'Mesh port closed'}
          </span>
        </div>
      </div>
    </section>
  );
}

