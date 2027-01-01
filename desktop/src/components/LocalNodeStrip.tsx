import { Loader2, Play, Plus, ShieldCheck, Square } from 'lucide-react';
import type { LocalGpuTelemetry } from '../types/aether';
import { deriveLocalGpuMetrics } from '../utils/format';
import { trackCardSpotlight } from '../utils/spotlight';

interface LocalNodeStripProps {
  telemetry: LocalGpuTelemetry | null;
  isToggling: boolean;
  onToggleSharing: () => void;
  canControlManagedWorker: boolean;
  isManagedRunning: boolean;
  workerActionBusy: boolean;
  onStartManagedWorker?: () => Promise<void>;
  onStopManagedWorker?: () => Promise<void>;
  canSetupGpu?: boolean;
  setupBusy?: boolean;
  onEnableGpuSetup?: () => void;
  onNewJob: () => void;
}

/**
 * Compact full-width horizontal Local Node telemetry, sharing interlock, and primary action strip.
 */
export function LocalNodeStrip({
  telemetry,
  isToggling,
  onToggleSharing,
  canControlManagedWorker,
  isManagedRunning,
  workerActionBusy,
  onStartManagedWorker,
  onStopManagedWorker,
  canSetupGpu = false,
  setupBusy = false,
  onEnableGpuSetup,
  onNewJob,
}: LocalNodeStripProps) {
  const metrics = deriveLocalGpuMetrics(telemetry);
  const actionLabel = metrics.hasWorker
    ? metrics.isSharingEnabled
      ? 'Disable GPU Sharing'
      : 'Enable GPU Sharing'
    : 'GPU sharing toggle (worker required)';
  const sharingText = metrics.isSharingEnabled ? 'Enabled' : 'Paused';
  const accessibleSharingState =
    metrics.isOffline && metrics.hasWorker
      ? 'WORKER OFFLINE'
      : metrics.isSharingEnabled
        ? 'SHARING ENABLED'
        : 'SHARING PAUSED';

  return (
    <section
      className="local-node-strip bento-card"
      onMouseMove={trackCardSpotlight}
      aria-label="Local GPU provider status and kill-switch"
    >
      <div className="local-node-facts">
        <div className="local-node-identity">
          <span className="local-node-title">
            Local Node: <span className="local-node-gpu">{metrics.gpuLabel}</span>
          </span>
          <span className={`peer-status-pill ${metrics.statusDotTone}`}>
            <span className="peer-status-dot" aria-hidden="true" />
            <span>{metrics.statusLabel}</span>
          </span>
        </div>

        <span className="local-node-metric mono-data">
          <span className="local-node-label">VRAM:</span>{' '}
          <strong>
            {metrics.usedVram} MB / {metrics.totalVram} MB
          </strong>
        </span>

        <span className="local-node-metric mono-data">
          <span className="local-node-label">Load:</span>{' '}
          <strong>{metrics.utilPct}%</strong>
        </span>

        <span className="local-node-metric mono-data">
          <span className="local-node-label">Temp:</span>{' '}
          <strong>{metrics.tempLabel}</strong>
        </span>

        <div
          className="local-node-sharing"
          title={metrics.hasWorker ? `${accessibleSharingState} — ${actionLabel}` : 'Start a local worker agent to toggle GPU sharing'}
        >
          <span className="local-node-label">Sharing:</span>
          <strong className={metrics.isSharingEnabled && !metrics.isOffline ? 'is-sharing-on' : 'is-sharing-off'}>
            {sharingText}
          </strong>
          <button
            type="button"
            className={`strip-switch-btn${metrics.isSharingEnabled ? ' is-armed' : ''}`}
            aria-pressed={metrics.isSharingEnabled}
            aria-busy={isToggling}
            aria-label={actionLabel}
            disabled={isToggling || !metrics.hasWorker}
            onClick={onToggleSharing}
            title={accessibleSharingState}
          >
            <span className="strip-switch-thumb" aria-hidden="true" />
            <span className="sr-only">{accessibleSharingState}</span>
          </button>
        </div>
      </div>

      <div className="local-node-actions">
        {canSetupGpu && !isManagedRunning && !metrics.hasWorker ? (
          <button
            type="button"
            className="btn-secondary strip-worker-btn"
            disabled={setupBusy || workerActionBusy}
            onClick={onEnableGpuSetup}
          >
            {setupBusy ? (
              <Loader2 size={13} className="spin" aria-hidden="true" />
            ) : (
              <ShieldCheck size={13} strokeWidth={2} aria-hidden="true" />
            )}
            <span>Enable GPU Sharing</span>
          </button>
        ) : null}

        {canControlManagedWorker ? (
          isManagedRunning ? (
            <button
              type="button"
              className="btn-danger-ghost strip-worker-btn"
              disabled={workerActionBusy}
              onClick={() => void onStopManagedWorker?.()}
            >
              {workerActionBusy ? (
                <Loader2 size={13} className="spin" aria-hidden="true" />
              ) : (
                <Square size={12} strokeWidth={2.2} aria-hidden="true" />
              )}
              <span>Stop Worker</span>
            </button>
          ) : (
            <button
              type="button"
              className="btn-secondary strip-worker-btn"
              disabled={workerActionBusy}
              onClick={() => void onStartManagedWorker?.()}
            >
              {workerActionBusy ? (
                <Loader2 size={13} className="spin" aria-hidden="true" />
              ) : (
                <Play size={12} strokeWidth={2.1} aria-hidden="true" />
              )}
              <span>Start Worker</span>
            </button>
          )
        ) : null}

        <button
          type="button"
          className="btn-primary strip-new-job-btn"
          aria-label="New Training Job"
          onClick={onNewJob}
          title="Submit a training job to a shared peer GPU"
        >
          <Plus size={14} strokeWidth={2.25} aria-hidden="true" />
          <span>New Job</span>
        </button>
      </div>
    </section>
  );
}
