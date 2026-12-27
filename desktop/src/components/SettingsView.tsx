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
  Wrench,
  X,
} from 'lucide-react';
import { authAndPeersApi } from '../services/authAndPeersApi';
import { useServerConnection } from '../sync/serverConnectionStore';
import type { LocalWorkerSummary, User } from '../types/aether';
import { getErrorMessage } from '../utils/errors';
import { buildHardwarePills } from '../utils/format';
import {
  describeDdpHostKind,
  formatHostDisplay,
  isLoopbackHost,
  isNonLoopbackUrlHost,
  type DdpHostKind,
} from '../utils/serverUrl';
import type { ManagedWorkerStatus } from '../vite-env';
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

const DDP_HOST_KIND_LABEL: Record<DdpHostKind, string> = {
  lan: 'LAN IP',
  mesh: 'Mesh IP',
  loopback: 'Loopback',
  remote: 'Remote',
  auto: 'auto',
};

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
  const { savedUrl, healthResult, discoveredServers: discoveredLanServers } =
    useServerConnection();

  const [isEditingName, setIsEditingName] = useState(false);
  const [nameInput, setNameInput] = useState(user.name);
  const [nameError, setNameError] = useState<string | null>(null);
  const [nameSavedBadge, setNameSavedBadge] = useState(false);
  const [isSavingName, setIsSavingName] = useState(false);
  const [showAdvanced, setShowAdvanced] = useState(false);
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
      const updated = await authAndPeersApi.updateProfileName(trimmed);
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
      setNameError(getErrorMessage(error, 'Unable to update display name.'));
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
  const hasDesktopWorkerBridge = Boolean(
    onStartManagedWorker || onStopManagedWorker,
  );
  const canLaunchLocally =
    hasDesktopWorkerBridge && managedWorkerStatus?.supported !== false;
  const isManagedRunning = Boolean(
    managedWorkerStatus?.running || managedWorkerStatus?.state === 'starting',
  );

  let managedBadgeLabel = 'Stopped';
  let managedBadgeTone: 'is-sage' | 'is-amber' | 'is-crimson' | 'is-neutral' =
    'is-neutral';
  if (!canLaunchLocally) {
    managedBadgeLabel = 'CLI only';
  } else if (managedWorkerStatus?.state === 'starting') {
    managedBadgeLabel = 'Starting...';
    managedBadgeTone = 'is-amber';
  } else if (managedWorkerStatus?.running) {
    managedBadgeLabel = 'Running';
    managedBadgeTone = 'is-sage';
  } else if (managedWorkerStatus?.state === 'error') {
    managedBadgeLabel = 'Error';
    managedBadgeTone = 'is-crimson';
  }

  const headerDotClass = healthResult
    ? healthResult.ok
      ? 'meta-dot'
      : 'meta-dot is-error'
    : 'meta-dot';

  const headerLabel = showAdvanced
    ? healthResult
      ? healthResult.ok
        ? `${formatHostDisplay(savedUrl)} · ${healthResult.latencyMs} ms`
        : `${formatHostDisplay(savedUrl)} · Unreachable`
      : formatHostDisplay(savedUrl)
    : healthResult && !healthResult.ok
      ? 'Offline'
      : 'Connected';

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
          <span className={showAdvanced ? 'mono-data' : undefined}>{headerLabel}</span>
        </div>
      }
    >
      <div className="settings-modal-body">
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
              <h2 className="panel-title">Local GPU Worker</h2>
              <span className={`status-badge ${managedBadgeTone}`}>
                {managedBadgeLabel}
              </span>
            </div>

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
          </div>

          <p className="settings-worker-summary">
            {localWorker
              ? `Ready to share ${localWorker.worker_name} with trusted friends.`
              : canLaunchLocally
                ? 'Start the local GPU worker to share compute with friends you approve.'
                : 'Managed GPU workers are available in the desktop app.'}
          </p>

          {hardwarePills.length > 0 ? (
            <div
              className="hardware-pills-row mono-data"
              aria-label="Local GPU hardware and runtime telemetry"
            >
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
        </section>

        <section
          className="settings-modal-section settings-advanced-section"
          aria-label="Advanced and developer settings"
        >
          <button
            type="button"
            className="settings-advanced-toggle"
            aria-expanded={showAdvanced}
            onClick={() => setShowAdvanced((prev) => !prev)}
          >
            <span className="panel-title-group">
              <Wrench size={14} strokeWidth={1.75} aria-hidden="true" />
              <span className="panel-title">Advanced / Developer</span>
            </span>
            {showAdvanced ? (
              <ChevronUp size={15} strokeWidth={1.75} aria-hidden="true" />
            ) : (
              <ChevronDown size={15} strokeWidth={1.75} aria-hidden="true" />
            )}
          </button>

          {showAdvanced ? (
            <div className="settings-advanced-body">
              <div className="settings-advanced-group">
                <ServerUrlControl
                  inputId="settings-server-url"
                  variant="settings"
                  onSwitchServerUrl={onSwitchServerUrl}
                />
              </div>

              <div className="settings-advanced-group">
                <div className="panel-title-group">
                  <Terminal size={14} strokeWidth={1.75} aria-hidden="true" />
                  <h3 className="settings-advanced-subtitle">
                    Worker Diagnostics &amp; Headless CLI
                  </h3>
                </div>

                <div className="settings-worker-meta mono-data">
                  <span>
                    {managedWorkerStatus?.running && managedWorkerStatus.pid
                      ? `Running · PID ${managedWorkerStatus.pid}`
                      : managedBadgeLabel}
                    {localWorker
                      ? ` · Registered as ${localWorker.worker_name} · DDP IP ${
                          localWorker.advertised_host ?? 'auto'
                        } (${DDP_HOST_KIND_LABEL[describeDdpHostKind(localWorker.advertised_host)]})`
                      : ''}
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
              </div>
            </div>
          ) : null}
        </section>
      </div>
    </ModalDialog>
  );
}
