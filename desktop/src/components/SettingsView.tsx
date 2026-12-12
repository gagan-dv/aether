import { useEffect, useState, type FormEvent } from 'react';
import {
  AlertCircle,
  Check,
  Loader2,
  RotateCcw,
  Server,
  ShieldCheck,
  Terminal,
} from 'lucide-react';
import {
  DEFAULT_API_BASE_URL,
  getApiBaseUrl,
  resetApiBaseUrl,
  setApiBaseUrl,
  testServerHealth,
  type ServerHealthResult,
} from '../services/api';
import { normalizeApiBaseUrl } from '../services/config';
import type { LocalWorkerSummary, User } from '../types/aether';
import { trackCardSpotlight } from '../utils/spotlight';
import { CopyIdControl } from './CopyIdControl';

interface SettingsViewProps {
  user: User;
  localWorker: LocalWorkerSummary | null;
  onRefreshLocalWorker?: () => Promise<void>;
  onSwitchServerUrl: (nextUrl: string | null) => Promise<void>;
}

function formatHostDisplay(url: string): string {
  try {
    return new URL(url).host;
  } catch {
    return url;
  }
}

export function SettingsView({
  user,
  localWorker,
  onRefreshLocalWorker,
  onSwitchServerUrl,
}: SettingsViewProps) {
  const [savedUrl, setSavedUrl] = useState(() => getApiBaseUrl());
  const [serverInput, setServerInput] = useState(() => getApiBaseUrl());
  const [urlError, setUrlError] = useState<string | null>(null);
  const [saveFeedback, setSaveFeedback] = useState<string | null>(null);
  const [isTesting, setIsTesting] = useState(false);
  const [isSaving, setIsSaving] = useState(false);
  const [healthResult, setHealthResult] = useState<ServerHealthResult | null>(
    null,
  );

  useEffect(() => {
    void onRefreshLocalWorker?.();
    if (!onRefreshLocalWorker) return;
    const intervalId = window.setInterval(() => {
      void onRefreshLocalWorker();
    }, 5000);
    return () => window.clearInterval(intervalId);
  }, [onRefreshLocalWorker]);

  let normalizedCandidate: string | null = null;
  try {
    normalizedCandidate = normalizeApiBaseUrl(serverInput);
  } catch {
    normalizedCandidate = null;
  }
  const willSwitchHostOnSave =
    normalizedCandidate !== null && normalizedCandidate !== savedUrl;

  async function handleTestConnection() {
    if (isTesting || isSaving) return;
    setUrlError(null);
    setSaveFeedback(null);
    setIsTesting(true);
    try {
      const result = await testServerHealth(serverInput);
      setHealthResult(result);
    } finally {
      setIsTesting(false);
    }
  }

  async function handleSaveSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (isSaving || isTesting) return;
    setUrlError(null);
    setSaveFeedback(null);

    let normalized: string;
    try {
      normalized = normalizeApiBaseUrl(serverInput);
    } catch (error) {
      setUrlError(
        error instanceof Error ? error.message : 'Enter a valid server URL.',
      );
      return;
    }

    if (normalized === savedUrl) {
      setApiBaseUrl(normalized);
      setServerInput(normalized);
      setSaveFeedback('Saved');
      return;
    }

    setIsSaving(true);
    try {
      await onSwitchServerUrl(normalized);
    } finally {
      setIsSaving(false);
    }
  }

  async function handleReset() {
    if (isSaving || isTesting) return;
    setUrlError(null);
    setSaveFeedback(null);
    setHealthResult(null);

    if (savedUrl !== DEFAULT_API_BASE_URL) {
      setIsSaving(true);
      try {
        await onSwitchServerUrl(null);
      } finally {
        setIsSaving(false);
      }
      return;
    }

    const restored = resetApiBaseUrl();
    setSavedUrl(restored);
    setServerInput(restored);
    setSaveFeedback('Default restored');
  }

  const launchCommand = `python agent.py --api-url ${savedUrl} --email ${user.email} --advertise-host <your_lan_or_tailscale_ip>`;
  const workerOnline = localWorker?.status === 'online';

  const headerDotClass = healthResult
    ? healthResult.ok
      ? 'meta-dot'
      : 'meta-dot is-error'
    : 'meta-dot is-paused';

  const headerLabel = healthResult
    ? healthResult.ok
      ? `${formatHostDisplay(savedUrl)} · ${healthResult.latencyMs} ms`
      : `${formatHostDisplay(savedUrl)} · Unreachable`
    : formatHostDisplay(savedUrl);

  return (
    <main className="main-workspace view-enter">
      <header className="workspace-header">
        <h1 className="workspace-title">Settings</h1>
        <div className="workspace-meta">
          <span className={headerDotClass} aria-hidden="true" />
          <span className="mono-data">{headerLabel}</span>
        </div>
      </header>

      <div className="settings-bento-matrix bento-matrix-shell">
        <span className="bento-crosshair is-top-left" aria-hidden="true" />
        <span className="bento-crosshair is-top-right" aria-hidden="true" />
        <span className="bento-crosshair is-bottom-left" aria-hidden="true" />
        <span className="bento-crosshair is-bottom-right" aria-hidden="true" />

        <div className="settings-bento-top">
          <span className="bento-crosshair is-seam-left" aria-hidden="true" />
          <span className="bento-crosshair is-seam-right" aria-hidden="true" />

          <section
            className="panel-card bento-card settings-card"
            onMouseMove={trackCardSpotlight}
            aria-label="Control Plane configuration"
          >
            <div className="panel-header">
              <div className="panel-title-group">
                <Server size={15} strokeWidth={1.75} aria-hidden="true" />
                <h2 className="panel-title">Control Plane</h2>
              </div>

              {healthResult ? (
                <span
                  className={`status-badge mono-data ${
                    healthResult.ok ? 'is-sage' : 'is-crimson'
                  }`}
                >
                  {healthResult.ok
                    ? `Online · ${healthResult.latencyMs} ms`
                    : 'Unreachable'}
                </span>
              ) : saveFeedback ? (
                <span className="status-badge is-sage">
                  <Check size={12} strokeWidth={2} aria-hidden="true" />
                  <span>{saveFeedback}</span>
                </span>
              ) : null}
            </div>

            <form
              className="settings-cp-form"
              onSubmit={(e) => void handleSaveSubmit(e)}
              noValidate
            >
              <div className="field-group">
                <label className="field-label" htmlFor="settings-server-url">
                  Server URL
                </label>
                <input
                  id="settings-server-url"
                  type="url"
                  className={`field-input mono-data${
                    urlError ? ' has-error' : ''
                  }`}
                  placeholder="http://100.x.y.z:8000"
                  value={serverInput}
                  disabled={isTesting || isSaving}
                  onChange={(e) => {
                    setServerInput(e.target.value);
                    setUrlError(null);
                    setSaveFeedback(null);
                    setHealthResult(null);
                  }}
                />
              </div>

              {urlError ? (
                <div className="form-alert" role="alert">
                  <AlertCircle size={14} strokeWidth={1.75} aria-hidden="true" />
                  <span>{urlError}</span>
                </div>
              ) : healthResult && !healthResult.ok && healthResult.detail ? (
                <div className="form-alert" role="alert">
                  <AlertCircle size={14} strokeWidth={1.75} aria-hidden="true" />
                  <span>{healthResult.detail}</span>
                </div>
              ) : willSwitchHostOnSave ? (
                <div className="settings-switch-notice" role="status">
                  Switching hosts signs out of the current session.
                </div>
              ) : null}

              <div className="settings-cp-actions">
                <button
                  type="button"
                  className="btn-secondary"
                  disabled={isTesting || isSaving}
                  onClick={() => void handleTestConnection()}
                >
                  {isTesting ? (
                    <>
                      <Loader2 size={13} className="spin" aria-hidden="true" />
                      <span>Testing...</span>
                    </>
                  ) : (
                    <span>Test</span>
                  )}
                </button>

                <button
                  type="submit"
                  className="btn-primary settings-save-btn"
                  disabled={isTesting || isSaving}
                >
                  {isSaving ? (
                    <>
                      <Loader2 size={13} className="spin" aria-hidden="true" />
                      <span>Saving...</span>
                    </>
                  ) : (
                    <span>Save</span>
                  )}
                </button>

                <button
                  type="button"
                  className="btn-ghost-sm settings-reset-btn"
                  disabled={isTesting || isSaving}
                  onClick={() => void handleReset()}
                >
                  <RotateCcw size={13} strokeWidth={1.75} aria-hidden="true" />
                  <span>Reset</span>
                </button>
              </div>
            </form>
          </section>

          <section
            className="panel-card bento-card settings-card"
            onMouseMove={trackCardSpotlight}
            aria-label="Operator identity and local worker"
          >
            <div className="panel-header">
              <div className="panel-title-group">
                <ShieldCheck size={15} strokeWidth={1.75} aria-hidden="true" />
                <h2 className="panel-title">Identity</h2>
              </div>
            </div>

            <div className="settings-identity-rows">
              <div className="settings-kv-row">
                <span className="metric-label">Name</span>
                <span className="settings-kv-val">{user.name}</span>
              </div>

              <div className="settings-kv-row">
                <span className="metric-label">Email</span>
                <span className="settings-kv-val mono-data">{user.email}</span>
              </div>

              <div className="settings-kv-row">
                <span className="metric-label">Aether ID</span>
                <div className="settings-id-inline">
                  <span className="settings-kv-val mono-data">
                    {user.aether_id}
                  </span>
                  <CopyIdControl
                    value={user.aether_id}
                    variant="pill"
                    idleLabel="Copy"
                    labelPrefix="Copy Aether ID"
                  />
                </div>
              </div>

              <div className="settings-kv-row">
                <span className="metric-label">Local Worker</span>
                {localWorker ? (
                  <div className="settings-worker-summary">
                    <span
                      className={`status-badge ${
                        workerOnline ? 'is-sage' : 'is-neutral'
                      }`}
                    >
                      {workerOnline ? 'Online' : 'Offline'}
                    </span>
                    <span className="settings-kv-val mono-data">
                      {localWorker.hostname}
                      {localWorker.advertised_host
                        ? ` · ${localWorker.advertised_host}`
                        : ''}
                    </span>
                  </div>
                ) : (
                  <span className="status-badge is-neutral">Requester Only</span>
                )}
              </div>
            </div>
          </section>
        </div>

        <section
          className="panel-card bento-card settings-launch-card"
          onMouseMove={trackCardSpotlight}
          aria-label="Worker launch command"
        >
          <div className="panel-header">
            <div className="panel-title-group">
              <Terminal size={15} strokeWidth={1.75} aria-hidden="true" />
              <h2 className="panel-title">Worker Launch</h2>
            </div>

            <div className="panel-actions">
              <span className="panel-count mono-data">
                Linux · NVIDIA CUDA · Docker
              </span>
              <CopyIdControl
                value={launchCommand}
                variant="pill"
                idleLabel="Copy"
                labelPrefix="Copy worker launch command"
              />
            </div>
          </div>

          <pre className="settings-command-well mono-data">
            <code>{launchCommand}</code>
          </pre>
        </section>
      </div>
    </main>
  );
}
