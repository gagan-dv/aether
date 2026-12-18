import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  AlertCircle,
  Plus,
  RefreshCw,
  TerminalSquare,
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

type JobFilterTab = 'all' | 'needs_approval' | 'submitted' | 'hosted';

const EMPTY_TAB_LABEL: Record<JobFilterTab, string> = {
  all: 'No jobs',
  needs_approval: 'No jobs awaiting approval',
  submitted: 'No submitted jobs yet',
  hosted: 'No hosted jobs yet',
};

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
    localGpu,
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

  const jobsForTab = useCallback(
    (tab: JobFilterTab) => {
      if (!snapshot) return [];
      if (tab === 'needs_approval') return pendingApprovals;
      if (tab === 'submitted') return snapshot.sent_jobs;
      if (tab === 'hosted') return snapshot.received_jobs;
      return allJobs;
    },
    [snapshot, pendingApprovals, allJobs],
  );

  const visibleJobs = useMemo(() => jobsForTab(filterTab), [jobsForTab, filterTab]);

  const handleSelectFilterTab = useCallback(
    (tab: JobFilterTab) => {
      setFilterTab(tab);
      const nextJobs = jobsForTab(tab);
      if (selectedJobId && nextJobs.some((j) => j.job_id === selectedJobId)) {
        return;
      }
      selectJob(nextJobs[0]?.job_id ?? null);
    },
    [jobsForTab, selectedJobId, selectJob],
  );

  // Keep a valid job selected when the snapshot loads or the selected job leaves the pool.
  useEffect(() => {
    if (!snapshot || requestedJobId) return;
    if (filterTab === 'all') {
      if (selectedJobId && allJobs.some((j) => j.job_id === selectedJobId)) {
        return;
      }
      selectJob(pendingApprovals[0]?.job_id ?? allJobs[0]?.job_id ?? null);
      return;
    }
    if (!selectedJobId) return;
    if (visibleJobs.some((j) => j.job_id === selectedJobId)) {
      return;
    }
    selectJob(visibleJobs[0]?.job_id ?? null);
  }, [snapshot, requestedJobId, filterTab, visibleJobs, selectedJobId, allJobs, pendingApprovals, selectJob]);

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
                    id: 'needs_approval',
                    label: 'Approval',
                    count: pendingApprovals.length,
                  },
                  {
                    id: 'submitted',
                    label: 'Sent',
                    count: snapshot?.sent_jobs.length ?? 0,
                  },
                  {
                    id: 'hosted',
                    label: 'Hosted',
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
                    onClick={() => handleSelectFilterTab(tab.id)}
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
                <p className="empty-title">{EMPTY_TAB_LABEL[filterTab]}</p>
                {filterTab === 'all' || filterTab === 'submitted' ? (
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
                ) : (
                  <button
                    type="button"
                    className="btn-secondary"
                    onClick={() => handleSelectFilterTab('all')}
                  >
                    Show All Jobs
                  </button>
                )}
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
          localGpu={localGpu}
          peerGpus={peerGpus}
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
