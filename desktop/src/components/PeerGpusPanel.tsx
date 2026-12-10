import { Eye, EyeOff, ServerOff } from 'lucide-react';
import type { PeerAvailability, PeerGpu } from '../types/aether';
import { formatVramMb } from '../utils/format';

interface PeerGpusPanelProps {
  peers: PeerGpu[];
  isEmptyPreview: boolean;
  isUpdatingPreview: boolean;
  onToggleEmptyPreview: () => void;
}

const AVAILABILITY_BADGE: Record<
  PeerAvailability,
  { label: string; tone: 'is-sage' | 'is-amber' | 'is-neutral' }
> = {
  available: { label: 'Available', tone: 'is-sage' },
  in_use: { label: 'In Use', tone: 'is-amber' },
  offline: { label: 'Offline', tone: 'is-neutral' },
};

export function PeerGpusPanel({
  peers,
  isEmptyPreview,
  isUpdatingPreview,
  onToggleEmptyPreview,
}: PeerGpusPanelProps) {
  const readyCount = peers.filter((p) => p.availability === 'available').length;

  return (
    <section className="panel-card" aria-label="Available peer GPUs">
      <div className="panel-header">
        <div className="panel-title-group">
          <h2 className="panel-title">Available Peer GPUs</h2>
          <span className="panel-count mono-data">
            {readyCount} ready
          </span>
        </div>

        <div className="panel-actions">
          <button
            type="button"
            className="panel-toggle-btn"
            disabled={isUpdatingPreview}
            onClick={onToggleEmptyPreview}
            aria-pressed={isEmptyPreview}
          >
            {isEmptyPreview ? (
              <>
                <Eye size={13} strokeWidth={1.75} aria-hidden="true" />
                <span>Show peers</span>
              </>
            ) : (
              <>
                <EyeOff size={13} strokeWidth={1.75} aria-hidden="true" />
                <span>Empty state</span>
              </>
            )}
          </button>
        </div>
      </div>

      <div className="panel-body">
        {peers.length === 0 ? (
          <div className="empty-state">
            <div className="empty-icon-frame">
              <ServerOff size={17} strokeWidth={1.75} aria-hidden="true" />
            </div>
            <p className="empty-title">No peer GPUs online</p>
            <p className="empty-desc">
              Trusted friends who enable GPU sharing using your Aether ID will
              appear here with live VRAM headroom.
            </p>
          </div>
        ) : (
          <table className="data-table">
            <colgroup>
              <col style={{ width: '25%' }} />
              <col style={{ width: '27%' }} />
              <col style={{ width: '20%' }} />
              <col style={{ width: '10%' }} />
              <col style={{ width: '18%' }} />
            </colgroup>
            <thead>
              <tr>
                <th>Worker</th>
                <th>GPU</th>
                <th className="is-right">Free VRAM</th>
                <th className="is-right">Util</th>
                <th className="is-right">Status</th>
              </tr>
            </thead>
            <tbody>
              {peers.map((peer) => {
                const badge = AVAILABILITY_BADGE[peer.availability];
                return (
                  <tr key={peer.id}>
                    <td>
                      <div className="cell-primary mono-data">
                        {peer.worker_name}
                      </div>
                      <div className="cell-secondary">{peer.owner_name}</div>
                    </td>
                    <td>
                      <div className="cell-primary">{peer.gpu_name}</div>
                      <div className="cell-secondary mono-data">
                        {peer.latency_ms} ms RTT
                      </div>
                    </td>
                    <td className="is-right mono-data">
                      {formatVramMb(peer.free_vram_mb)}
                    </td>
                    <td className="is-right mono-data">
                      {peer.utilization_percent}%
                    </td>
                    <td className="is-right">
                      <span className={`status-badge ${badge.tone}`}>
                        {badge.label}
                      </span>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
      </div>
    </section>
  );
}
