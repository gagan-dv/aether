import { Plus, TerminalSquare } from 'lucide-react';
import type { JobSummary } from '../types/aether';
import {
  JOB_STATUS_META,
  formatCompactGpuName,
  formatRelativeTime,
} from '../utils/format';
import { trackCardSpotlight } from '../utils/spotlight';

interface RecentJobsPanelProps {
  jobs: JobSummary[];
  currentUserId?: string;
  onSelectJob?: (jobId: string) => void;
  onNewJob?: () => void;
}

const MAX_RECENT_JOBS = 6;

export function RecentJobsPanel({
  jobs,
  currentUserId,
  onSelectJob,
  onNewJob,
}: RecentJobsPanelProps) {
  const visibleJobs = jobs.slice(0, MAX_RECENT_JOBS);
  const pendingCount = jobs.filter(
    (j) => j.status === 'pending' || j.status === 'pending_approval',
  ).length;
  const runningCount = jobs.filter((j) => j.status === 'running').length;
  const doneCount = jobs.filter((j) => j.status === 'completed').length;

  const washClass =
    runningCount > 0
      ? ' is-wash-indigo'
      : pendingCount > 0
        ? ' is-wash-amber'
        : '';

  return (
    <section
      className={`panel-card bento-card${washClass}`}
      onMouseMove={trackCardSpotlight}
      aria-label="Recent training jobs"
    >
      <div className="panel-header">
        <div className="panel-title-group">
          <h2 className="panel-title">Recent Jobs</h2>
          <span className="panel-count mono-data">{jobs.length}</span>
        </div>

        <div className="panel-actions">
          <button
            type="button"
            className="btn-primary panel-action-stub"
            aria-label="New Training Job"
            disabled={!onNewJob}
            onClick={() => onNewJob?.()}
            title="Submit a training job to a shared peer GPU"
          >
            <Plus size={14} strokeWidth={2.2} aria-hidden="true" />
            <span>New Job</span>
          </button>
        </div>
      </div>

      <div className="panel-body">
        <div className="activity-summary-bar" aria-label="Job summary counts">
          <span className="activity-stat-pill is-amber mono-data">
            Pending {pendingCount}
          </span>
          <span className="activity-stat-pill is-indigo mono-data">
            Running {runningCount}
          </span>
          <span className="activity-stat-pill is-sage mono-data">
            Done {doneCount}
          </span>
        </div>

        {visibleJobs.length === 0 ? (
          <div className="empty-state">
            <div className="empty-icon-frame">
              <TerminalSquare size={17} strokeWidth={1.75} aria-hidden="true" />
            </div>
            <p className="empty-title">No jobs yet</p>
          </div>
        ) : (
          <div className="recent-jobs-list" role="list">
            {visibleJobs.map((job) => {
              const badge = JOB_STATUS_META[job.status];
              const isIncoming =
                Boolean(currentUserId) && job.sender_user_id !== currentUserId;
              const peerLabel = isIncoming
                ? `From ${job.sender_name}`
                : (job.approver_name ?? 'Peer');
              const gpuLabel = job.target_gpu_name
                ? formatCompactGpuName(job.target_gpu_name)
                : null;
              const targetLabel = job.target_worker_name ?? gpuLabel ?? 'GPU';
              const isRunning = job.status === 'running';

              return (
                <div key={job.job_id} role="listitem" className="recent-job-item">
                  <button
                    type="button"
                    className="recent-job-row-btn"
                    disabled={!onSelectJob}
                    onClick={() => onSelectJob?.(job.job_id)}
                  >
                    <div className="recent-job-main">
                      <span className="cell-primary">{job.job_name}</span>
                      <span className="cell-secondary">
                        {peerLabel} · <span className="mono-data">{targetLabel}</span>
                        {gpuLabel && job.target_worker_name ? ` · ${gpuLabel}` : ''}
                      </span>
                    </div>

                    <div className="recent-job-meta">
                      <span
                        className={`mode-tag mono-data${
                          job.training_mode === 'distributed' ? ' is-ddp' : ''
                        }`}
                      >
                        {job.training_mode === 'distributed'
                          ? `DDP ×${job.world_size}`
                          : 'Single'}
                      </span>
                      <span
                        className={`status-badge ${
                          isRunning ? 'is-indigo' : badge.tone
                        }`}
                      >
                        {isRunning ? (
                          <span className="pulse-dot is-indigo" aria-hidden="true" />
                        ) : null}
                        <span>{badge.label}</span>
                      </span>
                      <span className="recent-job-time mono-data">
                        {formatRelativeTime(job.created_at)}
                      </span>
                    </div>
                  </button>
                </div>
              );
            })}
          </div>
        )}
      </div>
    </section>
  );
}
