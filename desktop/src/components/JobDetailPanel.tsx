import { useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  Check,
  Copy,
  FileCode2,
  FileText,
  Loader2,
  Square,
  TerminalSquare,
  X,
} from 'lucide-react';
import { isTerminalJobStatus, jobsApi } from '../services/jobsApi';
import type {
  DdpBackend,
  JobApproval,
  JobArchivePreview,
  JobArtifact,
  JobDetail,
  JobEvent,
  JobStreamConnectionState,
  LocalGpuTelemetry,
  PeerGpu,
} from '../types/aether';
import {
  STOPPABLE_JOB_STATUSES,
  getUserPendingApprovals,
  isAwaitingUserApproval,
} from '../utils/domainPolicy';
import {
  JOB_STATUS_META,
  formatBytes,
  formatSeconds,
  isPendingJobStatus,
} from '../utils/format';
import { trackCardSpotlight } from '../utils/spotlight';
import {
  exportJobLogs,
  fetchJobPreview,
  getRankStatusMeta,
  resolveJobDiagnostic,
} from '../workflows/jobPreview';
import { JobArtifactsList } from './JobArtifactsList';
import { JobCodePreviewPanel } from './JobCodePreviewPanel';
import { JobExecutionConsole } from './JobExecutionConsole';
import { JobGpuTelemetryStrip } from './JobGpuTelemetryStrip';

interface JobDetailPanelProps {
  currentUserId: string;
  job: JobDetail | null;
  events: JobEvent[];
  streamState: JobStreamConnectionState;
  isLoading: boolean;
  actionBusy: boolean;
  actionError: string | null;
  localGpu?: LocalGpuTelemetry | null;
  peerGpus?: PeerGpu[];
  onApprove: (jobId: string, approvalId?: string) => void;
  onReject: (jobId: string, approvalId?: string) => void;
  onStop: (jobId: string) => void;
  onDownloadArtifact: (artifact: JobArtifact, signal?: AbortSignal) => Promise<void>;
}

const DDP_BACKEND_LABEL: Record<DdpBackend, string> = {
  auto: 'Auto',
  nccl: 'NCCL',
  gloo: 'Gloo',
};

