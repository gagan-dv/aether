import { useEffect, useRef, useState } from 'react';
import { Download, FolderOpen, Loader2, Package } from 'lucide-react';
import { getErrorMessage, isAbortError } from '../utils/errors';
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
  const downloadControllersRef = useRef<Map<string, AbortController>>(new Map());
  const [downloadingIds, setDownloadingIds] = useState<Set<string>>(() => new Set());
  const [downloadErrors, setDownloadErrors] = useState<Map<string, string>>(() => new Map());

  useEffect(() => {
    setDownloadErrors(new Map());
    setDownloadingIds(new Set());
    return () => {
      for (const controller of downloadControllersRef.current.values()) {
        controller.abort();
      }
      downloadControllersRef.current.clear();
    };
  }, [resetKey]);

  async function handleDownload(artifact: JobArtifact) {
    const artifactId = artifact.artifact_id;
    const isLocalP2p = artifact.storage_key.startsWith('p2p://');
    if (isLocalP2p && typeof window !== 'undefined' && window.aetherTransfer) {
      await window.aetherTransfer.revealArtifact({
        jobId: resetKey,
        artifactName: artifact.artifact_name,
      });
      return;
    }
    if (!artifact.download_url || downloadControllersRef.current.has(artifactId)) return;
    const controller = new AbortController();
    downloadControllersRef.current.set(artifactId, controller);
    setDownloadErrors((prev) => {
      if (!prev.has(artifactId)) return prev;
      const next = new Map(prev);
      next.delete(artifactId);
      return next;
    });
    setDownloadingIds((prev) => {
      const next = new Set(prev);
      next.add(artifactId);
      return next;
    });
    try {
      await onDownloadArtifact(artifact, controller.signal);
    } catch (error) {
      if (isAbortError(error)) {
        return;
      }
      if (!controller.signal.aborted) {
        const message = getErrorMessage(error, 'Unable to download artifact right now.');
        setDownloadErrors((prev) => {
          const next = new Map(prev);
          next.set(artifactId, message);
          return next;
        });
      }
    } finally {
      if (downloadControllersRef.current.get(artifactId) === controller) {
        downloadControllersRef.current.delete(artifactId);
      }
      if (!controller.signal.aborted) {
        setDownloadingIds((prev) => {
          if (!prev.has(artifactId)) return prev;
          const next = new Set(prev);
          next.delete(artifactId);
          return next;
        });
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
      </div>

      {artifacts.length === 0 ? (
        <p className="job-artifacts-empty">
          {jobStatus === 'completed' ? 'No output files.' : 'No artifacts yet.'}
        </p>
      ) : (
        <div className="artifacts-list">
          {artifacts.map((artifact) => {
            const isDownloading = downloadingIds.has(artifact.artifact_id);
            const rowError = downloadErrors.get(artifact.artifact_id);
            const isLocalP2p = artifact.storage_key.startsWith('p2p://');
            const canRevealLocal =
              isLocalP2p &&
              typeof window !== 'undefined' &&
              Boolean(window.aetherTransfer);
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
                  {rowError ? (
                    <span className="field-error" role="alert">
                      {rowError}
                    </span>
                  ) : null}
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
                    disabled={(!canRevealLocal && !artifact.download_url) || isDownloading}
                    title={
                      canRevealLocal
                        ? 'Reveal artifact in local job output folder'
                        : artifactsExpired
                          ? 'Object expired past retention policy'
                          : undefined
                    }
                    onClick={() => void handleDownload(artifact)}
                  >
                    {isDownloading ? (
                      <Loader2 size={13} className="spin" aria-hidden="true" />
                    ) : canRevealLocal ? (
                      <FolderOpen size={13} strokeWidth={1.75} aria-hidden="true" />
                    ) : (
                      <Download size={13} strokeWidth={1.75} aria-hidden="true" />
                    )}
                    <span>
                      {canRevealLocal
                        ? 'Show in Folder'
                        : artifactsExpired
                          ? 'Expired'
                          : 'Download'}
                    </span>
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
