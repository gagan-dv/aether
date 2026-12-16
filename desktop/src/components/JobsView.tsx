import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertCircle,
  Check,
  Plus,
  RefreshCw,
  ShieldCheck,
  TerminalSquare,
  X,
} from 'lucide-react';
import {
  ApiError,
  api,
  countPendingApprovals,
  isTerminalJobStatus,
  mergeJobsUnique,
} from '../services/api';
import type {
  JobArtifact,
  JobDetail,
  JobEvent,
  JobsListSnapshot,
  JobStreamConnectionState,
  JobSummary,
  User,
} from '../types/aether';
import { JOB_STATUS_META, formatRelativeTime, isPendingJobStatus } from '../utils/format';
import { trackCardSpotlight } from '../utils/spotlight';
import { JobDetailPanel } from './JobDetailPanel';
import { SubmitJobModal } from './SubmitJobModal';

interface JobsViewProps {
  user: User;
  requestedJobId: string | null;
  preselectedWorkerId: string | null;
  openSubmitOnMount: boolean;
  onConsumeIntent: () => void;
  onPendingApprovalCountChange: (count: number) => void;
  onNavigateToPeers: () => void;
}

type JobFilterTab = 'all' | 'sent' | 'received';

const JOBS_POLL_MS = 5000;
const STREAM_REFRESH_DEBOUNCE_MS = 150;

export const JOB_LIFECYCLE_EVENT_TYPES: ReadonlySet<string> = new Set([
  'job_created',
  'upload_verified',
  'upload_abandoned',
  'peer_approved',
  'approval_expired',
  'job_approved',
  'job_rejected',
  'job_claimed',
  'stop_requested',
  'kill_switch_stopped',
  'worker_lost',
  'rank_completed',
  'job_completed',
  'job_failed',
  'job_stopped',
]);

function appendOrMergeEvents(prev: JobEvent[], incoming: JobEvent[]): JobEvent[] {
  if (incoming.length === 0) return prev;
  if (
    prev.length > 0 &&
    incoming.length === 1 &&
    incoming[0].seq > prev[prev.length - 1].seq
  ) {
    return [...prev, incoming[0]];
  }
  const bySeq = new Map<number, JobEvent>();
  for (const item of prev) bySeq.set(item.seq, item);
  for (const item of incoming) bySeq.set(item.seq, item);
  return Array.from(bySeq.values()).sort((a, b) => a.seq - b.seq);
}