export function JobDetailPanel({
  currentUserId,
  job,
  events,
  streamState,
  isLoading,
  actionBusy,
  actionError,
  localGpu = null,
  peerGpus = [],
  onApprove,
  onReject,
  onStop,
  onDownloadArtifact,
}: JobDetailPanelProps) {
  const isTerminal = job ? isTerminalJobStatus(job.status) : true;
  const hasUploadedArchive = Boolean(job && job.upload_verified);
  const hasInputArtifact = Boolean(
    job &&
      (job.upload_verified ||
        job.artifacts.some((item) => item.artifact_type === 'input_archive')),
  );
  const isAwaitingCallerApproval = isAwaitingUserApproval(job, currentUserId);

  const [previewOpen, setPreviewOpen] = useState(
    () => isAwaitingCallerApproval && hasUploadedArchive,
  );
  const [preview, setPreview] = useState<JobArchivePreview | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [selectedPreviewPath, setSelectedPreviewPath] = useState<string | null>(null);
  const [previewReloadSeq, setPreviewReloadSeq] = useState(0);
  const [logsCopied, setLogsCopied] = useState(false);
  const fetchedPreviewKeyRef = useRef<string | null>(null);
  const copyTimerRef = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current);
      }
    };
  }, []);

  async function handleCopyLogs() {
    if (!job || events.length === 0) return;
    const text = events
      .map((ev) => {
        const rank =
          ev.worker_rank !== null && ev.worker_rank !== undefined
            ? ` [R${ev.worker_rank}]`
            : '';
        return `${ev.created_at}${rank} ${ev.message}`;
      })
      .join('\n');
    try {
      await navigator.clipboard.writeText(text);
      setLogsCopied(true);
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current);
      }
      copyTimerRef.current = window.setTimeout(() => setLogsCopied(false), 1800);
    } catch {
      // Clipboard unavailable in restricted contexts; ignore silently.
    }
  }

  useEffect(() => {
    fetchedPreviewKeyRef.current = null;
    setPreview(null);
    setPreviewError(null);
    setSelectedPreviewPath(null);
    setPreviewLoading(false);
    setPreviewOpen(isAwaitingCallerApproval && hasUploadedArchive);
  }, [job?.job_id]);

  useEffect(() => {
    if (isAwaitingCallerApproval && hasUploadedArchive) {
      setPreviewOpen(true);
    }
  }, [isAwaitingCallerApproval, hasUploadedArchive]);

  useEffect(() => {
    if (!job || !previewOpen) {
      return;
    }
    const fetchKey = `${job.job_id}:${previewReloadSeq}`;
    if (fetchedPreviewKeyRef.current === fetchKey) {
      return;
    }
    fetchedPreviewKeyRef.current = fetchKey;
    const controller = new AbortController();
    setPreviewLoading(true);
    setPreviewError(null);

    void fetchJobPreview(jobsApi.getJobPreview, job.job_id, controller.signal).then(
      (outcome) => {
        if (outcome.kind === 'aborted') {
          return;
        }
        if (outcome.kind === 'ok') {
          setPreview(outcome.data);
          setSelectedPreviewPath((prev) =>
            prev && outcome.data.files.some((item) => item.path === prev)
              ? prev
              : (outcome.data.files[0]?.path ?? null),
          );
        } else {
          setPreviewError(outcome.message);
        }
        setPreviewLoading(false);
      },
    );

    return () => {
      controller.abort();
      if (fetchedPreviewKeyRef.current === fetchKey) {
        fetchedPreviewKeyRef.current = null;
      }
      setPreviewLoading(false);
    };
  }, [job?.job_id, previewOpen, previewReloadSeq]);

  const isDistributed = job?.training_mode === 'distributed';

  const sortedWorkers = useMemo(() => {
    if (!job?.workers) return [];
    return [...job.workers].sort((a, b) => a.worker_rank - b.worker_rank);
  }, [job?.workers]);

  const rankNumbers = useMemo(() => {
    if (!isDistributed || !job) return [];
    if (sortedWorkers.length > 0) {
      return sortedWorkers.map((w) => w.worker_rank);
    }
    return Array.from({ length: Math.max(1, job.world_size) }, (_, i) => i);
  }, [isDistributed, job, sortedWorkers]);

  if (isLoading && !job) {
    return (
      <section
        className="panel-card bento-card job-detail-card"
        onMouseMove={trackCardSpotlight}
        aria-busy="true"
      >
        <div
          className="skeleton-block"
          style={{ height: '56px', marginBottom: '14px' }}
        />
        <div
          className="skeleton-block"
          style={{ height: '64px', marginBottom: '14px' }}
        />
        <div className="skeleton-block" style={{ flex: 1, minHeight: '260px' }} />
      </section>
    );
  }

  if (!job) {
    return (
      <section
        className="panel-card bento-card job-detail-card"
        onMouseMove={trackCardSpotlight}
      >
        <div className="empty-state">
          <div className="empty-icon-frame">
            <TerminalSquare size={17} strokeWidth={1.75} aria-hidden="true" />
          </div>
          <p className="empty-title">Select a job</p>
        </div>
      </section>
    );
  }

  const statusBadge = JOB_STATUS_META[job.status];
  const { list: myPendingApprovals, fallback: myPendingFallback } =
    getUserPendingApprovals(job, currentUserId);
  const scopedApprovalId =
    myPendingApprovals.length === 1
      ? myPendingApprovals[0].approval_id
      : myPendingFallback?.approval_id;
  const canRespond =
    myPendingApprovals.length > 0 || myPendingFallback !== null;
  const canStop = STOPPABLE_JOB_STATUSES.has(job.status) && !canRespond;

  const datasetReference =
    typeof job.configuration?.dataset_reference === 'string'
      ? job.configuration.dataset_reference.trim()
      : '';

  const approvalByWorkerId = new Map<string, JobApproval>();
  for (const appr of job.approvals ?? []) {
    approvalByWorkerId.set(appr.worker_id, appr);
  }

  const outputArtifacts = job.artifacts.filter(
    (a) => a.artifact_type !== 'input_archive',
  );
  const inputArtifact = job.artifacts.find(
    (a) => a.artifact_type === 'input_archive',
  );
  const diagnostic = resolveJobDiagnostic(job, events);

  const timings = job.phase_timings;
  const detailWashClass =
    job.status === 'running'
      ? ' is-wash-indigo'
      : isPendingJobStatus(job.status)
        ? ' is-wash-amber'
        : '';

  const ddpBackendLabel = DDP_BACKEND_LABEL[job.ddp_backend] ?? 'Auto';

  return (
    <section
      className={`panel-card bento-card job-detail-card${detailWashClass}${
        isDistributed && sortedWorkers.length > 0 ? ' has-ranks' : ''
      }`}
      onMouseMove={trackCardSpotlight}
      aria-label={`Job details for ${job.job_name}`}
    >
      <div className="job-detail-header">
        <div className="job-detail-identity">
          <div className="job-detail-title-row">
            <h2 className="job-detail-title">{job.job_name}</h2>
          </div>
          <div className="job-detail-meta-bar mono-data">
            <span className={`status-badge ${statusBadge.tone}`}>
              {statusBadge.label}
            </span>
            <span className="status-badge is-indigo mono-data">
              {isDistributed
                ? `DDP · World Size ${job.world_size} · ${ddpBackendLabel}`
                : 'Single GPU'}
            </span>
            {isDistributed && job.master_addr && job.master_port ? (
              <span className="job-master-inline">
                Master {job.master_addr}:{job.master_port}
              </span>
            ) : null}
            <span className="job-detail-meta-text">
              {job.sender_name} →{' '}
              {isDistributed
                ? `${job.world_size} workers`
                : `${job.target_worker_name ?? 'worker'} · ${job.target_gpu_name ?? 'GPU'}`}{' '}
              · {job.entry_file}
              {datasetReference ? ` · Dataset ${datasetReference}` : ''}
              {inputArtifact ? ` · ${formatBytes(inputArtifact.size_bytes)}` : ''}
            </span>
          </div>
        </div>

        <div className="job-detail-actions">
          <button
            type="button"
            className="btn-secondary job-export-logs-btn"
            disabled={events.length === 0}
            title={
              events.length === 0
                ? 'No events recorded yet'
                : 'Export full timestamped event and rank log stream'
            }
            onClick={() => exportJobLogs(job, events)}
          >
            <FileText size={13} strokeWidth={1.85} aria-hidden="true" />
            <span>Download Logs (.txt)</span>
          </button>

          <button
            type="button"
            className="btn-secondary job-copy-logs-btn"
            disabled={events.length === 0}
            title={events.length === 0 ? 'No logs to copy yet' : 'Copy console logs'}
            onClick={() => void handleCopyLogs()}
          >
            {logsCopied ? (
              <Check size={13} strokeWidth={2} aria-hidden="true" />
            ) : (
              <Copy size={13} strokeWidth={1.85} aria-hidden="true" />
            )}
            <span>{logsCopied ? 'Copied' : 'Copy Logs'}</span>
          </button>

          {hasInputArtifact ? (
            <button
              type="button"
              className="btn-secondary job-inspect-btn"
              aria-expanded={previewOpen}
              onClick={() => setPreviewOpen((prev) => !prev)}
            >
              <FileCode2 size={13} strokeWidth={1.85} aria-hidden="true" />
              <span>{previewOpen ? 'Hide Code' : 'Inspect Code'}</span>
            </button>
          ) : null}

          {canStop ? (
            <button
              type="button"
              className="btn-danger-solid job-stop-btn"
              disabled={actionBusy}
              onClick={() => onStop(job.job_id)}
            >
              {actionBusy ? (
                <Loader2 size={13} className="spin" aria-hidden="true" />
              ) : (
                <Square size={12} strokeWidth={2.2} aria-hidden="true" />
              )}
              <span>Stop Job</span>
            </button>
          ) : null}
        </div>
      </div>

      {previewOpen ? (
        <JobCodePreviewPanel
          jobName={job.job_name}
          jobStatus={job.status}
          preview={preview}
          selectedPath={selectedPreviewPath}
          isLoading={previewLoading}
          error={previewError}
          onSelectPath={setSelectedPreviewPath}
          onClose={() => setPreviewOpen(false)}
          onRetry={() => setPreviewReloadSeq((seq) => seq + 1)}
        />
      ) : null}

      {canRespond ? (
        <div
          className={`pre-approval-decision-bar${
            preview && preview.safety_warnings.length > 0 ? ' has-warnings' : ''
          }`}
        >
          <span className="pre-approval-decision-copy">
            {preview && preview.safety_warnings.length > 0
              ? 'Static AST safety warnings flagged — review source above before approving.'
              : hasInputArtifact
                ? 'Inspect uploaded source before authorizing GPU execution.'
                : 'Archive upload not verified yet.'}
          </span>
          <div className="pre-approval-decision-actions">
            <button
              type="button"
              className="btn-sage-sm"
              disabled={actionBusy}
              onClick={() => onApprove(job.job_id, scopedApprovalId)}
            >
              <Check size={13} strokeWidth={2} aria-hidden="true" />
              <span>Approve</span>
            </button>
            <button
              type="button"
              className="btn-danger-ghost"
              disabled={actionBusy}
              onClick={() => onReject(job.job_id, scopedApprovalId)}
            >
              <X size={13} strokeWidth={2} aria-hidden="true" />
              <span>Reject</span>
            </button>
          </div>
        </div>
      ) : null}

      {actionError ? (
        <div className="form-alert" role="alert">
          <AlertTriangle size={15} strokeWidth={1.75} aria-hidden="true" />
          <span>{actionError}</span>
        </div>
      ) : null}

      {diagnostic ? (
        <div className="job-diagnostic-banner" role="alert">
          <AlertTriangle size={15} strokeWidth={1.75} aria-hidden="true" />
          <div className="job-diagnostic-copy">
            <strong>{diagnostic.title}</strong>
            <span>{diagnostic.message}</span>
          </div>
        </div>
      ) : null}

      <JobGpuTelemetryStrip
        job={job}
        localGpu={localGpu}
        peerGpus={peerGpus}
      />

      <div className="ranks-timing-compact-strip" aria-label="Execution phase timings">
        <div className="ranks-compact-left">
          {isDistributed && sortedWorkers.length > 0 ? (
            sortedWorkers.map((worker) => {
              const rankStatus = getRankStatusMeta(
                worker.status,
                approvalByWorkerId.get(worker.worker_id),
              );
              return (
                <div
                  key={worker.job_worker_id}
                  className="rank-compact-pill mono-data"
                  title={`${worker.worker_name ?? 'worker'}${worker.owner_name ? ` · ${worker.owner_name}` : ''}`}
                >
                  <span className="rank-compact-label">R{worker.worker_rank}</span>
                  <span className="rank-compact-name">
                    {worker.owner_name ?? worker.worker_name ?? 'worker'}
                  </span>
                  <span className={`status-badge ${rankStatus.tone}`}>
                    {rankStatus.label}
                  </span>
                </div>
              );
            })
          ) : (
            <span className="rank-compact-single mono-data">
              {job.target_worker_name ?? 'worker'}
            </span>
          )}
        </div>

        <div className="timings-compact-right mono-data">
          <span className="timing-inline-chip">
            <span className="timing-dot is-download" aria-hidden="true" />
            <span>dl: {timings ? formatSeconds(timings.t_download) : '--'}</span>
          </span>
          <span className="timing-inline-chip">
            <span className="timing-dot is-setup" aria-hidden="true" />
            <span>setup: {timings ? formatSeconds(timings.t_setup) : '--'}</span>
          </span>
          <span className="timing-inline-chip">
            <span className="timing-dot is-train" aria-hidden="true" />
            <span>train: {timings ? formatSeconds(timings.t_train) : '--'}</span>
          </span>
          <span className="timing-inline-chip">
            <span className="timing-dot is-upload" aria-hidden="true" />
            <span>up: {timings ? formatSeconds(timings.t_upload) : '--'}</span>
          </span>
        </div>
      </div>

      <JobExecutionConsole
        jobId={job.job_id}
        isDistributed={isDistributed}
        isTerminal={isTerminal}
        rankNumbers={rankNumbers}
        events={events}
        streamState={streamState}
      />

      <JobArtifactsList
        resetKey={job.job_id}
        jobStatus={job.status}
        artifacts={outputArtifacts}
        artifactsExpired={Boolean(job.runtime_metadata?.artifacts_expired_at)}
        onDownloadArtifact={onDownloadArtifact}
      />
    </section>
  );
}
