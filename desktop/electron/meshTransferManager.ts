import { spawn, spawnSync, type ChildProcessWithoutNullStreams } from 'node:child_process';
import crypto from 'node:crypto';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import readline from 'node:readline';
import { shell } from 'electron';
import { buildHostResourceCandidates } from './managedSubprocess.js';

export interface MeshTransferStatus {
  supported: boolean;
  running: boolean;
  bindHost: string | null;
  transferBaseUrl: string | null;
  error: string | null;
}

export interface StageBundleOptions {
  filename: string;
  bytes: Uint8Array;
}

export interface RegisterTransferJobOptions {
  jobId: string;
  transferToken: string;
  bundlePath: string;
  expectedBundleSha256: string;
  outputDir?: string;
}

export interface RevealArtifactOptions {
  jobId: string;
  artifactName?: string;
}

interface TransferPaths {
  workerDir: string;
  scriptPath: string;
  pythonBin: string;
}

function isTailscaleIpv4(ip: string): boolean {
  const parts = ip.split('.');
  if (parts.length !== 4) return false;
  const nums = parts.map((p) => Number(p));
  if (nums.some((n) => !Number.isInteger(n) || n < 0 || n > 255)) return false;
  return nums[0] === 100 && nums[1] >= 64 && nums[1] <= 127;
}

export function detectLocalMeshIpv4(): string | null {
  const ifaces = os.networkInterfaces();
  for (const entries of Object.values(ifaces)) {
    if (!entries) continue;
    for (const entry of entries) {
      if (entry.family === 'IPv4' && !entry.internal && isTailscaleIpv4(entry.address)) {
        return entry.address;
      }
    }
  }
  const probe = spawnSync('tailscale', ['ip', '-4'], {
    encoding: 'utf8',
    timeout: 3000,
  });
  if (probe.status === 0 && probe.stdout) {
    for (const raw of probe.stdout.split(/\r?\n/)) {
      const candidate = raw.trim();
      if (isTailscaleIpv4(candidate)) return candidate;
    }
  }
  return null;
}

function resolveTransferPaths(opts: {
  isPackaged: boolean;
  getAppPath: () => string;
  resourcesPath: string;
  fallbackDir: string;
}): TransferPaths | null {
  const candidates = buildHostResourceCandidates(opts, ['worker', 'mesh_transfer.py']);
  for (const scriptPath of candidates) {
    if (!fs.existsSync(scriptPath)) continue;
    const workerDir = path.dirname(scriptPath);
    const venvPython =
      process.platform === 'win32'
        ? path.join(workerDir, '.venv', 'Scripts', 'python.exe')
        : path.join(workerDir, '.venv', 'bin', 'python');
    const pythonBin = fs.existsSync(venvPython)
      ? venvPython
      : process.platform === 'win32'
        ? 'python'
        : 'python3';
    return { workerDir, scriptPath, pythonBin };
  }
  return null;
}

function sanitizeFilename(raw: string): string {
  const base = path.basename((raw || 'bundle.zip').replace(/\\/g, '/'));
  const clean = base.replace(/[^a-zA-Z0-9._-]+/g, '_').replace(/^\.+/, '');
  return clean || 'bundle.zip';
}

function sanitizeJobId(raw: string): string {
  const clean = (raw || '').replace(/[^a-zA-Z0-9_-]+/g, '');
  if (!clean) throw new Error('Invalid job ID.');
  return clean;
}

export class MeshTransferManager {
  private child: ChildProcessWithoutNullStreams | null = null;
  private bindHost: string | null = null;
  private transferBaseUrl: string | null = null;
  private lastError: string | null = null;
  private startPromise: Promise<MeshTransferStatus> | null = null;
  private pendingWaiters: Array<(msg: Record<string, unknown>) => void> = [];
  private readonly pathsOpts: {
    isPackaged: boolean;
    getAppPath: () => string;
    resourcesPath: string;
    fallbackDir: string;
  };

  constructor(pathsOpts: {
    isPackaged: boolean;
    getAppPath: () => string;
    resourcesPath: string;
    fallbackDir: string;
  }) {
    this.pathsOpts = pathsOpts;
  }

  getAetherRootDir(): string {
    return path.join(os.homedir(), 'Aether');
  }

  getOutputDir(jobId: string): string {
    return path.join(this.getAetherRootDir(), 'outputs', sanitizeJobId(jobId));
  }

  hasActiveProcess(): boolean {
    return this.child !== null && !this.child.killed;
  }

  getStatus(): MeshTransferStatus {
    const paths = resolveTransferPaths(this.pathsOpts);
    return {
      supported: paths !== null,
      running: this.hasActiveProcess() && this.transferBaseUrl !== null,
      bindHost: this.bindHost,
      transferBaseUrl: this.transferBaseUrl,
      error: this.lastError,
    };
  }

  async start(): Promise<MeshTransferStatus> {
    if (this.hasActiveProcess() && this.transferBaseUrl) {
      return this.getStatus();
    }
    if (this.startPromise) {
      return this.startPromise;
    }

    this.startPromise = this._spawnServer().finally(() => {
      this.startPromise = null;
    });
    return this.startPromise;
  }

