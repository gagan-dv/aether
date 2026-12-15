import { useEffect, useRef, useState } from 'react';
import { AlertCircle, Loader2, Play, Square } from 'lucide-react';
import { ApiError, api } from '../services/api';
import type {
  HomeDashboardSnapshot,
  TrustedFriend,
  User,
} from '../types/aether';
import type { ManagedWorkerStatus } from '../vite-env';
import { ClusterTopologyCard } from './ClusterTopologyCard';
import { PeerGpusPanel } from './PeerGpusPanel';
import { ProviderInterlockCard } from './ProviderInterlockCard';
import { RecentJobsPanel } from './RecentJobsPanel';
import {
  indexFriendsByAetherId,
  resolvePeerStatus,
} from '../utils/peerStatus';
import { trackCardSpotlight } from '../utils/spotlight';

const HOME_POLL_INTERVAL_MS = 5000;
const MAX_UTILIZATION_SAMPLES = 24;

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
  const [utilHistory, setUtilHistory] = useState<number[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [isTogglingSharing, setIsTogglingSharing] = useState(false);

  const isTogglingRef = useRef(false);
  const toggleEpochRef = useRef(0);
  const pollEpochRef = useRef(0);
  const lastWorkerIdRef = useRef<string | null>(null);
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

        const nextWorkerId = data.local_gpu.worker_id;
        const utilSample = data.local_gpu.utilization_percent;
        setUtilHistory((prev) => {
          if (lastWorkerIdRef.current !== nextWorkerId) {
            lastWorkerIdRef.current = nextWorkerId;
            return [utilSample];
          }
          const appended = [...prev, utilSample];
          return appended.slice(-MAX_UTILIZATION_SAMPLES);
        });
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

  const isSharing = snapshot?.local_gpu.sharing_enabled ?? false;
  const workerStatus = snapshot?.local_gpu.worker_status ?? 'offline';
  const isLiveOnline = Boolean(
    snapshot && isSharing && workerStatus !== 'offline',
  );
  const friendByAetherId = indexFriendsByAetherId(trustedFriends);
  const readyPeerCount =
    snapshot?.peer_gpus.filter(
      (peer) =>
        resolvePeerStatus({
          gpu: peer,
          friend: friendByAetherId.get(peer.owner_aether_id),
        }) === 'ready',
    ).length ?? 0;
  const readyPeerLabel = `${readyPeerCount} ${
    readyPeerCount === 1 ? 'peer' : 'peers'
  } ready`;

  const headerStatusText = !snapshot
    ? 'Syncing...'
    : !snapshot.local_gpu.worker_id
      ? `No worker · ${readyPeerLabel}`
      : workerStatus === 'offline'
        ? `Offline · ${readyPeerLabel}`
        : readyPeerLabel;

  const canControlManagedWorker = Boolean(
    (typeof window !== 'undefined' && window.aetherWorker) ||
      onStartManagedWorker ||
      onStopManagedWorker,
  ) && managedWorkerStatus?.supported !== false;
  const isManagedRunning = Boolean(
    managedWorkerStatus?.running || managedWorkerStatus?.state === 'starting',
  );

  return (
    <main className="main-workspace view-enter">
      <header className="workspace-header">
        <h1 className="workspace-title">Home</h1>
        <div className="home-header-actions">
          {canControlManagedWorker ? (
            isManagedRunning ? (
              <button
                type="button"
                className="btn-danger-ghost home-worker-btn"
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
                className="btn-indigo-sm home-worker-btn"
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

          <div className="workspace-meta">
            <span
              className={`meta-dot${
                isLiveOnline ? ' is-pulsing' : ' is-paused'
              }`}
              aria-hidden="true"
            />
            <span>{headerStatusText}</span>
          </div>
        </div>
      </header>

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
        <div className="home-bento-matrix">
          <div className="home-bento-top">
            <section
              className="interlock-card bento-card"
              onMouseMove={trackCardSpotlight}
              aria-label="Loading local GPU telemetry"
            >
              <div className="interlock-header">
                <div className="skeleton-block" style={{ height: '36px', width: '60%' }} />
                <div className="skeleton-block" style={{ height: '36px', width: '188px' }} />
              </div>
              <div className="skeleton-block" style={{ height: '148px', width: '100%' }} />
              <div className="interlock-metrics">
                <div className="skeleton-block" style={{ height: '54px', width: '100%' }} />
                <div className="skeleton-block" style={{ height: '54px', width: '100%' }} />
                <div className="skeleton-block" style={{ height: '54px', width: '100%' }} />
                <div className="skeleton-block" style={{ height: '54px', width: '100%' }} />
              </div>
            </section>
            <section className="panel-card bento-card" onMouseMove={trackCardSpotlight}>
              <div className="panel-header">
                <div className="skeleton-block" style={{ height: '24px', width: '150px' }} />
              </div>
              <div className="skeleton-block" style={{ height: '190px', width: '100%', marginTop: '14px' }} />
            </section>
          </div>
          <div className="home-bento-bottom">
            <section className="panel-card bento-card" onMouseMove={trackCardSpotlight}>
              <div className="panel-header">
                <div className="skeleton-block" style={{ height: '24px', width: '180px' }} />
              </div>
              <div className="skeleton-block" style={{ height: '140px', width: '100%', marginTop: '14px' }} />
            </section>
            <section className="panel-card bento-card" onMouseMove={trackCardSpotlight}>
              <div className="panel-header">
                <div className="skeleton-block" style={{ height: '24px', width: '170px' }} />
              </div>
              <div className="skeleton-block" style={{ height: '140px', width: '100%', marginTop: '14px' }} />
            </section>
          </div>
        </div>
      ) : snapshot ? (
        <div className="home-bento-matrix">
          <span className="bento-crosshair is-top-left" aria-hidden="true" />
          <span className="bento-crosshair is-top-right" aria-hidden="true" />
          <span className="bento-crosshair is-bottom-left" aria-hidden="true" />
          <span className="bento-crosshair is-bottom-right" aria-hidden="true" />

          <div className="home-bento-top">
            <span className="bento-crosshair is-seam-left" aria-hidden="true" />
            <span className="bento-crosshair is-seam-right" aria-hidden="true" />
            <ProviderInterlockCard
              telemetry={snapshot.local_gpu}
              utilizationHistory={utilHistory}
              isToggling={isTogglingSharing}
              onToggleSharing={() => void handleToggleSharing()}
            />

            <ClusterTopologyCard
              user={user}
              localGpu={snapshot.local_gpu}
              friends={trustedFriends}
              peerGpus={snapshot.peer_gpus}
              onOpenPeers={onOpenPeers}
            />
          </div>

          <div className="home-bento-bottom">
            <PeerGpusPanel
              peers={snapshot.peer_gpus}
              friends={trustedFriends}
              onSubmitJobToWorker={onSubmitJobToWorker}
            />

            <RecentJobsPanel
              jobs={snapshot.recent_jobs}
              currentUserId={user.id}
              onSelectJob={onSelectJob}
              onNewJob={onNewJob}
            />
          </div>
        </div>
      ) : null}
    </main>
  );
}
