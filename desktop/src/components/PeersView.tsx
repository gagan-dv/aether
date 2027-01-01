import { useEffect, useMemo, useRef, useState, type FormEvent } from 'react';
import {
  AlertCircle,
  Check,
  Info,
  Loader2,
  MoreHorizontal,
  Play,
  Radio,
  RefreshCw,
  Trash2,
  Users,
  X,
} from 'lucide-react';
import { useClusterSync } from '../context/ClusterSyncContext';
import { authAndPeersApi } from '../services/authAndPeersApi';
import { workersApi } from '../services/workersApi';
import type {
  PeerLookupResult,
  PeerNetworkClass,
  PeerReachabilityResult,
  User,
} from '../types/aether';
import { buildHardwarePills, formatRelativeTime } from '../utils/format';
import { resolvePeerStatus, selectFriendPeerGpu } from '../utils/peerStatus';
import { trackCardSpotlight } from '../utils/spotlight';
import {
  clearLookupFriendship,
  createPeerLookupController,
  executeFriendshipAction,
  executeSendFriendRequest,
  formatGpuLabel,
  formatPeerReachabilityBadge,
  markLookupFriends,
  probePeerReachability,
  type PeerFriendshipAction,
} from '../workflows/peersWorkflow';
import { NetworkTopologyCard } from './NetworkTopologyCard';
import { PeerStatusBadge } from './PeerStatusBadge';
import { PeersSidePanels } from './PeersSidePanels';

interface PeersViewProps {
  user: User;
  embedded?: boolean;
  onSubmitJobToWorker?: (workerId: string) => void;
}

const NETWORK_CLASS_LABEL: Record<PeerNetworkClass, string> = {
  tailscale: 'Private Mesh',
  lan: 'LAN',
  wan: 'Direct',
};

function getPeerInitials(name: string): string {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  if (parts.length === 0) return '??';
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return `${parts[0][0]}${parts[parts.length - 1][0]}`.toUpperCase();
}

