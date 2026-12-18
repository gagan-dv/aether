import { useEffect, useRef, useState } from 'react';
import { Download, Loader2, Package } from 'lucide-react';
import type { JobArtifact, JobStatus } from '../types/aether';
import { formatBytes, truncateSha256 } from '../utils/format';
import { CopyIdControl } from './CopyIdControl';

interface JobArtifactsListProps {
  resetKey: string;
  jobStatus: JobStatus;
  artifacts: JobArtifact[];
  artifactsExpired: boolean;
  onDownloadArtifact: (artifact: JobArtifact, signal?: AbortSignal) => Promise<void>;
}

export function JobArtifactsList({
  resetKey,
  jobStatus,
  artifacts,
  artifactsExpired,
  onDownloadArtifact,
}: JobArtifactsListProps) {
  const downloadAbortRef = useRef<AbortController | null>(null);
  const isDownloadingRef = useRef(false);
  const [downloadingId, setDownloadingId] = useState<string | null>(null);
  const [downloadError, setDownloadError] = useState<string | null>(null);

  useEffect(() => {
    setDownloadError(null);
    setDownloadingId(null);
    return () => {
      downloadAbortRef.current?.abort();
      downloadAbortRef.current = null;
      isDownloadingRef.current = false;
    };
  }, [resetKey]);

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

  return (
    <div className="job-artifacts-section">
      <div className="job-section-bar">
        <div className="panel-title-group">
          <Package size={14} strokeWidth={1.75} aria-hidden="true" />
          <h3 className="panel-title">Output Artifacts</h3>
          <span className="panel-count mono-data">{artifacts.length}</span>
          {artifactsExpired ? (
            <span className="status-badge is-neutral">Expired</span>
          ) : null}
        </div>
        {downloadError ? (
          <span className="field-error" role="alert">
            {downloadError}
          </span>
        ) : null}
      </div>

      {artifacts.length === 0 ? (
        <p className="job-artifacts-empty">
          {jobStatus === 'completed' ? 'No output files.' : 'No artifacts yet.'}
        </p>
      ) : (
        <div className="artifacts-list">
          {artifacts.map((artifact) => {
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
                    title={
                      artifactsExpired
                        ? 'Object expired past retention policy'
                        : undefined
                    }
                    onClick={() => void handleDownload(artifact)}
                  >
                    {isDownloading ? (
                      <Loader2 size={13} className="spin" aria-hidden="true" />
                    ) : (
                      <Download size={13} strokeWidth={1.75} aria-hidden="true" />
                    )}
                    <span>{artifactsExpired ? 'Expired' : 'Download'}</span>
                  </button>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
