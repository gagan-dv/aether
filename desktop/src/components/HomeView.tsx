import { useEffect, useRef, useState } from 'react';
import { AlertCircle } from 'lucide-react';
import { ApiError, api } from '../services/api';
import type {
  HomeDashboardSnapshot,
  TrustedFriend,
  User,
} from '../types/aether';
import type { ManagedWorkerStatus } from '../vite-env';
import { deriveLocalGpuMetrics, summarizeJobCounts } from '../utils/format';
import {
  indexFriendsByAetherId,
  resolvePeerStatus,
} from '../utils/peerStatus';
import { trackCardSpotlight } from '../utils/spotlight';
import { ClusterTopologyCard } from './ClusterTopologyCard';
import { LocalNodeStrip } from './LocalNodeStrip';
import { LocalVramMeter } from './LocalVramMeter';
import { PeerGpusList } from './PeerGpusPanel';
import { RecentJobsList } from './RecentJobsPanel';

const HOME_POLL_INTERVAL_MS = 5000;

interface HomeViewProps {
  user: User;
  managedWorkerStatus?: ManagedWorkerStatus | null;
  workerActionBusy?: boolean;
  onStartManagedWorker?: () => Promise<void>;
  onStopManagedWorker?: () => Promise<void>;
  onSelectJob: (jobId: string) => void;
  onNewJob: () => void;
  onSubmitJobToWorker: (workerId: string) => void;
  onOpenPeers: () => void;
  onPendingApprovalCountChange: (count: number) => void;
}

