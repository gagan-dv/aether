import { type SpawnOptions } from 'node:child_process';
import {
  appendCappedLogLines,
  buildHostResourceCandidates,
  createProcessLineBuffer,
  resolveFirstRegularFile,
  spawnDesktopSubprocess,
  terminateManagedChild,
  type ManagedChildProcessLike,
  type ManagedReadableStreamLike,
} from './managedSubprocess.js';

export interface SetupRunOptions {
  checkOnly?: boolean;
  image?: string;
}

export type SetupRunState =
  | 'idle'
  | 'running'
  | 'completed'
  | 'skipped_no_gpu'
  | 'cancelled'
  | 'error';

export interface SetupProgressStatus {
  supported: boolean;
  running: boolean;
  state: SetupRunState;
  step: number;
  totalSteps: number;
  percent: number;
  label: string;
  noGpuDetected: boolean;
  missingItems: string[];
  checkOnly: boolean;
  exitCode: number | null;
  error: string | null;
  recentLogs: string[];
}

export type SetupReadableStreamLike = ManagedReadableStreamLike;
export type SetupChildProcessLike = ManagedChildProcessLike;

export interface SetupHostAdapter {
  resolveScriptPath: () => string | null;
  spawnProcess: (
    command: string,
    args: string[],
    options: SpawnOptions,
  ) => SetupChildProcessLike;
  platform: NodeJS.Platform;
  stopGraceMs?: number;
}

export interface NodeSetupHostOptions {
  isPackaged: boolean;
  getAppPath: () => string;
  resourcesPath?: string;
  fallbackDir?: string;
  cwd?: () => string;
  platform?: NodeJS.Platform;
}

const MAX_LOG_LINES = 40;
const DEFAULT_STOP_GRACE_MS = 4000;
const IMAGE_REF_PATTERN = /^[a-zA-Z0-9][a-zA-Z0-9._/:@-]{0,255}$/;
const STEP_LINE_PATTERN = /^\[STEP\s+(\d+)\/(\d+)\]\s*(.+)$/;
const PROGRESS_LINE_PATTERN = /^\[PROGRESS\s+(\d+)%\]\s*(.+)$/;
const NO_GPU_LINE_PATTERN = /^\[NO_GPU\]\s*(.+)$/;
const CHECK_MISSING_PATTERN = /^\[CHECK_MISSING\]\s*(.+)$/;
const CHECK_OK_PATTERN = /^\[CHECK_OK\]\s*(.+)$/;
const ERROR_LINE_PATTERN = /^\[ERROR\]\s*(.+)$/;

export interface ParsedSetupLine {
  step?: number;
  totalSteps?: number;
  percent?: number;
  label?: string;
  noGpuDetected?: boolean;
  missingItem?: string;
  okItem?: string;
  errorMessage?: string;
}

/**
 * Parses structured progress/status lines emitted by scripts/setup-worker.sh.
 */
export function parseSetupProgressLine(rawLine: string): ParsedSetupLine {
  const line = rawLine.trim();
  if (!line) return {};

  const stepMatch = STEP_LINE_PATTERN.exec(line);
  if (stepMatch) {
    return {
      step: Number.parseInt(stepMatch[1], 10),
      totalSteps: Math.max(1, Number.parseInt(stepMatch[2], 10)),
      label: stepMatch[3].trim(),
    };
  }

  const progressMatch = PROGRESS_LINE_PATTERN.exec(line);
  if (progressMatch) {
    const rawPct = Number.parseInt(progressMatch[1], 10);
    return {
      percent: Math.max(0, Math.min(100, rawPct)),
      label: progressMatch[2].trim(),
    };
  }

  const noGpuMatch = NO_GPU_LINE_PATTERN.exec(line);
  if (noGpuMatch) {
    return {
      noGpuDetected: true,
      label: noGpuMatch[1].trim(),
    };
  }

  const missingMatch = CHECK_MISSING_PATTERN.exec(line);
  if (missingMatch) {
    return { missingItem: missingMatch[1].trim() };
  }

  const okMatch = CHECK_OK_PATTERN.exec(line);
  if (okMatch) {
    return { okItem: okMatch[1].trim() };
  }

  const errMatch = ERROR_LINE_PATTERN.exec(line);
  if (errMatch) {
    return { errorMessage: errMatch[1].trim() };
  }

  return {};
}

/**
 * Validates IPC options strictly to prevent flag injection or invalid image references.
 */
