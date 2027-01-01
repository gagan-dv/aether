import { Check, ServerOff } from 'lucide-react';
import type { DdpBackend, PeerGpu, TrainingMode } from '../types/aether';
import { formatCompactGpuName, formatVramMb } from '../utils/format';

interface SubmitTargetSelectorProps {
  trainingMode: TrainingMode;
  ddpBackend: DdpBackend;
  targetWorkerId: string;
  selectedWorkerIds: string[];
  selfWorkerId?: string | null;
  peerGpus: PeerGpu[];
  uniqueWorkerPeers: PeerGpu[];
  isLoadingPeers: boolean;
  isBusy: boolean;
  onChangeTargetWorker: (workerId: string) => void;
  onChangeDdpBackend: (backend: DdpBackend) => void;
  onToggleDdpWorker: (workerId: string) => void;
  onGoToPeers?: () => void;
  onCloseModal: () => void;
}

export function SubmitTargetSelector({
  trainingMode,
  ddpBackend,
  targetWorkerId,
  selectedWorkerIds,
  selfWorkerId = null,
  peerGpus,
  uniqueWorkerPeers,
  isLoadingPeers,
  isBusy,
  onChangeTargetWorker,
  onChangeDdpBackend,
  onToggleDdpWorker,
  onGoToPeers,
  onCloseModal,
}: SubmitTargetSelectorProps) {
  const emptyPeersState = (
    <div className="modal-empty-peers">
      <div className="modal-empty-peers-text">
        <ServerOff size={15} strokeWidth={1.75} aria-hidden="true" />
        <span>No online friend GPUs.</span>
      </div>
      {onGoToPeers ? (
        <button
          type="button"
          className="btn-secondary panel-action-stub"
          onClick={() => {
            onCloseModal();
            onGoToPeers();
          }}
        >
          Peers &amp; GPUs
        </button>
      ) : null}
    </div>
  );

  if (trainingMode === 'single') {
    return (
      <div className="field-group">
        <label className="field-label" htmlFor="submit-target-worker">
          Target GPU
        </label>
        {isLoadingPeers ? (
          <div className="skeleton-block" style={{ height: '36px' }} />
        ) : peerGpus.length === 0 ? (
          emptyPeersState
        ) : (
          <select
            id="submit-target-worker"
            className="field-input"
            value={targetWorkerId}
            disabled={isBusy}
            onChange={(e) => onChangeTargetWorker(e.target.value)}
          >
            {peerGpus.map((gpu) => (
              <option key={gpu.id} value={gpu.worker_id}>
                {gpu.worker_name} · {formatCompactGpuName(gpu.gpu_name)} (
                {formatVramMb(gpu.free_vram_mb)} free · {gpu.owner_name})
              </option>
            ))}
          </select>
        )}
      </div>
    );
  }

  return (
    <div className="ddp-target-section">
      <div className="ddp-target-header">
        <div className="ddp-target-title-wrap">
          <span className="field-label">Target Workers</span>
          <span
            className={`status-badge mono-data ${
              selectedWorkerIds.length >= 2 ? 'is-indigo' : 'is-amber'
            }`}
          >
            world_size {selectedWorkerIds.length}
          </span>
        </div>

        <div className="ddp-backend-field">
          <label className="field-label" htmlFor="submit-ddp-backend">
            Backend
          </label>
          <select
            id="submit-ddp-backend"
            className="field-input ddp-backend-select"
            value={ddpBackend}
            disabled={isBusy}
            onChange={(e) => onChangeDdpBackend(e.target.value as DdpBackend)}
          >
            <option value="auto">Auto</option>
            <option value="nccl">NCCL</option>
            <option value="gloo">Gloo</option>
          </select>
        </div>
      </div>

      {isLoadingPeers ? (
        <div className="skeleton-block" style={{ height: '72px' }} />
      ) : uniqueWorkerPeers.length === 0 ? (
        emptyPeersState
      ) : (
        <div
          className="ddp-worker-checklist"
          role="group"
          aria-label="Select distributed peer workers"
        >
          {uniqueWorkerPeers.map((gpu) => {
            const rankNumber = selectedWorkerIds.indexOf(gpu.worker_id);
            const isChecked = rankNumber !== -1;
            const isSelf = Boolean(selfWorkerId && gpu.worker_id === selfWorkerId);
            return (
              <label
                key={gpu.worker_id}
                className={`ddp-worker-item${isChecked ? ' is-selected' : ''}`}
              >
                <input
                  type="checkbox"
                  className="ddp-worker-checkbox"
                  checked={isChecked}
                  disabled={isBusy}
                  onChange={() => onToggleDdpWorker(gpu.worker_id)}
                />
                <span
                  className={`ddp-check-box${isChecked ? ' is-checked' : ''}`}
                  aria-hidden="true"
                >
                  {isChecked ? <Check size={12} strokeWidth={2.5} /> : null}
                </span>
                <span className="ddp-worker-info">
                  <span className="ddp-worker-primary mono-data">
                    {gpu.worker_name}
                    {isSelf ? ' (This PC)' : ''}
                  </span>
                  <span className="ddp-worker-sub">
                    {formatCompactGpuName(gpu.gpu_name)} ·{' '}
                    {formatVramMb(gpu.free_vram_mb)} free ·{' '}
                    {isSelf ? 'Auto-approved' : gpu.owner_name}
                    {gpu.advertised_host ? ` · ${gpu.advertised_host}` : ''}
                  </span>
                </span>
                {isChecked ? (
                  <span className="status-badge is-indigo mono-data">
                    {rankNumber === 0 ? 'Rank 0 · Master' : `Rank ${rankNumber}`}
                  </span>
                ) : null}
              </label>
            );
          })}
        </div>
      )}

      {uniqueWorkerPeers.length > 0 && selectedWorkerIds.length < 2 ? (
        <div className="ddp-min-hint">Select at least 2 workers (include at least 1 friend).</div>
      ) : null}
    </div>
  );
}
