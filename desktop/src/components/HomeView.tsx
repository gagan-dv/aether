import { useEffect } from 'react';
import { AlertCircle, Loader2, Play, Plus, ShieldCheck, Square } from 'lucide-react';
import { useClusterSync } from '../context/ClusterSyncContext';
import type { User } from '../types/aether';
import type { GpuSetupStatus, ManagedWorkerStatus } from '../vite-env';
import { deriveLocalGpuMetrics } from '../utils/format';
import { trackCardSpotlight } from '../utils/spotlight';
import { GpuSetupBanner } from './GpuSetupBanner';
import { LocalVramMeter } from './LocalVramMeter';
import { PeersView } from './PeersView';

interface HomeViewProps {
  user: User;
  managedWorkerStatus?: ManagedWorkerStatus | null;
  workerActionBusy?: boolean;
  onStartManagedWorker?: () => Promise<void>;
  onStopManagedWorker?: () => Promise<void>;
  gpuSetupStatus?: GpuSetupStatus | null;
  gpuSetupBusy?: boolean;
  onRunGpuSetup?: () => Promise<void>;
  onCancelGpuSetup?: () => Promise<void>;
  onSelectJob: (jobId: string) => void;
  onNewJob: () => void;
  onSubmitJobToWorker: (workerId: string) => void;
  onOpenPeers: () => void;
}

export function HomeView({
  user,
  managedWorkerStatus = null,
  workerActionBusy = false,
  onStartManagedWorker,
  onStopManagedWorker,
  gpuSetupStatus = null,
  gpuSetupBusy = false,
  onRunGpuSetup,
  onCancelGpuSetup,
  onNewJob,
  onSubmitJobToWorker,
}: HomeViewProps) {
  const {
    allJobs,
    localGpu,
    isInitialLoading,
    jobsError,
    workerError,
    isTogglingSharing,
    refreshLocalWorker,
    toggleLocalGpuSharing,
  } = useClusterSync();

  useEffect(() => {
    if (!managedWorkerStatus) return;
    const t1 = window.setTimeout(() => void refreshLocalWorker(), 600);
    const t2 = window.setTimeout(() => void refreshLocalWorker(), 1800);
    return () => {
      window.clearTimeout(t1);
      window.clearTimeout(t2);
    };
  }, [managedWorkerStatus?.running, refreshLocalWorker]);

  const canControlManagedWorker =
    Boolean(onStartManagedWorker || onStopManagedWorker) &&
    managedWorkerStatus?.supported !== false;
  const isManagedRunning = Boolean(
    managedWorkerStatus?.running || managedWorkerStatus?.state === 'starting',
  );

  const localMetrics = deriveLocalGpuMetrics(localGpu);
  const activeJobCount = allJobs.filter((j) => j.status === 'running').length;
  const loadError = workerError ?? jobsError;

  const canSetupGpu =
    Boolean(onRunGpuSetup) && gpuSetupStatus?.supported !== false;
  const setupRunning = Boolean(
    gpuSetupBusy || gpuSetupStatus?.running || gpuSetupStatus?.state === 'running',
  );

  const sharingActionLabel = localMetrics.hasWorker
    ? localMetrics.isSharingEnabled
      ? 'Disable GPU Sharing'
      : 'Enable GPU Sharing'
    : 'GPU sharing toggle (worker required)';
  const sharingText = localMetrics.isSharingEnabled ? 'ON' : 'OFF';
  const accessibleSharingState =
    localMetrics.isOffline && localMetrics.hasWorker
      ? 'WORKER OFFLINE'
      : localMetrics.isSharingEnabled
        ? 'SHARING ENABLED'
        : 'SHARING PAUSED';

  return (
    <main className="main-workspace home-workspace view-enter">
      {isInitialLoading || (!localGpu && !loadError) ? (
        <section className="panel-card bento-card home-this-pc-card">
          <div className="skeleton-block" style={{ height: '28px', width: '240px' }} />
          <div className="skeleton-block" style={{ height: '78px', width: '100%' }} />
        </section>
      ) : localGpu ? (
        <section
          className="panel-card bento-card home-this-pc-card"
          onMouseMove={trackCardSpotlight}
          aria-label="Local GPU status and sharing toggle"
        >
          <div className="home-this-pc-header">
            <div className="home-this-pc-identity">
              <h1 className="home-this-pc-title">This PC</h1>
              <span className="home-this-pc-gpu">{localMetrics.gpuLabel}</span>
              <span className={`peer-status-pill ${localMetrics.statusDotTone}`}>
                <span className="peer-status-dot" aria-hidden="true" />
                <span>{localMetrics.statusLabel}</span>
              </span>
            </div>

            <div className="home-this-pc-controls">
              {canSetupGpu && !isManagedRunning && !localMetrics.hasWorker ? (
                <button
                  type="button"
                  className="btn-secondary strip-worker-btn"
                  disabled={setupRunning || workerActionBusy}
                  onClick={() => void onRunGpuSetup?.()}
                >
                  {setupRunning ? (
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

              <div
                className="local-node-sharing"
                title={
                  localMetrics.hasWorker
                    ? `${accessibleSharingState} — ${sharingActionLabel}`
                    : 'Start a local worker agent to toggle GPU sharing'
                }
              >
                <span className="local-node-label">Sharing</span>
                <strong
                  className={
                    localMetrics.isSharingEnabled && !localMetrics.isOffline
                      ? 'is-sharing-on'
                      : 'is-sharing-off'
                  }
                >
                  {sharingText}
                </strong>
                <button
                  type="button"
                  className={`strip-switch-btn${localMetrics.isSharingEnabled ? ' is-armed' : ''}`}
                  aria-pressed={localMetrics.isSharingEnabled}
                  aria-busy={isTogglingSharing}
                  aria-label={sharingActionLabel}
                  disabled={isTogglingSharing || !localMetrics.hasWorker}
                  onClick={() => void toggleLocalGpuSharing()}
                  title={accessibleSharingState}
                >
                  <span className="strip-switch-thumb" aria-hidden="true" />
                  <span className="sr-only">{accessibleSharingState}</span>
                </button>
              </div>
            </div>
          </div>

          <LocalVramMeter metrics={localMetrics} />

          <div className="home-this-pc-footer">
            <span className="home-this-pc-summary mono-data">
              {localMetrics.utilPct}% load ·{' '}
              {activeJobCount === 0
                ? 'No active jobs'
                : `${activeJobCount} active job${activeJobCount === 1 ? '' : 's'}`}
            </span>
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
      ) : null}

      {gpuSetupStatus ? (
        <GpuSetupBanner
          status={gpuSetupStatus}
          busy={setupRunning}
          onCancel={() => void onCancelGpuSetup?.()}
          onRetry={() => void onRunGpuSetup?.()}
        />
      ) : null}

      {managedWorkerStatus?.error ? (
        <div className="form-alert" role="alert">
          <AlertCircle size={15} strokeWidth={1.75} aria-hidden="true" />
          <span>{managedWorkerStatus.error}</span>
        </div>
      ) : null}

      {loadError ? (
        <div className="form-alert" role="alert">
          <AlertCircle size={15} strokeWidth={1.75} aria-hidden="true" />
          <span>{loadError}</span>
        </div>
      ) : null}

      <PeersView
        user={user}
        embedded
        onSubmitJobToWorker={onSubmitJobToWorker}
      />
    </main>
  );
}
