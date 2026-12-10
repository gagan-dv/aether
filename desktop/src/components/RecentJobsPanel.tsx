import { Eye, EyeOff, Plus, TerminalSquare } from 'lucide-react';
import type { JobStatus, TrainingJob } from '../types/aether';

interface RecentJobsPanelProps {
  jobs: TrainingJob[];
  isEmptyPreview: boolean;
  isUpdatingPreview: boolean;
  onToggleEmptyPreview: () => void;
}

const JOB_STATUS_BADGE: Record<
  JobStatus,
  { label: string; tone: 'is-sage' | 'is-amber' | 'is-crimson' | 'is-neutral' }
> = {
  running: { label: 'Running', tone: 'is-sage' },
  completed: { label: 'Completed', tone: 'is-neutral' },
  stopped: { label: 'Stopped', tone: 'is-amber' },
  failed: { label: 'Failed', tone: 'is-crimson' },
};

export function RecentJobsPanel({
  jobs,
  isEmptyPreview,
  isUpdatingPreview,
  onToggleEmptyPreview,
}: RecentJobsPanelProps) {
  return (
    <section className="panel-card" aria-label="Recent training jobs">
      <div className="panel-header">
        <div className="panel-title-group">
          <h2 className="panel-title">Recent Training Jobs</h2>
          <span className="panel-count mono-data">{jobs.length}</span>
        </div>

        <div className="panel-actions">
          <button
            type="button"
            className="panel-toggle-btn"
            disabled={isUpdatingPreview}
            onClick={onToggleEmptyPreview}
            aria-pressed={isEmptyPreview}
          >
            {isEmptyPreview ? (
              <>
                <Eye size={13} strokeWidth={1.75} aria-hidden="true" />
                <span>Show jobs</span>
              </>
            ) : (
              <>
                <EyeOff size={13} strokeWidth={1.75} aria-hidden="true" />
                <span>Empty state</span>
              </>
            )}
          </button>

          <button
            type="button"
            className="btn-secondary panel-action-stub"
            disabled
            title="New Training Job launch will be enabled in the Jobs milestone"
          >
            <Plus size={13} strokeWidth={2} aria-hidden="true" />
            <span>New Training Job</span>
          </button>
        </div>
      </div>

      <div className="panel-body">
        {jobs.length === 0 ? (
          <div className="empty-state">
            <div className="empty-icon-frame">
              <TerminalSquare size={17} strokeWidth={1.75} aria-hidden="true" />
            </div>
            <p className="empty-title">No training jobs yet</p>
            <p className="empty-desc">
              Single-GPU and distributed DDP training runs dispatched to trusted
              peers will appear here.
            </p>
          </div>
        ) : (
          <table className="data-table">
            <colgroup>
              <col style={{ width: '38%' }} />
              <col style={{ width: '18%' }} />
              <col style={{ width: '24%' }} />
              <col style={{ width: '20%' }} />
            </colgroup>
            <thead>
              <tr>
                <th>Job</th>
                <th>Mode</th>
                <th>Status</th>
                <th className="is-right">Updated</th>
              </tr>
            </thead>
            <tbody>
              {jobs.map((job) => {
                const badge = JOB_STATUS_BADGE[job.status];
                return (
                  <tr key={job.id}>
                    <td>
                      <div className="cell-primary">{job.job_name}</div>
                      <div className="cell-secondary">{job.gpu_summary}</div>
                    </td>
                    <td>
                      <span className="mode-tag mono-data">
                        {job.training_mode === 'ddp' ? 'DDP' : 'Single'}
                      </span>
                    </td>
                    <td>
                      <span className={`status-badge ${badge.tone}`}>
                        {badge.label}
                      </span>
                    </td>
                    <td className="is-right mono-data cell-secondary">
                      {job.timestamp}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
      </div>
    </section>
  );
}
