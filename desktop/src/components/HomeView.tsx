import { useEffect, useRef, useState } from 'react';
import { api } from '../services/api';
import type { HomeDashboardSnapshot } from '../types/aether';
import { PeerGpusPanel } from './PeerGpusPanel';
import { ProviderInterlockCard } from './ProviderInterlockCard';
import { RecentJobsPanel } from './RecentJobsPanel';

const HOME_POLL_INTERVAL_MS = 5000;

export function HomeView() {
  const [snapshot, setSnapshot] = useState<HomeDashboardSnapshot | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [isTogglingSharing, setIsTogglingSharing] = useState(false);
  const isTogglingRef = useRef(false);
  const toggleEpochRef = useRef(0);

  useEffect(() => {
    let active = true;

    async function refreshDashboard(initial: boolean) {
      if (!initial && isTogglingRef.current) {
        return;
      }
      const startEpoch = toggleEpochRef.current;
      try {
        const data = await api.getHomeDashboard();
        if (active && toggleEpochRef.current === startEpoch) {
          setSnapshot(data);
        }
      } catch {
        // Keep existing telemetry snapshot rendered during transient poll failures.
      } finally {
        if (active && initial) {
          setIsLoading(false);
        }
      }
    }

    void refreshDashboard(true);
    const intervalId = window.setInterval(() => {
      void refreshDashboard(false);
    }, HOME_POLL_INTERVAL_MS);

    return () => {
      active = false;
      window.clearInterval(intervalId);
    };
  }, []);

  async function handleToggleSharing() {
    if (!snapshot || isTogglingSharing || !snapshot.local_gpu.worker_id) {
      return;
    }
    const workerId = snapshot.local_gpu.worker_id;
    const previousGpu = snapshot.local_gpu;
    const nextEnabled = !previousGpu.sharing_enabled;
    toggleEpochRef.current += 1;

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
    } catch {
      toggleEpochRef.current += 1;
      setSnapshot((prev) =>
        prev ? { ...prev, local_gpu: previousGpu } : prev,
      );
    } finally {
      isTogglingRef.current = false;
      setIsTogglingSharing(false);
    }
  }

  const isSharing = snapshot?.local_gpu.sharing_enabled ?? false;
  const workerStatus = snapshot?.local_gpu.worker_status ?? 'offline';
  const readyPeerCount =
    snapshot?.peer_gpus.filter((p) => p.availability === 'available').length ??
    0;

  const headerStatusText = !snapshot
    ? 'Syncing telemetry...'
    : !snapshot.local_gpu.worker_id
      ? `No Local Worker · ${readyPeerCount} peers ready`
      : workerStatus === 'offline'
        ? `Worker Offline · ${readyPeerCount} peers ready`
        : isSharing
          ? `Interlock Active · ${readyPeerCount} peers ready`
          : `Sharing Paused · ${readyPeerCount} peers ready`;

  return (
    <main className="main-workspace">
      <header className="workspace-header">
        <h1 className="workspace-title">Local Hardware &amp; Peer Mesh</h1>
        <div className="workspace-meta">
          <span
            className={`meta-dot${
              isSharing && workerStatus !== 'offline' ? '' : ' is-paused'
            }`}
            aria-hidden="true"
          />
          <span>{headerStatusText}</span>
        </div>
      </header>

      {isLoading || !snapshot ? (
        <>
          <section
            className="interlock-card"
            aria-label="Loading local GPU telemetry"
          >
            <div className="interlock-header">
              <div className="skeleton-block" style={{ height: '36px', width: '62%' }} />
              <div className="skeleton-block" style={{ height: '36px', width: '196px' }} />
            </div>
            <div className="skeleton-block" style={{ height: '10px', width: '100%' }} />
            <div className="interlock-metrics">
              <div className="skeleton-block" style={{ height: '60px', width: '100%' }} />
              <div className="skeleton-block" style={{ height: '60px', width: '100%' }} />
              <div className="skeleton-block" style={{ height: '60px', width: '100%' }} />
              <div className="skeleton-block" style={{ height: '60px', width: '100%' }} />
            </div>
          </section>
          <section className="dashboard-panels">
            <div className="panel-card">
              <div className="panel-header">
                <div className="skeleton-block" style={{ height: '28px', width: '180px' }} />
                <div className="skeleton-block" style={{ height: '28px', width: '102px' }} />
              </div>
              <div className="skeleton-block" style={{ height: '220px', width: '100%', marginTop: '14px' }} />
            </div>
            <div className="panel-card">
              <div className="panel-header">
                <div className="skeleton-block" style={{ height: '28px', width: '160px' }} />
                <div className="skeleton-block" style={{ height: '28px', width: '216px' }} />
              </div>
              <div className="skeleton-block" style={{ height: '220px', width: '100%', marginTop: '14px' }} />
            </div>
          </section>
        </>
      ) : (
        <>
          <ProviderInterlockCard
            telemetry={snapshot.local_gpu}
            isToggling={isTogglingSharing}
            onToggleSharing={() => void handleToggleSharing()}
          />

          <div className="dashboard-panels">
            <PeerGpusPanel peers={snapshot.peer_gpus} />

            <RecentJobsPanel jobs={snapshot.recent_jobs} />
          </div>
        </>
      )}
    </main>
  );
}
