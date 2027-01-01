import { useMemo } from 'react';
import {
  AlertTriangle,
  Loader2,
  ShieldCheck,
} from 'lucide-react';
import type { JobArchivePreview, JobStatus } from '../types/aether';
import { JOB_STATUS_META, formatBytes } from '../utils/format';
import { ModalDialog } from './ModalDialog';

interface JobCodePreviewPanelProps {
  jobName?: string;
  jobStatus?: JobStatus;
  preview: JobArchivePreview | null;
  selectedPath: string | null;
  isLoading: boolean;
  error: string | null;
  onSelectPath: (path: string) => void;
  onClose?: () => void;
  onRetry?: () => void;
}

export function JobCodePreviewPanel({
  jobName,
  jobStatus,
  preview,
  selectedPath,
  isLoading,
  error,
  onSelectPath,
  onClose,
  onRetry,
}: JobCodePreviewPanelProps) {
  const activeEntry = useMemo(() => {
    if (!preview || preview.files.length === 0) return null;
    if (selectedPath) {
      const exact = preview.files.find((item) => item.path === selectedPath);
      if (exact) return exact;
    }
    return preview.files[0];
  }, [preview, selectedPath]);

  const activeText =
    activeEntry && preview ? (preview.previews[activeEntry.path] ?? null) : null;
  const codeLines = useMemo(
    () => (activeText !== null ? activeText.split('\n') : []),
    [activeText],
  );
  const isTruncated = Boolean(
    activeEntry && preview?.truncated_files.includes(activeEntry.path),
  );
  const warningCount = preview?.safety_warnings.length ?? 0;
  const statusMeta = jobStatus ? JOB_STATUS_META[jobStatus] : null;

  const headerMeta = (
    <div className="code-preview-status-group">
      {statusMeta ? (
        <span className={`status-badge ${statusMeta.tone}`}>
          {statusMeta.label}
        </span>
      ) : null}
      {preview ? (
        <span className="panel-count mono-data">
          {preview.files.length === preview.total_files
            ? `${preview.total_files} file${preview.total_files === 1 ? '' : 's'}`
            : `${preview.files.length} / ${preview.total_files} files`}
        </span>
      ) : null}
      {isLoading ? (
        <span className="status-badge is-neutral" role="status">
          <Loader2 size={12} className="spin" aria-hidden="true" />
          <span>Scanning</span>
        </span>
      ) : preview ? (
        warningCount === 0 ? (
          <span className="status-badge is-sage" role="status">
            <ShieldCheck size={12} strokeWidth={2} aria-hidden="true" />
            <span>AST Clean</span>
          </span>
        ) : (
          <span className="status-badge is-amber" role="status">
            <AlertTriangle size={12} strokeWidth={2} aria-hidden="true" />
            <span>
              {warningCount} Warning{warningCount === 1 ? '' : 's'}
            </span>
          </span>
        )
      ) : null}
    </div>
  );

  return (
    <ModalDialog
      title={jobName ? `${jobName} · Code Inspector` : 'Code & Files'}
      titleId="code-inspector-modal-title"
      closeLabel="Close code inspector"
      size="xl"
      dialogClassName="code-inspector-modal"
      headerClassName="code-inspector-modal-header"
      headerMeta={headerMeta}
      onClose={onClose ?? (() => undefined)}
    >
      {error ? (
        <div className="code-preview-note mono-data" role="status">
          <span>{error}</span>
          {onRetry ? (
            <button type="button" className="btn-ghost-sm" onClick={onRetry}>
              Retry
            </button>
          ) : null}
        </div>
      ) : null}

      {preview && warningCount > 0 ? (
        <div className="code-preview-warnings mono-data" role="alert">
          {preview.safety_warnings.map((warning, idx) => (
            <div key={`${idx}-${warning}`} className="code-preview-warning-line">
              {warning}
            </div>
          ))}
        </div>
      ) : null}

      {preview && preview.files.length > 0 ? (
        <div className="code-inspector-body">
          <div
            className="code-inspector-sidebar"
            role="tablist"
            aria-label="Archive files"
          >
            {preview.files.map((entry) => {
              const isSelected = activeEntry?.path === entry.path;
              return (
                <button
                  key={entry.path}
                  type="button"
                  role="tab"
                  aria-selected={isSelected}
                  className={`code-file-pill mono-data${
                    isSelected ? ' is-active' : ''
                  }${!entry.is_text ? ' is-binary' : ''}`}
                  onClick={() => onSelectPath(entry.path)}
                >
                  <span className="code-file-pill-name">{entry.path}</span>
                  {entry.is_entry_file ? (
                    <span className="code-file-entry-tag">entry</span>
                  ) : null}
                  {!entry.is_text ? (
                    <span className="code-file-bin-tag">bin</span>
                  ) : null}
                  <span className="code-file-size">
                    {formatBytes(entry.size_bytes)}
                  </span>
                </button>
              );
            })}
          </div>

          <div className="code-inspector-main">
            <div
              className="code-preview-well code-inspector-well mono-data"
              role="tabpanel"
              aria-label={
                activeEntry
                  ? `Source preview for ${activeEntry.path}`
                  : 'File preview'
              }
            >
              {activeEntry && activeText !== null ? (
                <div className="code-lines-table">
                  {codeLines.map((line, index) => (
                    <div key={index} className="code-line-row">
                      <span className="code-line-num">{index + 1}</span>
                      <span className="code-line-content">
                        {line.length > 0 ? line : ' '}
                      </span>
                    </div>
                  ))}
                </div>
              ) : activeEntry ? (
                <div className="code-preview-binary-note">
                  {!activeEntry.is_text
                    ? `Binary or non-UTF-8 file (${formatBytes(activeEntry.size_bytes)}) — text preview omitted safely.`
                    : `Text preview omitted beyond the first 15 files (${formatBytes(activeEntry.size_bytes)}).`}
                </div>
              ) : null}
            </div>

            {activeEntry && isTruncated ? (
              <div className="code-preview-footer mono-data">
                <span>{activeEntry.path} truncated at 32 KB limit.</span>
              </div>
            ) : null}
          </div>
        </div>
      ) : preview && preview.files.length === 0 ? (
        <div className="code-preview-note mono-data">
          <span>Archive contains no previewable files.</span>
        </div>
      ) : isLoading ? (
        <div
          className="skeleton-block"
          style={{ flex: 1, minHeight: '260px', borderRadius: '8px' }}
          aria-hidden="true"
        />
      ) : null}
    </ModalDialog>
  );
}