export function HomeView({
  user,
  managedWorkerStatus = null,
  workerActionBusy = false,
  onStartManagedWorker,
  onStopManagedWorker,
  onSelectJob,
  onNewJob,
  onSubmitJobToWorker,
  onOpenPeers,
  onPendingApprovalCountChange,
}: HomeViewProps) {
  const [snapshot, setSnapshot] = useState<HomeDashboardSnapshot | null>(null);
  const [trustedFriends, setTrustedFriends] = useState<TrustedFriend[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [isTogglingSharing, setIsTogglingSharing] = useState(false);

  const isTogglingRef = useRef(false);
  const toggleEpochRef = useRef(0);
  const pollEpochRef = useRef(0);
  const refreshFnRef = useRef<((initial: boolean) => Promise<void>) | null>(null);
  const onPendingCountRef = useRef(onPendingApprovalCountChange);
  onPendingCountRef.current = onPendingApprovalCountChange;

  useEffect(() => {
    let active = true;

    async function refreshDashboard(initial: boolean) {
      if (!initial && isTogglingRef.current) {
        return;
      }
      const startToggleEpoch = toggleEpochRef.current;
      const pollEpoch = ++pollEpochRef.current;
      try {
        const [data, friendsSnapshot] = await Promise.all([
          api.getHomeDashboard(),
          api.getFriendsSnapshot().catch(() => null),
        ]);
        if (
          !active ||
          pollEpoch !== pollEpochRef.current ||
          toggleEpochRef.current !== startToggleEpoch
        ) {
          return;
        }
        setSnapshot(data);
        setLoadError(null);
        if (friendsSnapshot) {
          setTrustedFriends(friendsSnapshot.friends);
        }
        onPendingCountRef.current(data.pending_approval_count);
      } catch (error) {
        if (active && pollEpoch === pollEpochRef.current) {
          setLoadError(
            error instanceof ApiError
              ? error.message
              : 'Unable to reach Aether backend for live GPU telemetry.',
          );
        }
      } finally {
        if (active && initial) {
          setIsLoading(false);
        }
      }
    }

    refreshFnRef.current = refreshDashboard;
    void refreshDashboard(true);
    const intervalId = window.setInterval(() => {
      void refreshDashboard(false);
    }, HOME_POLL_INTERVAL_MS);

    return () => {
      active = false;
      refreshFnRef.current = null;
      window.clearInterval(intervalId);
    };
  }, []);

  useEffect(() => {
    if (!managedWorkerStatus) return;
    const t1 = window.setTimeout(() => void refreshFnRef.current?.(false), 600);
    const t2 = window.setTimeout(() => void refreshFnRef.current?.(false), 1800);
    return () => {
      window.clearTimeout(t1);
      window.clearTimeout(t2);
    };
  }, [managedWorkerStatus?.running]);

  async function handleToggleSharing() {
    if (!snapshot || isTogglingRef.current || !snapshot.local_gpu.worker_id) {
      return;
    }
    const workerId = snapshot.local_gpu.worker_id;
    const previousGpu = snapshot.local_gpu;
    const nextEnabled = !previousGpu.sharing_enabled;
    toggleEpochRef.current += 1;

    setLoadError(null);
    setSnapshot((prev) =>
      prev
        ? {
            ...prev,
            local_gpu: {
              ...prev.local_gpu,
              sharing_enabled: nextEnabled,
              worker_status:
                prev.local_gpu.worker_status === 'offline'
                  ? 'offline'
                  : nextEnabled
                    ? 'online_ready'
                    : 'sharing_paused',
            },
          }
        : prev,
    );

    isTogglingRef.current = true;
    setIsTogglingSharing(true);
    try {
      const confirmedGpu = await api.toggleGpuSharing(workerId, nextEnabled);
      toggleEpochRef.current += 1;
      setSnapshot((prev) =>
        prev ? { ...prev, local_gpu: confirmedGpu } : prev,
      );
    } catch (error) {
      toggleEpochRef.current += 1;
      setSnapshot((prev) =>
        prev ? { ...prev, local_gpu: previousGpu } : prev,
      );
      setLoadError(
        error instanceof ApiError
          ? error.message
          : 'Failed to update GPU sharing state.',
      );
    } finally {
      isTogglingRef.current = false;
      setIsTogglingSharing(false);
    }
  }

  const canControlManagedWorker =
    Boolean(
      (typeof window !== 'undefined' && window.aetherWorker) ||
        onStartManagedWorker ||
        onStopManagedWorker,
    ) && managedWorkerStatus?.supported !== false;
  const isManagedRunning = Boolean(
    managedWorkerStatus?.running || managedWorkerStatus?.state === 'starting',
  );

  const localGpu = snapshot?.local_gpu ?? null;
  const friendByAetherId = indexFriendsByAetherId(trustedFriends);
  const readyPeerCount =
    snapshot?.peer_gpus.filter(
      (peer) =>
        resolvePeerStatus({
          gpu: peer,
          friend: friendByAetherId.get(peer.owner_aether_id),
        }) === 'ready',
    ).length ?? 0;

  const localMetrics = deriveLocalGpuMetrics(localGpu);
  const recentJobs = snapshot?.recent_jobs ?? [];
  const jobCounts = summarizeJobCounts(recentJobs);

  return (
    <main className="main-workspace home-workspace view-enter">
      <LocalNodeStrip
        telemetry={localGpu}
        isToggling={isTogglingSharing}
        onToggleSharing={() => void handleToggleSharing()}
        canControlManagedWorker={canControlManagedWorker}
        isManagedRunning={isManagedRunning}
        workerActionBusy={workerActionBusy}
        onStartManagedWorker={onStartManagedWorker}
        onStopManagedWorker={onStopManagedWorker}
        onNewJob={onNewJob}
      />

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

      {isLoading || (!snapshot && !loadError) ? (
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
      ) : snapshot ? (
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
              localGpu={snapshot.local_gpu}
              friends={trustedFriends}
              peerGpus={snapshot.peer_gpus}
            />

            <div className="peer-network-list-well" aria-label="Available peer GPUs">
              <PeerGpusList
                peers={snapshot.peer_gpus}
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
                <span className="panel-count mono-data">{recentJobs.length}</span>
              </div>
              <span className="activity-summary-text mono-data">
                {jobCounts.pending} pending · {jobCounts.running} running · {jobCounts.done} done
              </span>
            </div>

            <LocalVramMeter metrics={localMetrics} />

            <div className="home-jobs-feed" aria-label="Recent training jobs">
              <RecentJobsList
                jobs={recentJobs}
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
