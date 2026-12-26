import { spawn, type SpawnOptions } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';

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

export interface ReadableStreamLike {
  on(event: 'data', listener: (chunk: Buffer | string) => void): unknown;
}

export interface ChildProcessLike {
  pid?: number;
  exitCode: number | null;
  killed: boolean;
  stdout: ReadableStreamLike | null;
  stderr: ReadableStreamLike | null;
  once(event: 'error', listener: (err: Error) => void): unknown;
  once(event: 'exit', listener: (code: number | null) => void): unknown;
  on(event: 'exit', listener: (code: number | null) => void): unknown;
  kill(signal?: NodeJS.Signals | number): boolean;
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
  const getCwd = options.cwd ?? (() => process.cwd());
  const fallbackDir = options.fallbackDir ?? getCwd();

  return {
    env,
    platform,
    now: () => new Date().toISOString(),
    spawnProcess: (command, args, spawnOptions) =>
      spawn(command, args, spawnOptions),
    resolveWorkerPaths: () => {
      const appPath = options.getAppPath();
      const cwd = getCwd();
      const candidates = [
        path.resolve(appPath, '..', 'worker'),
        path.resolve(appPath, 'worker'),
        path.resolve(fallbackDir, '../../worker'),
        path.resolve(cwd, '..', 'worker'),
        path.resolve(cwd, 'worker'),
      ];
      if (typeof options.resourcesPath === 'string' && options.resourcesPath) {
        candidates.push(path.join(options.resourcesPath, 'worker'));
      }

      for (const dir of candidates) {
        const agentScript = path.join(dir, 'agent.py');
        if (!fs.existsSync(agentScript)) {
          continue;
        }
        const venvPython =
          platform === 'win32'
            ? path.join(dir, '.venv', 'Scripts', 'python.exe')
            : path.join(dir, '.venv', 'bin', 'python');
        const venvPython3 = path.join(dir, '.venv', 'bin', 'python3');

        const pythonBin =
          env.AETHER_PYTHON?.trim() ||
          (fs.existsSync(venvPython)
            ? venvPython
            : fs.existsSync(venvPython3)
              ? venvPython3
              : platform === 'win32'
                ? 'python'
                : 'python3');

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
  private activeToken: string | null = null;
  private stoppingIntentional = false;
  private stopPromise: Promise<ManagedWorkerStatus> | null = null;

  constructor(host: WorkerHostAdapter) {
    this.host = host;
    this.startupSettleMs = host.startupSettleMs ?? DEFAULT_STARTUP_SETTLE_MS;
    this.stopGraceMs = host.stopGraceMs ?? DEFAULT_STOP_GRACE_MS;
  }

  isRunning(): boolean {
    return this.child !== null && this.child.exitCode === null && !this.child.killed;
  }

  getStatus(): ManagedWorkerStatus {
    const paths = this.host.resolveWorkerPaths();
    return {
      supported: paths !== null,
      running: this.isRunning(),
      state: this.state,
      pid: this.child?.pid ?? null,
      apiUrl: this.apiUrl,
      startedAt: this.startedAt,
      exitCode: this.exitCode,
      error: this.error,
      recentLogs: [...this.recentLogs],
    };
  }

  private pushLogLines(chunk: string): void {
    const sanitized = this.activeToken
      ? chunk.split(this.activeToken).join('[REDACTED]')
      : chunk;
    const lines = sanitized
      .split(/\r?\n/)
      .map((line) => line.trimEnd())
      .filter((line) => line.length > 0);
    if (lines.length === 0) return;
    this.recentLogs.push(...lines);
    if (this.recentLogs.length > MAX_LOG_LINES) {
      this.recentLogs = this.recentLogs.slice(-MAX_LOG_LINES);
    }
  }

  async start(rawOptions: WorkerStartOptions): Promise<ManagedWorkerStatus> {
    const { apiUrl, accessToken } = validateStartOptions(rawOptions);
    const runtime = this.host.resolveWorkerPaths();
    if (!runtime) {
      this.state = 'error';
      this.error = 'Local worker script (worker/agent.py) not found.';
      return this.getStatus();
    }

    if (this.isRunning() && this.apiUrl === apiUrl) {
      this.activeToken = accessToken;
      return this.getStatus();
    }
    if (this.isRunning()) {
      await this.stop();
    }

    this.stoppingIntentional = false;
    this.state = 'starting';
    this.apiUrl = apiUrl;
    this.startedAt = this.host.now();
    this.exitCode = null;
    this.error = null;
    this.recentLogs = [];
    this.activeToken = accessToken;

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

    child.stdout?.on('data', (buf) => {
      this.pushLogLines(buf.toString('utf-8'));
    });
    child.stderr?.on('data', (buf) => {
      this.pushLogLines(buf.toString('utf-8'));
    });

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
        if (this.child === child) {
          this.child = null;
          this.state = 'error';
          this.error = `Unable to launch Python worker (${runtime.pythonBin}): ${err.message}`;
        }
        done();
      });

      child.on('exit', (code) => {
        const wasIntentional = this.stoppingIntentional;
        if (this.child === child) {
          this.child = null;
        }
        this.exitCode = code;
        if (wasIntentional) {
          this.state = 'stopped';
          this.error = null;
        } else if (code !== 0) {
          this.state = 'error';
          const tailMsg = this.recentLogs[this.recentLogs.length - 1];
          this.error =
            tailMsg || `Worker exited unexpectedly with status ${code ?? 'unknown'}.`;
        } else {
          this.state = 'stopped';
        }
        done();
      });
    });

    return this.getStatus();
  }

  async stop(): Promise<ManagedWorkerStatus> {
    if (this.stopPromise) {
      return this.stopPromise;
    }
    const child = this.child;
    if (!child || child.exitCode !== null) {
      this.child = null;
      this.state = 'stopped';
      this.error = null;
      return this.getStatus();
    }

    this.stoppingIntentional = true;
    this.stopPromise = new Promise<ManagedWorkerStatus>((resolve) => {
      let finished = false;
      const finalize = () => {
        if (finished) return;
        finished = true;
        clearTimeout(forceTimer);
        this.child = null;
        this.state = 'stopped';
        this.error = null;
        this.stopPromise = null;
        resolve(this.getStatus());
      };

      child.once('exit', () => finalize());
      try {
        if (this.host.platform === 'win32') {
          child.kill();
        } else {
          child.kill('SIGTERM');
        }
      } catch {
        finalize();
        return;
      }

      const forceTimer = setTimeout(() => {
        if (child.exitCode === null) {
          try {
            child.kill('SIGKILL');
          } catch {
            // Process already gone.
          }
        }
        finalize();
      }, this.stopGraceMs);
    });

    return this.stopPromise;
  }
}
