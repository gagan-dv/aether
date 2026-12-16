import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  AlertCircle,
  Check,
  Plus,
  RefreshCw,
  ShieldCheck,
  TerminalSquare,
  X,
} from 'lucide-react';
import { useClusterSync } from '../context/ClusterSyncContext';
import { api } from '../services/api';
import { JOB_LIFECYCLE_EVENT_TYPES } from '../services/jobsApi';
import type { JobArtifact, JobDetail, User } from '../types/aether';
import { JOB_STATUS_META, formatRelativeTime } from '../utils/format';
import { trackCardSpotlight } from '../utils/spotlight';
import { JobDetailPanel } from './JobDetailPanel';
import { SubmitJobModal } from './SubmitJobModal';

export { JOB_LIFECYCLE_EVENT_TYPES };

interface JobsViewProps {
  user: User;
  requestedJobId: string | null;
  preselectedWorkerId: string | null;
  openSubmitOnMount: boolean;
  onConsumeIntent: () => void;
  onNavigateToPeers: () => void;
}

type JobFilterTab = 'all' | 'sent' | 'received';

export function JobsView({
  user,
  requestedJobId,
  preselectedWorkerId,
  openSubmitOnMount,
  onConsumeIntent,
  onNavigateToPeers,
}: JobsViewProps) {
  const {
    jobsSnapshot: snapshot,
    allJobs,
    pendingApprovals,
    peerGpus,
    isInitialLoading: isLoadingList,
    jobsError: listError,
    selectedJobId,
    selectJob,
    jobDetail,
    events,
    streamState,
    isLoadingDetail,
    jobActionError: actionError,
    busyJobIds,
    refreshJobs,
    refreshSelectedJob,
    respondToJob,
    stopJob,
    registerCreatedJob,
  } = useClusterSync();

  const [filterTab, setFilterTab] = useState<JobFilterTab>('all');
  const [isSubmitModalOpen, setIsSubmitModalOpen] = useState(
    openSubmitOnMount || Boolean(preselectedWorkerId),
  );
  const [modalWorkerId, setModalWorkerId] = useState<string | null>(
    preselectedWorkerId,
  );

  useEffect(() => {
    if (requestedJobId) {
      selectJob(requestedJobId);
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
    selectJob,
  ]);

  // Keep a valid job selected when the snapshot loads or the selected job is removed.
  useEffect(() => {
    if (!snapshot || requestedJobId) return;
    if (selectedJobId && allJobs.some((j) => j.job_id === selectedJobId)) {
      return;
    }
    if (pendingApprovals.length > 0) {
      selectJob(pendingApprovals[0].job_id);
      return;
    }
    selectJob(allJobs[0]?.job_id ?? null);
  }, [snapshot, requestedJobId, selectedJobId, allJobs, pendingApprovals, selectJob]);

  async function handleDownloadArtifact(artifact: JobArtifact, signal?: AbortSignal) {
    if (!artifact.download_url) return;
    await api.downloadJobArtifact(artifact.download_url, artifact.artifact_name, signal);
  }

  function handleJobCreated(created: JobDetail) {
    setIsSubmitModalOpen(false);
    setModalWorkerId(null);
    registerCreatedJob(created);
  }

  const handleRefresh = useCallback(() => {
    void refreshJobs();
    void refreshSelectedJob();
  }, [refreshJobs, refreshSelectedJob]);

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
                    onClick={() => selectJob(item.job_id)}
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
                      onClick={() => void respondToJob(item.job_id, 'approved')}
                    >
                      <Check size={13} strokeWidth={2} aria-hidden="true" />
                      <span>Approve</span>
                    </button>
                    <button
                      type="button"
                      className="btn-danger-ghost"
                      disabled={rowBusy}
                      onClick={() => void respondToJob(item.job_id, 'rejected')}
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
                  onClick={() => void refreshJobs()}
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
                    onClick={() => selectJob(item.job_id)}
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
            void respondToJob(jobId, 'approved', approvalId)
          }
          onReject={(jobId, approvalId) =>
            void respondToJob(jobId, 'rejected', approvalId)
          }
          onStop={(jobId) => void stopJob(jobId)}
          onDownloadArtifact={handleDownloadArtifact}
        />
        </div>
      )}

      <SubmitJobModal
        isOpen={isSubmitModalOpen}
        preselectedWorkerId={modalWorkerId}
        initialPeerGpus={peerGpus}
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
