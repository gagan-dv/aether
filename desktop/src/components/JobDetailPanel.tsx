import { useEffect, useRef, useState } from 'react';
import {
  AlertTriangle,
  ArrowDown,
  Check,
  Download,
  Loader2,
  Package,
  Square,
  TerminalSquare,
  X,
} from 'lucide-react';
import type {
  JobArtifact,
  JobDetail,
  JobEvent,
  JobStreamConnectionState,
} from '../types/aether';
import {
  JOB_STATUS_META,
  formatBytes,
  formatSeconds,
  truncateSha256,
} from '../utils/format';
import { trackCardSpotlight } from '../utils/spotlight';
import { CopyIdControl } from './CopyIdControl';

interface JobDetailPanelProps {
  currentUserId: string;
  job: JobDetail | null;
  events: JobEvent[];
  streamState: JobStreamConnectionState;
  isLoading: boolean;
  actionBusy: boolean;
  actionError: string | null;
  onApprove: (jobId: string) => void;
  onReject: (jobId: string) => void;
  onStop: (jobId: string) => void;
  onDownloadArtifact: (artifact: JobArtifact, signal?: AbortSignal) => Promise<void>;
}

const STREAM_BADGE: Record<
  JobStreamConnectionState,
  { label: string; tone: 'is-indigo' | 'is-amber' | 'is-neutral' }
> = {
  live: { label: 'LIVE WS', tone: 'is-indigo' },
  connecting: { label: 'CONNECTING', tone: 'is-amber' },
  reconnecting: { label: 'RECONNECTING', tone: 'is-amber' },
  closed: { label: 'SYNCED', tone: 'is-neutral' },
};

const STOPPABLE_STATUSES = new Set(['pending', 'approved', 'running']);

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
  job_approved: 'APPROVED',
  job_rejected: 'REJECTED',
  job_claimed: 'CLAIMED',
  job_running: 'RUNNING',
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
}: JobDetailPanelProps) {
  const consoleRef = useRef<HTMLDivElement | null>(null);
  const downloadAbortRef = useRef<AbortController | null>(null);
  const isDownloadingRef = useRef(false);
  const [autoScroll, setAutoScroll] = useState(true);
  const [downloadingId, setDownloadingId] = useState<string | null>(null);
  const [downloadError, setDownloadError] = useState<string | null>(null);

  useEffect(() => {
    setAutoScroll(true);
    setDownloadError(null);
    return () => {
      downloadAbortRef.current?.abort();
      downloadAbortRef.current = null;
      isDownloadingRef.current = false;
    };
  }, [job?.job_id]);

  useEffect(() => {
    const el = consoleRef.current;
    if (!el || !autoScroll) return;
    el.scrollTop = el.scrollHeight;
  }, [events, autoScroll]);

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
          <p className="empty-title">Select a job to inspect</p>
          <p className="empty-desc">
            Pick a job from the ledger or submit a new training run to stream live
            logs, phase timings, and downloaded checkpoints.
          </p>
        </div>
      </section>
    );
  }

  const statusBadge = JOB_STATUS_META[job.status];
  const streamMeta = STREAM_BADGE[streamState];
  const isIncomingApprover = job.approver_user_id === currentUserId;
  const canRespond = isIncomingApprover && job.status === 'pending';
  const canStop = STOPPABLE_STATUSES.has(job.status);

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
      : job.status === 'pending'
        ? ' is-wash-amber'
        : '';

  return (
    <section
      className={`panel-card bento-card job-detail-card${detailWashClass}`}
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
          </div>
          <p className="job-detail-meta mono-data">
            {job.sender_name} ({job.sender_aether_id}) →{' '}
            {job.target_worker_name ?? 'worker'} ·{' '}
            {job.target_gpu_name ?? 'GPU'} · {job.entry_file}
            {inputArtifact ? ` · ${formatBytes(inputArtifact.size_bytes)}` : ''}
          </p>
        </div>

        <div className="job-detail-actions">
          {canRespond ? (
            <>
              <button
                type="button"
                className="btn-sage-sm"
                disabled={actionBusy}
                onClick={() => onApprove(job.job_id)}
              >
                <Check size={13} strokeWidth={2} aria-hidden="true" />
                <span>Approve</span>
              </button>
              <button
                type="button"
                className="btn-danger-ghost"
                disabled={actionBusy}
                onClick={() => onReject(job.job_id)}
              >
                <X size={13} strokeWidth={2} aria-hidden="true" />
                <span>Reject</span>
              </button>
            </>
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
            <span className={`status-badge ${streamMeta.tone}`}>
              {streamState === 'live' ? (
                <span className="pulse-dot is-indigo" aria-hidden="true" />
              ) : null}
              <span>{streamMeta.label}</span>
            </span>
          </div>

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
              {events.length} lines
            </span>
          )}
        </div>

        <div
          ref={consoleRef}
          className="job-console-well mono-data"
          onScroll={handleConsoleScroll}
          role="log"
          aria-live="polite"
          aria-label="Job execution console output"
        >
          {events.length === 0 ? (
            <div className="job-console-empty">
              Waiting for worker events and container stdout/stderr...
            </div>
          ) : (
            events.map((ev) => {
              const tag = getEventTag(ev.event_type);
              return (
                <div
                  key={`${ev.event_id}-${ev.seq}`}
                  className={`console-line ${tag.tone}`}
                >
                  <span className="console-ts">
                    {formatEventTime(ev.created_at)}
                  </span>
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
              ? 'No output files were written to /workspace/output.'
              : 'Uploaded checkpoints and output files will appear here once training completes.'}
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
