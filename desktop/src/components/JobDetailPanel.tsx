import { useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  ArrowDown,
  Check,
  Download,
  FileCode2,
  FileText,
  Loader2,
  Package,
  Square,
  TerminalSquare,
  X,
} from 'lucide-react';
import { ApiError, api, isTerminalJobStatus } from '../services/api';
import type {
  DdpBackend,
  JobApproval,
  JobArchivePreview,
  JobArtifact,
  JobDetail,
  JobEvent,
  JobStreamConnectionState,
} from '../types/aether';
import {
  JOB_STATUS_META,
  formatBytes,
  formatSeconds,
  isPendingJobStatus,
  truncateSha256,
} from '../utils/format';
import { trackCardSpotlight } from '../utils/spotlight';
import { CopyIdControl } from './CopyIdControl';
import { JobCodePreviewPanel } from './JobCodePreviewPanel';

interface JobDetailPanelProps {
  currentUserId: string;
  job: JobDetail | null;
  events: JobEvent[];
  streamState: JobStreamConnectionState;
  isLoading: boolean;
  actionBusy: boolean;
  actionError: string | null;
  onApprove: (jobId: string, approvalId?: string) => void;
  onReject: (jobId: string, approvalId?: string) => void;
  onStop: (jobId: string) => void;
  onDownloadArtifact: (artifact: JobArtifact, signal?: AbortSignal) => Promise<void>;
  loadPreview?: (jobId: string, signal?: AbortSignal) => Promise<JobArchivePreview>;
}

const STREAM_BADGE: Record<
  JobStreamConnectionState,
  { label: string; tone: 'is-indigo' | 'is-amber' | 'is-neutral' }
> = {
  connected: { label: 'LIVE WS', tone: 'is-indigo' },
  reconnecting: { label: 'CONNECTING', tone: 'is-amber' },
  stale: { label: 'Stream Stale · Reconnecting', tone: 'is-amber' },
  closed: { label: 'SYNCED', tone: 'is-neutral' },
};

const STOPPABLE_STATUSES = new Set([
  'pending',
  'pending_approval',
  'approved',
  'running',
]);

const DDP_BACKEND_LABEL: Record<DdpBackend, string> = {
  auto: 'Auto',
  nccl: 'NCCL',
  gloo: 'Gloo',
};

function sanitizeLogFilename(jobName: string, jobId: string): string {
  const slug = jobName
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 48) || 'job';
  return `${slug}-${jobId.slice(0, 8)}-logs.txt`;
}

export function formatJobLogsExport(job: JobDetail, events: JobEvent[]): string {
  const headerLines = [
    `Aether Training Log Export`,
    `Job: ${job.job_name} (${job.job_id})`,
    `Status: ${job.status}`,
    `Mode: ${job.training_mode}${job.training_mode === 'distributed' ? ` (world_size=${job.world_size}, backend=${job.ddp_backend})` : ''}`,
    `Entry File: ${job.entry_file}`,
    `Sender: ${job.sender_name} (${job.sender_aether_id})`,
    `Target: ${job.training_mode === 'distributed' ? `${job.world_size} workers` : `${job.target_worker_name ?? 'worker'} (${job.target_gpu_name ?? 'GPU'})`}`,
    `Exported At: ${new Date().toISOString()}`,
    `Events: ${events.length}`,
    '------------------------------------------------------------------------',
  ];

  const ordered = [...events].sort((a, b) => a.seq - b.seq);
  const bodyLines = ordered.map((ev) => {
    const rankTag =
      ev.worker_rank !== null && ev.worker_rank !== undefined
        ? `[R${ev.worker_rank}]`
        : '[SYS]';
    const tag = getEventTag(ev.event_type).label;
    return `${ev.created_at} ${rankTag} [${tag}] ${ev.message}`;
  });

  return [...headerLines, ...bodyLines].join('\n') + '\n';
}

function triggerTextDownload(filename: string, content: string): void {
  const blob = new Blob([content], { type: 'text/plain;charset=utf-8' });
  const objectUrl = URL.createObjectURL(blob);
  try {
    const anchor = document.createElement('a');
    anchor.href = objectUrl;
    anchor.download = filename;
    anchor.style.display = 'none';
    document.body.appendChild(anchor);
    anchor.click();
    document.body.removeChild(anchor);
  } finally {
    window.setTimeout(() => URL.revokeObjectURL(objectUrl), 60_000);
  }
}

