import { useEffect, useRef, useState, type FormEvent } from 'react';
import {
  AlertCircle,
  AlertTriangle,
  Check,
  ChevronDown,
  ChevronUp,
  Cpu,
  Loader2,
  Pencil,
  Play,
  ShieldCheck,
  Square,
  Terminal,
  X,
} from 'lucide-react';
import {
  ApiError,
  api,
  getApiBaseUrl,
  type ServerHealthResult,
} from '../services/api';
import { isLoopbackHost } from '../services/config';
import type { LocalWorkerSummary, User } from '../types/aether';
import type { LanDiscoveredServer, ManagedWorkerStatus } from '../vite-env';
import { buildHardwarePills } from '../utils/format';
import { CopyIdControl } from './CopyIdControl';
import { ModalDialog } from './ModalDialog';
import { ServerUrlControl } from './ServerUrlControl';

interface SettingsViewProps {
  user: User;
  localWorker: LocalWorkerSummary | null;
  managedWorkerStatus?: ManagedWorkerStatus | null;
  workerActionBusy?: boolean;
  onStartManagedWorker?: () => Promise<void>;
  onStopManagedWorker?: () => Promise<void>;
  onRefreshLocalWorker?: () => Promise<void>;
  onSwitchServerUrl: (nextUrl: string | null) => Promise<void>;
  onUserUpdated?: (user: User) => void;
  onClose: () => void;
}

function formatHostDisplay(url: string): string {
  try {
    return new URL(url).host;
  } catch {
    return url;
  }
}

function isNonLoopbackUrlHost(url: string): boolean {
  try {
    const { hostname } = new URL(url);
    return Boolean(hostname) && !isLoopbackHost(hostname);
  } catch {
    return false;
  }
}

