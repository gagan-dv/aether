import { type SpawnOptions } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {
  appendCappedLogLines,
  buildHostResourceCandidates,
  createProcessLineBuffer,
  spawnDesktopSubprocess,
  terminateManagedChild,
  type ManagedChildProcessLike,
} from './managedSubprocess.js';

export interface WorkerStartOptions {
  apiUrl: string;
  accessToken: string;
}

export interface ManagedWorkerStatus {
  supported: boolean;
  running: boolean;
  state: 'stopped' | 'starting' | 'running' | 'error';
  pid: number | null;
  apiUrl: string | null;
  startedAt: string | null;
  exitCode: number | null;
  error: string | null;
  recentLogs: string[];
}

export interface WorkerRuntimePaths {
  workerDir: string;
  agentScript: string;
  pythonBin: string;
}

export type { ManagedReadableStreamLike as ReadableStreamLike } from './managedSubprocess.js';

export interface ChildProcessLike extends ManagedChildProcessLike {
  killed: boolean;
}

export interface WorkerHostAdapter {
  resolveWorkerPaths: () => WorkerRuntimePaths | null;
  spawnProcess: (
    command: string,
    args: string[],
    options: SpawnOptions,
  ) => ChildProcessLike;
  env: NodeJS.ProcessEnv;
  platform: NodeJS.Platform;
  now: () => string;
  startupSettleMs?: number;
  stopGraceMs?: number;
}

const MAX_LOG_LINES = 30;
const DEFAULT_STARTUP_SETTLE_MS = 350;
const DEFAULT_STOP_GRACE_MS = 4000;

export interface NodeWorkerHostOptions {
  isPackaged?: boolean;
  getAppPath: () => string;
  resourcesPath?: string;
  env?: NodeJS.ProcessEnv;
  platform?: NodeJS.Platform;
  cwd?: () => string;
  fallbackDir?: string;
}

/**
 * Creates the default filesystem/child_process adapter without importing Electron directly.
 */
export function createNodeWorkerHostAdapter(
  options: NodeWorkerHostOptions,
): WorkerHostAdapter {
  const env = options.env ?? process.env;
  const platform = options.platform ?? process.platform;

  return {
    env,
    platform,
    now: () => new Date().toISOString(),
    spawnProcess: (command, args, spawnOptions) =>
      spawnDesktopSubprocess(command, args, spawnOptions),
    resolveWorkerPaths: () => {
      const candidates = buildHostResourceCandidates(options, ['worker'], {
        includeAppPathDirect: true,
        includeResourcesInDev: true,
      });

      for (const dir of candidates) {
        const agentScript = path.join(dir, 'agent.py');
        if (!fs.existsSync(agentScript)) {
          continue;
        }
        const envPython = env.AETHER_PYTHON?.trim();
        let pythonBin = platform === 'win32' ? 'python' : 'python3';
        if (envPython) {
          pythonBin = envPython;
        } else {
          const homeDir = env.HOME?.trim() || os.homedir();
          const pythonCandidates =
            platform === 'win32'
              ? [path.join(dir, '.venv', 'Scripts', 'python.exe')]
              : options.isPackaged
                ? [
                    path.join(dir, '.venv', 'bin', 'python'),
                    '/opt/Aether/resources/worker/.venv/bin/python',
                    path.join(homeDir, '.local', 'share', 'aether', 'worker-venv', 'bin', 'python'),
                  ]
                : [
                    path.join(dir, '.venv', 'bin', 'python'),
                    path.join(dir, '.venv', 'bin', 'python3'),
                  ];
          const foundPython = pythonCandidates.find((candidate) => fs.existsSync(candidate));
          if (foundPython) {
            pythonBin = foundPython;
          }
        }

        return { workerDir: dir, agentScript, pythonBin };
      }
      return null;
    },
  };
}

function validateStartOptions(options: WorkerStartOptions): {
  apiUrl: string;
  accessToken: string;
} {
  if (!options || typeof options.apiUrl !== 'string' || typeof options.accessToken !== 'string') {
    throw new Error('apiUrl and accessToken are required to start the local worker.');
  }
  const rawUrl = options.apiUrl.trim().replace(/\/+$/, '');
  const parsed = new URL(rawUrl);
  if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
    throw new Error('Worker apiUrl must start with http:// or https://.');
  }
  if (!parsed.hostname) {
    throw new Error('Worker apiUrl must include a hostname or IP address.');
  }
  if (parsed.search || parsed.hash) {
    throw new Error('Worker apiUrl must not include query parameters or fragments.');
  }
  const token = options.accessToken.trim();
  if (!token || token.length > 4096 || /[\r\n\0]/.test(token)) {
    throw new Error('Invalid accessToken provided to local worker.');
  }
  return { apiUrl: parsed.toString().replace(/\/+$/, ''), accessToken: token };
}

export class ManagedWorkerController {
  private readonly host: WorkerHostAdapter;
  private readonly startupSettleMs: number;
  private readonly stopGraceMs: number;
  private child: ChildProcessLike | null = null;
  private state: ManagedWorkerStatus['state'] = 'stopped';
  private apiUrl: string | null = null;
  private startedAt: string | null = null;
  private exitCode: number | null = null;
  private error: string | null = null;
  private recentLogs: string[] = [];
  private activeRedactedTokens: Set<string> = new Set();
  private stoppingIntentional = false;
  private stopPromise: Promise<ManagedWorkerStatus> | null = null;
  private opQueue: Promise<unknown> = Promise.resolve();

  constructor(host: WorkerHostAdapter) {
    this.host = host;
    this.startupSettleMs = host.startupSettleMs ?? DEFAULT_STARTUP_SETTLE_MS;
    this.stopGraceMs = host.stopGraceMs ?? DEFAULT_STOP_GRACE_MS;
  }