  private async _spawnServer(): Promise<MeshTransferStatus> {
    const paths = resolveTransferPaths(this.pathsOpts);
    if (!paths) {
      this.lastError = 'Local worker/mesh_transfer.py not found.';
      return this.getStatus();
    }

    const meshIp = detectLocalMeshIpv4();
    if (!meshIp) {
      this.lastError =
        'No active Tailscale/Headscale IPv4 (100.64.0.0/10) detected. Join the mesh before submitting P2P jobs.';
      return this.getStatus();
    }

    const child = spawn(
      paths.pythonBin,
      [paths.scriptPath, '--bind', meshIp, '--port', '0'],
      {
        cwd: paths.workerDir,
        stdio: ['pipe', 'pipe', 'pipe'],
      },
    );
    this.child = child;
    this.bindHost = meshIp;
    this.lastError = null;

    const rl = readline.createInterface({ input: child.stdout });
    rl.on('line', (line) => {
      let msg: Record<string, unknown>;
      try {
        msg = JSON.parse(line) as Record<string, unknown>;
      } catch {
        return;
      }
      const waiter = this.pendingWaiters.shift();
      if (waiter) waiter(msg);
    });

    child.once('exit', () => {
      this.child = null;
      this.transferBaseUrl = null;
      while (this.pendingWaiters.length > 0) {
        const w = this.pendingWaiters.shift();
        w?.({ ok: false, event: 'error', error: 'mesh_transfer.py exited unexpectedly.' });
      }
    });

    const ready = await this._waitNextMessage(8000);
    if (!ready.ok || typeof ready.transfer_base_url !== 'string') {
      this.lastError = String(ready.error || 'Failed to start local mesh transfer server.');
      await this.stop();
      return this.getStatus();
    }

    this.transferBaseUrl = ready.transfer_base_url;
    this.lastError = null;
    return this.getStatus();
  }

  private _waitNextMessage(timeoutMs: number): Promise<Record<string, unknown>> {
    return new Promise((resolve) => {
      const timer = setTimeout(() => {
        const idx = this.pendingWaiters.indexOf(handler);
        if (idx >= 0) this.pendingWaiters.splice(idx, 1);
        resolve({ ok: false, event: 'error', error: 'Timed out waiting for mesh_transfer.py response.' });
      }, timeoutMs);
      const handler = (msg: Record<string, unknown>) => {
        clearTimeout(timer);
        resolve(msg);
      };
      this.pendingWaiters.push(handler);
    });
  }

  private async _sendCommand(payload: Record<string, unknown>): Promise<Record<string, unknown>> {
    if (!this.child || this.child.killed || !this.child.stdin.writable) {
      throw new Error('Local mesh transfer server is not running.');
    }
    const respPromise = this._waitNextMessage(8000);
    this.child.stdin.write(JSON.stringify(payload) + '\n');
    const resp = await respPromise;
    if (!resp.ok) {
      throw new Error(String(resp.error || 'Local mesh transfer command failed.'));
    }
    return resp;
  }

  async stageBundle(options: StageBundleOptions): Promise<{ bundlePath: string }> {
    const bundlesDir = path.join(this.getAetherRootDir(), 'bundles');
    fs.mkdirSync(bundlesDir, { recursive: true });
    const safeName = sanitizeFilename(options.filename);
    const bundlePath = path.join(bundlesDir, `${crypto.randomUUID()}-${safeName}`);
    fs.writeFileSync(bundlePath, Buffer.from(options.bytes));
    return { bundlePath };
  }

  async registerJob(
    options: RegisterTransferJobOptions,
  ): Promise<{ outputDir: string; transferBaseUrl: string }> {
    const status = await this.start();
    if (!status.running || !status.transferBaseUrl) {
      throw new Error(status.error || 'Unable to start local mesh transfer server.');
    }
    const outputDir = options.outputDir ?? this.getOutputDir(options.jobId);
    fs.mkdirSync(outputDir, { recursive: true });
    const resp = await this._sendCommand({
      cmd: 'register',
      job_id: options.jobId,
      transfer_token: options.transferToken,
      bundle_path: options.bundlePath,
      expected_bundle_sha256: options.expectedBundleSha256,
      output_dir: outputDir,
    });
    return {
      outputDir: String(resp.output_dir || outputDir),
      transferBaseUrl: String(resp.transfer_base_url || status.transferBaseUrl),
    };
  }

  async unregisterJob(jobId: string): Promise<void> {
    if (!this.hasActiveProcess()) return;
    await this._sendCommand({ cmd: 'unregister', job_id: jobId }).catch(() => undefined);
  }

  revealArtifact(options: RevealArtifactOptions): { revealed: boolean; path: string } {
    const outputDir = path.resolve(this.getOutputDir(options.jobId));
    fs.mkdirSync(outputDir, { recursive: true });
    if (!options.artifactName) {
      shell.showItemInFolder(outputDir);
      return { revealed: true, path: outputDir };
    }
    const normalized = options.artifactName.replace(/\\/g, '/').replace(/^\/+/, '');
    const target = path.resolve(outputDir, normalized);
    if (!target.startsWith(outputDir + path.sep) && target !== outputDir) {
      throw new Error('Artifact path escapes local job output directory.');
    }
    if (fs.existsSync(target)) {
      shell.showItemInFolder(target);
      return { revealed: true, path: target };
    }
    shell.showItemInFolder(outputDir);
    return { revealed: false, path: outputDir };
  }

  async stop(): Promise<void> {
    const child = this.child;
    if (!child) return;
    this.child = null;
    this.transferBaseUrl = null;
    try {
      if (child.stdin.writable) {
        child.stdin.write(JSON.stringify({ cmd: 'stop' }) + '\n');
        child.stdin.end();
      }
    } catch {
      // Ignore write failures during shutdown.
    }
    await new Promise<void>((resolve) => {
      const timer = setTimeout(() => {
        try {
          child.kill('SIGTERM');
        } catch {
          // Ignore already exited child.
        }
        resolve();
      }, 2500);
      child.once('exit', () => {
        clearTimeout(timer);
        resolve();
      });
    });
  }
}
