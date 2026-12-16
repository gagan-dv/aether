import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from 'react';
import {
  AlertCircle,
  Check,
  FileArchive,
  Loader2,
  ServerOff,
  Upload,
  X,
} from 'lucide-react';
import { ApiError, api } from '../services/api';
import type {
  CreateJobResponse,
  DdpBackend,
  JobDetail,
  PeerGpu,
  TrainingMode,
} from '../types/aether';
import {
  computeBlobSha256,
  formatBytes,
  formatCompactGpuName,
  formatVramMb,
  truncateSha256,
} from '../utils/format';
import { trackCardSpotlight } from '../utils/spotlight';

interface SubmitJobModalProps {
  isOpen: boolean;
  preselectedWorkerId?: string | null;
  initialPeerGpus?: PeerGpu[];
  onClose: () => void;
  onJobCreated: (job: JobDetail) => void;
  onGoToPeers?: () => void;
}

type SubmitStage =
  | 'idle'
  | 'hashing'
  | 'creating'
  | 'uploading'
  | 'verifying';

const STAGE_LABEL: Record<Exclude<SubmitStage, 'idle'>, string> = {
  hashing: 'Computing SHA-256...',
  creating: 'Registering job...',
  uploading: 'Uploading archive to RustFS...',
  verifying: 'Verifying SHA-256 checksum...',
};

const MAX_DDP_WORKERS = 8;
const MODAL_EXIT_MS = 160;