function formatEventTime(iso: string): string {
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return '--:--:--';
  return parsed.toLocaleTimeString('en-US', {
    hour12: false,
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  });
}

const EVENT_TAG_LABELS: Record<string, string> = {
  log: 'OUT',
  job_created: 'CREATED',
  upload_verified: 'VERIFIED',
  peer_approved: 'PEER_OK',
  job_approved: 'APPROVED',
  job_rejected: 'REJECTED',
  job_claimed: 'CLAIMED',
  job_running: 'RUNNING',
  rank_completed: 'RANK_OK',
  job_completed: 'DONE',
  job_failed: 'FAILED',
  preflight_failed: 'PREFLIGHT',
  download_failed: 'DL_FAIL',
  upload_failed: 'UL_FAIL',
  runner_error: 'ERR',
  stop_requested: 'STOP_REQ',
  kill_switch_stopped: 'KILLSW',
  job_stopped: 'STOPPED',
  job_timed_out: 'TIMEOUT',
};

function getEventTag(eventType: string): {
  label: string;
  tone: 'is-log' | 'is-lifecycle' | 'is-warn' | 'is-error';
} {
  const label =
    EVENT_TAG_LABELS[eventType] ??
    eventType.toUpperCase().slice(0, 9);
  if (eventType === 'log') {
    return { label, tone: 'is-log' };
  }
  if (
    eventType === 'preflight_failed' ||
    eventType === 'download_failed' ||
    eventType === 'upload_failed' ||
    eventType === 'runner_error' ||
    eventType === 'job_failed' ||
    eventType === 'job_rejected'
  ) {
    return { label, tone: 'is-error' };
  }
  if (
    eventType === 'stop_requested' ||
    eventType === 'kill_switch_stopped' ||
    eventType === 'job_stopped' ||
    eventType === 'job_timed_out'
  ) {
    return { label, tone: 'is-warn' };
  }
  return { label, tone: 'is-lifecycle' };
}

function getRankStatusMeta(
  workerStatus: string,
  approval?: JobApproval,
): {
  label: string;
  tone: 'is-sage' | 'is-indigo' | 'is-amber' | 'is-crimson' | 'is-neutral';
} {
  if (workerStatus === 'pending' && approval?.decision === 'approved') {
    return { label: 'Approved', tone: 'is-sage' };
  }
  switch (workerStatus) {
    case 'running':
      return { label: 'Running', tone: 'is-indigo' };
    case 'assigned':
      return { label: 'Assigned', tone: 'is-sage' };
    case 'completed':
      return { label: 'Completed', tone: 'is-sage' };
    case 'failed':
      return { label: 'Failed', tone: 'is-crimson' };
    case 'rejected':
      return { label: 'Rejected', tone: 'is-crimson' };
    case 'stopped':
      return { label: 'Stopped', tone: 'is-amber' };
    case 'cancelling':
      return { label: 'Stopping', tone: 'is-amber' };
    default:
      return { label: 'Pending', tone: 'is-amber' };
  }
}

