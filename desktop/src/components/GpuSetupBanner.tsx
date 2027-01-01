import { AlertCircle, AlertTriangle, CheckCircle2, RotateCcw, X } from 'lucide-react';
import type { GpuSetupStatus } from '../vite-env';

interface GpuSetupBannerProps {
  status: GpuSetupStatus;
  busy: boolean;
  onCancel: () => void;
  onRetry: () => void;
}

/**
 * Displays live bootstrap progress, cancellation, retry, and Polkit/no-GPU feedback for setup-worker.sh.
 */
export function GpuSetupBanner({
  status,
  busy,
  onCancel,
  onRetry,
}: GpuSetupBannerProps) {
  if (status.state === 'idle' || (status.state === 'completed' && status.checkOnly)) {
    return null;
  }

  const isRunning = status.running || status.state === 'running';
  const isNoGpu = status.state === 'skipped_no_gpu';
  const isCompleted = status.state === 'completed';
  const isError = status.state === 'error';
  const isCancelled = status.state === 'cancelled';

  const toneClass = isError
    ? ' is-error'
    : isNoGpu || isCancelled
      ? ' is-warn'
      : isCompleted
        ? ' is-done'
        : '';

  const stepPrefix =
    status.step > 0 ? `Step ${status.step}/${status.totalSteps} · ` : '';
  const headingText = isCompleted
    ? 'GPU worker prerequisites ready'
    : isNoGpu
      ? 'No NVIDIA GPU detected'
      : isCancelled
        ? status.label || 'Setup cancelled'
        : isError
          ? 'GPU setup failed'
          : `${stepPrefix}${status.label || 'Preparing GPU worker...'}`;

  const detailText = status.error || (isNoGpu ? status.label : null);

  return (
    <section
      className={`gpu-setup-banner bento-card${toneClass}`}
      aria-label="GPU worker setup progress"
      aria-live="polite"
    >
      <div className="gpu-setup-top">
        <div className="gpu-setup-heading-group">
          {isError ? (
            <AlertCircle size={15} strokeWidth={1.9} aria-hidden="true" />
          ) : isNoGpu || isCancelled ? (
            <AlertTriangle size={15} strokeWidth={1.9} aria-hidden="true" />
          ) : isCompleted ? (
            <CheckCircle2 size={15} strokeWidth={1.9} aria-hidden="true" />
          ) : null}
          <span className="gpu-setup-heading">{headingText}</span>
        </div>

        <div className="gpu-setup-controls">
          <span className="gpu-setup-pct mono-data">{status.percent}%</span>
          {isRunning ? (
            <button
              type="button"
              className="btn-ghost-sm gpu-setup-action-btn"
              onClick={onCancel}
            >
              <X size={12} strokeWidth={2} aria-hidden="true" />
              <span>Cancel</span>
            </button>
          ) : isError || isCancelled ? (
            <button
              type="button"
              className="btn-secondary gpu-setup-action-btn"
              disabled={busy}
              onClick={onRetry}
            >
              <RotateCcw size={12} strokeWidth={2} aria-hidden="true" />
              <span>Retry</span>
            </button>
          ) : null}
        </div>
      </div>

      <div
        className="gpu-setup-track"
        role="progressbar"
        aria-label="GPU worker setup progress bar"
        aria-valuenow={status.percent}
        aria-valuemin={0}
        aria-valuemax={100}
      >
        <div
          className={`gpu-setup-fill${toneClass}`}
          style={{ width: `${Math.max(0, Math.min(100, status.percent))}%` }}
        />
      </div>

      {detailText ? (
        <p className="gpu-setup-detail" role={isError ? 'alert' : 'note'}>
          {detailText}
        </p>
      ) : null}
    </section>
  );
}
