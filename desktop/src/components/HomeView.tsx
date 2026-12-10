import { useEffect, useState } from 'react';
import { api } from '../services/api';
import type { HomeDashboardSnapshot, User } from '../types/aether';
import { PeerGpusPanel } from './PeerGpusPanel';
import { ProviderInterlockCard } from './ProviderInterlockCard';
import { RecentJobsPanel } from './RecentJobsPanel';
import { Sidebar } from './Sidebar';

interface HomeViewProps {
  user: User;
  onLogout: () => Promise<void>;
}

export function HomeView({ user, onLogout }: HomeViewProps) {
  const [snapshot, setSnapshot] = useState<HomeDashboardSnapshot | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [isTogglingSharing, setIsTogglingSharing] = useState(false);
  const [isUpdatingPeersPreview, setIsUpdatingPeersPreview] = useState(false);
  const [isUpdatingJobsPreview, setIsUpdatingJobsPreview] = useState(false);
  const [isLoggingOut, setIsLoggingOut] = useState(false);

  useEffect(() => {
    let active = true;
    async function loadDashboard() {
      try {
        const data = await api.getHomeDashboard();
        if (active) {
          setSnapshot(data);
        }
      } finally {
        if (active) {
          setIsLoading(false);
        }
      }
    }
    void loadDashboard();
    return () => {
      active = false;
    };
  }, []);

  async function handleToggleSharing() {
    if (!snapshot || isTogglingSharing) return;
    const previousGpu = snapshot.local_gpu;
    const nextEnabled = !previousGpu.sharing_enabled;

    setSnapshot((prev) =>
      prev
        ? {
            ...prev,
            local_gpu: {
              ...prev.local_gpu,
              sharing_enabled: nextEnabled,
              worker_status: nextEnabled ? 'online_ready' : 'sharing_paused',
            },
          }
        : prev,
    );

    setIsTogglingSharing(true);
    try {
      const confirmedGpu = await api.toggleGpuSharing(nextEnabled);
      setSnapshot((prev) =>
        prev ? { ...prev, local_gpu: confirmedGpu } : prev,
      );
    } catch {
      setSnapshot((prev) =>
        prev ? { ...prev, local_gpu: previousGpu } : prev,
      );
    } finally {
      setIsTogglingSharing(false);
    }
  }

  async function handleTogglePeersEmpty() {
    if (!snapshot || isUpdatingPeersPreview) return;
    setIsUpdatingPeersPreview(true);
    try {
      const nextEmpty = !snapshot.peers_empty_preview;
      const peers = await api.setPeerGpusEmptyPreview(nextEmpty);
      setSnapshot((prev) =>
        prev
          ? {
              ...prev,
              peer_gpus: peers,
              peers_empty_preview: nextEmpty,
            }
          : prev,
      );
    } finally {
      setIsUpdatingPeersPreview(false);
    }
  }

  async function handleToggleJobsEmpty() {
    if (!snapshot || isUpdatingJobsPreview) return;
    setIsUpdatingJobsPreview(true);
    try {
      const nextEmpty = !snapshot.jobs_empty_preview;
      const jobs = await api.setRecentJobsEmptyPreview(nextEmpty);
      setSnapshot((prev) =>
        prev
          ? {
              ...prev,
              recent_jobs: jobs,
              jobs_empty_preview: nextEmpty,
            }
          : prev,
      );
    } finally {
      setIsUpdatingJobsPreview(false);
    }
  }

  async function handleLogoutClick() {
    if (isLoggingOut) return;
    setIsLoggingOut(true);
    try {
      await onLogout();
    } finally {
      setIsLoggingOut(false);
    }
  }

  const isSharing = snapshot?.local_gpu.sharing_enabled ?? false;
  const readyPeerCount =
    snapshot?.peer_gpus.filter((p) => p.availability === 'available').length ??
    0;

  return (
    <div className="app-shell">
      <Sidebar
        user={user}
        activeNav="home"
        onLogout={() => void handleLogoutClick()}
        isLoggingOut={isLoggingOut}
      />

      <main className="main-workspace">
        <header className="workspace-header">
          <h1 className="workspace-title">Local Hardware &amp; Peer Mesh</h1>
          <div className="workspace-meta">
            <span
              className={`meta-dot${isSharing ? '' : ' is-paused'}`}
              aria-hidden="true"
            />
            <span>
              {snapshot
                ? isSharing
                  ? `Interlock Active · ${readyPeerCount} peers ready`
                  : `Local Only · ${readyPeerCount} peers ready`
                : 'Syncing telemetry...'}
            </span>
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
              <PeerGpusPanel
                peers={snapshot.peer_gpus}
                isEmptyPreview={snapshot.peers_empty_preview}
                isUpdatingPreview={isUpdatingPeersPreview}
                onToggleEmptyPreview={() => void handleTogglePeersEmpty()}
              />

              <RecentJobsPanel
                jobs={snapshot.recent_jobs}
                isEmptyPreview={snapshot.jobs_empty_preview}
                isUpdatingPreview={isUpdatingJobsPreview}
                onToggleEmptyPreview={() => void handleToggleJobsEmpty()}
              />
            </div>
          </>
        )}
      </main>
    </div>
  );
}