  private enqueueOp<T>(fn: () => Promise<T>): Promise<T> {
    const next = this.opQueue.then(fn, fn);
    this.opQueue = next.then(
      () => undefined,
      () => undefined,
    );
    return next;
  }

  isRunning(): boolean {
    return this.child !== null && this.child.exitCode === null;
  }

  hasActiveProcess(): boolean {
    return this.child !== null || this.stopPromise !== null;
  }

  getStatus(): ManagedWorkerStatus {
    const paths = this.host.resolveWorkerPaths();
    return {
      supported: paths !== null,
      running: this.isRunning(),
      state: this.state,
      pid: this.isRunning() ? (this.child?.pid ?? null) : null,
      apiUrl: this.apiUrl,
      startedAt: this.startedAt,
      exitCode: this.exitCode,
      error: this.error,
      recentLogs: [...this.recentLogs],
    };
  }

  private pushLogLine(rawLine: string, redactedTokens: ReadonlySet<string>): void {
    let sanitized = rawLine;
    for (const token of redactedTokens) {
      if (token) {
        sanitized = sanitized.split(token).join('[REDACTED]');
      }
    }
    const cleaned = sanitized.trimEnd();
    if (!cleaned) return;
    this.recentLogs = appendCappedLogLines(this.recentLogs, [cleaned], MAX_LOG_LINES);
  }

  private clearActiveChildState(child: ChildProcessLike): void {
    if (this.child !== child) return;
    this.child = null;
    this.activeRedactedTokens = new Set();
  }

  start(rawOptions: WorkerStartOptions): Promise<ManagedWorkerStatus> {
    return this.enqueueOp(() => this.startInternal(rawOptions));
  }

  stop(): Promise<ManagedWorkerStatus> {
    return this.enqueueOp(() => this.stopInternal());
  }

  private async startInternal(
    rawOptions: WorkerStartOptions,
  ): Promise<ManagedWorkerStatus> {
    const { apiUrl, accessToken } = validateStartOptions(rawOptions);
    const runtime = this.host.resolveWorkerPaths();
    if (!runtime) {
      if (!this.hasActiveProcess()) {
        this.state = 'error';
        this.error = 'Local worker script (worker/agent.py) not found.';
      }
      return this.getStatus();
    }

    if (this.isRunning() && this.apiUrl === apiUrl) {
      this.activeRedactedTokens.add(accessToken);
      return this.getStatus();
    }
    if (this.child !== null || this.stopPromise !== null) {
      await this.stopInternal();
    }

    const redactedTokens = new Set<string>([accessToken]);
    this.stoppingIntentional = false;
    this.state = 'starting';
    this.apiUrl = apiUrl;
    this.startedAt = this.host.now();
    this.exitCode = null;
    this.error = null;
    this.recentLogs = [];
    this.activeRedactedTokens = redactedTokens;

    const child = this.host.spawnProcess(
      runtime.pythonBin,
      ['-u', runtime.agentScript, '--api-url', apiUrl],
      {
        cwd: runtime.workerDir,
        env: {
          ...this.host.env,
          PYTHONUNBUFFERED: '1',
          AETHER_API_URL: apiUrl,
          AETHER_ACCESS_TOKEN: accessToken,
        },
        stdio: ['ignore', 'pipe', 'pipe'],
        windowsHide: true,
      },
    );
    this.child = child;

    const lineBuffer = createProcessLineBuffer({
      isActive: () => this.child === child,
      onLine: (line) => this.pushLogLine(line, redactedTokens),
    });
    lineBuffer.attach(child);

    await new Promise<void>((resolve) => {
      let settled = false;
      const done = () => {
        if (!settled) {
          settled = true;
          clearTimeout(timer);
          resolve();
        }
      };

      const timer = setTimeout(() => {
        if (this.child === child && child.exitCode === null) {
          this.state = 'running';
        }
        done();
      }, this.startupSettleMs);

      child.once('error', (err) => {
        if (this.child !== child) {
          done();
          return;
        }
        lineBuffer.flush();
        this.clearActiveChildState(child);
        this.state = 'error';
        this.error = `Unable to launch Python worker (${runtime.pythonBin}): ${err.message}`;
        done();
      });

      child.on('exit', (code) => {
        if (this.child !== child) {
          done();
          return;
        }
        lineBuffer.flush();
        const wasIntentional = this.stoppingIntentional;
        this.clearActiveChildState(child);
        this.exitCode = code;
        if (wasIntentional) {
          this.state = 'stopped';
          this.error = null;
        } else if (code !== 0) {
          this.state = 'error';
          const tailMsg = this.recentLogs[this.recentLogs.length - 1];
          this.error =
            code === 3
              ? 'Docker group permission pending — log out and back in once, then click Start Worker.'
              : tailMsg || `Worker exited unexpectedly with status ${code ?? 'unknown'}.`;
        } else {
          this.state = 'stopped';
        }
        done();
      });
    });

    return this.getStatus();
  }

  private async stopInternal(): Promise<ManagedWorkerStatus> {
    if (this.stopPromise) {
      return this.stopPromise;
    }
    const child = this.child;
    if (!child || child.exitCode !== null) {
      if (child) {
        this.clearActiveChildState(child);
      } else {
        this.activeRedactedTokens = new Set();
      }
      this.state = 'stopped';
      this.error = null;
      return this.getStatus();
    }

    this.stoppingIntentional = true;
    const stopTask = terminateManagedChild({
      child,
      platform: this.host.platform,
      graceMs: this.stopGraceMs,
      onFinalize: () => {
        if (this.child === child) {
          this.clearActiveChildState(child);
          this.state = 'stopped';
          this.error = null;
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
