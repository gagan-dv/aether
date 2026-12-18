import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import {
  AlertCircle,
  Check,
  Loader2,
  Radar,
  RotateCcw,
  Server,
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
import type { LanDiscoveredServer } from '../vite-env';

interface ServerUrlControlProps {
  inputId: string;
  panelId?: string;
  variant: 'drawer' | 'settings';
  disabled?: boolean;
  onActiveUrlChange?: (url: string) => void;
  onHealthResultChange?: (result: ServerHealthResult | null) => void;
  onDiscoveredServersChange?: (servers: LanDiscoveredServer[]) => void;
  onSwitchServerUrl?: (nextUrl: string | null) => Promise<void>;
}

/**
 * Shared Control Plane Server URL probe/save/reset + LAN discovery control for LoginView and SettingsView.
 */
export function ServerUrlControl({
  inputId,
  panelId,
  variant,
  disabled = false,
  onActiveUrlChange,
  onHealthResultChange,
  onDiscoveredServersChange,
  onSwitchServerUrl,
}: ServerUrlControlProps) {
  const [savedUrl, setSavedUrl] = useState(() => getApiBaseUrl());
  const [serverInput, setServerInput] = useState(() => getApiBaseUrl());
  const [urlError, setUrlError] = useState<string | null>(null);
  const [saveFeedback, setSaveFeedback] = useState<string | null>(null);
  const [isTesting, setIsTesting] = useState(false);
  const [isSaving, setIsSaving] = useState(false);
  const [isScanningLan, setIsScanningLan] = useState(false);
  const [discoveredServers, setDiscoveredServers] = useState<LanDiscoveredServer[]>([]);
  const [healthResult, setHealthResult] = useState<ServerHealthResult | null>(
    null,
  );

  const controlsDisabled = disabled || isTesting || isSaving;
  const hasLanDiscovery =
    typeof window !== 'undefined' && typeof window.aetherDiscovery?.scan === 'function';

  let normalizedCandidate: string | null = null;
  try {
    normalizedCandidate = normalizeApiBaseUrl(serverInput);
  } catch {
    normalizedCandidate = null;
  }
  const willSwitchHostOnSave =
    Boolean(onSwitchServerUrl) &&
    normalizedCandidate !== null &&
    normalizedCandidate !== savedUrl;

  function updateHealthResult(next: ServerHealthResult | null) {
    setHealthResult(next);
    onHealthResultChange?.(next);
  }

  const discoveredCallbackRef = useRef(onDiscoveredServersChange);
  discoveredCallbackRef.current = onDiscoveredServersChange;

  const runLanScan = useCallback(async () => {
    const scanFn = window.aetherDiscovery?.scan;
    if (!scanFn) return;
    setIsScanningLan(true);
    try {
      const found = await scanFn();
      const normalizedFound = Array.isArray(found) ? found : [];
      setDiscoveredServers(normalizedFound);
      discoveredCallbackRef.current?.(normalizedFound);
    } catch {
      // LAN broadcast failures shouldn't clutter manual Server URL entry.
    } finally {
      setIsScanningLan(false);
    }
  }, []);

  useEffect(() => {
    if (!hasLanDiscovery) return;
    void runLanScan();
  }, [hasLanDiscovery, runLanScan]);

  async function handleSelectLanServer(item: LanDiscoveredServer) {
    if (controlsDisabled) return;
    setUrlError(null);
    setSaveFeedback(null);
    setServerInput(item.url);

    setIsTesting(true);
    try {
      const result = await testServerHealth(item.url);
      updateHealthResult(result);
      if (!onSwitchServerUrl && result.ok) {
        try {
          const persisted = setApiBaseUrl(item.url);
          setSavedUrl(persisted);
          onActiveUrlChange?.(persisted);
          setSaveFeedback('Connected');
        } catch {
          // Keep selected input even if storage is unavailable.
        }
      }
    } finally {
      setIsTesting(false);
    }
  }

  async function handleTest() {
    if (controlsDisabled) return;
    setUrlError(null);
    setSaveFeedback(null);
    setIsTesting(true);
    try {
      const result = await testServerHealth(serverInput);
      updateHealthResult(result);
    } finally {
      setIsTesting(false);
    }
  }

  async function handleSave(event?: FormEvent<HTMLFormElement>) {
    event?.preventDefault();
    if (controlsDisabled) return;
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

    if (onSwitchServerUrl && normalized !== savedUrl) {
      setIsSaving(true);
      try {
        await onSwitchServerUrl(normalized);
      } finally {
        setIsSaving(false);
      }
      return;
    }

    try {
      const persisted = setApiBaseUrl(normalized);
      setSavedUrl(persisted);
      setServerInput(persisted);
      onActiveUrlChange?.(persisted);
      setSaveFeedback('Saved');
    } catch (error) {
      setUrlError(
        error instanceof Error ? error.message : 'Unable to save server URL.',
      );
    }
  }

  async function handleReset() {
    if (controlsDisabled) return;
    setUrlError(null);
    setSaveFeedback(null);
    updateHealthResult(null);

    if (onSwitchServerUrl && savedUrl !== DEFAULT_API_BASE_URL) {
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
    onActiveUrlChange?.(restored);
    setSaveFeedback('Default restored');
  }

  const statusPill = healthResult ? (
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
  ) : null;

  const urlInput = (
    <input
      id={inputId}
      type="url"
      placeholder="http://100.x.y.z:8000"
      value={serverInput}
      disabled={controlsDisabled}
      onChange={(e) => {
        setServerInput(e.target.value);
        setUrlError(null);
        setSaveFeedback(null);
        updateHealthResult(null);
      }}
      className={`field-input mono-data${urlError ? ' has-error' : ''}`}
    />
  );

  const discoveryRow =
    hasLanDiscovery || discoveredServers.length > 0 ? (
      <div className="lan-discovery-row">
        {discoveredServers.map((item) => (
          <button
            key={`${item.ip}:${item.port}`}
            type="button"
            className="lan-discovery-pill mono-data"
            disabled={controlsDisabled}
            onClick={() => void handleSelectLanServer(item)}
            aria-label={`Use LAN control plane ${item.ip}:${item.port}`}
          >
            <span className="meta-dot" aria-hidden="true" />
            <span>{`Found on LAN: ${item.ip}:${item.port}`}</span>
          </button>
        ))}

        {hasLanDiscovery ? (
          <button
            type="button"
            className="btn-ghost-sm lan-scan-btn"
            disabled={controlsDisabled || isScanningLan}
            onClick={() => void runLanScan()}
            aria-label="Scan LAN for control plane"
          >
            {isScanningLan ? (
              <Loader2 size={12} className="spin" aria-hidden="true" />
            ) : (
              <Radar size={12} strokeWidth={1.75} aria-hidden="true" />
            )}
            <span>{isScanningLan ? 'Scanning...' : 'Scan LAN'}</span>
          </button>
        ) : null}
      </div>
    ) : null;

  if (variant === 'drawer') {
    return (
      <div id={panelId} className="auth-server-drawer">
        <div className="auth-server-top">
          <label className="field-label" htmlFor={inputId}>
            Server URL
          </label>
          {statusPill}
        </div>

        {urlInput}
        {discoveryRow}

        {urlError ? (
          <div className="field-error" role="alert">
            {urlError}
          </div>
        ) : healthResult && !healthResult.ok && healthResult.detail ? (
          <div className="field-error" role="alert">
            {healthResult.detail}
          </div>
        ) : null}

        <div className="auth-server-actions">
          <button
            type="button"
            className="btn-secondary auth-server-btn"
            disabled={controlsDisabled}
            onClick={() => void handleTest()}
          >
            {isTesting ? (
              <>
                <Loader2 size={13} className="spin" aria-hidden="true" />
                <span>Testing</span>
              </>
            ) : (
              <span>Test</span>
            )}
          </button>
          <button
            type="button"
            className="btn-indigo-sm auth-server-btn"
            disabled={controlsDisabled}
            onClick={() => void handleSave()}
          >
            Save
          </button>
          <button
            type="button"
            className="btn-ghost-sm auth-server-btn"
            disabled={controlsDisabled}
            onClick={() => void handleReset()}
          >
            Reset
          </button>
        </div>
      </div>
    );
  }

  return (
    <>
      <div className="panel-header">
        <div className="panel-title-group">
          <Server size={15} strokeWidth={1.75} aria-hidden="true" />
          <h2 className="panel-title">Control Plane</h2>
        </div>
        {statusPill}
      </div>

      <form
        className="settings-cp-form"
        onSubmit={(e) => void handleSave(e)}
        noValidate
      >
        <div className="field-group">
          <label className="field-label" htmlFor={inputId}>
            Server URL
          </label>
          {urlInput}
        </div>

        {discoveryRow}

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
            disabled={controlsDisabled}
            onClick={() => void handleTest()}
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
            disabled={controlsDisabled}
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
            disabled={controlsDisabled}
            onClick={() => void handleReset()}
          >
            <RotateCcw size={13} strokeWidth={1.75} aria-hidden="true" />
            <span>Reset</span>
          </button>
        </div>
      </form>
    </>
  );
}