export function SubmitJobModal({
  isOpen,
  preselectedWorkerId,
  initialPeerGpus,
  onClose,
  onJobCreated,
  onGoToPeers,
}: SubmitJobModalProps) {
  const [peerGpus, setPeerGpus] = useState<PeerGpu[]>([]);
  const [isLoadingPeers, setIsLoadingPeers] = useState(false);

  const [trainingMode, setTrainingMode] = useState<TrainingMode>('single');
  const [ddpBackend, setDdpBackend] = useState<DdpBackend>('auto');
  const [targetWorkerId, setTargetWorkerId] = useState('');
  const [selectedWorkerIds, setSelectedWorkerIds] = useState<string[]>([]);

  const [jobName, setJobName] = useState('');
  const [entryFile, setEntryFile] = useState('train.py');
  const [requirementsFile, setRequirementsFile] = useState('');
  const [datasetReference, setDatasetReference] = useState('');
  const [minVramMb, setMinVramMb] = useState('512');
  const [timeoutSeconds, setTimeoutSeconds] = useState('300');

  const [archiveFile, setArchiveFile] = useState<File | null>(null);
  const [archiveSha256, setArchiveSha256] = useState<string | null>(null);
  const [stage, setStage] = useState<SubmitStage>('idle');
  const [formError, setFormError] = useState<string | null>(null);

  const [isClosing, setIsClosing] = useState(false);
  const closeTimerRef = useRef<number | null>(null);
  const isSubmittingRef = useRef(false);
  const draftJobRef = useRef<{ signature: string; created: CreateJobResponse } | null>(null);
  const initialPeerGpusRef = useRef<PeerGpu[] | undefined>(initialPeerGpus);
  initialPeerGpusRef.current = initialPeerGpus;

  const isBusy = stage !== 'idle';

  const uniqueWorkerPeers = useMemo(() => {
    const byWorkerId = new Map<string, PeerGpu>();
    for (const gpu of peerGpus) {
      if (!byWorkerId.has(gpu.worker_id)) {
        byWorkerId.set(gpu.worker_id, gpu);
      }
    }
    return Array.from(byWorkerId.values());
  }, [peerGpus]);

  const resetModalForm = useCallback(() => {
    setTrainingMode('single');
    setDdpBackend('auto');
    setSelectedWorkerIds([]);
    setJobName('');
    setEntryFile('train.py');
    setRequirementsFile('');
    setDatasetReference('');
    setMinVramMb('512');
    setTimeoutSeconds('300');
    setArchiveFile(null);
    setArchiveSha256(null);
    setStage('idle');
    setFormError(null);
    draftJobRef.current = null;
  }, []);

  const applyAvailablePeers = useCallback(
    (list: PeerGpu[]) => {
      const available = list.filter((g) => g.availability === 'available');
      setPeerGpus(available);

      if (
        preselectedWorkerId &&
        available.some((g) => g.worker_id === preselectedWorkerId)
      ) {
        setTargetWorkerId(preselectedWorkerId);
        setSelectedWorkerIds([preselectedWorkerId]);
      } else if (available.length > 0) {
        setTargetWorkerId((prev) =>
          available.some((g) => g.worker_id === prev)
            ? prev
            : available[0].worker_id,
        );
        setSelectedWorkerIds((prev) =>
          prev.filter((id) => available.some((g) => g.worker_id === id)),
        );
      } else {
        setTargetWorkerId('');
        setSelectedWorkerIds([]);
      }
    },
    [preselectedWorkerId],
  );

  useEffect(() => {
    if (!isOpen) {
      resetModalForm();
      return;
    }
    let active = true;

    setFormError(null);
    setStage('idle');

    const seededPeers = initialPeerGpusRef.current;
    const hasInitialPeers = Boolean(seededPeers && seededPeers.length > 0);
    if (hasInitialPeers && seededPeers) {
      applyAvailablePeers(seededPeers);
      setIsLoadingPeers(false);
    } else {
      setIsLoadingPeers(true);
    }

    void api
      .getAvailablePeerGpus()
      .then((list) => {
        if (!active) return;
        applyAvailablePeers(list);
      })
      .catch((error) => {
        if (!active || hasInitialPeers) return;
        setFormError(
          error instanceof ApiError
            ? error.message
            : 'Unable to load available friend GPUs.',
        );
      })
      .finally(() => {
        if (active) setIsLoadingPeers(false);
      });

    return () => {
      active = false;
    };
  }, [isOpen, applyAvailablePeers, resetModalForm]);

  useEffect(() => {
    if (!isOpen) {
      if (closeTimerRef.current !== null) {
        window.clearTimeout(closeTimerRef.current);
        closeTimerRef.current = null;
      }
      setIsClosing(false);
    }
  }, [isOpen]);

  useEffect(() => {
    return () => {
      if (closeTimerRef.current !== null) {
        window.clearTimeout(closeTimerRef.current);
      }
    };
  }, []);

  const handleRequestClose = useCallback(() => {
    if (isBusy || isSubmittingRef.current || isClosing) return;
    const reduceMotion =
      typeof window !== 'undefined' &&
      window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
    if (reduceMotion) {
      resetModalForm();
      onClose();
      return;
    }
    setIsClosing(true);
    closeTimerRef.current = window.setTimeout(() => {
      closeTimerRef.current = null;
      setIsClosing(false);
      resetModalForm();
      onClose();
    }, MODAL_EXIT_MS);
  }, [isBusy, isClosing, onClose, resetModalForm]);

  useEffect(() => {
    if (!isOpen) return;
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === 'Escape' && !isBusy && !isSubmittingRef.current) {
        handleRequestClose();
      }
    }
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [isOpen, isBusy, handleRequestClose]);

  if (!isOpen) {
    return null;
  }

  function handleToggleDdpWorker(workerId: string) {
    if (isBusy) return;
    setFormError(null);
    setSelectedWorkerIds((prev) => {
      if (prev.includes(workerId)) {
        return prev.filter((id) => id !== workerId);
      }
      if (prev.length >= MAX_DDP_WORKERS) {
        setFormError(`Distributed training supports at most ${MAX_DDP_WORKERS} workers.`);
        return prev;
      }
      return [...prev, workerId];
    });
  }

  async function handleFileChange(fileList: FileList | null) {
    const picked = fileList?.[0] ?? null;
    draftJobRef.current = null;
    setArchiveFile(picked);
    setArchiveSha256(null);
    setFormError(null);
    if (!picked) return;

    setStage('hashing');
    try {
      const digest = await computeBlobSha256(picked);
      setArchiveSha256(digest);
    } catch {
      setFormError('Unable to read and hash the selected archive file.');
    } finally {
      setStage('idle');
    }
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (isBusy || isSubmittingRef.current) return;
    setFormError(null);

    if (trainingMode === 'single') {
      if (!targetWorkerId) {
        setFormError('Select an online friend GPU before submitting.');
        return;
      }
    } else if (selectedWorkerIds.length < 2) {
      setFormError('Select at least 2 online friend workers for Distributed (DDP).');
      return;
    }

    const cleanName = jobName.trim();
    if (!cleanName) {
      setFormError('Enter a descriptive job name.');
      return;
    }
    const cleanEntry = entryFile.trim();
    if (!cleanEntry || !cleanEntry.toLowerCase().endsWith('.py')) {
      setFormError('Entry file must be a relative .py script path (e.g. train.py).');
      return;
    }
    if (!archiveFile) {
      setFormError('Choose a .zip or .tar.gz project bundle archive.');
      return;
    }

    const parsedVram = Number.parseInt(minVramMb, 10);
    const parsedTimeout = Number.parseInt(timeoutSeconds, 10);
    if (Number.isNaN(parsedVram) || parsedVram < 0) {
      setFormError('Min VRAM must be 0 or greater.');
      return;
    }
    if (Number.isNaN(parsedTimeout) || parsedTimeout < 5) {
      setFormError('Timeout must be at least 5 seconds.');
      return;
    }

    isSubmittingRef.current = true;
    try {
      let sha256 = archiveSha256;
      if (!sha256) {
        setStage('hashing');
        sha256 = await computeBlobSha256(archiveFile);
        setArchiveSha256(sha256);
      }

      const cleanReqs = requirementsFile.trim();
      const cleanDatasetRef = datasetReference.trim();
      const targetKey =
        trainingMode === 'single'
          ? targetWorkerId
          : selectedWorkerIds.join(',');
      const draftSignature = `${trainingMode}|${ddpBackend}|${targetKey}|${cleanName}|${cleanEntry}|${cleanReqs}|${cleanDatasetRef}|${parsedVram}|${parsedTimeout}|${archiveFile.name}|${sha256}|${archiveFile.size}`;

      let created =
        draftJobRef.current?.signature === draftSignature
          ? draftJobRef.current.created
          : null;

      if (!created) {
        setStage('creating');
        const configPayload: Record<string, unknown> = {
          min_vram_mb: parsedVram,
          timeout_seconds: parsedTimeout,
          ...(cleanDatasetRef ? { dataset_reference: cleanDatasetRef } : {}),
        };
        created = await api.createJob(
          trainingMode === 'single'
            ? {
                job_name: cleanName,
                training_mode: 'single',
                target_worker_id: targetWorkerId,
                ddp_backend: 'auto',
                entry_file: cleanEntry,
                requirements_file: cleanReqs || null,
                ...(cleanDatasetRef ? { dataset_reference: cleanDatasetRef } : {}),
                configuration: configPayload,
                archive_filename: archiveFile.name,
                archive_sha256: sha256,
                archive_size_bytes: archiveFile.size,
              }
            : {
                job_name: cleanName,
                training_mode: 'distributed',
                target_worker_ids: selectedWorkerIds,
                ddp_backend: ddpBackend,
                entry_file: cleanEntry,
                requirements_file: cleanReqs || null,
                ...(cleanDatasetRef ? { dataset_reference: cleanDatasetRef } : {}),
                configuration: configPayload,
                archive_filename: archiveFile.name,
                archive_sha256: sha256,
                archive_size_bytes: archiveFile.size,
              },
        );
        draftJobRef.current = { signature: draftSignature, created };
      }

      setStage('uploading');
      await api.uploadJobArchive(created.upload_url, archiveFile);

      setStage('verifying');
      const verifiedJob = await api.completeJobUpload(created.job.job_id);

      resetModalForm();
      onJobCreated(verifiedJob);
    } catch (error) {
      setStage('idle');
      setFormError(
        error instanceof ApiError
          ? error.message
          : 'Failed to submit training job. Check connection and retry.',
      );
    } finally {
      isSubmittingRef.current = false;
    }
  }

  const hasValidTarget =
    trainingMode === 'single'
      ? peerGpus.length > 0 && Boolean(targetWorkerId)
      : selectedWorkerIds.length >= 2;

  return (
    <div
      className={`modal-backdrop${isClosing ? ' is-exiting' : ''}`}
      role="presentation"
      onClick={(e) => {
        if (e.target === e.currentTarget) {
          handleRequestClose();
        }
      }}
    >
      <section
        className={`modal-dialog${isClosing ? ' is-exiting' : ''}`}
        role="dialog"
        aria-modal="true"
        aria-labelledby="submit-job-modal-title"
        onMouseMove={trackCardSpotlight}
      >
        <div className="modal-header">
          <div>
            <h2 id="submit-job-modal-title" className="modal-title">
              New Job
            </h2>
          </div>
          <button
            type="button"
            className="modal-close-btn"
            onClick={handleRequestClose}
            disabled={isBusy}
            aria-label="Close submit job modal"
          >
            <X size={16} strokeWidth={1.75} aria-hidden="true" />
          </button>
        </div>

        <form className="modal-form" onSubmit={(e) => void handleSubmit(e)}>
          <div className="field-group">
            <div className="modal-mode-row">
              <span className="field-label">Mode</span>
              <div
                className="mode-segmented-toggle"
                role="tablist"
                aria-label="Training mode"
              >
                <button
                  type="button"
                  role="tab"
                  aria-selected={trainingMode === 'single'}
                  className={`mode-segment-btn${
                    trainingMode === 'single' ? ' is-active' : ''
                  }`}
                  disabled={isBusy}
                  onClick={() => {
                    setTrainingMode('single');
                    setFormError(null);
                  }}
                >
                  Single GPU
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={trainingMode === 'distributed'}
                  className={`mode-segment-btn${
                    trainingMode === 'distributed' ? ' is-active' : ''
                  }`}
                  disabled={isBusy}
                  onClick={() => {
                    setTrainingMode('distributed');
                    setFormError(null);
                  }}
                >
                  Distributed (DDP)
                </button>
              </div>
            </div>
          </div>

          {trainingMode === 'single' ? (
            <div className="field-group">
              <label className="field-label" htmlFor="submit-target-worker">
                Target GPU
              </label>
              {isLoadingPeers ? (
                <div className="skeleton-block" style={{ height: '36px' }} />
              ) : peerGpus.length === 0 ? (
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
                        onClose();
                        onGoToPeers();
                      }}
                    >
                      Peers &amp; GPUs
                    </button>
                  ) : null}
                </div>
              ) : (
                <select
                  id="submit-target-worker"
                  className="field-input"
                  value={targetWorkerId}
                  disabled={isBusy}
                  onChange={(e) => setTargetWorkerId(e.target.value)}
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
          ) : (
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
                    onChange={(e) => setDdpBackend(e.target.value as DdpBackend)}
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
                        onClose();
                        onGoToPeers();
                      }}
                    >
                      Peers &amp; GPUs
                    </button>
                  ) : null}
                </div>
              ) : (
                <div
                  className="ddp-worker-checklist"
                  role="group"
                  aria-label="Select distributed peer workers"
                >
                  {uniqueWorkerPeers.map((gpu) => {
                    const rankIndex = selectedWorkerIds.indexOf(gpu.worker_id);
                    const isChecked = rankIndex !== -1;
                    return (
                      <label
                        key={gpu.worker_id}
                        className={`ddp-worker-item${
                          isChecked ? ' is-selected' : ''
                        }`}
                      >
                        <input
                          type="checkbox"
                          className="ddp-worker-checkbox"
                          checked={isChecked}
                          disabled={isBusy}
                          onChange={() => handleToggleDdpWorker(gpu.worker_id)}
                        />
                        <span
                          className={`ddp-check-box${
                            isChecked ? ' is-checked' : ''
                          }`}
                          aria-hidden="true"
                        >
                          {isChecked ? (
                            <Check size={12} strokeWidth={2.5} />
                          ) : null}
                        </span>
                        <span className="ddp-worker-info">
                          <span className="ddp-worker-primary mono-data">
                            {gpu.worker_name}
                          </span>
                          <span className="ddp-worker-sub">
                            {formatCompactGpuName(gpu.gpu_name)} ·{' '}
                            {formatVramMb(gpu.free_vram_mb)} free ·{' '}
                            {gpu.owner_name}
                            {gpu.advertised_host ? ` · ${gpu.advertised_host}` : ''}
                          </span>
                        </span>
                        {isChecked ? (
                          <span className="status-badge is-indigo mono-data">
                            {rankIndex === 0 ? 'Rank 0 · Master' : `Rank ${rankIndex}`}
                          </span>
                        ) : null}
                      </label>
                    );
                  })}
                </div>
              )}

              {uniqueWorkerPeers.length > 0 && selectedWorkerIds.length < 2 ? (
                <div className="ddp-min-hint">
                  Select at least 2 peer workers.
                </div>
              ) : null}
            </div>
          )}

          <div className="field-group">
            <label className="field-label" htmlFor="submit-job-name">
              Job Name
            </label>
            <input
              id="submit-job-name"
              type="text"
              className="field-input"
              placeholder={
                trainingMode === 'distributed'
                  ? 'ddp-mlp-2node-01'
                  : 'tiny-mlp-ablation-01'
              }
              value={jobName}
              disabled={isBusy}
              onChange={(e) => setJobName(e.target.value)}
              required
            />
          </div>

          <div className="modal-grid-2">
            <div className="field-group">
              <label className="field-label" htmlFor="submit-entry-file">
                Entry File
              </label>
              <input
                id="submit-entry-file"
                type="text"
                className="field-input mono-data"
                placeholder="train.py"
                value={entryFile}
                disabled={isBusy}
                onChange={(e) => setEntryFile(e.target.value)}
                required
              />
            </div>

            <div className="field-group">
              <label className="field-label" htmlFor="submit-reqs-file">
                Requirements
              </label>
              <input
                id="submit-reqs-file"
                type="text"
                className="field-input mono-data"
                placeholder="requirements.txt"
                value={requirementsFile}
                disabled={isBusy}
                onChange={(e) => setRequirementsFile(e.target.value)}
              />
            </div>
          </div>

          <div className="modal-grid-2">
            <div className="field-group">
              <label className="field-label" htmlFor="submit-min-vram">
                Min VRAM
              </label>
              <input
                id="submit-min-vram"
                type="number"
                min={0}
                step={64}
                className="field-input mono-data"
                value={minVramMb}
                disabled={isBusy}
                onChange={(e) => setMinVramMb(e.target.value)}
                required
              />
            </div>

            <div className="field-group">
              <label className="field-label" htmlFor="submit-timeout">
                Timeout
              </label>
              <input
                id="submit-timeout"
                type="number"
                min={5}
                max={86400}
                className="field-input mono-data"
                value={timeoutSeconds}
                disabled={isBusy}
                onChange={(e) => setTimeoutSeconds(e.target.value)}
                required
              />
            </div>
          </div>

          <div className="field-group">
            <label className="field-label" htmlFor="submit-dataset-ref">
              Dataset Reference
            </label>
            <input
              id="submit-dataset-ref"
              type="text"
              className="field-input mono-data"
              placeholder="Optional (e.g. s3://datasets/cifar10 or hf://user/ds)"
              value={datasetReference}
              disabled={isBusy}
              onChange={(e) => setDatasetReference(e.target.value)}
            />
          </div>

          <div className="field-group">
            <label className="field-label" htmlFor="submit-archive-file">
              Archive
            </label>
            <div className="archive-picker-box">
              <input
                id="submit-archive-file"
                type="file"
                accept=".zip,.tar.gz,.tgz,.tar"
                disabled={isBusy}
                className="archive-file-input"
                onChange={(e) => void handleFileChange(e.target.files)}
              />
              {archiveFile ? (
                <div className="archive-picked-meta">
                  <FileArchive
                    size={15}
                    strokeWidth={1.75}
                    aria-hidden="true"
                  />
                  <span className="mono-data">{archiveFile.name}</span>
                  <span className="archive-picked-sub mono-data">
                    {formatBytes(archiveFile.size)}
                    {archiveSha256
                      ? ` · sha256:${truncateSha256(archiveSha256)}`
                      : ' · hashing...'}
                  </span>
                </div>
              ) : (
                <div className="archive-picker-empty">
                  <Upload size={14} strokeWidth={1.75} aria-hidden="true" />
                  <span>Select .zip or .tar.gz</span>
                </div>
              )}
            </div>
          </div>

          {formError ? (
            <div className="form-alert" role="alert">
              <AlertCircle size={15} strokeWidth={1.75} aria-hidden="true" />
              <span>{formError}</span>
            </div>
          ) : null}

          <div className="modal-footer">
            <button
              type="button"
              className="btn-secondary"
              onClick={handleRequestClose}
              disabled={isBusy}
            >
              Cancel
            </button>
            <button
              type="submit"
              className="btn-primary modal-submit-btn"
              disabled={
                isBusy ||
                !hasValidTarget ||
                !archiveFile ||
                !archiveSha256
              }
            >
              {isBusy ? (
                <>
                  <Loader2 size={14} className="spin" aria-hidden="true" />
                  <span>{STAGE_LABEL[stage]}</span>
                </>
              ) : (
                <>
                  <Upload size={14} strokeWidth={2} aria-hidden="true" />
                  <span>Submit &amp; Upload</span>
                </>
              )}
            </button>
          </div>
        </form>
      </section>
    </div>
  );
}
