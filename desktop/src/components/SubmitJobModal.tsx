import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from 'react';
import { AlertCircle, FileArchive, Loader2, Upload } from 'lucide-react';
import { getErrorMessage } from '../utils/errors';
import { jobsApi } from '../services/jobsApi';
import { workersApi } from '../services/workersApi';
import type {
  DdpBackend,
  JobDetail,
  LocalGpuTelemetry,
  PeerGpu,
  TrainingMode,
} from '../types/aether';
import { computeBlobSha256, formatBytes, truncateSha256 } from '../utils/format';
import {
  SUBMIT_STAGE_LABEL,
  createJobSubmissionRunner,
  selectAvailablePeerDefaults,
  toggleDdpWorkerSelection,
  validateJobSubmission,
  type SubmitStage,
} from '../workflows/jobSubmission';
import { ModalDialog, type ModalDialogHandle } from './ModalDialog';
import { SubmitTargetSelector } from './SubmitTargetSelector';

interface SubmitJobModalProps {
  isOpen: boolean;
  preselectedWorkerId?: string | null;
  initialPeerGpus?: PeerGpu[];
  localGpu?: LocalGpuTelemetry | null;
  onClose: () => void;
  onJobCreated: (job: JobDetail) => void;
  onGoToPeers?: () => void;
}

