import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import {
  AlertCircle,
  Check,
  ChevronDown,
  ChevronUp,
  Inbox,
  Loader2,
  RefreshCw,
  Search,
  UserPlus,
  Users,
  X,
} from 'lucide-react';
import { ApiError, api } from '../services/api';
import type {
  FriendsSnapshot,
  PeerGpu,
  PeerLookupResult,
  User,
} from '../types/aether';
import {
  formatCompactGpuName,
  formatRelativeTime,
  formatVramMb,
} from '../utils/format';
import { trackCardSpotlight } from '../utils/spotlight';

interface PeersViewProps {
  user: User;
}

const AETHER_ID_REGEX = /^AETH-[A-Z0-9]{4}-[A-Z0-9]{4}$/;

function getErrorMessage(error: unknown, fallback: string): string {
  return error instanceof ApiError ? error.message : fallback;
}

function clearLookupFriendship(prev: PeerLookupResult): PeerLookupResult {
  return {
    ...prev,
    relationship_status: 'none',
    friendship_id: null,
  };
}

export function PeersView({ user }: PeersViewProps) {
  const [snapshot, setSnapshot] = useState<FriendsSnapshot | null>(null);
  const [peerGpus, setPeerGpus] = useState<PeerGpu[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);

  const [lookupInput, setLookupInput] = useState('');
  const [lookupError, setLookupError] = useState<string | null>(null);
  const [isSearching, setIsSearching] = useState(false);
  const [lookupResult, setLookupResult] = useState<PeerLookupResult | null>(null);
  const [lookupActionBusy, setLookupActionBusy] = useState(false);
  const [lookupActionError, setLookupActionError] = useState<string | null>(null);

  const [busyIds, setBusyIds] = useState<Record<string, boolean>>({});
  const [actionError, setActionError] = useState<string | null>(null);
  const [confirmUnfriendId, setConfirmUnfriendId] = useState<string | null>(null);
  const [outgoingExpanded, setOutgoingExpanded] = useState(false);

  const loadSeqRef = useRef(0);
  const lookupSeqRef = useRef(0);
  const lookupBusyRef = useRef(false);
  const inFlightIdsRef = useRef<Set<string>>(new Set());

  const loadFriends = useCallback(async (showSkeleton = false) => {
    const seq = ++loadSeqRef.current;
    if (showSkeleton) {
      setIsLoading(true);
    }
    setLoadError(null);
    try {
      const [data, livePeerGpus] = await Promise.all([
        api.getFriendsSnapshot(),
        api.getAvailablePeerGpus().catch(() => [] as PeerGpu[]),
      ]);
      if (seq !== loadSeqRef.current) return;
      setSnapshot(data);
      setPeerGpus(livePeerGpus);
      setActionError(null);
    } catch (error) {
      if (seq !== loadSeqRef.current) return;
      setLoadError(getErrorMessage(error, 'Unable to load peers right now.'));
    } finally {
      if (seq === loadSeqRef.current) {
        setIsLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    void loadFriends();
  }, [loadFriends]);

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

  const friends = snapshot?.friends ?? [];
  const incoming = snapshot?.incoming_requests ?? [];
  const outgoing = snapshot?.outgoing_requests ?? [];
  const pendingTotal = incoming.length + outgoing.length;
  const isInitialLoadError = Boolean(!snapshot && loadError && !isLoading);
  const inlineBannerError = actionError ?? (snapshot ? loadError : null);
  const lookupErrorMessage = lookupError ?? lookupActionError ?? '';
  const lookupErrorId = 'peer-lookup-error';

  const peerGpuByAetherId = new Map<string, PeerGpu>();
  for (const gpu of peerGpus) {
    if (!peerGpuByAetherId.has(gpu.owner_aether_id)) {
      peerGpuByAetherId.set(gpu.owner_aether_id, gpu);
    }
  }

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
        <div className="workspace-meta">
          <span className={metaDotClass} aria-hidden="true" />
          <span>{metaLabel}</span>
        </div>
      </header>

      <div className="peers-lookup-section">
        <section
          className="lookup-card bento-card"
          onMouseMove={trackCardSpotlight}
          aria-label="Exact Aether ID lookup"
        >
          <div className="lookup-header">
            <h2 className="panel-title">Add Peer</h2>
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
                size={15}
                strokeWidth={1.75}
                className="lookup-command-icon"
                aria-hidden="true"
              />
              <input
                type="text"
                value={lookupInput}
                onChange={(e) => handleLookupChange(e.target.value)}
                placeholder="Aether ID (AETH-XXXX-XXXX)"
                aria-label="Lookup peer by Aether ID"
                aria-invalid={Boolean(lookupError)}
                aria-describedby={lookupErrorMessage ? lookupErrorId : undefined}
                disabled={isSearching || lookupActionBusy}
                className="lookup-command-input mono-data"
              />
              <span className="lookup-format-chip mono-data" aria-hidden="true">
                AETH-XXXX-XXXX
              </span>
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

        {inlineBannerError ? (
          <div className="form-alert" role="alert">
            <AlertCircle size={15} strokeWidth={1.75} aria-hidden="true" />
            <span>{inlineBannerError}</span>
          </div>
        ) : null}
      </div>

      {isLoading && !snapshot ? (
        <div className="peers-panels">
          <section className="panel-card">
            <div className="panel-header">
              <div className="skeleton-block" style={{ height: '24px', width: '160px' }} />
            </div>
            <div className="skeleton-block" style={{ height: '240px', width: '100%', marginTop: '14px' }} />
          </section>
          <div className="peers-side-column">
            <section className="panel-card">
              <div className="panel-header">
                <div className="skeleton-block" style={{ height: '24px', width: '160px' }} />
              </div>
              <div className="skeleton-block" style={{ height: '180px', width: '100%', marginTop: '14px' }} />
            </section>
            <div className="skeleton-block" style={{ height: '52px', width: '100%' }} />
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
          <span className="bento-crosshair is-top-left" aria-hidden="true" />
          <span className="bento-crosshair is-top-right" aria-hidden="true" />
          <span className="bento-crosshair is-bottom-left" aria-hidden="true" />
          <span className="bento-crosshair is-bottom-right" aria-hidden="true" />
          <section
            className="panel-card bento-card"
            onMouseMove={trackCardSpotlight}
            aria-label="Trusted friends"
          >
            <div className="panel-header">
              <div className="panel-title-group">
                <h2 className="panel-title">Friends</h2>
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
                    const liveGpu = peerGpuByAetherId.get(friend.aether_id);
                    const isOnlineShared =
                      liveGpu?.availability === 'available';

                    return (
                      <div key={friend.friendship_id} className="peer-list-row">
                        <div className="peer-row-main">
                          <div className="peer-row-identity">
                            <span className="cell-primary">{friend.name}</span>
                            <span className="mono-data peer-id-code">
                              {friend.aether_id}
                            </span>
                            {friend.has_active_job ? (
                              <span
                                className="status-badge is-indigo"
                                title={`${friend.active_jobs_count} active job${friend.active_jobs_count === 1 ? '' : 's'}`}
                              >
                                <span
                                  className="pulse-dot is-indigo"
                                  aria-hidden="true"
                                />
                                <span>Active Job</span>
                              </span>
                            ) : null}
                          </div>
                          {liveGpu ? (
                            <div className="peer-live-meta">
                              <span
                                className={`status-badge ${
                                  isOnlineShared ? 'is-sage' : 'is-amber'
                                }`}
                              >
                                {isOnlineShared ? 'Online · Shared' : 'In Use'}
                              </span>
                              <span className="peer-live-hardware mono-data">
                                {liveGpu.worker_name} ·{' '}
                                {formatCompactGpuName(liveGpu.gpu_name)} ·{' '}
                                {formatVramMb(liveGpu.free_vram_mb)} free
                              </span>
                            </div>
                          ) : (
                            <span className="status-badge is-neutral telemetry-placeholder-badge">
                              Offline
                            </span>
                          )}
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
                            <button
                              type="button"
                              className="btn-danger-ghost"
                              disabled={isBusy}
                              onClick={() =>
                                setConfirmUnfriendId(friend.friendship_id)
                              }
                            >
                              Unfriend
                            </button>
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
              className={`panel-card bento-card${
                incoming.length > 0 ? ' is-wash-amber' : ''
              }`}
              onMouseMove={trackCardSpotlight}
              aria-label="Incoming friend requests"
            >
              <div className="panel-header">
                <div className="panel-title-group">
                  <h2 className="panel-title">Requests</h2>
                  <span className="panel-count mono-data">{incoming.length}</span>
                </div>
              </div>

              <div className="panel-body">
                {incoming.length === 0 ? (
                  <div className="empty-state">
                    <div className="empty-icon-frame">
                      <Inbox size={17} strokeWidth={1.75} aria-hidden="true" />
                    </div>
                    <p className="empty-title">No requests</p>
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
              <h2 className="outgoing-heading">
                <button
                  type="button"
                  className="outgoing-toggle-header"
                  aria-expanded={outgoingExpanded}
                  aria-controls="outgoing-pending-list"
                  onClick={() => setOutgoingExpanded((prev) => !prev)}
                >
                  <span className="panel-title-group">
                    <span className="panel-title">Outgoing</span>
                    <span className="panel-count mono-data">{outgoing.length}</span>
                  </span>
                  <span className="outgoing-chevron">
                    <span>{outgoingExpanded ? 'Hide' : 'Show'}</span>
                    {outgoingExpanded ? (
                      <ChevronUp size={14} strokeWidth={1.75} aria-hidden="true" />
                    ) : (
                      <ChevronDown size={14} strokeWidth={1.75} aria-hidden="true" />
                    )}
                  </span>
                </button>
              </h2>

              {outgoingExpanded ? (
                <div id="outgoing-pending-list" className="outgoing-body">
                  {outgoing.length === 0 ? (
                    <p className="outgoing-empty">No outgoing requests.</p>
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
              ) : null}
            </section>
          </div>
        </div>
      )}
    </main>
  );
}
