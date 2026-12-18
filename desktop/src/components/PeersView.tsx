import { useRef, useState, type FormEvent } from 'react';
import {
  AlertCircle,
  Check,
  Clock,
  Inbox,
  Loader2,
  Play,
  Radio,
  RefreshCw,
  Search,
  UserPlus,
  Users,
  X,
} from 'lucide-react';
import { useClusterSync } from '../context/ClusterSyncContext';
import { ApiError, api } from '../services/api';
import type {
  PeerLookupResult,
  PeerNetworkClass,
  PeerReachabilityResult,
  User,
} from '../types/aether';
import {
  buildHardwarePills,
  formatRelativeTime,
  formatVramMb,
} from '../utils/format';
import { resolvePeerStatus, selectFriendPeerGpu } from '../utils/peerStatus';
import { trackCardSpotlight } from '../utils/spotlight';
import { PeerStatusBadge } from './PeerStatusBadge';

interface PeersViewProps {
  user: User;
  onSubmitJobToWorker?: (workerId: string) => void;
}

const AETHER_ID_REGEX = /^AETH-[A-Z0-9]{4}-[A-Z0-9]{4}$/;

function getErrorMessage(error: unknown, fallback: string): string {
  return error instanceof ApiError ? error.message : fallback;
}

const NETWORK_CLASS_LABEL: Record<PeerNetworkClass, string> = {
  tailscale: 'Tailscale Mesh',
  lan: 'LAN',
  wan: 'Direct WAN',
};

function clearLookupFriendship(prev: PeerLookupResult): PeerLookupResult {
  return {
    ...prev,
    relationship_status: 'none',
    friendship_id: null,
  };
}

function getPeerInitials(name: string): string {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  if (parts.length === 0) return '??';
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return `${parts[0][0]}${parts[parts.length - 1][0]}`.toUpperCase();
}

function formatVramGb(mb: number): string {
  const gb = mb / 1024;
  return Number.isInteger(gb) ? `${gb} GB` : `${gb.toFixed(1)} GB`;
}