export function SettingsView({
  user,
  localWorker,
  managedWorkerStatus = null,
  workerActionBusy = false,
  onStartManagedWorker,
  onStopManagedWorker,
  onRefreshLocalWorker,
  onSwitchServerUrl,
  onUserUpdated,
  onClose,
}: SettingsViewProps) {
  const [savedUrl, setSavedUrl] = useState(() => getApiBaseUrl());
  const [healthResult, setHealthResult] = useState<ServerHealthResult | null>(
    null,
  );
  const [discoveredLanServers, setDiscoveredLanServers] = useState<
    LanDiscoveredServer[]
  >([]);

  const [isEditingName, setIsEditingName] = useState(false);
  const [nameInput, setNameInput] = useState(user.name);
  const [nameError, setNameError] = useState<string | null>(null);
  const [nameSavedBadge, setNameSavedBadge] = useState(false);
  const [isSavingName, setIsSavingName] = useState(false);
  const [showCliCommand, setShowCliCommand] = useState(false);
  const nameBadgeTimerRef = useRef<number | null>(null);

  useEffect(() => {
    if (!isEditingName) {
      setNameInput(user.name);
    }
  }, [user.name, isEditingName]);

  useEffect(() => {
    void onRefreshLocalWorker?.();
  }, [onRefreshLocalWorker]);

  useEffect(() => {
    return () => {
      if (nameBadgeTimerRef.current !== null) {
        window.clearTimeout(nameBadgeTimerRef.current);
        nameBadgeTimerRef.current = null;
      }
    };
  }, []);

  async function handleNameSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (isSavingName) return;
    const trimmed = nameInput.trim();
    if (!trimmed) {
      setNameError('Display name cannot be empty.');
      return;
    }
    if (trimmed.length > 120) {
      setNameError('Display name must be at most 120 characters.');
      return;
    }
    if (trimmed === user.name) {
      setNameError(null);
      setIsEditingName(false);
      return;
    }

    setNameError(null);
    setIsSavingName(true);
    try {
      const updated = await api.updateProfileName(trimmed);
      onUserUpdated?.(updated);
      setIsEditingName(false);
      setNameSavedBadge(true);
      if (nameBadgeTimerRef.current !== null) {
        window.clearTimeout(nameBadgeTimerRef.current);
      }
      nameBadgeTimerRef.current = window.setTimeout(() => {
        nameBadgeTimerRef.current = null;
        setNameSavedBadge(false);
      }, 2200);
    } catch (error) {
      setNameError(
        error instanceof ApiError
          ? error.message
          : 'Unable to update display name.',
      );
    } finally {
      setIsSavingName(false);
    }
  }

  const launchCommand = `python agent.py --api-url ${savedUrl} --email ${user.email}`;
  const hasLanServerDetected =
    isNonLoopbackUrlHost(savedUrl) ||
    discoveredLanServers.some((server) => Boolean(server.ip) && !isLoopbackHost(server.ip));
  const showLoopbackDdpWarning = Boolean(
    localWorker &&
      isLoopbackHost(localWorker.advertised_host) &&
      hasLanServerDetected,
  );
  const hasDesktopWorkerBridge =
    typeof window !== 'undefined' &&
    Boolean(window.aetherWorker || onStartManagedWorker || onStopManagedWorker);
  const canLaunchLocally =
    hasDesktopWorkerBridge && managedWorkerStatus?.supported !== false;
  const isManagedRunning = Boolean(
    managedWorkerStatus?.running || managedWorkerStatus?.state === 'starting',
  );

  let managedBadgeLabel = 'Stopped';
  let managedBadgeTone: 'is-sage' | 'is-amber' | 'is-crimson' | 'is-neutral' =
    'is-neutral';
  if (!canLaunchLocally) {
    managedBadgeLabel = 'Headless CLI';
  } else if (managedWorkerStatus?.state === 'starting') {
    managedBadgeLabel = 'Starting...';
    managedBadgeTone = 'is-amber';
  } else if (managedWorkerStatus?.running) {
    managedBadgeLabel = managedWorkerStatus.pid
      ? `Running · PID ${managedWorkerStatus.pid}`
      : 'Running';
    managedBadgeTone = 'is-sage';
  } else if (managedWorkerStatus?.state === 'error') {
    managedBadgeLabel = 'Error';
    managedBadgeTone = 'is-crimson';
  }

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

  const hardwarePills = buildHardwarePills(localWorker, {
    includeGpuAndVram: true,
  });

  return (
    <ModalDialog
      title="Settings"
      titleId="settings-modal-title"
      closeLabel="Close settings"
      onClose={onClose}
      backdropClassName="settings-modal-backdrop"
      dialogClassName="settings-modal-dialog"
      headerClassName="settings-modal-header"
      headerMeta={
        <div className="workspace-meta">
          <span className={headerDotClass} aria-hidden="true" />
          <span className="mono-data">{headerLabel}</span>
        </div>
      }
    >
      <div className="settings-modal-body">
          <section
            className="settings-modal-section"
            aria-label="Control Plane configuration"
          >
            <ServerUrlControl
              inputId="settings-server-url"
              variant="settings"
              onActiveUrlChange={setSavedUrl}
              onHealthResultChange={setHealthResult}
              onDiscoveredServersChange={setDiscoveredLanServers}
              onSwitchServerUrl={onSwitchServerUrl}
            />
          </section>

          <section
            className="settings-modal-section"
            aria-label="Operator identity"
          >
            <div className="panel-header">
              <div className="panel-title-group">
                <ShieldCheck size={15} strokeWidth={1.75} aria-hidden="true" />
                <h2 className="panel-title">Identity</h2>
              </div>
              {nameSavedBadge ? (
                <span className="status-badge is-sage">
                  <Check size={12} strokeWidth={2} aria-hidden="true" />
                  <span>Updated</span>
                </span>
              ) : null}
            </div>

            <div className="settings-identity-rows">
              <div className="settings-kv-row">
                <span className="metric-label">Name</span>
                {isEditingName ? (
                  <form
                    className="settings-name-form"
                    onSubmit={(e) => void handleNameSubmit(e)}
                    noValidate
                  >
                    <input
                      type="text"
                      aria-label="Display name"
                      className={`field-input settings-name-input${
                        nameError ? ' has-error' : ''
                      }`}
                      value={nameInput}
                      maxLength={120}
                      disabled={isSavingName}
                      onChange={(e) => {
                        setNameInput(e.target.value);
                        setNameError(null);
                      }}
                    />
                    <button
                      type="submit"
                      className="btn-indigo-sm settings-name-btn"
                      aria-label="Save display name"
                      disabled={isSavingName}
                    >
                      {isSavingName ? (
                        <Loader2 size={12} className="spin" aria-hidden="true" />
                      ) : (
                        <Check size={12} strokeWidth={2.2} aria-hidden="true" />
                      )}
                      <span>Save</span>
                    </button>
                    <button
                      type="button"
                      className="btn-ghost-sm settings-name-btn"
                      aria-label="Cancel editing display name"
                      disabled={isSavingName}
                      onClick={() => {
                        setIsEditingName(false);
                        setNameInput(user.name);
                        setNameError(null);
                      }}
                    >
                      <X size={12} strokeWidth={2} aria-hidden="true" />
                    </button>
                  </form>
                ) : (
                  <div className="settings-id-inline">
                    <span className="settings-kv-val">{user.name}</span>
                    <button
                      type="button"
                      className="btn-ghost-sm settings-edit-btn"
                      aria-label="Edit display name"
                      onClick={() => {
                        setNameInput(user.name);
                        setNameError(null);
                        setNameSavedBadge(false);
                        setIsEditingName(true);
                      }}
                    >
                      <Pencil size={12} strokeWidth={1.75} aria-hidden="true" />
                      <span>Edit</span>
                    </button>
                  </div>
                )}
              </div>

              {nameError ? (
                <div className="field-error" role="alert">
                  {nameError}
                </div>
              ) : null}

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
            </div>
          </section>

        <section
          className="settings-modal-section"
          aria-label="Local Worker Node"
        >
          <div className="panel-header">
            <div className="panel-title-group">
              <Cpu size={15} strokeWidth={1.75} aria-hidden="true" />
              <h2 className="panel-title">Local Worker Node</h2>
              <span className={`status-badge mono-data ${managedBadgeTone}`}>
                {managedBadgeLabel}
              </span>
            </div>

            <div className="panel-actions">
              {canLaunchLocally ? (
                isManagedRunning ? (
                  <button
                    type="button"
                    className="btn-danger-ghost settings-worker-action-btn"
                    disabled={workerActionBusy}
                    onClick={() => void onStopManagedWorker?.()}
                  >
                    {workerActionBusy ? (
                      <Loader2 size={13} className="spin" aria-hidden="true" />
                    ) : (
                      <Square size={12} strokeWidth={2.2} aria-hidden="true" />
                    )}
                    <span>Stop Worker</span>
                  </button>
                ) : (
                  <button
                    type="button"
                    className="btn-primary settings-worker-action-btn"
                    disabled={workerActionBusy}
                    onClick={() => void onStartManagedWorker?.()}
                  >
                    {workerActionBusy ? (
                      <Loader2 size={13} className="spin" aria-hidden="true" />
                    ) : (
                      <Play size={13} strokeWidth={2.1} aria-hidden="true" />
                    )}
                    <span>Start Worker</span>
                  </button>
                )
              ) : null}

              <button
                type="button"
                className="btn-ghost-sm settings-cli-toggle"
                aria-expanded={showCliCommand}
                onClick={() => setShowCliCommand((prev) => !prev)}
              >
                <Terminal size={12} strokeWidth={1.75} aria-hidden="true" />
                <span>Headless CLI</span>
                {showCliCommand ? (
                  <ChevronUp size={12} strokeWidth={1.75} aria-hidden="true" />
                ) : (
                  <ChevronDown size={12} strokeWidth={1.75} aria-hidden="true" />
                )}
              </button>
            </div>
          </div>

          <div className="settings-worker-meta mono-data">
            <span>
              {localWorker
                ? `Registered as ${localWorker.worker_name} · DDP IP ${
                    localWorker.advertised_host ?? 'auto'
                  }`
                : canLaunchLocally
                  ? 'Start the background GPU daemon using your signed-in session.'
                  : 'Run worker/agent.py manually on headless Linux GPU hosts.'}
            </span>
            {showLoopbackDdpWarning ? (
              <span className="settings-ddp-hint" role="note">
                <AlertTriangle size={13} strokeWidth={1.9} aria-hidden="true" />
                <span>
                  Loopback only — switch to LAN or mesh IP for multi-node DDP
                </span>
              </span>
            ) : null}
          </div>

          {hardwarePills.length > 0 ? (
            <div className="hardware-pills-row mono-data" aria-label="Local GPU hardware and runtime telemetry">
              {hardwarePills.map((label) => (
                <span key={label} className="hardware-telemetry-pill">
                  {label}
                </span>
              ))}
            </div>
          ) : null}

          {managedWorkerStatus?.error ? (
            <div className="form-alert" role="alert">
              <AlertCircle size={14} strokeWidth={1.75} aria-hidden="true" />
              <span>{managedWorkerStatus.error}</span>
            </div>
          ) : null}

          {showCliCommand ? (
            <div className="settings-cli-drawer">
              <pre className="settings-command-well mono-data">
                <code>{launchCommand}</code>
              </pre>
              <CopyIdControl
                value={launchCommand}
                variant="pill"
                idleLabel="Copy"
                labelPrefix="Copy worker launch command"
              />
            </div>
          ) : null}
        </section>
      </div>
    </ModalDialog>
  );
}