export function PeersView({
  user,
  embedded = false,
  onSubmitJobToWorker,
}: PeersViewProps) {
  const {
    allJobs,
    localGpu,
    friendsSnapshot: snapshot,
    peerGpus,
    isInitialLoading: isLoading,
    isRefreshing,
    peersError: loadError,
    refreshPeers,
  } = useClusterSync();

  const [lookupInput, setLookupInput] = useState('');
  const [lookupError, setLookupError] = useState<string | null>(null);
  const [isSearching, setIsSearching] = useState(false);
  const [lookupResult, setLookupResult] = useState<PeerLookupResult | null>(null);
  const [lookupActionBusy, setLookupActionBusy] = useState(false);
  const [lookupActionError, setLookupActionError] = useState<string | null>(null);

  const [busyIds, setBusyIds] = useState<Record<string, boolean>>({});
  const [actionError, setActionError] = useState<string | null>(null);
  const [confirmUnfriendId, setConfirmUnfriendId] = useState<string | null>(null);
  const [openMenuId, setOpenMenuId] = useState<string | null>(null);
  const [leftTab, setLeftTab] = useState<'friends' | 'incoming' | 'outgoing'>('friends');
  const [expandedDetailsIds, setExpandedDetailsIds] = useState<Record<string, boolean>>({});
  const [reachabilityByWorker, setReachabilityByWorker] = useState<
    Record<string, PeerReachabilityResult>
  >({});
  const [probingWorkerIds, setProbingWorkerIds] = useState<Record<string, boolean>>({});

  useEffect(() => {
    if (!openMenuId) return;
    function onKeyDown(e: KeyboardEvent) {
      if (e.key === 'Escape') setOpenMenuId(null);
    }
    function onDocClick(e: MouseEvent) {
      const target = e.target as HTMLElement | null;
      if (target && target.closest('.peer-menu-wrap')) return;
      setOpenMenuId(null);
    }
    window.addEventListener('keydown', onKeyDown);
    window.addEventListener('mousedown', onDocClick);
    return () => {
      window.removeEventListener('keydown', onKeyDown);
      window.removeEventListener('mousedown', onDocClick);
    };
  }, [openMenuId]);

  const lookupController = useMemo(
    () => createPeerLookupController(authAndPeersApi),
    [],
  );
  const lookupBusyRef = useRef(false);
  const inFlightIdsRef = useRef<Set<string>>(new Set());
  const probingIdsRef = useRef<Set<string>>(new Set());

  useEffect(() => {
    return () => {
      lookupController.invalidate();
    };
  }, [lookupController]);

  const loadFriends = (showRefreshing = false) =>
    refreshPeers({ showRefreshing });

  function setItemBusy(id: string, busy: boolean) {
    if (busy) {
      inFlightIdsRef.current.add(id);
    } else {
      inFlightIdsRef.current.delete(id);
    }
    setBusyIds((prev) => {
      if (busy) {
        return { ...prev, [id]: true };
      }
      const next = { ...prev };
      delete next[id];
      return next;
    });
  }

  function handleLookupChange(rawValue: string) {
    lookupController.invalidate();
    setIsSearching(false);
    setLookupInput(rawValue.toUpperCase());
    setLookupError(null);
    setLookupActionError(null);
  }

  async function handleLookupSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (isSearching || lookupActionBusy) return;

    setLookupError(null);
    setLookupActionError(null);
    setIsSearching(true);
    const outcome = await lookupController.lookup(lookupInput, user.aether_id);
    if (outcome.kind === 'stale') {
      return;
    }
    setIsSearching(false);
    if (outcome.kind === 'ok') {
      setLookupResult(outcome.result);
    } else {
      setLookupResult(null);
      setLookupError(outcome.error);
    }
  }

  async function handleLookupSendRequest() {
    if (!lookupResult || lookupBusyRef.current || isSearching) return;
    lookupBusyRef.current = true;
    const targetAetherId = lookupResult.peer.aether_id;
    setActionError(null);
    setLookupActionError(null);
    setLookupActionBusy(true);
    try {
      const outcome = await executeSendFriendRequest(authAndPeersApi, targetAetherId);
      if (outcome.kind === 'error') {
        setLookupActionError(outcome.error);
        return;
      }
      setLookupResult((prev) =>
        prev && prev.peer.aether_id === targetAetherId
          ? {
              ...prev,
              relationship_status: 'outgoing_pending',
              friendship_id: outcome.friendshipId ?? null,
            }
          : prev,
      );
      await loadFriends();
    } finally {
      lookupBusyRef.current = false;
      setLookupActionBusy(false);
    }
  }

  async function runFriendshipRowAction(
    friendshipId: string,
    action: PeerFriendshipAction,
    patchLookup: (prev: PeerLookupResult) => PeerLookupResult,
    options?: {
      onSuccess?: () => void;
      onError?: (message: string) => void;
      markLookupBusy?: boolean;
    },
  ) {
    if (inFlightIdsRef.current.has(friendshipId)) return;
    if (options?.markLookupBusy) {
      if (lookupBusyRef.current || isSearching) return;
      lookupBusyRef.current = true;
      setLookupActionError(null);
      setLookupActionBusy(true);
    }
    setActionError(null);
    setItemBusy(friendshipId, true);
    try {
      const outcome = await executeFriendshipAction(authAndPeersApi, action, friendshipId);
      if (outcome.kind === 'error') {
        if (options?.onError) {
          options.onError(outcome.error);
        } else {
          setActionError(outcome.error);
        }
        return;
      }
      options?.onSuccess?.();
      setLookupResult((prev) =>
        prev && prev.friendship_id === friendshipId ? patchLookup(prev) : prev,
      );
      await loadFriends();
    } finally {
      if (options?.markLookupBusy) {
        lookupBusyRef.current = false;
        setLookupActionBusy(false);
      }
      setItemBusy(friendshipId, false);
    }
  }

  async function handleLookupAcceptIncoming() {
    const targetFriendshipId = lookupResult?.friendship_id;
    if (!targetFriendshipId) return;
    await runFriendshipRowAction(
      targetFriendshipId,
      'accept',
      markLookupFriends,
      {
        markLookupBusy: true,
        onError: setLookupActionError,
      },
    );
  }

  async function handleTestReachability(workerId: string) {
    if (probingIdsRef.current.has(workerId)) return;
    probingIdsRef.current.add(workerId);
    setProbingWorkerIds((prev) => ({ ...prev, [workerId]: true }));
    try {
      const result = await probePeerReachability(workersApi, workerId);
      setReachabilityByWorker((prev) => ({ ...prev, [workerId]: result }));
    } finally {
      probingIdsRef.current.delete(workerId);
      setProbingWorkerIds((prev) => {
        const next = { ...prev };
        delete next[workerId];
        return next;
      });
    }
  }

  const friends = (snapshot?.friends ?? []).filter(
    (friend) => friend.peer_id !== user.id && friend.aether_id !== user.aether_id,
  );
  const incoming = snapshot?.incoming_requests ?? [];
  const outgoing = snapshot?.outgoing_requests ?? [];
  const isInitialLoadError = Boolean(!snapshot && loadError && !isLoading);
  const inlineBannerError = actionError ?? (snapshot ? loadError : null);

  const ContainerTag = embedded ? 'div' : 'main';
  const containerClass = embedded
    ? 'home-peers-section'
    : 'main-workspace view-enter';

  return (
    <ContainerTag className={containerClass}>
      {!embedded ? (
        <header className="workspace-header">
          <h1 className="workspace-title">Peers &amp; GPUs</h1>
          <div className="workspace-header-actions">
            <button
              type="button"
              className="btn-secondary header-refresh-btn"
              onClick={() => void loadFriends(true)}
              disabled={isRefreshing}
              aria-label="Refresh peers and GPUs"
            >
              <RefreshCw
                size={13}
                strokeWidth={1.75}
                className={isRefreshing ? 'spin' : undefined}
                aria-hidden="true"
              />
              <span>Refresh</span>
            </button>
          </div>
        </header>
      ) : null}

      {inlineBannerError ? (
        <div className="form-alert" role="alert">
          <AlertCircle size={15} strokeWidth={1.75} aria-hidden="true" />
          <span>{inlineBannerError}</span>
        </div>
      ) : null}

      {isLoading && !snapshot ? (
        <div className="peers-panels">
          <section className="panel-card peers-friends-card">
            <div className="panel-header">
              <div className="skeleton-block" style={{ height: '24px', width: '210px' }} />
            </div>
            <div className="skeleton-block" style={{ height: '100%', minHeight: '280px', width: '100%', marginTop: '14px' }} />
          </section>
          <div className="peers-side-column">
            <section className="lookup-card bento-card">
              <div className="skeleton-block" style={{ height: '20px', width: '120px' }} />
              <div className="skeleton-block" style={{ height: '44px', width: '100%', marginTop: '8px' }} />
            </section>
            <section className="panel-card peers-requests-card">
              <div className="panel-header">
                <div className="skeleton-block" style={{ height: '22px', width: '160px' }} />
              </div>
              <div className="skeleton-block" style={{ flex: 1, minHeight: '110px', width: '100%', marginTop: '14px' }} />
            </section>
            <section className="panel-card outgoing-card">
              <div className="panel-header">
                <div className="skeleton-block" style={{ height: '22px', width: '160px' }} />
              </div>
              <div className="skeleton-block" style={{ flex: 1, minHeight: '110px', width: '100%', marginTop: '14px' }} />
            </section>
          </div>
        </div>
      ) : isInitialLoadError ? (
        <section
          className="panel-card bento-card peers-error-panel"
          onMouseMove={trackCardSpotlight}
          aria-label="Peer load error"
        >
          <div className="empty-state">
            <div className="empty-icon-frame">
              <AlertCircle size={17} strokeWidth={1.75} aria-hidden="true" />
            </div>
            <p className="empty-title">Unable to load peers</p>
            <p className="empty-desc">{loadError}</p>
            <button
              type="button"
              className="btn-secondary"
              onClick={() => void loadFriends(true)}
            >
              <RefreshCw size={13} strokeWidth={2} aria-hidden="true" />
              <span>Retry</span>
            </button>
          </div>
        </section>
      ) : (
        <div className="peers-panels bento-matrix-shell">
          <section
            className="panel-card bento-card peers-friends-card"
            onMouseMove={trackCardSpotlight}
            aria-label="Trusted friends"
          >
            <div className="panel-header">
              <div className="panel-title-group">
                <h2 className="panel-title">Friends &amp; Shared GPUs</h2>
              </div>
              <div className="workspace-header-actions">
                <div className="requests-tabs" role="tablist" aria-label="Peers and requests">
                  <button
                    type="button"
                    role="tab"
                    aria-selected={leftTab === 'friends'}
                    className={`requests-tab${leftTab === 'friends' ? ' is-active' : ''}`}
                    onClick={() => setLeftTab('friends')}
                  >
                    <span>Friends</span>
                    <span className="requests-tab-count mono-data">{friends.length}</span>
                  </button>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={leftTab === 'incoming'}
                    className={`requests-tab${leftTab === 'incoming' ? ' is-active' : ''}`}
                    onClick={() => setLeftTab('incoming')}
                  >
                    <span>Incoming</span>
                    {incoming.length > 0 ? (
                      <span className="requests-tab-count mono-data">{incoming.length}</span>
                    ) : null}
                  </button>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={leftTab === 'outgoing'}
                    className={`requests-tab${leftTab === 'outgoing' ? ' is-active' : ''}`}
                    onClick={() => setLeftTab('outgoing')}
                  >
                    <span>Outgoing</span>
                    {outgoing.length > 0 ? (
                      <span className="requests-tab-count mono-data">{outgoing.length}</span>
                    ) : null}
                  </button>
                </div>
                {embedded ? (
                  <button
                    type="button"
                    className="btn-secondary header-refresh-btn"
                    onClick={() => void loadFriends(true)}
                    disabled={isRefreshing}
                    aria-label="Refresh peers and GPUs"
                  >
                    <RefreshCw
                      size={13}
                      strokeWidth={1.75}
                      className={isRefreshing ? 'spin' : undefined}
                      aria-hidden="true"
                    />
                    <span>Refresh</span>
                  </button>
                ) : null}
              </div>
            </div>

            <div className="panel-body">
              {leftTab === 'incoming' ? (
                incoming.length === 0 ? (
                  <p className="requests-empty-line">No pending requests</p>
                ) : (
                  <div className="peer-list">
                    {incoming.map((req) => {
                      const isBusy = Boolean(busyIds[req.friendship_id]);
                      return (
                        <div key={req.friendship_id} className="request-row">
                          <div className="request-row-meta">
                            <span className="cell-primary">{req.name}</span>
                            <div className="request-row-sub">
                              <span className="mono-data">{req.aether_id}</span>
                              <span>·</span>
                              <span className="mono-data">
                                {formatRelativeTime(req.created_at)}
                              </span>
                            </div>
                          </div>

                          <div className="request-row-actions">
                            <button
                              type="button"
                              className="btn-sage-sm"
                              disabled={isBusy}
                              onClick={() =>
                                void runFriendshipRowAction(
                                  req.friendship_id,
                                  'accept',
                                  markLookupFriends,
                                )
                              }
                            >
                              <Check size={13} strokeWidth={2} aria-hidden="true" />
                              <span>Accept</span>
                            </button>
                            <button
                              type="button"
                              className="btn-danger-ghost"
                              disabled={isBusy}
                              onClick={() =>
                                void runFriendshipRowAction(
                                  req.friendship_id,
                                  'reject',
                                  clearLookupFriendship,
                                )
                              }
                            >
                              <X size={13} strokeWidth={2} aria-hidden="true" />
                              <span>Reject</span>
                            </button>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                )
              ) : leftTab === 'outgoing' ? (
                outgoing.length === 0 ? (
                  <p className="requests-empty-line">No pending requests</p>
                ) : (
                  <div className="peer-list">
                    {outgoing.map((req) => {
                      const isBusy = Boolean(busyIds[req.friendship_id]);
                      return (
                        <div key={req.friendship_id} className="request-row">
                          <div className="request-row-meta">
                            <span className="cell-primary">{req.name}</span>
                            <div className="request-row-sub">
                              <span className="mono-data">{req.aether_id}</span>
                              <span>·</span>
                              <span className="mono-data">
                                {formatRelativeTime(req.created_at)}
                              </span>
                            </div>
                          </div>

                          <button
                            type="button"
                            className="btn-ghost-sm outgoing-cancel-btn"
                            disabled={isBusy}
                            onClick={() =>
                              void runFriendshipRowAction(
                                req.friendship_id,
                                'cancel',
                                clearLookupFriendship,
                              )
                            }
                          >
                            {isBusy ? 'Cancelling...' : 'Cancel'}
                          </button>
                        </div>
                      );
                    })}
                  </div>
                )
              ) : friends.length === 0 ? (
                <div className="empty-state">
                  <div className="empty-icon-frame">
                    <Users size={17} strokeWidth={1.75} aria-hidden="true" />
                  </div>
                  <p className="empty-title">No trusted friends yet</p>
                </div>
              ) : (
                <div className="peer-list">
                  {friends.map((friend) => {
                    const isBusy = Boolean(busyIds[friend.friendship_id]);
                    const isArmed = confirmUnfriendId === friend.friendship_id;
                    const liveGpu = selectFriendPeerGpu(peerGpus, friend.aether_id);
                    const peerStatus = resolvePeerStatus({ gpu: liveGpu, friend });
                    const statusTitle =
                      peerStatus === 'busy' && friend.has_active_job
                        ? `${friend.active_jobs_count} active job${friend.active_jobs_count === 1 ? '' : 's'}`
                        : undefined;
                    const busyDetail =
                      peerStatus === 'busy'
                        ? friend.has_active_job
                          ? `${friend.active_jobs_count} active job${friend.active_jobs_count === 1 ? '' : 's'}`
                          : liveGpu
                            ? `${liveGpu.utilization_percent}% load`
                            : null
                        : null;
                    const reachability = liveGpu
                      ? reachabilityByWorker[liveGpu.worker_id]
                      : undefined;
                    const reachabilityBadge = reachability
                      ? formatPeerReachabilityBadge(
                          reachability,
                          peerStatus,
                          NETWORK_CLASS_LABEL[reachability.network_class],
                        )
                      : null;
                    const isProbing = Boolean(
                      liveGpu && probingWorkerIds[liveGpu.worker_id],
                    );
                    const hwPills = buildHardwarePills(liveGpu);
                    const isMenuOpen = openMenuId === friend.friendship_id;
                    const isDetailsOpen = Boolean(expandedDetailsIds[friend.friendship_id]);

                    return (
                      <div key={friend.friendship_id} className="peer-list-row">
                        <div className="peer-row-left">
                          <div
                            className={`peer-avatar mono-data is-${peerStatus}`}
                            aria-hidden="true"
                          >
                            {getPeerInitials(friend.name)}
                          </div>
                          <div className="peer-row-main">
                            <div className="peer-row-identity">
                              <span className="cell-primary peer-full-name">
                                {friend.name}
                              </span>
                              <span className="mono-data peer-id-code">
                                {friend.aether_id}
                              </span>
                            </div>
                            <div className="peer-live-meta">
                              <PeerStatusBadge
                                status={peerStatus}
                                title={statusTitle}
                              />
                              {busyDetail ? (
                                <span className="peer-busy-detail mono-data">
                                  {busyDetail}
                                </span>
                              ) : null}
                              {reachabilityBadge ? (
                                <span
                                  className={`reachability-pill mono-data is-${reachabilityBadge.tone}`}
                                  title={reachabilityBadge.title}
                                >
                                  <span
                                    className={`reachability-dot is-${reachabilityBadge.tone}`}
                                    aria-hidden="true"
                                  />
                                  <span>{reachabilityBadge.label}</span>
                                </span>
                              ) : null}
                            </div>
                            <div
                              className="peer-live-hardware mono-data"
                              title={
                                liveGpu
                                  ? `Host: ${friend.node_label} · Worker: ${liveGpu.worker_name}`
                                  : `Host: ${friend.node_label}`
                              }
                            >
                              {liveGpu ? (
                                formatGpuLabel(
                                  liveGpu.gpu_name,
                                  liveGpu.total_vram_mb,
                                  peerStatus !== 'offline' ? liveGpu.free_vram_mb : null,
                                )
                              ) : (
                                <>No live GPU telemetry</>
                              )}
                            </div>
                            {isDetailsOpen ? (
                              <div
                                className="peer-details-row mono-data"
                                aria-label={`${friend.name} peer details`}
                              >
                                <span className="peer-host-label">
                                  Host: {friend.node_label}
                                </span>
                                {liveGpu ? (
                                  <span className="peer-host-label">
                                    Worker: {liveGpu.worker_name}
                                  </span>
                                ) : null}
                                {hwPills.map((label) => (
                                  <span key={label} className="hardware-telemetry-pill">
                                    {label}
                                  </span>
                                ))}
                              </div>
                            ) : null}
                          </div>
                        </div>

                        <div className="peer-row-actions-fixed">
                          {isArmed ? (
                            <>
                              <button
                                type="button"
                                className="btn-danger-solid"
                                disabled={isBusy}
                                onClick={() =>
                                  void runFriendshipRowAction(
                                    friend.friendship_id,
                                    'unfriend',
                                    clearLookupFriendship,
                                    { onSuccess: () => setConfirmUnfriendId(null) },
                                  )
                                }
                              >
                                {isBusy ? 'Removing...' : 'Confirm'}
                              </button>
                              <button
                                type="button"
                                className="btn-ghost-sm"
                                disabled={isBusy}
                                onClick={() => setConfirmUnfriendId(null)}
                              >
                                Cancel
                              </button>
                            </>
                          ) : (
                            <>
                              {peerStatus === 'ready' && liveGpu && onSubmitJobToWorker ? (
                                <button
                                  type="button"
                                  className="btn-indigo-sm peer-run-job-btn"
                                  disabled={isBusy}
                                  title={`Run job on ${liveGpu.worker_name}`}
                                  onClick={() => onSubmitJobToWorker(liveGpu.worker_id)}
                                >
                                  <Play size={11} strokeWidth={2.2} aria-hidden="true" />
                                  <span>Run Job</span>
                                </button>
                              ) : null}
                              <div className="peer-menu-wrap">
                                <button
                                  type="button"
                                  className="btn-ghost-sm peer-menu-btn"
                                  aria-label={`More actions for ${friend.name}`}
                                  aria-haspopup="menu"
                                  aria-expanded={isMenuOpen}
                                  disabled={isBusy}
                                  onClick={() =>
                                    setOpenMenuId((prev) =>
                                      prev === friend.friendship_id ? null : friend.friendship_id,
                                    )
                                  }
                                >
                                  <MoreHorizontal size={15} strokeWidth={1.9} aria-hidden="true" />
                                </button>
                                {isMenuOpen ? (
                                  <div className="peer-menu-popover" role="menu">
                                    {peerStatus === 'ready' && liveGpu ? (
                                      <button
                                        type="button"
                                        className="peer-menu-item"
                                        role="menuitem"
                                        disabled={isProbing}
                                        onClick={() => {
                                          setOpenMenuId(null);
                                          void handleTestReachability(liveGpu.worker_id);
                                        }}
                                      >
                                        {isProbing ? (
                                          <Loader2 size={13} className="spin" aria-hidden="true" />
                                        ) : (
                                          <Radio size={13} strokeWidth={1.9} aria-hidden="true" />
                                        )}
                                        <span>Test Reachability</span>
                                      </button>
                                    ) : null}
                                    <button
                                      type="button"
                                      className="peer-menu-item"
                                      role="menuitem"
                                      onClick={() => {
                                        setOpenMenuId(null);
                                        setExpandedDetailsIds((prev) => ({
                                          ...prev,
                                          [friend.friendship_id]: !prev[friend.friendship_id],
                                        }));
                                      }}
                                    >
                                      <Info size={13} strokeWidth={1.9} aria-hidden="true" />
                                      <span>{isDetailsOpen ? 'Hide Details' : 'Details'}</span>
                                    </button>
                                    <button
                                      type="button"
                                      className="peer-menu-item is-danger"
                                      role="menuitem"
                                      onClick={() => {
                                        setOpenMenuId(null);
                                        setConfirmUnfriendId(friend.friendship_id);
                                      }}
                                    >
                                      <Trash2 size={13} strokeWidth={1.9} aria-hidden="true" />
                                      <span>Unfriend</span>
                                    </button>
                                  </div>
                                ) : null}
                              </div>
                            </>
                          )}
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          </section>

          <PeersSidePanels
            lookupInput={lookupInput}
            lookupError={lookupError}
            lookupActionError={lookupActionError}
            isSearching={isSearching}
            lookupResult={lookupResult}
            lookupActionBusy={lookupActionBusy}
            busyIds={busyIds}
            onLookupChange={handleLookupChange}
            onLookupSubmit={(e) => void handleLookupSubmit(e)}
            onLookupSendRequest={() => void handleLookupSendRequest()}
            onLookupAcceptIncoming={() => void handleLookupAcceptIncoming()}
            bottomSlot={
              embedded ? (
                <NetworkTopologyCard
                  localGpu={localGpu}
                  friends={friends}
                  peerGpus={peerGpus}
                  activeJobs={allJobs}
                  onSubmitJobToWorker={onSubmitJobToWorker}
                />
              ) : null
            }
          />
        </div>
      )}
    </ContainerTag>
  );
}