export function validateSetupOptions(options?: SetupRunOptions): {
  checkOnly: boolean;
  image?: string;
} {
  if (options === undefined || options === null) {
    return { checkOnly: false };
  }
  if (typeof options !== 'object' || Array.isArray(options)) {
    throw new Error('Invalid setup options payload.');
  }
  const checkOnly = Boolean(options.checkOnly);
  if (options.image === undefined || options.image === null || options.image === '') {
    return { checkOnly };
  }
  if (typeof options.image !== 'string') {
    throw new Error('Trainer image must be a string.');
  }
  const cleaned = options.image.trim();
  if (!cleaned) {
    return { checkOnly };
  }
  if (!IMAGE_REF_PATTERN.test(cleaned)) {
    throw new Error('Invalid trainer image reference.');
  }
  return { checkOnly, image: cleaned };
}

/**
 * Resolves the allowlisted setup-worker.sh path without trusting renderer input.
 */
export function createNodeSetupHostAdapter(
  options: NodeSetupHostOptions,
): SetupHostAdapter {
  const platform = options.platform ?? process.platform;

  return {
    platform,
    spawnProcess: (command, args, spawnOptions) =>
      spawnDesktopSubprocess(command, args, spawnOptions),
    resolveScriptPath: () => {
      if (platform !== 'linux') {
        return null;
      }
      const candidates = buildHostResourceCandidates(
        options,
        ['scripts', 'setup-worker.sh'],
        { packagedFallbacks: ['/opt/Aether/resources/scripts/setup-worker.sh'] },
      );
      return resolveFirstRegularFile(candidates, 'setup-worker.sh');
    },
  };
}

function buildInitialStatus(supported: boolean): SetupProgressStatus {
  return {
    supported,
    running: false,
    state: 'idle',
    step: 0,
    totalSteps: 5,
    percent: 0,
    label: '',
    noGpuDetected: false,
    missingItems: [],
    checkOnly: false,
    exitCode: null,
    error: null,
    recentLogs: [],
  };
}

export class WorkerSetupRunner {
  private readonly host: SetupHostAdapter;
  private readonly stopGraceMs: number;
  private child: SetupChildProcessLike | null = null;
  private status: SetupProgressStatus;
  private lastErrorLine: string | null = null;
  private cancelRequested = false;
  private stopPromise: Promise<SetupProgressStatus> | null = null;
  private listeners = new Set<(status: SetupProgressStatus) => void>();

  constructor(host: SetupHostAdapter) {
    this.host = host;
    this.stopGraceMs = host.stopGraceMs ?? DEFAULT_STOP_GRACE_MS;
    this.status = buildInitialStatus(host.resolveScriptPath() !== null);
  }

  hasActiveProcess(): boolean {
    return this.child !== null || this.stopPromise !== null;
  }

  onProgress(listener: (status: SetupProgressStatus) => void): () => void {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  }

  getStatus(): SetupProgressStatus {
    const supported = this.host.resolveScriptPath() !== null;
    return {
      ...this.status,
      supported,
      missingItems: [...this.status.missingItems],
      recentLogs: [...this.status.recentLogs],
    };
  }

  private emit(): void {
    const snapshot = this.getStatus();
    for (const listener of this.listeners) {
      listener(snapshot);
    }
  }

  private applyLine(rawLine: string): void {
    const trimmed = rawLine.trimEnd();
    if (!trimmed) return;

    this.status.recentLogs = appendCappedLogLines(
      this.status.recentLogs,
      [trimmed],
      MAX_LOG_LINES,
    );

    const parsed = parseSetupProgressLine(trimmed);
    if (parsed.step !== undefined) {
      this.status.step = parsed.step;
    }
    if (parsed.totalSteps !== undefined) {
      this.status.totalSteps = parsed.totalSteps;
    }
    if (parsed.percent !== undefined) {
      this.status.percent = parsed.percent;
    }
    if (parsed.label) {
      this.status.label = parsed.label;
    }
    if (parsed.noGpuDetected) {
      this.status.noGpuDetected = true;
    }
    if (parsed.missingItem && !this.status.missingItems.includes(parsed.missingItem)) {
      this.status.missingItems = [...this.status.missingItems, parsed.missingItem];
    }
    if (parsed.okItem) {
      this.status.missingItems = this.status.missingItems.filter(
        (item) => item !== parsed.okItem,
      );
    }
    if (parsed.errorMessage) {
      this.lastErrorLine = parsed.errorMessage;
    }
    this.emit();
  }