export function PeersView({ user, onSubmitJobToWorker }: PeersViewProps) {
  const {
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
  const [reachabilityByWorker, setReachabilityByWorker] = useState<
    Record<string, PeerReachabilityResult>
  >({});
  const [probingWorkerIds, setProbingWorkerIds] = useState<Record<string, boolean>>({});

  const lookupSeqRef = useRef(0);
  const lookupBusyRef = useRef(false);
  const inFlightIdsRef = useRef<Set<string>>(new Set());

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
    setLookupInput(rawValue.toUpperCase());
    setLookupError(null);
    setLookupActionError(null);
  }

  async function handleLookupSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (isSearching || lookupActionBusy) return;

    const seq = ++lookupSeqRef.current;
    setLookupError(null);
    setLookupActionError(null);

    const candidate = lookupInput.trim().toUpperCase();
    if (!AETHER_ID_REGEX.test(candidate)) {
      setLookupResult(null);
      setLookupError('Enter a valid Aether ID (format: AETH-XXXX-XXXX).');
      return;
    }

    if (candidate === user.aether_id.toUpperCase()) {
      setLookupResult(null);
      setLookupError('That is your own Aether ID.');
      return;
    }

    setIsSearching(true);
    try {
      const result = await api.lookupPeerByAetherId(candidate);
      if (seq !== lookupSeqRef.current) return;
      setLookupResult(result);
    } catch (error) {
      if (seq !== lookupSeqRef.current) return;
      setLookupResult(null);
      setLookupError(
        getErrorMessage(error, 'Lookup failed. Check backend connectivity.'),
      );
    } finally {
      if (seq === lookupSeqRef.current) {
        setIsSearching(false);
      }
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
      const created = await api.sendFriendRequest(targetAetherId);
      setLookupResult((prev) =>
        prev && prev.peer.aether_id === targetAetherId
          ? {
              ...prev,
              relationship_status: 'outgoing_pending',
              friendship_id: created.friendship_id,
            }
          : prev,
      );
      await loadFriends();
    } catch (error) {
      setLookupActionError(
        getErrorMessage(error, 'Unable to send friend request.'),
      );
    } finally {
      lookupBusyRef.current = false;
      setLookupActionBusy(false);
    }
  }

  async function handleLookupAcceptIncoming() {
    const targetFriendshipId = lookupResult?.friendship_id;
    if (
      !lookupResult ||
      !targetFriendshipId ||
      lookupBusyRef.current ||
      isSearching ||
      inFlightIdsRef.current.has(targetFriendshipId)
    ) {
      return;
    }

    lookupBusyRef.current = true;
    const targetAetherId = lookupResult.peer.aether_id;
    setActionError(null);
    setLookupActionError(null);
    setLookupActionBusy(true);
    setItemBusy(targetFriendshipId, true);
    try {
      await api.acceptFriendRequest(targetFriendshipId);
      setLookupResult((prev) =>
        prev &&
        prev.peer.aether_id === targetAetherId &&
        prev.friendship_id === targetFriendshipId
          ? { ...prev, relationship_status: 'friends' }
          : prev,
      );
      await loadFriends();
    } catch (error) {
      setLookupActionError(
        getErrorMessage(error, 'Unable to accept incoming request.'),
      );
    } finally {
      lookupBusyRef.current = false;
      setItemBusy(targetFriendshipId, false);
      setLookupActionBusy(false);
    }
  }

  async function runFriendshipRowAction(
    friendshipId: string,
    fallbackError: string,
    request: () => Promise<void>,
    patchLookup: (prev: PeerLookupResult) => PeerLookupResult,
    onSuccess?: () => void,
  ) {
    if (inFlightIdsRef.current.has(friendshipId)) return;
    setActionError(null);
    setItemBusy(friendshipId, true);
    try {
      await request();
      onSuccess?.();
      setLookupResult((prev) =>
        prev && prev.friendship_id === friendshipId ? patchLookup(prev) : prev,
      );
      await loadFriends();
    } catch (error) {
      setActionError(getErrorMessage(error, fallbackError));
    } finally {
      setItemBusy(friendshipId, false);
    }
  }

  function handleAcceptIncoming(friendshipId: string) {
    return runFriendshipRowAction(
      friendshipId,
      'Unable to accept request.',
      () => api.acceptFriendRequest(friendshipId).then(() => undefined),
      (prev) => ({ ...prev, relationship_status: 'friends' }),
    );
  }

  function handleRejectIncoming(friendshipId: string) {
    return runFriendshipRowAction(
      friendshipId,
      'Unable to reject request.',
      () => api.rejectFriendRequest(friendshipId),
      clearLookupFriendship,
    );
  }

  function handleCancelOutgoing(friendshipId: string) {
    return runFriendshipRowAction(
      friendshipId,
      'Unable to cancel request.',
      () => api.cancelFriendRequest(friendshipId),
      clearLookupFriendship,
    );
  }

  function handleConfirmUnfriend(friendshipId: string) {
    return runFriendshipRowAction(
      friendshipId,
      'Unable to remove friend.',
      () => api.unfriend(friendshipId),
      clearLookupFriendship,
      () => setConfirmUnfriendId(null),
    );
  }

  async function handleTestReachability(workerId: string) {
    if (probingWorkerIds[workerId]) return;
    setProbingWorkerIds((prev) => ({ ...prev, [workerId]: true }));
    try {
      const result = await api.checkPeerReachability(workerId);
      setReachabilityByWorker((prev) => ({ ...prev, [workerId]: result }));
    } catch {
      setReachabilityByWorker((prev) => ({
        ...prev,
        [workerId]: {
          worker_id: workerId,
          advertised_host: null,
          listen_port: null,
          network_class: 'lan',
          reachable: false,
          latency_ms: null,
          probe_mode: 'unreachable',
        },
      }));
    } finally {
      setProbingWorkerIds((prev) => {
        const next = { ...prev };
        delete next[workerId];
        return next;
      });
    }
  }

  const friends = snapshot?.friends ?? [];
  const incoming = snapshot?.incoming_requests ?? [];
  const outgoing = snapshot?.outgoing_requests ?? [];
  const pendingTotal = incoming.length + outgoing.length;
  const isInitialLoadError = Boolean(!snapshot && loadError && !isLoading);
  const inlineBannerError = actionError ?? (snapshot ? loadError : null);
  const lookupErrorMessage = lookupError ?? lookupActionError ?? '';
  const lookupErrorId = 'peer-lookup-error';

  let metaDotClass = 'meta-dot is-paused';
  if (isInitialLoadError) {
    metaDotClass = 'meta-dot is-error';
  } else if (friends.length > 0) {
    metaDotClass = 'meta-dot';
  }

  let metaLabel = 'Loading peer mesh...';
  if (snapshot) {
    metaLabel = `${friends.length} trusted · ${pendingTotal} pending`;
  } else if (isInitialLoadError) {
    metaLabel = 'Peer sync failed';
  }

  function renderLookupAction(result: PeerLookupResult) {
    if (result.relationship_status === 'none') {
      return (
        <button
          type="button"
          className="btn-primary lookup-action-btn"
          disabled={lookupActionBusy}
          onClick={() => void handleLookupSendRequest()}
        >
          {lookupActionBusy ? (
            <>
              <Loader2 size={14} className="spin" aria-hidden="true" />
              <span>Sending...</span>
            </>
          ) : (
            <>
              <UserPlus size={14} strokeWidth={2} aria-hidden="true" />
              <span>Send Request</span>
            </>
          )}
        </button>
      );
    }

    if (result.relationship_status === 'incoming_pending') {
      const rowBusy = Boolean(result.friendship_id && busyIds[result.friendship_id]);
      return (
        <button
          type="button"
          className="btn-sage lookup-action-btn"
          disabled={lookupActionBusy || rowBusy}
          onClick={() => void handleLookupAcceptIncoming()}
        >
          {lookupActionBusy ? (
            <>
              <Loader2 size={14} className="spin" aria-hidden="true" />
              <span>Accepting...</span>
            </>
          ) : (
            <>
              <Check size={14} strokeWidth={2} aria-hidden="true" />
              <span>Accept Incoming</span>
            </>
          )}
        </button>
      );
    }

    if (result.relationship_status === 'outgoing_pending') {
      return (
        <span className="status-badge is-amber lookup-status-pill">
          Request Pending
        </span>
      );
    }

    return (
      <span className="status-badge is-sage lookup-status-pill">
        Already Friends
      </span>
    );
  }

  return (
    <main className="main-workspace view-enter">
      <header className="workspace-header">
        <h1 className="workspace-title">Peers &amp; GPUs</h1>
        <div className="workspace-header-actions">
          <div className="workspace-meta">
            <span className={metaDotClass} aria-hidden="true" />
            <span>{metaLabel}</span>
          </div>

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
                <span className="panel-count mono-data">{friends.length}</span>
              </div>
            </div>

            <div className="panel-body">
              {friends.length === 0 ? (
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
                    const isProbing = Boolean(
                      liveGpu && probingWorkerIds[liveGpu.worker_id],
                    );
                    const hwPills = buildHardwarePills(liveGpu);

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
                              <span className="peer-host-label mono-data">
                                Host: {friend.node_label}
                              </span>
                              {reachability ? (
                                <span
                                  className={`reachability-pill mono-data ${
                                    reachability.reachable ? 'is-ok' : 'is-fail'
                                  }`}
                                  title={
                                    reachability.reachable
                                      ? `${reachability.advertised_host ?? 'peer'} (${reachability.probe_mode === 'tcp_rst' ? 'host responded; DDP port idle' : 'TCP connected'})`
                                      : 'Peer advertised host did not respond'
                                  }
                                >
                                  <span
                                    className={`reachability-dot ${
                                      reachability.reachable ? 'is-ok' : 'is-fail'
                                    }`}
                                    aria-hidden="true"
                                  />
                                  <span>
                                    {reachability.reachable
                                      ? `${reachability.latency_ms ?? reachability.control_plane_rtt_ms ?? 1} ms · ${NETWORK_CLASS_LABEL[reachability.network_class]}`
                                      : `Unreachable · ${NETWORK_CLASS_LABEL[reachability.network_class]}`}
                                  </span>
                                </span>
                              ) : null}
                            </div>
                            <div className="peer-live-hardware mono-data">
                              {liveGpu ? (
                                <>
                                  {liveGpu.worker_name} · {liveGpu.gpu_name} (
                                  {formatVramGb(liveGpu.total_vram_mb)} VRAM)
                                  {peerStatus !== 'offline'
                                    ? ` · ${formatVramMb(liveGpu.free_vram_mb)} free`
                                    : ''}
                                </>
                              ) : (
                                <>No live GPU telemetry</>
                              )}
                            </div>
                            {hwPills.length > 0 ? (
                              <div
                                className="hardware-pills-row mono-data"
                                aria-label={`${friend.name} GPU hardware telemetry`}
                              >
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
                                  void handleConfirmUnfriend(friend.friendship_id)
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
                              {peerStatus === 'ready' && liveGpu ? (
                                <button
                                  type="button"
                                  className="btn-ghost-sm peer-reach-btn"
                                  disabled={isBusy || isProbing}
                                  title={`Measure DDP reachability to ${liveGpu.advertised_host ?? liveGpu.worker_name}`}
                                  onClick={() => void handleTestReachability(liveGpu.worker_id)}
                                >
                                  {isProbing ? (
                                    <Loader2 size={12} className="spin" aria-hidden="true" />
                                  ) : (
                                    <Radio size={12} strokeWidth={1.9} aria-hidden="true" />
                                  )}
                                  <span>Test Reachability</span>
                                </button>
                              ) : null}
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
                              <button
                                type="button"
                                className="btn-ghost-sm peer-unfriend-btn"
                                disabled={isBusy}
                                onClick={() =>
                                  setConfirmUnfriendId(friend.friendship_id)
                                }
                              >
                                Unfriend
                              </button>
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

          <div className="peers-side-column">
            <section
              className="lookup-card bento-card"
              onMouseMove={trackCardSpotlight}
              aria-label="Exact Aether ID lookup"
            >
              <div className="lookup-header">
                <h2 className="panel-title">Add Peer</h2>
                <p className="lookup-help-text">
                  Search by exact Aether ID to connect a trusted peer node.
                </p>
              </div>

              <form
                className="lookup-form"
                onSubmit={(e) => void handleLookupSubmit(e)}
                noValidate
              >
                <div
                  className={`lookup-command-shell${
                    lookupError || lookupActionError ? ' has-error' : ''
                  }`}
                >
                  <Search
                    size={16}
                    strokeWidth={1.75}
                    className="lookup-command-icon"
                    aria-hidden="true"
                  />
                  <input
                    type="text"
                    value={lookupInput}
                    onChange={(e) => handleLookupChange(e.target.value)}
                    placeholder="Enter Aether ID (AETH-XXXX-XXXX)"
                    aria-label="Lookup peer by Aether ID"
                    aria-invalid={Boolean(lookupError)}
                    aria-describedby={lookupErrorMessage ? lookupErrorId : undefined}
                    disabled={isSearching || lookupActionBusy}
                    className="lookup-command-input mono-data"
                  />
                </div>
                <button
                  type="submit"
                  className="btn-primary lookup-submit-btn"
                  disabled={isSearching || lookupActionBusy}
                >
                  {isSearching ? (
                    <>
                      <Loader2 size={14} className="spin" aria-hidden="true" />
                      <span>Searching...</span>
                    </>
                  ) : (
                    <>
                      <Search size={14} strokeWidth={2} aria-hidden="true" />
                      <span>Search</span>
                    </>
                  )}
                </button>
              </form>

              <div id={lookupErrorId} className="field-error-slot" role="alert">
                {lookupErrorMessage}
              </div>

              {lookupResult ? (
                <div className="lookup-result" aria-live="polite">
                  <div className="lookup-peer-meta">
                    <span className="lookup-peer-name">{lookupResult.peer.name}</span>
                    <span className="lookup-peer-sub">
                      <span className="mono-data">{lookupResult.peer.aether_id}</span>
                      <span>·</span>
                      <span>{lookupResult.peer.node_label}</span>
                    </span>
                  </div>

                  <div className="lookup-peer-action">
                    {renderLookupAction(lookupResult)}
                  </div>
                </div>
              ) : null}
            </section>

            <section
              className={`panel-card bento-card peers-requests-card${
                incoming.length > 0 ? ' is-wash-amber' : ''
              }`}
              onMouseMove={trackCardSpotlight}
              aria-label="Incoming friend requests"
            >
              <div className="panel-header">
                <div className="panel-title-group">
                  <h2 className="panel-title">Incoming Requests</h2>
                  <span className="panel-count mono-data">{incoming.length}</span>
                </div>
              </div>

              <div className="panel-body">
                {incoming.length === 0 ? (
                  <div className="empty-state">
                    <div className="empty-icon-frame">
                      <Inbox size={17} strokeWidth={1.75} aria-hidden="true" />
                    </div>
                    <p className="empty-title">No incoming requests</p>
                  </div>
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
                                void handleAcceptIncoming(req.friendship_id)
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
                                void handleRejectIncoming(req.friendship_id)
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
                )}
              </div>
            </section>

            <section
              className="panel-card bento-card outgoing-card"
              onMouseMove={trackCardSpotlight}
              aria-label="Outgoing pending requests"
            >
              <div className="panel-header">
                <div className="panel-title-group">
                  <h2 className="panel-title">Outgoing Requests</h2>
                  <span className="panel-count mono-data">{outgoing.length}</span>
                </div>
              </div>

              <div className="panel-body">
                {outgoing.length === 0 ? (
                  <div className="empty-state">
                    <div className="empty-icon-frame">
                      <Clock size={17} strokeWidth={1.75} aria-hidden="true" />
                    </div>
                    <p className="empty-title">No outgoing requests.</p>
                  </div>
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
                              void handleCancelOutgoing(req.friendship_id)
                            }
                          >
                            {isBusy ? 'Cancelling...' : 'Cancel'}
                          </button>
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>
            </section>
          </div>
        </div>
      )}
    </main>
  );
}
