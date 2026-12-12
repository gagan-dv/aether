import { ServerOff } from 'lucide-react';
import type { PeerAvailability, PeerGpu } from '../types/aether';
import { formatRelativeTime, formatVramMb } from '../utils/format';

import { trackCardSpotlight } from '../utils/spotlight';

interface PeerGpusPanelProps {
  peers: PeerGpu[];
  onSubmitJobToWorker?: (workerId: string) => void;
}

const AVAILABILITY_BADGE: Record<
  PeerAvailability,
  { label: string; tone: 'is-sage' | 'is-amber' | 'is-neutral' }
> = {
  available: { label: 'Available', tone: 'is-sage' },
  in_use: { label: 'In Use', tone: 'is-amber' },
  offline: { label: 'Offline', tone: 'is-neutral' },
};

export function PeerGpusPanel({ peers, onSubmitJobToWorker }: PeerGpusPanelProps) {
  const readyCount = peers.filter((p) => p.availability === 'available').length;

  return (
    <section
      className="panel-card bento-card"
      onMouseMove={trackCardSpotlight}
      aria-label="Available peer GPUs"
    >
      <div className="panel-header">
        <div className="panel-title-group">
          <h2 className="panel-title">Available Peer GPUs</h2>
          <span className="panel-count mono-data">{readyCount} ready</span>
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
          <div className="peer-spotlight-list" role="list">
            {peers.map((peer) => {
              const badge = AVAILABILITY_BADGE[peer.availability];
              const freePct =
                peer.total_vram_mb > 0
                  ? Math.max(
                      0,
                      Math.min(
                        100,
                        Math.round((peer.free_vram_mb / peer.total_vram_mb) * 100),
                      ),
                    )
                  : 0;

              return (
                <div
                  key={peer.id}
                  role="listitem"
                  className="peer-spotlight-row"
                >
                  <div className="peer-spotlight-top">
                    <div className="peer-spotlight-identity">
                      <span className="cell-primary mono-data">
                        {peer.worker_name}
                      </span>
                      <span className="peer-spotlight-owner">
                        {peer.owner_name}
                      </span>
                    </div>

                    <div className="peer-spotlight-controls">
                      <span className={`status-badge ${badge.tone}`}>
                        {badge.label}
                      </span>
                      {peer.availability === 'available' && onSubmitJobToWorker ? (
                        <button
                          type="button"
                          className="btn-indigo-sm panel-action-stub"
                          onClick={() => onSubmitJobToWorker(peer.worker_id)}
                          title={`Submit training job to ${peer.worker_name}`}
                        >
                          Submit Job
                        </button>
                      ) : null}
                    </div>
                  </div>

                  <div className="peer-spotlight-bottom">
                    <div className="peer-spotlight-gpu">
                      <span className="peer-spotlight-model">{peer.gpu_name}</span>
                      <span className="cell-secondary mono-data">
                        Seen {formatRelativeTime(peer.last_seen)}
                      </span>
                    </div>

                    <div className="peer-spotlight-vram">
                      <div className="peer-vram-bar-track" aria-hidden="true">
                        <div
                          className={`peer-vram-bar-fill ${
                            peer.availability === 'available'
                              ? 'is-sage'
                              : 'is-amber'
                          }`}
                          style={{ width: `${freePct}%` }}
                        />
                      </div>
                      <span className="mono-data peer-vram-text">
                        {formatVramMb(peer.free_vram_mb)} free ·{' '}
                        {peer.utilization_percent}%
                      </span>
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>
    </section>
  );
}