export function JobsView({
  user,
  requestedJobId,
  preselectedWorkerId,
  openSubmitOnMount,
  onConsumeIntent,
  onPendingApprovalCountChange,
  onNavigateToPeers,
}: JobsViewProps) {
  const [snapshot, setSnapshot] = useState<JobsListSnapshot | null>(null);
  const [isLoadingList, setIsLoadingList] = useState(true);
  const [listError, setListError] = useState<string | null>(null);

  const [filterTab, setFilterTab] = useState<JobFilterTab>('all');
  const [selectedJobId, setSelectedJobId] = useState<string | null>(
    requestedJobId,
  );
  const [jobDetail, setJobDetail] = useState<JobDetail | null>(null);
  const [isLoadingDetail, setIsLoadingDetail] = useState(false);

  const [events, setEvents] = useState<JobEvent[]>([]);
  const [streamState, setStreamState] =
    useState<JobStreamConnectionState>('closed');

  const [busyJobIds, setBusyJobIds] = useState<Record<string, boolean>>({});
  const [actionError, setActionError] = useState<string | null>(null);

  const [isSubmitModalOpen, setIsSubmitModalOpen] = useState(
    openSubmitOnMount || Boolean(preselectedWorkerId),
  );
  const [modalWorkerId, setModalWorkerId] = useState<string | null>(
    preselectedWorkerId,
  );

  const selectedJobIdRef = useRef<string | null>(selectedJobId);
  selectedJobIdRef.current = selectedJobId;
  const mountedRef = useRef(true);
  const listEpochRef = useRef(0);
  const detailEpochRef = useRef(0);
  const busyJobIdsRef = useRef<Set<string>>(new Set());
  const onPendingCountRef = useRef(onPendingApprovalCountChange);
  onPendingCountRef.current = onPendingApprovalCountChange;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (requestedJobId) {
      setSelectedJobId(requestedJobId);
    }
    if (openSubmitOnMount || preselectedWorkerId) {
      setModalWorkerId(preselectedWorkerId);
      setIsSubmitModalOpen(true);
    }
    if (requestedJobId || openSubmitOnMount || preselectedWorkerId) {
      onConsumeIntent();
    }
  }, [
    requestedJobId,
    preselectedWorkerId,
    openSubmitOnMount,
    onConsumeIntent,
  ]);

  const refreshJobsList = useCallback(async (initial = false) => {
    const epoch = ++listEpochRef.current;
    try {
      const data = await api.listJobs();
      if (!mountedRef.current || epoch !== listEpochRef.current) return;
      setSnapshot(data);
      setListError(null);
      onPendingCountRef.current(countPendingApprovals(data));

      setSelectedJobId((prev) => {
        const merged = mergeJobsUnique(data);
        const allIds = new Set(merged.map((j) => j.job_id));
        if (prev && allIds.has(prev)) {
          return prev;
        }
        const firstPending = data.received_jobs.find(
          (j) => isPendingJobStatus(j.status) && j.approval_decision === 'pending',
        );
        if (firstPending) return firstPending.job_id;
        return merged[0]?.job_id ?? null;
      });
    } catch (error) {
      if (!mountedRef.current || epoch !== listEpochRef.current) return;
      setListError(
        error instanceof ApiError
          ? error.message
          : 'Unable to load training jobs right now.',
      );
    } finally {
      if (mountedRef.current && initial) {
        setIsLoadingList(false);
      }
    }
  }, []);

  useEffect(() => {
    void refreshJobsList(true);
    const intervalId = window.setInterval(() => {
      void refreshJobsList(false);
    }, JOBS_POLL_MS);
    return () => window.clearInterval(intervalId);
  }, [refreshJobsList]);

  const refreshDetail = useCallback(async (jobId: string, expectedEpoch?: number) => {
    try {
      const detail = await api.getJob(jobId);
      if (
        !mountedRef.current ||
        selectedJobIdRef.current !== jobId ||
        (expectedEpoch !== undefined && expectedEpoch !== detailEpochRef.current)
      ) {
        return;
      }
      setJobDetail(detail);
      setActionError(null);
    } catch {
      // Preserve last loaded detail cleanly if transient network error occurs.
    }
  }, []);

  useEffect(() => {
    const epoch = ++detailEpochRef.current;
    if (!selectedJobId) {
      setJobDetail(null);
      setEvents([]);
      setStreamState('closed');
      setActionError(null);
      setIsLoadingDetail(false);
      return;
    }

    let active = true;
    let closeStream: (() => void) | null = null;
    let refreshTimerId: number | null = null;
    const abortController = new AbortController();

    const clearPendingRefresh = () => {
      if (refreshTimerId !== null) {
        window.clearTimeout(refreshTimerId);
        refreshTimerId = null;
      }
    };

    const runStreamRefresh = () => {
      clearPendingRefresh();
      if (!active || epoch !== detailEpochRef.current) return;
      void refreshDetail(selectedJobId, epoch);
      void refreshJobsList(false);
    };

    const scheduleStreamRefresh = () => {
      if (refreshTimerId !== null) {
        window.clearTimeout(refreshTimerId);
      }
      refreshTimerId = window.setTimeout(runStreamRefresh, STREAM_REFRESH_DEBOUNCE_MS);
    };

    setActionError(null);
    setJobDetail(null);
    setEvents([]);
    setStreamState('closed');
    setIsLoadingDetail(true);

    void Promise.all([
      api.getJob(selectedJobId, abortController.signal),
      api.getAllJobEvents(selectedJobId, undefined, abortController.signal),
    ])
      .then(([detail, feedResult]) => {
        if (!active || epoch !== detailEpochRef.current) return;
        setJobDetail(detail);
        setActionError(null);
        setEvents((prev) => appendOrMergeEvents(prev, feedResult.events));

        if (!isTerminalJobStatus(detail.status)) {
          closeStream = api.openJobLogStream(selectedJobId, {
            onConnectionChange: (state) => {
              if (active && epoch === detailEpochRef.current) {
                setStreamState(state);
                if (state === 'connected') {
                  setActionError((prev) =>
                    prev === 'Log stream interrupted; reconnecting...' ? null : prev,
                  );
                }
              }
            },
            onEvent: (ev) => {
              if (!active || epoch !== detailEpochRef.current) return;
              setEvents((prev) => appendOrMergeEvents(prev, [ev]));
              if (JOB_LIFECYCLE_EVENT_TYPES.has(ev.event_type)) {
                scheduleStreamRefresh();
              }
            },
            onStatus: () => {
              runStreamRefresh();
            },
            onError: (message) => {
              if (active && epoch === detailEpochRef.current) {
                setActionError(message);
              }
            },
          });
        } else {
          setStreamState('closed');
        }
      })
      .catch((error) => {
        if (!active || epoch !== detailEpochRef.current) return;
        if (error instanceof DOMException && error.name === 'AbortError') return;
        setActionError(
          error instanceof ApiError
            ? error.message
            : 'Unable to load job details.',
        );
      })
      .finally(() => {
        if (active && epoch === detailEpochRef.current) {
          setIsLoadingDetail(false);
        }
      });

    return () => {
      active = false;
      clearPendingRefresh();
      abortController.abort();
      closeStream?.();
    };
  }, [selectedJobId, refreshDetail, refreshJobsList]);

  function markJobBusy(jobId: string, busy: boolean) {
    if (busy) {
      busyJobIdsRef.current.add(jobId);
    } else {
      busyJobIdsRef.current.delete(jobId);
    }
    setBusyJobIds((prev) => {
      if (busy) return { ...prev, [jobId]: true };
      const next = { ...prev };
      delete next[jobId];
      return next;
    });
  }

  async function handleRespond(
    jobId: string,
    decision: 'approved' | 'rejected',
    approvalId?: string,
  ) {
    if (busyJobIdsRef.current.has(jobId)) return;
    setActionError(null);
    markJobBusy(jobId, true);
    try {
      const updated = await api.respondToJob(
        jobId,
        decision,
        approvalId ? { approval_id: approvalId } : undefined,
      );
      if (mountedRef.current && selectedJobIdRef.current === jobId) {
        setJobDetail(updated);
      }
      await refreshJobsList(false);
    } catch (error) {
      if (!mountedRef.current) return;
      setActionError(
        error instanceof ApiError
          ? error.message
          : `Unable to ${decision === 'approved' ? 'approve' : 'reject'} job.`,
      );
    } finally {
      if (mountedRef.current) {
        markJobBusy(jobId, false);
      }
    }
  }

  async function handleStop(jobId: string) {
    if (busyJobIdsRef.current.has(jobId)) return;
    setActionError(null);
    markJobBusy(jobId, true);
    try {
      const updated = await api.stopJob(jobId);
      if (mountedRef.current && selectedJobIdRef.current === jobId) {
        setJobDetail(updated);
      }
      await refreshJobsList(false);
    } catch (error) {
      if (!mountedRef.current) return;
      setActionError(
        error instanceof ApiError ? error.message : 'Unable to stop job.',
      );
    } finally {
      if (mountedRef.current) {
        markJobBusy(jobId, false);
      }
    }
  }

  async function handleDownloadArtifact(artifact: JobArtifact, signal?: AbortSignal) {
    if (!artifact.download_url) return;
    await api.downloadJobArtifact(artifact.download_url, artifact.artifact_name, signal);
  }

  function handleJobCreated(created: JobDetail) {
    listEpochRef.current += 1;
    setIsSubmitModalOpen(false);
    setModalWorkerId(null);
    setSelectedJobId(created.job_id);
    setJobDetail(created);
    void refreshJobsList(false);
  }

  const handleRefresh = useCallback(() => {
    void refreshJobsList(false);
    const activeJobId = selectedJobIdRef.current;
    if (activeJobId) {
      void refreshDetail(activeJobId, detailEpochRef.current);
    }
  }, [refreshJobsList, refreshDetail]);

  const allJobs = useMemo<JobSummary[]>(() => {
    if (!snapshot) return [];
    return mergeJobsUnique(snapshot);
  }, [snapshot]);

  const pendingApprovals = useMemo(
    () =>
      (snapshot?.received_jobs ?? []).filter(
        (j) => isPendingJobStatus(j.status) && j.approval_decision === 'pending',
      ),
    [snapshot],
  );

  const visibleJobs = useMemo(() => {
    if (!snapshot) return [];
    if (filterTab === 'sent') return snapshot.sent_jobs;
    if (filterTab === 'received') return snapshot.received_jobs;
    return allJobs;
  }, [snapshot, filterTab, allJobs]);

  const runningCount = allJobs.filter((j) => j.status === 'running').length;

  return (
    <main className="main-workspace view-enter">
      <header className="workspace-header">
        <h1 className="workspace-title">Jobs</h1>

        <div className="workspace-header-actions jobs-header-actions">
          <div className="workspace-meta">
            <span
              className={`meta-dot${
                runningCount > 0 ? ' is-indigo is-pulsing' : ' is-paused'
              }`}
              aria-hidden="true"
            />
            <span>
              {snapshot
                ? `${runningCount} running · ${pendingApprovals.length} pending`
                : 'Loading...'}
            </span>
          </div>

          <button
            type="button"
            className="btn-secondary header-refresh-btn jobs-refresh-btn"
            onClick={handleRefresh}
            aria-label="Refresh training jobs"
          >
            <RefreshCw size={13} strokeWidth={1.75} aria-hidden="true" />
            <span>Refresh</span>
          </button>

          <button
            type="button"
            className="btn-primary jobs-new-btn"
            aria-label="New Training Job"
            onClick={() => {
              setModalWorkerId(null);
              setIsSubmitModalOpen(true);
            }}
          >
            <Plus size={14} strokeWidth={2.2} aria-hidden="true" />
            <span>New Job</span>
          </button>
        </div>
      </header>

      {listError ? (
        <div className="form-alert" role="alert">
          <AlertCircle size={15} strokeWidth={1.75} aria-hidden="true" />
          <span>{listError}</span>
        </div>
      ) : null}

      {actionError && (!jobDetail || jobDetail.job_id !== selectedJobId) ? (
        <div className="form-alert" role="alert">
          <AlertCircle size={15} strokeWidth={1.75} aria-hidden="true" />
          <span>{actionError}</span>
        </div>
      ) : null}

      {pendingApprovals.length > 0 ? (
        <section
          className="panel-card bento-card approval-inbox-card is-wash-amber"
          onMouseMove={trackCardSpotlight}
          aria-label="Needs approval inbox"
        >
          <div className="panel-header">
            <div className="panel-title-group">
              <h2 className="panel-title">Needs Approval</h2>
              <span className="panel-count mono-data">
                {pendingApprovals.length}
              </span>
            </div>
          </div>

          <div className="approval-inbox-list">
            {pendingApprovals.map((item) => {
              const rowBusy = Boolean(busyJobIds[item.job_id]);
              return (
                <div
                  key={item.job_id}
                  className={`approval-row${
                    selectedJobId === item.job_id ? ' is-selected' : ''
                  }`}
                >
                  <button
                    type="button"
                    className="approval-row-info"
                    onClick={() => setSelectedJobId(item.job_id)}
                  >
                    <div className="approval-row-top">
                      <span className="cell-primary">{item.job_name}</span>
                      {item.training_mode === 'distributed' ? (
                        <span className="mode-tag is-ddp mono-data">
                          DDP ×{item.world_size}
                        </span>
                      ) : null}
                      <span className="mode-tag mono-data">
                        {item.entry_file}
                      </span>
                      {item.upload_verified ? (
                        <span className="status-badge is-sage">
                          <ShieldCheck
                            size={11}
                            strokeWidth={2}
                            aria-hidden="true"
                          />
                          <span>SHA-256 Verified</span>
                        </span>
                      ) : (
                        <span className="status-badge is-amber">
                          Upload Pending
                        </span>
                      )}
                    </div>
                    <div className="cell-secondary mono-data">
                      From {item.sender_name} ({item.sender_aether_id}) · Worker{' '}
                      {item.target_worker_name ?? '--'} · Submitted{' '}
                      {formatRelativeTime(item.created_at)}
                    </div>
                  </button>

                  <div className="approval-row-actions">
                    <button
                      type="button"
                      className="btn-sage-sm"
                      disabled={rowBusy || !item.upload_verified}
                      title={
                        item.upload_verified
                          ? 'Approve job for execution on your local GPU'
                          : 'Waiting for sender archive upload verification'
                      }
                      onClick={() => void handleRespond(item.job_id, 'approved')}
                    >
                      <Check size={13} strokeWidth={2} aria-hidden="true" />
                      <span>Approve</span>
                    </button>
                    <button
                      type="button"
                      className="btn-danger-ghost"
                      disabled={rowBusy}
                      onClick={() => void handleRespond(item.job_id, 'rejected')}
                    >
                      <X size={13} strokeWidth={2} aria-hidden="true" />
                      <span>Reject</span>
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        </section>
      ) : null}

      {!isLoadingList && allJobs.length === 0 ? (
        <div className="jobs-empty-shell bento-matrix-shell">
          <section
            className="panel-card bento-card jobs-empty-card"
            onMouseMove={trackCardSpotlight}
            aria-label="Training job ledger"
          >
            {listError && !snapshot ? (
              <div className="empty-state">
                <div className="empty-icon-frame">
                  <AlertCircle size={18} strokeWidth={1.75} aria-hidden="true" />
                </div>
                <p className="empty-title">Unable to load training jobs</p>
                <p className="empty-desc">{listError}</p>
                <button
                  type="button"
                  className="btn-secondary"
                  onClick={() => void refreshJobsList(true)}
                >
                  <RefreshCw size={13} strokeWidth={2} aria-hidden="true" />
                  <span>Retry</span>
                </button>
              </div>
            ) : (
              <div className="empty-state">
                <div className="empty-icon-frame">
                  <TerminalSquare
                    size={18}
                    strokeWidth={1.75}
                    aria-hidden="true"
                  />
                </div>
                <p className="empty-title">No training jobs yet</p>
                <p className="empty-desc">
                  Submit a single-GPU or distributed PyTorch job to a trusted peer
                </p>
                <button
                  type="button"
                  className="btn-primary jobs-new-btn"
                  onClick={() => {
                    setModalWorkerId(null);
                    setIsSubmitModalOpen(true);
                  }}
                >
                  <Plus size={14} strokeWidth={2.2} aria-hidden="true" />
                  <span>New Job</span>
                </button>
              </div>
            )}
          </section>
        </div>
      ) : (
        <div className="jobs-workbench bento-matrix-shell">
        <section
          className="panel-card bento-card jobs-list-card"
          onMouseMove={trackCardSpotlight}
          aria-label="Training job ledger"
        >
          <div className="jobs-list-toolbar">
            <div className="jobs-filter-tabs" role="tablist" aria-label="Filter jobs">
              {(
                [
                  { id: 'all', label: 'All', count: allJobs.length },
                  {
                    id: 'sent',
                    label: 'Sent',
                    count: snapshot?.sent_jobs.length ?? 0,
                  },
                  {
                    id: 'received',
                    label: 'Received',
                    count: snapshot?.received_jobs.length ?? 0,
                  },
                ] as const
              ).map((tab) => {
                const active = filterTab === tab.id;
                return (
                  <button
                    key={tab.id}
                    type="button"
                    role="tab"
                    aria-selected={active}
                    className={`jobs-filter-tab${active ? ' is-active' : ''}`}
                    onClick={() => setFilterTab(tab.id)}
                  >
                    <span>{tab.label}</span>
                    <span className="tab-count mono-data">{tab.count}</span>
                  </button>
                );
              })}
            </div>
          </div>

          <div className="jobs-list-scroll">
            {isLoadingList ? (
              <div className="jobs-list-skeletons">
                <div className="skeleton-block" style={{ height: '62px' }} />
                <div className="skeleton-block" style={{ height: '62px' }} />
                <div className="skeleton-block" style={{ height: '62px' }} />
              </div>
            ) : visibleJobs.length === 0 ? (
              <div className="empty-state">
                <div className="empty-icon-frame">
                  <TerminalSquare
                    size={17}
                    strokeWidth={1.75}
                    aria-hidden="true"
                  />
                </div>
                <p className="empty-title">No jobs</p>
                <button
                  type="button"
                  className="btn-secondary"
                  onClick={() => {
                    setModalWorkerId(null);
                    setIsSubmitModalOpen(true);
                  }}
                >
                  New Job
                </button>
              </div>
            ) : (
              visibleJobs.map((item) => {
                const badge = JOB_STATUS_META[item.status];
                const isSelected = selectedJobId === item.job_id;
                const isSent = item.sender_user_id === user.id;
                return (
                  <button
                    key={item.job_id}
                    type="button"
                    className={`job-list-row${isSelected ? ' is-selected' : ''}`}
                    onClick={() => setSelectedJobId(item.job_id)}
                  >
                    <div className="job-list-row-top">
                      <span className="cell-primary">{item.job_name}</span>
                      <div className="job-list-row-badges">
                        {item.training_mode === 'distributed' ? (
                          <span className="mode-tag is-ddp mono-data">
                            DDP ×{item.world_size}
                          </span>
                        ) : null}
                        <span
                          className={`status-badge ${badge.tone}`}
                        >
                          {item.status === 'running' ? (
                            <span className="pulse-dot is-indigo" aria-hidden="true" />
                          ) : null}
                          <span>{badge.label}</span>
                        </span>
                      </div>
                    </div>
                    <div className="job-list-row-bottom mono-data">
                      <span>
                        {isSent
                          ? `To ${item.target_worker_name ?? 'peer'}${
                              item.training_mode === 'distributed' &&
                              item.world_size > 1
                                ? ` +${item.world_size - 1}`
                                : ''
                            }`
                          : `From ${item.sender_name}`}
                      </span>
                      <span>{formatRelativeTime(item.created_at)}</span>
                    </div>
                  </button>
                );
              })
            )}
          </div>
        </section>

        <JobDetailPanel
          key={jobDetail?.job_id ?? 'empty'}
          currentUserId={user.id}
          job={jobDetail}
          events={events}
          streamState={streamState}
          isLoading={isLoadingDetail}
          actionBusy={Boolean(
            selectedJobId && busyJobIds[selectedJobId],
          )}
          actionError={actionError}
          onApprove={(jobId, approvalId) =>
            void handleRespond(jobId, 'approved', approvalId)
          }
          onReject={(jobId, approvalId) =>
            void handleRespond(jobId, 'rejected', approvalId)
          }
          onStop={(jobId) => void handleStop(jobId)}
          onDownloadArtifact={handleDownloadArtifact}
        />
        </div>
      )}

      <SubmitJobModal
        isOpen={isSubmitModalOpen}
        preselectedWorkerId={modalWorkerId}
        onClose={() => {
          setIsSubmitModalOpen(false);
          setModalWorkerId(null);
        }}
        onJobCreated={handleJobCreated}
        onGoToPeers={onNavigateToPeers}
      />
    </main>
  );
}
