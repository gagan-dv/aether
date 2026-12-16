import { useEffect, useState, type FormEvent } from 'react';
import {
  AlertCircle,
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
import type { LocalWorkerSummary, User } from '../types/aether';
import type { ManagedWorkerStatus } from '../vite-env';
import { trackCardSpotlight } from '../utils/spotlight';
import { formatVramMb } from '../utils/format';
import { CopyIdControl } from './CopyIdControl';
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
  managedWorkerStatus = null,
  workerActionBusy = false,
  onStartManagedWorker,
  onStopManagedWorker,
  onRefreshLocalWorker,
  onSwitchServerUrl,
  onUserUpdated,
}: SettingsViewProps) {
  const [savedUrl, setSavedUrl] = useState(() => getApiBaseUrl());
  const [healthResult, setHealthResult] = useState<ServerHealthResult | null>(
    null,
  );

  const [isEditingName, setIsEditingName] = useState(false);
  const [nameInput, setNameInput] = useState(user.name);
  const [nameError, setNameError] = useState<string | null>(null);
  const [nameSavedBadge, setNameSavedBadge] = useState(false);
  const [isSavingName, setIsSavingName] = useState(false);
  const [showCliCommand, setShowCliCommand] = useState(false);

  useEffect(() => {
    if (!isEditingName) {
      setNameInput(user.name);
    }
  }, [user.name, isEditingName]);

  useEffect(() => {
    void onRefreshLocalWorker?.();
  }, [onRefreshLocalWorker]);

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
      window.setTimeout(() => setNameSavedBadge(false), 2200);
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
  const workerOnline = localWorker?.status === 'online';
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

  const hardwarePills: string[] = [];
  if (localWorker?.gpu_name) {
    hardwarePills.push(localWorker.gpu_name);
  }
  if (localWorker?.total_vram_mb && localWorker.total_vram_mb > 0) {
    const freeText =
      localWorker.available_vram_mb !== null &&
      localWorker.available_vram_mb !== undefined
        ? `${formatVramMb(localWorker.available_vram_mb)} free / `
        : '';
    hardwarePills.push(`${freeText}${formatVramMb(localWorker.total_vram_mb)}`);
  }
  if (localWorker?.compute_capability) {
    hardwarePills.push(`CC ${localWorker.compute_capability}`);
  }
  if (localWorker?.driver_version) {
    hardwarePills.push(`Driver ${localWorker.driver_version}`);
  }
  if (localWorker?.cuda_version) {
    hardwarePills.push(localWorker.cuda_version);
  }
  if (localWorker?.pytorch_version) {
    hardwarePills.push(`PyTorch ${localWorker.pytorch_version}`);
  }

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
        <div className="settings-bento-top">
          <section
            className="panel-card bento-card settings-card"
            onMouseMove={trackCardSpotlight}
            aria-label="Control Plane configuration"
          >
            <ServerUrlControl
              inputId="settings-server-url"
              variant="settings"
              onActiveUrlChange={setSavedUrl}
              onHealthResultChange={setHealthResult}
              onSwitchServerUrl={onSwitchServerUrl}
            />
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
    </main>
  );
}
