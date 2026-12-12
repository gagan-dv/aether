import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import {
  AlertCircle,
  FileArchive,
  Loader2,
  ServerOff,
  Upload,
  X,
} from 'lucide-react';
import { ApiError, api } from '../services/api';
import type { CreateJobResponse, JobDetail, PeerGpu } from '../types/aether';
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

export function SubmitJobModal({
  isOpen,
  preselectedWorkerId,
  onClose,
  onJobCreated,
  onGoToPeers,
}: SubmitJobModalProps) {
  const [peerGpus, setPeerGpus] = useState<PeerGpu[]>([]);
  const [isLoadingPeers, setIsLoadingPeers] = useState(false);

  const [targetWorkerId, setTargetWorkerId] = useState('');
  const [jobName, setJobName] = useState('');
  const [entryFile, setEntryFile] = useState('train.py');
  const [requirementsFile, setRequirementsFile] = useState('');
  const [minVramMb, setMinVramMb] = useState('512');
  const [timeoutSeconds, setTimeoutSeconds] = useState('300');

  const [archiveFile, setArchiveFile] = useState<File | null>(null);
  const [archiveSha256, setArchiveSha256] = useState<string | null>(null);
  const [stage, setStage] = useState<SubmitStage>('idle');
  const [formError, setFormError] = useState<string | null>(null);

  const isSubmittingRef = useRef(false);
  const draftJobRef = useRef<{ signature: string; created: CreateJobResponse } | null>(null);

  const isBusy = stage !== 'idle';

  const resetModalForm = useCallback(() => {
    setJobName('');
    setEntryFile('train.py');
    setRequirementsFile('');
    setMinVramMb('512');
    setTimeoutSeconds('300');
    setArchiveFile(null);
    setArchiveSha256(null);
    setStage('idle');
    setFormError(null);
    draftJobRef.current = null;
  }, []);

  useEffect(() => {
    if (!isOpen) {
      resetModalForm();
      return;
    }
    let active = true;

    setFormError(null);
    setStage('idle');
    setIsLoadingPeers(true);

    void api
      .getAvailablePeerGpus()
      .then((list) => {
        if (!active) return;
        const available = list.filter((g) => g.availability === 'available');
        setPeerGpus(available);

        if (
          preselectedWorkerId &&
          available.some((g) => g.worker_id === preselectedWorkerId)
        ) {
          setTargetWorkerId(preselectedWorkerId);
        } else if (available.length > 0) {
          setTargetWorkerId((prev) =>
            available.some((g) => g.worker_id === prev)
              ? prev
              : available[0].worker_id,
          );
        } else {
          setTargetWorkerId('');
        }
      })
      .catch((error) => {
        if (!active) return;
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
  }, [isOpen, preselectedWorkerId, resetModalForm]);

  const handleRequestClose = useCallback(() => {
    if (isBusy || isSubmittingRef.current) return;
    resetModalForm();
    onClose();
  }, [isBusy, onClose, resetModalForm]);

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

    if (!targetWorkerId) {
      setFormError('Select an online friend GPU before submitting.');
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
      const draftSignature = `${targetWorkerId}|${cleanName}|${cleanEntry}|${cleanReqs}|${parsedVram}|${parsedTimeout}|${archiveFile.name}|${sha256}|${archiveFile.size}`;

      let created =
        draftJobRef.current?.signature === draftSignature
          ? draftJobRef.current.created
          : null;

      if (!created) {
        setStage('creating');
        created = await api.createJob({
          job_name: cleanName,
          target_worker_id: targetWorkerId,
          entry_file: cleanEntry,
          requirements_file: cleanReqs || null,
          configuration: {
            min_vram_mb: parsedVram,
            timeout_seconds: parsedTimeout,
          },
          archive_filename: archiveFile.name,
          archive_sha256: sha256,
          archive_size_bytes: archiveFile.size,
        });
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

  return (
    <div
      className="modal-backdrop"
      role="presentation"
      onClick={(e) => {
        if (e.target === e.currentTarget) {
          handleRequestClose();
        }
      }}
    >
      <section
        className="modal-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="submit-job-modal-title"
        onMouseMove={trackCardSpotlight}
      >
        <div className="modal-header">
          <div>
            <h2 id="submit-job-modal-title" className="modal-title">
              New Single-GPU Training Job
            </h2>
            <p className="modal-subtitle">
              Upload a project bundle to RustFS and request execution on a
              friend&apos;s shared GPU.
            </p>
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
            <label className="field-label" htmlFor="submit-target-worker">
              Target Peer GPU
            </label>
            {isLoadingPeers ? (
              <div className="skeleton-block" style={{ height: '36px' }} />
            ) : peerGpus.length === 0 ? (
              <div className="modal-empty-peers">
                <div className="modal-empty-peers-text">
                  <ServerOff size={15} strokeWidth={1.75} aria-hidden="true" />
                  <span>
                    No online friend GPUs currently have sharing enabled.
                  </span>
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
                    Open Peers &amp; GPUs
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

          <div className="field-group">
            <label className="field-label" htmlFor="submit-job-name">
              Job Name
            </label>
            <input
              id="submit-job-name"
              type="text"
              className="field-input"
              placeholder="tiny-mlp-ablation-01"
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
                Requirements File (Optional)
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
                Min VRAM (MB)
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
                Timeout (s)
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
            <label className="field-label" htmlFor="submit-archive-file">
              Project Archive (.zip, .tar.gz, .tgz)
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
                  <span>Select a .zip or .tar.gz project bundle</span>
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
                peerGpus.length === 0 ||
                !targetWorkerId ||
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