export function JobDetailPanel({
  currentUserId,
  job,
  events,
  streamState,
  isLoading,
  actionBusy,
  actionError,
  onApprove,
  onReject,
  onStop,
  onDownloadArtifact,
  loadPreview,
}: JobDetailPanelProps) {
  const consoleRef = useRef<HTMLDivElement | null>(null);
  const downloadAbortRef = useRef<AbortController | null>(null);
  const isDownloadingRef = useRef(false);
  const [autoScroll, setAutoScroll] = useState(true);
  const [downloadingId, setDownloadingId] = useState<string | null>(null);
  const [downloadError, setDownloadError] = useState<string | null>(null);
  const [selectedRank, setSelectedRank] = useState<number | null>(null);
  const [streamHasDropped, setStreamHasDropped] = useState(false);

  const isTerminal = job ? isTerminalJobStatus(job.status) : true;
  const hasInputArtifact = Boolean(
    job &&
      (job.upload_verified ||
        job.artifacts.some((item) => item.artifact_type === 'input_archive')),
  );
  const isAwaitingCallerApproval = Boolean(
    job &&
      isPendingJobStatus(job.status) &&
      ((job.approvals ?? []).some(
        (a) => a.approver_user_id === currentUserId && a.decision === 'pending',
      ) ||
        (job.approver_user_id === currentUserId &&
          job.approval?.decision === 'pending')),
  );

  const [previewOpen, setPreviewOpen] = useState(
    () => isAwaitingCallerApproval && hasInputArtifact,
  );
  const [preview, setPreview] = useState<JobArchivePreview | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [selectedPreviewPath, setSelectedPreviewPath] = useState<string | null>(null);
  const [previewReloadSeq, setPreviewReloadSeq] = useState(0);

  useEffect(() => {
    setAutoScroll(true);
    setDownloadError(null);
    setSelectedRank(null);
    setStreamHasDropped(false);
    setPreview(null);
    setPreviewError(null);
    setSelectedPreviewPath(null);
    setPreviewLoading(false);
    setPreviewOpen(isAwaitingCallerApproval && hasInputArtifact);
    return () => {
      downloadAbortRef.current?.abort();
      downloadAbortRef.current = null;
      isDownloadingRef.current = false;
    };
  }, [job?.job_id]);

  useEffect(() => {
    if (isAwaitingCallerApproval && hasInputArtifact) {
      setPreviewOpen(true);
    }
  }, [isAwaitingCallerApproval, hasInputArtifact]);

  useEffect(() => {
    if (!job || !previewOpen) {
      return;
    }
    const targetJobId = job.job_id;
    const controller = new AbortController();
    const fetcher = loadPreview ?? api.getJobPreview;
    setPreviewLoading(true);
    setPreviewError(null);

    fetcher(targetJobId, controller.signal)
      .then((data) => {
        if (controller.signal.aborted) return;
        setPreview(data);
        setSelectedPreviewPath((prev) => {
          if (prev && data.files.some((item) => item.path === prev)) {
            return prev;
          }
          return data.files[0]?.path ?? null;
        });
      })
      .catch((error) => {
        if (controller.signal.aborted) return;
        if (error instanceof DOMException && error.name === 'AbortError') return;
        if (error instanceof ApiError && error.code === 'INPUT_ARCHIVE_NOT_READY') {
          setPreviewError('Archive is not uploaded yet or was cleaned up.');
          return;
        }
        setPreviewError(
          error instanceof Error ? error.message : 'Unable to load code preview.',
        );
      })
      .finally(() => {
        if (!controller.signal.aborted) {
          setPreviewLoading(false);
        }
      });

    return () => {
      controller.abort();
    };
  }, [job?.job_id, previewOpen, previewReloadSeq, loadPreview]);

  useEffect(() => {
    if (isTerminal || streamState === 'connected' || streamState === 'closed') {
      setStreamHasDropped(false);
    } else if (streamState === 'stale') {
      setStreamHasDropped(true);
    }
  }, [streamState, isTerminal]);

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

  const visibleEvents = useMemo(() => {
    if (!isDistributed || selectedRank === null) {
      return events;
    }
    return events.filter((ev) => ev.worker_rank === selectedRank);
  }, [events, isDistributed, selectedRank]);

  useEffect(() => {
    const el = consoleRef.current;
    if (!el || !autoScroll) return;
    el.scrollTop = el.scrollHeight;
  }, [visibleEvents, autoScroll]);

  function handleConsoleScroll() {
    const el = consoleRef.current;
    if (!el) return;
    const distanceFromBottom =
      el.scrollHeight - el.scrollTop - el.clientHeight;
    setAutoScroll(distanceFromBottom <= 28);
  }

  function jumpToLatest() {
    const el = consoleRef.current;
    setAutoScroll(true);
    if (el) {
      el.scrollTop = el.scrollHeight;
    }
  }

  async function handleDownload(artifact: JobArtifact) {
    if (!artifact.download_url || isDownloadingRef.current) return;
    isDownloadingRef.current = true;
    const controller = new AbortController();
    downloadAbortRef.current = controller;
    setDownloadError(null);
    setDownloadingId(artifact.artifact_id);
    try {
      await onDownloadArtifact(artifact, controller.signal);
    } catch (error) {
      if (error instanceof DOMException && error.name === 'AbortError') {
        return;
      }
      if (!controller.signal.aborted) {
        setDownloadError(
          error instanceof Error
            ? error.message
            : 'Unable to download artifact right now.',
        );
      }
    } finally {
      if (downloadAbortRef.current === controller) {
        downloadAbortRef.current = null;
      }
      isDownloadingRef.current = false;
      if (!controller.signal.aborted) {
        setDownloadingId(null);
      }
    }
  }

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
  const isStaleStream =
    !isTerminal &&
    (streamState === 'stale' ||
      (streamHasDropped && streamState === 'reconnecting'));
  const streamMeta = isStaleStream
    ? STREAM_BADGE.stale
    : STREAM_BADGE[streamState];

  const myPendingApprovals = (job.approvals ?? []).filter(
    (a) => a.approver_user_id === currentUserId && a.decision === 'pending',
  );
  const myPendingFallback =
    myPendingApprovals.length === 0 &&
    job.approver_user_id === currentUserId &&
    job.approval?.decision === 'pending'
      ? job.approval
      : null;
  const scopedApprovalId =
    myPendingApprovals.length === 1
      ? myPendingApprovals[0].approval_id
      : myPendingFallback?.approval_id;
  const canRespond =
    isPendingJobStatus(job.status) &&
    (myPendingApprovals.length > 0 || myPendingFallback !== null);
  const canStop = STOPPABLE_STATUSES.has(job.status);

  const datasetReference =
    typeof job.configuration?.dataset_reference === 'string'
      ? job.configuration.dataset_reference.trim()
      : '';

  const approvalByWorkerId = new Map<string, JobApproval>();
  for (const appr of job.approvals ?? []) {
    approvalByWorkerId.set(appr.worker_id, appr);
  }

  const preflightFailures = events.filter(
    (ev) => ev.event_type === 'preflight_failed',
  );
  const outputArtifacts = job.artifacts.filter(
    (a) => a.artifact_type !== 'input_archive',
  );
  const inputArtifact = job.artifacts.find(
    (a) => a.artifact_type === 'input_archive',
  );

  const showFailureBanner =
    job.cuda_oom_detected ||
    preflightFailures.length > 0 ||
    (job.status === 'failed' && Boolean(job.error_message));

  const timings = job.phase_timings;
  const phaseEntries = [
    { key: 'download', val: timings?.t_download ?? 0, tone: 'is-download' },
    { key: 'setup', val: timings?.t_setup ?? 0, tone: 'is-setup' },
    { key: 'train', val: timings?.t_train ?? 0, tone: 'is-train' },
    { key: 'upload', val: timings?.t_upload ?? 0, tone: 'is-upload' },
  ];
  const totalPhaseSeconds = phaseEntries.reduce(
    (sum, item) => sum + Math.max(0, item.val),
    0,
  );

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
            <span className={`status-badge ${statusBadge.tone}`}>
              {statusBadge.label}
            </span>
            {isDistributed ? (
              <span className="status-badge is-indigo mono-data">
                DDP · World Size {job.world_size} · {ddpBackendLabel}
              </span>
            ) : null}
          </div>
          <p className="job-detail-meta mono-data">
            {job.sender_name} ({job.sender_aether_id}) →{' '}
            {isDistributed
              ? `${job.world_size} workers`
              : `${job.target_worker_name ?? 'worker'} · ${job.target_gpu_name ?? 'GPU'}`}{' '}
            · {job.entry_file}
            {isDistributed && job.master_addr && job.master_port
              ? ` · Master ${job.master_addr}:${job.master_port}`
              : ''}
            {datasetReference ? ` · Dataset ${datasetReference}` : ''}
            {inputArtifact ? ` · ${formatBytes(inputArtifact.size_bytes)}` : ''}
          </p>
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
            onClick={() =>
              triggerTextDownload(
                sanitizeLogFilename(job.job_name, job.job_id),
                formatJobLogsExport(job, events),
              )
            }
          >
            <FileText size={13} strokeWidth={1.85} aria-hidden="true" />
            <span>Download Logs (.txt)</span>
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
          preview={preview}
          selectedPath={selectedPreviewPath}
          isLoading={previewLoading}
          error={previewError}
          onSelectPath={setSelectedPreviewPath}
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

      {showFailureBanner ? (
        <div className="job-diagnostic-banner" role="alert">
          <AlertTriangle size={15} strokeWidth={1.75} aria-hidden="true" />
          <div className="job-diagnostic-copy">
            <strong>
              {job.cuda_oom_detected
                ? 'CUDA Out of Memory on Target GPU'
                : preflightFailures.length > 0
                  ? 'Pre-flight AST Safety Filter Rejected Job'
                  : 'Execution Failed'}
            </strong>
            <span>
              {job.error_message ||
                preflightFailures[0]?.message ||
                'Job exited with an error.'}
            </span>
          </div>
        </div>
      ) : null}

      {isDistributed && sortedWorkers.length > 0 ? (
        <div className="ranks-strip-block" aria-label="Ranks">
          <div className="ranks-strip-header">
            <span className="metric-label">Ranks</span>
            {job.master_addr && job.master_port ? (
              <span className="ranks-rendezvous mono-data">
                {job.master_addr}:{job.master_port}
              </span>
            ) : null}
          </div>
          <div className="ranks-strip">
            {sortedWorkers.map((worker) => {
              const rankStatus = getRankStatusMeta(
                worker.status,
                approvalByWorkerId.get(worker.worker_id),
              );
              const isMaster = worker.worker_rank === 0;
              return (
                <div key={worker.job_worker_id} className="rank-chip-card">
                  <div className="rank-chip-top">
                    <span className="rank-chip-title mono-data">
                      {isMaster ? 'Rank 0 · Master' : `Rank ${worker.worker_rank}`}
                    </span>
                    <span className={`status-badge ${rankStatus.tone}`}>
                      {rankStatus.label}
                    </span>
                  </div>
                  <div className="rank-chip-worker mono-data">
                    {worker.worker_name ?? 'worker'}
                    {worker.owner_name ? ` · ${worker.owner_name}` : ''}
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      ) : null}

      <div className="phase-timings-block" aria-label="Execution phase timings">
        <div
          className={`phase-progress-track${
            totalPhaseSeconds <= 0 ? ' is-idle' : ''
          }`}
          aria-hidden="true"
        >
          {totalPhaseSeconds > 0
            ? phaseEntries.map((phase) =>
                phase.val > 0 ? (
                  <div
                    key={phase.key}
                    className={`phase-progress-segment ${phase.tone}`}
                    style={{
                      flexGrow: Math.max(0.03, phase.val / totalPhaseSeconds),
                    }}
                  />
                ) : null,
              )
            : null}
        </div>

        <div className="phase-timings-strip">
          <div className="timing-cell">
            <span className="timing-label-row">
              <span className="timing-dot is-download" aria-hidden="true" />
              <span className="metric-label">Download</span>
            </span>
            <span className="timing-value mono-data">
              {timings ? formatSeconds(timings.t_download) : '--'}
            </span>
          </div>
          <div className="timing-cell">
            <span className="timing-label-row">
              <span className="timing-dot is-setup" aria-hidden="true" />
              <span className="metric-label">Setup</span>
            </span>
            <span className="timing-value mono-data">
              {timings ? formatSeconds(timings.t_setup) : '--'}
            </span>
          </div>
          <div className="timing-cell">
            <span className="timing-label-row">
              <span className="timing-dot is-train" aria-hidden="true" />
              <span className="metric-label">Train</span>
            </span>
            <span className="timing-value mono-data">
              {timings ? formatSeconds(timings.t_train) : '--'}
            </span>
          </div>
          <div className="timing-cell">
            <span className="timing-label-row">
              <span className="timing-dot is-upload" aria-hidden="true" />
              <span className="metric-label">Upload</span>
            </span>
            <span className="timing-value mono-data">
              {timings ? formatSeconds(timings.t_upload) : '--'}
            </span>
          </div>
        </div>
      </div>

      <div className="job-console-section">
        <div className="job-section-bar">
          <div className="panel-title-group">
            <h3 className="panel-title">Execution Console</h3>
            <span
              className={`status-badge ${streamMeta.tone}`}
              role={isStaleStream ? 'status' : undefined}
            >
              {streamState === 'connected' ? (
                <span className="pulse-dot is-indigo" aria-hidden="true" />
              ) : null}
              <span>{streamMeta.label}</span>
            </span>
          </div>

          <div className="job-console-controls">
            {isDistributed && rankNumbers.length > 0 ? (
              <div
                className="rank-filter-bar"
                role="group"
                aria-label="Filter console logs by rank"
              >
                <button
                  type="button"
                  className={`rank-filter-pill mono-data${
                    selectedRank === null ? ' is-active' : ''
                  }`}
                  aria-pressed={selectedRank === null}
                  onClick={() => setSelectedRank(null)}
                >
                  All
                </button>
                {rankNumbers.map((rank) => (
                  <button
                    key={rank}
                    type="button"
                    className={`rank-filter-pill mono-data${
                      selectedRank === rank ? ' is-active' : ''
                    }`}
                    aria-pressed={selectedRank === rank}
                    onClick={() => setSelectedRank(rank)}
                  >
                    Rank {rank}
                  </button>
                ))}
              </div>
            ) : null}

            {!autoScroll ? (
              <button
                type="button"
                className="btn-ghost-sm"
                onClick={jumpToLatest}
              >
                <ArrowDown size={12} strokeWidth={2} aria-hidden="true" />
                <span>Follow latest</span>
              </button>
            ) : (
              <span className="cell-secondary mono-data">
                {visibleEvents.length} lines
              </span>
            )}
          </div>
        </div>

        <div
          ref={consoleRef}
          className="job-console-well mono-data"
          onScroll={handleConsoleScroll}
          role="log"
          aria-live="polite"
          aria-label="Job execution console output"
        >
          {visibleEvents.length === 0 ? (
            <div className="job-console-empty">
              {selectedRank !== null
                ? `No log events recorded for Rank ${selectedRank} yet.`
                : 'Waiting for worker events and container stdout/stderr...'}
            </div>
          ) : (
            visibleEvents.map((ev) => {
              const tag = getEventTag(ev.event_type);
              const rankLabel =
                ev.worker_rank !== null && ev.worker_rank !== undefined
                  ? `R${ev.worker_rank}`
                  : 'SYS';
              return (
                <div
                  key={`${ev.event_id}-${ev.seq}`}
                  className={`console-line ${tag.tone}${
                    isDistributed ? ' is-distributed' : ''
                  }`}
                >
                  <span className="console-ts">
                    {formatEventTime(ev.created_at)}
                  </span>
                  {isDistributed ? (
                    <span className="console-rank-tag">{rankLabel}</span>
                  ) : null}
                  <span className={`console-tag ${tag.tone}`}>{tag.label}</span>
                  <span className="console-msg">{ev.message}</span>
                </div>
              );
            })
          )}
        </div>
      </div>

      <div className="job-artifacts-section">
        <div className="job-section-bar">
          <div className="panel-title-group">
            <Package size={14} strokeWidth={1.75} aria-hidden="true" />
            <h3 className="panel-title">Output Artifacts</h3>
            <span className="panel-count mono-data">
              {outputArtifacts.length}
            </span>
          </div>
          {downloadError ? (
            <span className="field-error" role="alert">
              {downloadError}
            </span>
          ) : null}
        </div>

        {outputArtifacts.length === 0 ? (
          <p className="job-artifacts-empty">
            {job.status === 'completed'
              ? 'No output files.'
              : 'No artifacts yet.'}
          </p>
        ) : (
          <div className="artifacts-list">
            {outputArtifacts.map((artifact) => {
              const isDownloading = downloadingId === artifact.artifact_id;
              return (
                <div key={artifact.artifact_id} className="artifact-row">
                  <div className="artifact-meta">
                    <span className="cell-primary mono-data">
                      {artifact.artifact_name}
                    </span>
                    <span className="cell-secondary mono-data">
                      {formatBytes(artifact.size_bytes)} · sha256:
                      {truncateSha256(artifact.file_hash)}
                    </span>
                  </div>
                  <div className="artifact-actions">
                    <CopyIdControl
                      value={artifact.file_hash}
                      variant="pill"
                      idleLabel="SHA-256"
                      labelPrefix="Copy SHA-256"
                    />
                    <button
                      type="button"
                      className="btn-secondary job-download-btn"
                      disabled={!artifact.download_url || Boolean(downloadingId)}
                      onClick={() => void handleDownload(artifact)}
                    >
                      {isDownloading ? (
                        <Loader2
                          size={13}
                          className="spin"
                          aria-hidden="true"
                        />
                      ) : (
                        <Download
                          size={13}
                          strokeWidth={1.75}
                          aria-hidden="true"
                        />
                      )}
                      <span>Download</span>
                    </button>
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
