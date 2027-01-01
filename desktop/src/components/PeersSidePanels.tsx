import type { FormEvent, ReactNode } from 'react';
import {
  Check,
  Loader2,
  Search,
  UserPlus,
} from 'lucide-react';
import type { PeerLookupResult } from '../types/aether';
import { trackCardSpotlight } from '../utils/spotlight';

interface PeersSidePanelsProps {
  lookupInput: string;
  lookupError: string | null;
  lookupActionError: string | null;
  isSearching: boolean;
  lookupResult: PeerLookupResult | null;
  lookupActionBusy: boolean;
  busyIds: Record<string, boolean>;
  onLookupChange: (value: string) => void;
  onLookupSubmit: (event: FormEvent<HTMLFormElement>) => void;
  onLookupSendRequest: () => void;
  onLookupAcceptIncoming: () => void;
  bottomSlot?: ReactNode;
}

export function PeersSidePanels({
  lookupInput,
  lookupError,
  lookupActionError,
  isSearching,
  lookupResult,
  lookupActionBusy,
  busyIds,
  onLookupChange,
  onLookupSubmit,
  onLookupSendRequest,
  onLookupAcceptIncoming,
  bottomSlot,
}: PeersSidePanelsProps) {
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

      {bottomSlot}
    </div>
  );
}