export function SubmitJobModal({
  isOpen,
  preselectedWorkerId,
  initialPeerGpus,
  localGpu = null,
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

  const dialogRef = useRef<ModalDialogHandle | null>(null);
  const isSubmittingRef = useRef(false);
  const mountedRef = useRef(true);
  const hashSeqRef = useRef(0);
  const targetWorkerIdRef = useRef(targetWorkerId);
  targetWorkerIdRef.current = targetWorkerId;
  const selectedWorkerIdsRef = useRef(selectedWorkerIds);
  selectedWorkerIdsRef.current = selectedWorkerIds;
  const runner = useMemo(() => createJobSubmissionRunner(jobsApi), []);
  const initialPeerGpusRef = useRef<PeerGpu[] | undefined>(initialPeerGpus);
  initialPeerGpusRef.current = initialPeerGpus;

  const isSubmitBusy = stage !== 'idle';
  const isHashing = stage === 'hashing';

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      hashSeqRef.current += 1;
    };
  }, []);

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
    hashSeqRef.current += 1;
    setPeerGpus([]);
    setTargetWorkerId('');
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
    runner.resetDraft();
  }, [runner]);

  const applyAvailablePeers = useCallback(
    (list: PeerGpu[]) => {
      const next = selectAvailablePeerDefaults(
        list,
        preselectedWorkerId,
        targetWorkerIdRef.current,
        selectedWorkerIdsRef.current,
      );
      setPeerGpus(next.available);
      setTargetWorkerId(next.targetWorkerId);
      setSelectedWorkerIds(next.selectedWorkerIds);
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

    const seededPeers = initialPeerGpusRef.current ?? [];
    const hasAvailableSeededPeers = seededPeers.some(
      (gpu) => gpu.availability === 'available',
    );
    if (hasAvailableSeededPeers) {
      applyAvailablePeers(seededPeers);
      setIsLoadingPeers(false);
    } else {
      setIsLoadingPeers(true);
    }

    void workersApi
      .getAvailablePeerGpus()
      .then((list) => {
        if (!active) return;
        applyAvailablePeers(list);
      })
      .catch((error) => {
        if (!active || hasAvailableSeededPeers) return;
        setFormError(
          getErrorMessage(error, 'Unable to load available friend GPUs.'),
        );
      })
      .finally(() => {
        if (active) setIsLoadingPeers(false);
      });

    return () => {
      active = false;
    };
  }, [isOpen, applyAvailablePeers, resetModalForm]);

  const handleCloseComplete = useCallback(() => {
    resetModalForm();
    onClose();
  }, [onClose, resetModalForm]);

  const handleRequestClose = useCallback(() => {
    if (isSubmitBusy || isSubmittingRef.current) return;
    dialogRef.current?.requestClose();
  }, [isSubmitBusy]);

  function handleToggleDdpWorker(workerId: string) {
    if (isSubmitBusy) return;
    setFormError(null);
    setSelectedWorkerIds((prev) => {
      const { next, error } = toggleDdpWorkerSelection(prev, workerId);
      if (error) setFormError(error);
      return next;
    });
  }

  async function handleFileChange(fileList: FileList | null) {
    const picked = fileList?.[0] ?? null;
    const seq = ++hashSeqRef.current;
    runner.resetDraft();
    setArchiveFile(picked);
    setArchiveSha256(null);
    setFormError(null);
    if (!picked) {
      setStage((prev) => (prev === 'hashing' ? 'idle' : prev));
      return;
    }

    setStage('hashing');
    try {
      const digest = await computeBlobSha256(picked);
      if (mountedRef.current && seq === hashSeqRef.current) {
        setArchiveSha256(digest);
      }
    } catch {
      if (mountedRef.current && seq === hashSeqRef.current) {
        setArchiveSha256(null);
        setFormError('Unable to read and hash the selected archive file.');
      }
    } finally {
      if (mountedRef.current && seq === hashSeqRef.current) {
        setStage((prev) => (prev === 'hashing' ? 'idle' : prev));
      }
    }
  }

  const selfWorker = useMemo<PeerGpu | null>(() => {
    if (!localGpu?.worker_id) return null;
    if (localGpu.worker_status === 'offline' || !localGpu.sharing_enabled) return null;
    return {
      id: `self-${localGpu.worker_id}`,
      worker_id: localGpu.worker_id,
      worker_name: localGpu.worker_name ?? 'This PC',
      owner_name: 'You · Auto-approved',
      owner_aether_id: '',
      gpu_name: localGpu.gpu_name ?? 'GPU',
      free_vram_mb: localGpu.available_vram_mb,
      total_vram_mb: localGpu.total_vram_mb,
      utilization_percent: localGpu.utilization_percent,
      availability: 'available',
      advertised_host: localGpu.advertised_host,
      listen_port: localGpu.listen_port,
      cuda_version: localGpu.cuda_version,
      last_seen: new Date().toISOString(),
    };
  }, [localGpu]);

  const ddpWorkerOptions = useMemo(() => {
    if (!selfWorker) return uniqueWorkerPeers;
    if (uniqueWorkerPeers.some((g) => g.worker_id === selfWorker.worker_id)) {
      return uniqueWorkerPeers;
    }
    return [selfWorker, ...uniqueWorkerPeers];
  }, [selfWorker, uniqueWorkerPeers]);

  // Default-include local self worker as Rank 0 when opening DDP mode (user may opt out anytime).
  useEffect(() => {
    if (!isOpen || trainingMode !== 'distributed' || !selfWorker) return;
    setSelectedWorkerIds((prev) =>
      prev.includes(selfWorker.worker_id) ? prev : [selfWorker.worker_id, ...prev],
    );
  }, [isOpen, trainingMode, selfWorker]);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (isSubmitBusy || isSubmittingRef.current) return;
    setFormError(null);

    if (!archiveSha256) {
      setFormError('Choose an archive and wait for SHA-256 hashing to finish.');
      return;
    }

    const input = {
      trainingMode,
      ddpBackend,
      targetWorkerId,
      selectedWorkerIds,
      jobName,
      entryFile,
      requirementsFile,
      datasetReference,
      minVramMb,
      timeoutSeconds,
      archiveFile,
      archiveSha256,
    };
    const validationError = validateJobSubmission(input);
    if (validationError) {
      setFormError(validationError);
      return;
    }

    isSubmittingRef.current = true;
    try {
      const verifiedJob = await runner.submit(input, {
        onStage: setStage,
        onSha256: setArchiveSha256,
      });
      resetModalForm();
      onJobCreated(verifiedJob);
    } catch (error) {
      setStage('idle');
      setFormError(
        getErrorMessage(
          error,
          'Failed to submit training job. Check connection and retry.',
        ),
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
    <ModalDialog
      isOpen={isOpen}
      title="New Job"
      titleId="submit-job-modal-title"
      closeLabel="Close submit job modal"
      closeDisabled={isSubmitBusy}
      onClose={handleCloseComplete}
      dialogRef={dialogRef}
    >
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
                disabled={isSubmitBusy}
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
                disabled={isSubmitBusy}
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

        <SubmitTargetSelector
          trainingMode={trainingMode}
          ddpBackend={ddpBackend}
          targetWorkerId={targetWorkerId}
          selectedWorkerIds={selectedWorkerIds}
          selfWorkerId={selfWorker?.worker_id ?? null}
          peerGpus={peerGpus}
          uniqueWorkerPeers={ddpWorkerOptions}
          isLoadingPeers={isLoadingPeers}
          isBusy={isSubmitBusy}
          onChangeTargetWorker={setTargetWorkerId}
          onChangeDdpBackend={setDdpBackend}
          onToggleDdpWorker={handleToggleDdpWorker}
          onGoToPeers={onGoToPeers}
          onCloseModal={onClose}
        />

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
            disabled={isSubmitBusy}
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
              disabled={isSubmitBusy}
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
              disabled={isSubmitBusy}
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
              disabled={isSubmitBusy}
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
              disabled={isSubmitBusy}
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
            placeholder="Optional (e.g. hf://user/dataset)"
            value={datasetReference}
            disabled={isSubmitBusy}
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
              disabled={isSubmitBusy}
              className="archive-file-input"
              onChange={(e) => void handleFileChange(e.target.files)}
            />
            {archiveFile ? (
              <div className="archive-picked-meta">
                <FileArchive size={15} strokeWidth={1.75} aria-hidden="true" />
                <span className="mono-data">{archiveFile.name}</span>
                <span className="archive-picked-sub mono-data">
                  {formatBytes(archiveFile.size)}
                  {isHashing
                    ? ' · hashing...'
                    : archiveSha256
                      ? ` · sha256:${truncateSha256(archiveSha256)}`
                      : ''}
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
            disabled={isSubmitBusy}
          >
            Cancel
          </button>
          <button
            type="submit"
            className="btn-primary modal-submit-btn"
            disabled={isSubmitBusy || !hasValidTarget || !archiveFile || !archiveSha256}
          >
            {stage !== 'idle' ? (
              <>
                <Loader2 size={14} className="spin" aria-hidden="true" />
                <span>{SUBMIT_STAGE_LABEL[stage]}</span>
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
    </ModalDialog>
  );
}