  async start(rawOptions?: SetupRunOptions): Promise<SetupProgressStatus> {
    const { checkOnly, image } = validateSetupOptions(rawOptions);
    const scriptPath = this.host.resolveScriptPath();
    if (!scriptPath) {
      this.status = {
        ...buildInitialStatus(false),
        state: 'error',
        checkOnly,
        error: 'GPU setup script (scripts/setup-worker.sh) is unavailable on this platform.',
      };
      this.emit();
      return this.getStatus();
    }

    if (this.hasActiveProcess()) {
      return this.getStatus();
    }

    const scriptArgs: string[] = [];
    if (checkOnly) {
      scriptArgs.push('--check-only');
    }
    if (image) {
      scriptArgs.push('--image', image);
    }

    const command = checkOnly ? 'bash' : 'pkexec';
    const args = [scriptPath, ...scriptArgs];

    this.cancelRequested = false;
    this.lastErrorLine = null;
    this.status = {
      supported: true,
      running: true,
      state: 'running',
      step: 0,
      totalSteps: 5,
      percent: 0,
      label: checkOnly ? 'Checking GPU prerequisites...' : 'Requesting administrator approval...',
      noGpuDetected: false,
      missingItems: [],
      checkOnly,
      exitCode: null,
      error: null,
      recentLogs: [],
    };
    this.emit();

    const child = this.host.spawnProcess(command, args, {
      shell: false,
      stdio: ['ignore', 'pipe', 'pipe'],
      windowsHide: true,
    });
    this.child = child;

    const lineBuffer = createProcessLineBuffer({
      isActive: () => this.child === child,
      onLine: (line) => this.applyLine(line),
    });
    lineBuffer.attach(child);

    child.once('error', (err) => {
      if (this.child !== child) return;
      lineBuffer.flush();
      this.child = null;
      this.status.running = false;
      this.status.state = 'error';
      this.status.error =
        command === 'pkexec'
          ? `Unable to launch administrator prompt (pkexec): ${err.message}`
          : `Unable to run setup check: ${err.message}`;
      this.emit();
    });

    child.on('exit', (code) => {
      if (this.child !== child) return;
      lineBuffer.flush();
      this.child = null;
      this.status.running = false;
      this.status.exitCode = code;

      if (this.cancelRequested) {
        this.status.state = 'cancelled';
        this.status.label = 'Setup cancelled.';
        this.status.error = null;
      } else if (code === 0) {
        if (this.status.noGpuDetected) {
          this.status.state = 'skipped_no_gpu';
          this.status.percent = 100;
          this.status.error = null;
        } else {
          this.status.state = 'completed';
          this.status.percent = 100;
          this.status.error = null;
        }
      } else if (command === 'pkexec' && code === 126) {
        this.status.state = 'cancelled';
        this.status.label = 'Administrator authentication cancelled.';
        this.status.error = 'Administrator authentication was dismissed before setup could run.';
      } else if (command === 'pkexec' && code === 127) {
        this.status.state = 'error';
        this.status.error = 'Administrator authorization failed or pkexec is unavailable.';
      } else {
        this.status.state = 'error';
        this.status.error =
          this.lastErrorLine ||
          this.status.recentLogs[this.status.recentLogs.length - 1] ||
          `Setup exited with status ${code ?? 'unknown'}.`;
      }
      this.emit();
    });

    return this.getStatus();
  }

  async cancel(): Promise<SetupProgressStatus> {
    if (this.stopPromise) {
      return this.stopPromise;
    }
    const child = this.child;
    if (!child || child.exitCode !== null) {
      this.child = null;
      if (this.status.running) {
        this.status.running = false;
        this.status.state = 'cancelled';
        this.status.label = 'Setup cancelled.';
        this.emit();
      }
      return this.getStatus();
    }

    this.cancelRequested = true;
    const stopTask = terminateManagedChild({
      child,
      platform: this.host.platform,
      graceMs: this.stopGraceMs,
      onFinalize: () => {
        if (this.child === child) {
          this.child = null;
          this.status.running = false;
          this.status.state = 'cancelled';
          this.status.label = 'Setup cancelled.';
          this.status.error = null;
          this.emit();
        }
        if (this.stopPromise === stopTask) {
          this.stopPromise = null;
        }
        return this.getStatus();
      },
    });
    this.stopPromise = stopTask;
    return stopTask;
  }
}
