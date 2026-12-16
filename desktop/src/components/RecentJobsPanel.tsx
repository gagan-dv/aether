import { Plus, TerminalSquare } from 'lucide-react';
import type { JobSummary } from '../types/aether';
import {
  JOB_STATUS_META,
  formatCompactGpuName,
  formatRelativeTime,
  summarizeJobCounts,
} from '../utils/format';
import { trackCardSpotlight } from '../utils/spotlight';

const MAX_RECENT_JOBS = 6;

export interface RecentJobsListProps {
  jobs: JobSummary[];
  currentUserId?: string;
  onSelectJob?: (jobId: string) => void;
  emptyDescription?: string;
}

export function RecentJobsList({
  jobs,
  currentUserId,
  onSelectJob,
  emptyDescription,
}: RecentJobsListProps) {
  const visibleJobs = jobs.slice(0, MAX_RECENT_JOBS);

  if (visibleJobs.length === 0) {
    return (
      <div className={`empty-state${emptyDescription ? ' is-embedded' : ''}`}>
        <div className="empty-icon-frame">
          <TerminalSquare size={18} strokeWidth={1.75} aria-hidden="true" />
        </div>
        <p className="empty-title">No jobs yet</p>
        {emptyDescription ? <p className="empty-desc">{emptyDescription}</p> : null}
      </div>
    );
  }

  return (
    <div className="recent-jobs-list" role="list">
      {visibleJobs.map((job) => {
        const badge = JOB_STATUS_META[job.status];
        const isIncoming = Boolean(currentUserId) && job.sender_user_id !== currentUserId;
        const peerLabel = isIncoming ? `From ${job.sender_name}` : (job.approver_name ?? 'Peer');
        const gpuLabel = job.target_gpu_name ? formatCompactGpuName(job.target_gpu_name) : null;
        const targetLabel = job.target_worker_name ?? gpuLabel ?? 'GPU';
        const targetSummary = [
          peerLabel,
          targetLabel,
          gpuLabel && job.target_worker_name ? gpuLabel : null,
        ]
          .filter(Boolean)
          .join(' · ');
        const modeLabel = job.training_mode === 'distributed' ? `DDP ×${job.world_size}` : 'Single';
        const timeLabel = formatRelativeTime(job.created_at);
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
                <div className="recent-job-sub">
                  <span className="recent-job-target">{targetSummary}</span>
                  <span className="recent-job-dot" aria-hidden="true">·</span>
                  <span className="recent-job-facts mono-data">
                    {modeLabel} · {timeLabel}
                  </span>
                </div>
              </div>

              <div className="recent-job-meta">
                <span className={`status-badge ${isRunning ? 'is-indigo' : badge.tone}`}>
                  {isRunning ? <span className="pulse-dot is-indigo" aria-hidden="true" /> : null}
                  <span>{badge.label}</span>
                </span>
              </div>
            </button>
          </div>
        );
      })}
    </div>
  );
}

interface RecentJobsPanelProps {
  jobs: JobSummary[];
  currentUserId?: string;
  onSelectJob?: (jobId: string) => void;
  onNewJob?: () => void;
}

export function RecentJobsPanel({
  jobs,
  currentUserId,
  onSelectJob,
  onNewJob,
}: RecentJobsPanelProps) {
  const counts = summarizeJobCounts(jobs);
  const washClass =
    counts.running > 0 ? ' is-wash-indigo' : counts.pending > 0 ? ' is-wash-amber' : '';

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
          <span className="activity-summary-text mono-data">
            {counts.pending} pending · {counts.running} running · {counts.done} done
          </span>
        </div>

        <RecentJobsList
          jobs={jobs}
          currentUserId={currentUserId}
          onSelectJob={onSelectJob}
        />
      </div>
    </section>
  );
}
