import { useEffect } from 'react';
import { AlertCircle } from 'lucide-react';
import { useClusterSync } from '../context/ClusterSyncContext';
import type { User } from '../types/aether';
import type { ManagedWorkerStatus, GpuSetupStatus } from '../vite-env';
import { deriveLocalGpuMetrics, summarizeJobCounts } from '../utils/format';
import {
  indexFriendsByAetherId,
  resolvePeerStatus,
} from '../utils/peerStatus';
import { trackCardSpotlight } from '../utils/spotlight';
import { ClusterTopologyCard } from './ClusterTopologyCard';
import { GpuSetupBanner } from './GpuSetupBanner';
import { LocalNodeStrip } from './LocalNodeStrip';
import { LocalVramMeter } from './LocalVramMeter';
import { PeerGpusList } from './PeerGpusPanel';
import { RecentJobsList } from './RecentJobsPanel';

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
  onSelectJob,
  onNewJob,
  onSubmitJobToWorker,
  onOpenPeers,
}: HomeViewProps) {
  const {
    allJobs,
    peerGpus,
    friendsSnapshot,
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

  const trustedFriends = friendsSnapshot?.friends ?? [];
  const friendByAetherId = indexFriendsByAetherId(trustedFriends);
  const readyPeerCount = peerGpus.filter(
    (peer) =>
      resolvePeerStatus({
        gpu: peer,
        friend: friendByAetherId.get(peer.owner_aether_id),
      }) === 'ready',
  ).length;

  const localMetrics = deriveLocalGpuMetrics(localGpu);
  const jobCounts = summarizeJobCounts(allJobs);
  const loadError = workerError ?? jobsError;

  const canSetupGpu =
    Boolean(onRunGpuSetup) && gpuSetupStatus?.supported !== false;
  const setupRunning = Boolean(
    gpuSetupBusy || gpuSetupStatus?.running || gpuSetupStatus?.state === 'running',
  );

  return (
    <main className="main-workspace home-workspace view-enter">
      <LocalNodeStrip
        telemetry={localGpu}
        isToggling={isTogglingSharing}
        onToggleSharing={() => void toggleLocalGpuSharing()}
        canControlManagedWorker={canControlManagedWorker}
        isManagedRunning={isManagedRunning}
        workerActionBusy={workerActionBusy}
        onStartManagedWorker={onStartManagedWorker}
        onStopManagedWorker={onStopManagedWorker}
        canSetupGpu={canSetupGpu}
        setupBusy={setupRunning}
        onEnableGpuSetup={() => void onRunGpuSetup?.()}
        onNewJob={onNewJob}
      />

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

      {isInitialLoading || (!localGpu && !loadError) ? (
        <div className="home-split-grid">
          <section className="panel-card bento-card home-split-card">
            <div className="skeleton-block" style={{ height: '24px', width: '160px' }} />
            <div className="skeleton-block" style={{ height: '280px', width: '100%' }} />
            <div className="skeleton-block" style={{ height: '120px', width: '100%' }} />
          </section>
          <section className="panel-card bento-card home-split-card">
            <div className="skeleton-block" style={{ height: '24px', width: '120px' }} />
            <div className="skeleton-block" style={{ height: '84px', width: '100%' }} />
            <div className="skeleton-block" style={{ height: '240px', width: '100%' }} />
          </section>
        </div>
      ) : localGpu ? (
        <div className="home-split-grid">
          <section
            className="panel-card bento-card home-split-card peer-network-card"
            onMouseMove={trackCardSpotlight}
            aria-label="Live peer cluster topology"
          >
            <div className="panel-header">
              <div className="panel-title-group">
                <h2 className="panel-title">Peer Network</h2>
                <span className="panel-count mono-data">
                  {readyPeerCount} ready
                </span>
              </div>
              <button
                type="button"
                className="btn-secondary home-peers-btn"
                onClick={onOpenPeers}
              >
                Peers
              </button>
            </div>

            <ClusterTopologyCard
              user={user}
              localGpu={localGpu}
              friends={trustedFriends}
              peerGpus={peerGpus}
            />

            <div className="peer-network-list-well" aria-label="Available peer GPUs">
              <PeerGpusList
                peers={peerGpus}
                friends={trustedFriends}
                onSubmitJobToWorker={onSubmitJobToWorker}
                emptyDescription="Trusted peers will appear in the mesh when active"
              />
            </div>
          </section>

          <section
            className="panel-card bento-card home-split-card home-jobs-card"
            onMouseMove={trackCardSpotlight}
            aria-label="Jobs and VRAM telemetry"
          >
            <div className="panel-header">
              <div className="panel-title-group">
                <h2 className="panel-title">Jobs</h2>
                <span className="panel-count mono-data">{allJobs.length}</span>
              </div>
              <span className="activity-summary-text mono-data">
                {jobCounts.pending} pending · {jobCounts.running} running · {jobCounts.done} done
              </span>
            </div>

            <LocalVramMeter metrics={localMetrics} />

            <div className="home-jobs-feed" aria-label="Recent training jobs">
              <RecentJobsList
                jobs={allJobs}
                currentUserId={user.id}
                onSelectJob={onSelectJob}
                emptyDescription="Submit a training job to start monitoring telemetry"
              />
            </div>
          </section>
        </div>
      ) : null}
    </main>
  );
}
