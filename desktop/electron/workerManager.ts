import { spawn, type ChildProcess } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { app } from 'electron';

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

const MAX_LOG_LINES = 30;
const STARTUP_SETTLE_MS = 350;
const STOP_GRACE_MS = 4000;

function resolveWorkerPaths(): {
  workerDir: string;
  agentScript: string;
  pythonBin: string;
} | null {
  const candidates = [
    path.resolve(app.getAppPath(), '..', 'worker'),
    path.resolve(app.getAppPath(), 'worker'),
    path.resolve(__dirname_fallback(), '../../worker'),
    path.resolve(process.cwd(), '..', 'worker'),
    path.resolve(process.cwd(), 'worker'),
  ];
  if (typeof process.resourcesPath === 'string' && process.resourcesPath) {
    candidates.push(path.join(process.resourcesPath, 'worker'));
  }

  for (const dir of candidates) {
    const agentScript = path.join(dir, 'agent.py');
    if (!fs.existsSync(agentScript)) {
      continue;
    }
    const venvPython =
      process.platform === 'win32'
        ? path.join(dir, '.venv', 'Scripts', 'python.exe')
        : path.join(dir, '.venv', 'bin', 'python');
    const venvPython3 = path.join(dir, '.venv', 'bin', 'python3');

    let pythonBin =
      process.env.AETHER_PYTHON?.trim() ||
      (fs.existsSync(venvPython)
        ? venvPython
        : fs.existsSync(venvPython3)
          ? venvPython3
          : process.platform === 'win32'
            ? 'python'
            : 'python3');

    return { workerDir: dir, agentScript, pythonBin };
  }
  return null;
}

function __dirname_fallback(): string {
  return typeof __dirname === 'string' ? __dirname : process.cwd();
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
  private child: ChildProcess | null = null;
  private state: ManagedWorkerStatus['state'] = 'stopped';
  private apiUrl: string | null = null;
  private startedAt: string | null = null;
  private exitCode: number | null = null;
  private error: string | null = null;
  private recentLogs: string[] = [];
  private activeToken: string | null = null;
  private stoppingIntentional = false;
  private stopPromise: Promise<ManagedWorkerStatus> | null = null;

  isRunning(): boolean {
    return this.child !== null && this.child.exitCode === null && !this.child.killed;
  }

  getStatus(): ManagedWorkerStatus {
    const paths = resolveWorkerPaths();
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
    const runtime = resolveWorkerPaths();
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
    this.startedAt = new Date().toISOString();
    this.exitCode = null;
    this.error = null;
    this.recentLogs = [];
    this.activeToken = accessToken;

    const child = spawn(
      runtime.pythonBin,
      ['-u', runtime.agentScript, '--api-url', apiUrl],
      {
        cwd: runtime.workerDir,
        env: {
          ...process.env,
          PYTHONUNBUFFERED: '1',
          AETHER_API_URL: apiUrl,
          AETHER_ACCESS_TOKEN: accessToken,
        },
        stdio: ['ignore', 'pipe', 'pipe'],
        windowsHide: true,
      },
    );
    this.child = child;

    child.stdout?.on('data', (buf: Buffer) => {
      this.pushLogLines(buf.toString('utf-8'));
    });
    child.stderr?.on('data', (buf: Buffer) => {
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
      }, STARTUP_SETTLE_MS);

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
        if (process.platform === 'win32') {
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
      }, STOP_GRACE_MS);
    });

    return this.stopPromise;
  }
}
