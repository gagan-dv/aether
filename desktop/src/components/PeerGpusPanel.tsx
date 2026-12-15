import { ServerOff } from 'lucide-react';
import type { PeerGpu, TrustedFriend } from '../types/aether';
import { formatVramMb } from '../utils/format';
import {
  indexFriendsByAetherId,
  resolvePeerStatus,
} from '../utils/peerStatus';
import { trackCardSpotlight } from '../utils/spotlight';
import { PeerStatusBadge } from './PeerStatusBadge';

interface PeerGpusPanelProps {
  peers: PeerGpu[];
  friends?: TrustedFriend[];
  onSubmitJobToWorker?: (workerId: string) => void;
}

export function PeerGpusPanel({
  peers,
  friends = [],
  onSubmitJobToWorker,
}: PeerGpusPanelProps) {
  const friendByAetherId = indexFriendsByAetherId(friends);
  const peersWithStatus = peers.map((peer) => {
    const friend = friendByAetherId.get(peer.owner_aether_id);
    const status = resolvePeerStatus({ gpu: peer, friend });
    return { peer, friend, status };
  });
  const readyCount = peersWithStatus.filter(
    (entry) => entry.status === 'ready',
  ).length;

  return (
    <section
      className="panel-card bento-card"
      onMouseMove={trackCardSpotlight}
      aria-label="Available peer GPUs"
    >
      <div className="panel-header">
        <div className="panel-title-group">
          <h2 className="panel-title">Peer GPUs</h2>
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
          </div>
        ) : (
          <div className="peer-spotlight-list" role="list">
            {peersWithStatus.map(({ peer, friend, status }) => {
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
              const statusTitle =
                status === 'busy' && friend?.has_active_job
                  ? `${friend.active_jobs_count} active job${friend.active_jobs_count === 1 ? '' : 's'}`
                  : undefined;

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
                      <PeerStatusBadge status={status} title={statusTitle} />
                      {status === 'ready' && onSubmitJobToWorker ? (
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
                    </div>

                    <div className="peer-spotlight-vram">
                      <div className="peer-vram-bar-track" aria-hidden="true">
                        <div
                          className={`peer-vram-bar-fill ${
                            status === 'ready' ? 'is-sage' : 'is-amber'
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
