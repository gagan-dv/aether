import { PEER_STATUS_META, type PeerDisplayStatus } from '../utils/peerStatus';

interface PeerStatusBadgeProps {
  status: PeerDisplayStatus;
  title?: string;
}

/**
 * Low-noise dot + text status indicator matching the workspace header pill aesthetic.
 */
export function PeerStatusBadge({ status, title }: PeerStatusBadgeProps) {
  const meta = PEER_STATUS_META[status];
  return (
    <span className={`peer-status-pill ${meta.toneClass}`} title={title}>
      <span className="peer-status-dot" aria-hidden="true" />
      <span>{meta.label}</span>
    </span>
  );
}
