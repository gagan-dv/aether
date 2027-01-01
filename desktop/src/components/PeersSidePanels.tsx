import { useState, type FormEvent } from 'react';
import {
  Check,
  Loader2,
  Search,
  UserPlus,
  X,
} from 'lucide-react';
import type { FriendRequestRecord, PeerLookupResult } from '../types/aether';
import { formatRelativeTime } from '../utils/format';
import { trackCardSpotlight } from '../utils/spotlight';

interface PeersSidePanelsProps {
  lookupInput: string;
  lookupError: string | null;
  lookupActionError: string | null;
  isSearching: boolean;
  lookupResult: PeerLookupResult | null;
  lookupActionBusy: boolean;
  incoming: FriendRequestRecord[];
  outgoing: FriendRequestRecord[];
  busyIds: Record<string, boolean>;
  onLookupChange: (value: string) => void;
  onLookupSubmit: (event: FormEvent<HTMLFormElement>) => void;
  onLookupSendRequest: () => void;
  onLookupAcceptIncoming: () => void;
  onAcceptIncoming: (friendshipId: string) => void;
  onRejectIncoming: (friendshipId: string) => void;
  onCancelOutgoing: (friendshipId: string) => void;
}

export function PeersSidePanels({
  lookupInput,
  lookupError,
  lookupActionError,
  isSearching,
  lookupResult,
  lookupActionBusy,
  incoming,
  outgoing,
  busyIds,
  onLookupChange,
  onLookupSubmit,
  onLookupSendRequest,
  onLookupAcceptIncoming,
  onAcceptIncoming,
  onRejectIncoming,
  onCancelOutgoing,
}: PeersSidePanelsProps) {
  const [requestsTab, setRequestsTab] = useState<'incoming' | 'outgoing'>('incoming');
  const lookupErrorMessage = lookupError ?? lookupActionError ?? '';
  const lookupErrorId = 'peer-lookup-error';

  function renderLookupAction(result: PeerLookupResult) {
    if (result.relationship_status === 'none') {
      return (
        <button
          type="button"
          className="btn-primary lookup-action-btn"
          disabled={lookupActionBusy}
          onClick={onLookupSendRequest}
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
          onClick={onLookupAcceptIncoming}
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

        <form className="lookup-form" onSubmit={onLookupSubmit} noValidate>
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
              onChange={(e) => onLookupChange(e.target.value)}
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
        aria-label="Friend requests"
      >
        <div className="panel-header">
          <div className="panel-title-group">
            <h2 className="panel-title">Requests</h2>
          </div>
          <div className="requests-tabs" role="tablist" aria-label="Request direction">
            <button
              type="button"
              role="tab"
              aria-selected={requestsTab === 'incoming'}
              className={`requests-tab${requestsTab === 'incoming' ? ' is-active' : ''}`}
              onClick={() => setRequestsTab('incoming')}
            >
              <span>Incoming</span>
              {incoming.length > 0 ? (
                <span className="requests-tab-count mono-data">{incoming.length}</span>
              ) : null}
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={requestsTab === 'outgoing'}
              className={`requests-tab${requestsTab === 'outgoing' ? ' is-active' : ''}`}
              onClick={() => setRequestsTab('outgoing')}
            >
              <span>Outgoing</span>
              {outgoing.length > 0 ? (
                <span className="requests-tab-count mono-data">{outgoing.length}</span>
              ) : null}
            </button>
          </div>
        </div>

        <div className="panel-body">
          {requestsTab === 'incoming' ? (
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
                          onClick={() => onAcceptIncoming(req.friendship_id)}
                        >
                          <Check size={13} strokeWidth={2} aria-hidden="true" />
                          <span>Accept</span>
                        </button>
                        <button
                          type="button"
                          className="btn-danger-ghost"
                          disabled={isBusy}
                          onClick={() => onRejectIncoming(req.friendship_id)}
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
          ) : outgoing.length === 0 ? (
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
                      onClick={() => onCancelOutgoing(req.friendship_id)}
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
  );
}
