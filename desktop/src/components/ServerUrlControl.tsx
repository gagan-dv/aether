import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import {
  AlertCircle,
  Check,
  Loader2,
  Radar,
  RotateCcw,
  Server,
} from 'lucide-react';
import { DEFAULT_API_BASE_URL, testServerHealth } from '../services/config';
import {
  resetServerUrl,
  saveServerUrl,
  setDiscoveredLanServers,
  setServerHealthResult,
  syncSavedServerUrl,
  useServerConnection,
} from '../sync/serverConnectionStore';
import { getErrorMessage } from '../utils/errors';
import {
  inferConnectionMode,
  normalizeApiBaseUrl,
  tryNormalizeApiBaseUrl,
  type ConnectionMode,
} from '../utils/serverUrl';
import type { LanDiscoveredServer } from '../vite-env';

interface ServerUrlControlProps {
  inputId: string;
  panelId?: string;
  variant: 'drawer' | 'settings';
  disabled?: boolean;
  onSwitchServerUrl?: (nextUrl: string | null) => Promise<void>;
}

/**
 * Shared Control Plane Server URL probe/save/reset + LAN discovery control backed by serverConnectionStore.
 */
export function ServerUrlControl({
  inputId,
  panelId,
  variant,
  disabled = false,
  onSwitchServerUrl,
}: ServerUrlControlProps) {
  const { savedUrl, healthResult, discoveredServers } = useServerConnection();
  const [connectionMode, setConnectionMode] = useState<ConnectionMode>(() =>
    inferConnectionMode(savedUrl),
  );
  const [serverInput, setServerInput] = useState(savedUrl);
  const [urlError, setUrlError] = useState<string | null>(null);
  const [saveFeedback, setSaveFeedback] = useState<string | null>(null);
  const [isTesting, setIsTesting] = useState(false);
  const [isSaving, setIsSaving] = useState(false);
  const [isScanningLan, setIsScanningLan] = useState(false);
  const isDirtyRef = useRef(false);
  const mountedRef = useRef(true);
  const scanSeqRef = useRef(0);
  const probeSeqRef = useRef(0);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      scanSeqRef.current += 1;
      probeSeqRef.current += 1;
    };
  }, []);

  useEffect(() => {
    const current = syncSavedServerUrl();
    if (!isDirtyRef.current) {
      setServerInput(current);
    }
  }, []);

  useEffect(() => {
    if (!isDirtyRef.current) {
      setServerInput(savedUrl);
    }
  }, [savedUrl]);

  const controlsDisabled = disabled || isTesting || isSaving;
  const hasLanDiscovery =
    typeof window !== 'undefined' && typeof window.aetherDiscovery?.scan === 'function';

  const normalizedCandidate = tryNormalizeApiBaseUrl(serverInput);
  const willSwitchHostOnSave =
    Boolean(onSwitchServerUrl) &&
    normalizedCandidate !== null &&
    normalizedCandidate !== savedUrl;

  const runLanScan = useCallback(async () => {
    const scanFn = window.aetherDiscovery?.scan;
    if (!scanFn) return;
    const seq = ++scanSeqRef.current;
    setIsScanningLan(true);
    try {
      const found = await scanFn();
      if (!mountedRef.current || seq !== scanSeqRef.current) return;
      setDiscoveredLanServers(Array.isArray(found) ? found : []);
    } catch {
      // LAN broadcast failures shouldn't clutter manual Server URL entry.
    } finally {
      if (mountedRef.current && seq === scanSeqRef.current) {
        setIsScanningLan(false);
      }
    }
  }, []);

  useEffect(() => {
    if (!hasLanDiscovery || connectionMode !== 'lan') return;
    void runLanScan();
    // Triggered on mount when defaulting to LAN; manual mode switches invoke runLanScan directly.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [hasLanDiscovery, runLanScan]);

  function handleSelectMode(nextMode: ConnectionMode) {
    if (nextMode === connectionMode) return;
    setConnectionMode(nextMode);
    if (nextMode === 'lan' && hasLanDiscovery) {
      void runLanScan();
    }
  }

  async function handleSelectLanServer(item: LanDiscoveredServer) {
    if (controlsDisabled) return;
    const seq = ++probeSeqRef.current;
    isDirtyRef.current = false;
    setUrlError(null);
    setSaveFeedback(null);
    setServerInput(item.url);

    setIsTesting(true);
    let ok = false;
    try {
      const result = await testServerHealth(item.url);
      if (!mountedRef.current || seq !== probeSeqRef.current) return;
      setServerHealthResult(result);
      ok = result.ok;
    } finally {
      if (mountedRef.current && seq === probeSeqRef.current) {
        setIsTesting(false);
      }
    }

    if (!ok || !mountedRef.current || seq !== probeSeqRef.current) {
      return;
    }

    if (onSwitchServerUrl) {
      if (item.url !== savedUrl) {
        setIsSaving(true);
        try {
          await onSwitchServerUrl(item.url);
        } catch (error) {
          if (mountedRef.current) {
            setUrlError(getErrorMessage(error, 'Unable to switch server URL.'));
          }
        } finally {
          if (mountedRef.current) {
            setIsSaving(false);
          }
        }
      }
      return;
    }

    try {
      saveServerUrl(item.url);
      setSaveFeedback('Connected');
    } catch {
      // Keep selected input even if storage is unavailable.
    }
  }

  async function handleTest() {
    if (controlsDisabled) return;
    const seq = ++probeSeqRef.current;
    setUrlError(null);
    setSaveFeedback(null);
    setIsTesting(true);
    try {
      const result = await testServerHealth(serverInput);
      if (!mountedRef.current || seq !== probeSeqRef.current) return;
      setServerHealthResult(result);
    } finally {
      if (mountedRef.current && seq === probeSeqRef.current) {
        setIsTesting(false);
      }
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
      setUrlError(getErrorMessage(error, 'Enter a valid server URL.'));
      return;
    }

    if (onSwitchServerUrl && normalized !== savedUrl) {
      setIsSaving(true);
      try {
        await onSwitchServerUrl(normalized);
        if (mountedRef.current) {
          isDirtyRef.current = false;
        }
      } catch (error) {
        if (mountedRef.current) {
          setUrlError(getErrorMessage(error, 'Unable to switch server URL.'));
        }
      } finally {
        if (mountedRef.current) {
          setIsSaving(false);
        }
      }
      return;
    }

    try {
      const persisted = saveServerUrl(normalized);
      isDirtyRef.current = false;
      setServerInput(persisted);
      setSaveFeedback('Saved');
    } catch (error) {
      setUrlError(getErrorMessage(error, 'Unable to save server URL.'));
    }
  }

  async function handleReset() {
    if (controlsDisabled) return;
    setUrlError(null);
    setSaveFeedback(null);
    setServerHealthResult(null);

    if (onSwitchServerUrl && savedUrl !== DEFAULT_API_BASE_URL) {
      setIsSaving(true);
      try {
        await onSwitchServerUrl(null);
        if (mountedRef.current) {
          isDirtyRef.current = false;
        }
      } catch (error) {
        if (mountedRef.current) {
          setUrlError(getErrorMessage(error, 'Unable to reset server URL.'));
        }
      } finally {
        if (mountedRef.current) {
          setIsSaving(false);
        }
      }
      return;
    }

    const restored = resetServerUrl();
    isDirtyRef.current = false;
    setServerInput(restored);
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

  const modeToggle = (
    <div
      className="mode-segmented-toggle connection-mode-toggle"
      role="tablist"
      aria-label="Connection mode"
    >
      <button
        type="button"
        role="tab"
        aria-selected={connectionMode === 'lan'}
        className={`mode-segment-btn${connectionMode === 'lan' ? ' is-active' : ''}`}
        disabled={controlsDisabled}
        onClick={() => handleSelectMode('lan')}
      >
        Same Wi-Fi / LAN
      </button>
      <button
        type="button"
        role="tab"
        aria-selected={connectionMode === 'remote'}
        className={`mode-segment-btn${connectionMode === 'remote' ? ' is-active' : ''}`}
        disabled={controlsDisabled}
        onClick={() => handleSelectMode('remote')}
      >
        Different Wi-Fi / Remote
      </button>
    </div>
  );

  const modeHint = (
    <p className="connection-mode-hint">
      {connectionMode === 'lan'
        ? 'Auto-discovers hosts on this Wi-Fi. Allow ports 8000/9000/29500-29699 and avoid campus Wi-Fi client isolation.'
        : 'Single-GPU jobs work over HTTPS; multi-node DDP requires Tailscale/Headscale (direct via UDP 3478 STUN, or DERP relay over TCP 443 fallback).'}
    </p>
  );

  const urlInput = (
    <input
      id={inputId}
      type="url"
      placeholder={
        connectionMode === 'lan'
          ? 'http://192.168.1.x:8000'
          : 'https://api.example.com or http://100.x.y.z:8000'
      }
      value={serverInput}
      disabled={controlsDisabled}
      onChange={(e) => {
        isDirtyRef.current = true;
        setServerInput(e.target.value);
        setUrlError(null);
        setSaveFeedback(null);
        setServerHealthResult(null);
      }}
      className={`field-input mono-data${urlError ? ' has-error' : ''}`}
    />
  );

  const discoveryRow =
    connectionMode === 'lan' && (hasLanDiscovery || discoveredServers.length > 0) ? (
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

        {modeToggle}
        {urlInput}
        {discoveryRow}
        {modeHint}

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
        {modeToggle}

        <div className="field-group">
          <label className="field-label" htmlFor={inputId}>
            Server URL
          </label>
          {urlInput}
        </div>

        {discoveryRow}
        {modeHint}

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
