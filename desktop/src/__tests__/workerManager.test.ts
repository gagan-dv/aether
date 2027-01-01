import { EventEmitter } from 'node:events';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  ManagedWorkerController,
  createNodeWorkerHostAdapter,
  type ChildProcessLike,
  type WorkerHostAdapter,
  type WorkerRuntimePaths,
} from '../../electron/workerManager';

class FakeChildProcess extends EventEmitter implements ChildProcessLike {
  pid = 9876;
  exitCode: number | null = null;
  killed = false;
  stdout = new EventEmitter();
  stderr = new EventEmitter();
  killSignals: Array<NodeJS.Signals | number | undefined> = [];

  kill(signal?: NodeJS.Signals | number): boolean {
    this.killSignals.push(signal);
    this.killed = true;
    this.exitCode = 0;
    queueMicrotask(() => this.emit('exit', 0));
    return true;
  }
}

function makeHost(
  paths: WorkerRuntimePaths | null = {
    workerDir: '/fake/worker',
    agentScript: '/fake/worker/agent.py',
    pythonBin: '/fake/worker/.venv/bin/python',
  },
) {
  const children: FakeChildProcess[] = [];
  const spawnProcess = vi.fn(() => {
    const child = new FakeChildProcess();
    children.push(child);
    return child;
  });
  const host: WorkerHostAdapter = {
    resolveWorkerPaths: vi.fn(() => paths),
    spawnProcess,
    env: { BASE_ENV: '1' },
    platform: 'linux',
    now: () => '2026-12-21T10:00:00.000Z',
    startupSettleMs: 10,
    stopGraceMs: 50,
  };
  return { host, spawnProcess, children };
}

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  vi.useRealTimers();
});

describe('ManagedWorkerController with injected WorkerHostAdapter', () => {
  it('validates start options and reports unsupported when worker script is missing', async () => {
    const { host } = makeHost(null);
    const controller = new ManagedWorkerController(host);

    expect(controller.getStatus().supported).toBe(false);
    await expect(
      controller.start({ apiUrl: 'ws://127.0.0.1:8000', accessToken: 'tok' }),
    ).rejects.toThrow('http:// or https://');
    await expect(
      controller.start({ apiUrl: 'http://127.0.0.1:8000', accessToken: 'bad\ntoken' }),
    ).rejects.toThrow('Invalid accessToken');

    const missing = await controller.start({
      apiUrl: 'http://127.0.0.1:8000',
      accessToken: 'secret-token',
    });
    expect(missing.state).toBe('error');
    expect(missing.error).toContain('worker/agent.py');
  });

  it('starts worker, redacts access token from logs, stops cleanly, and captures unexpected exits', async () => {
    const { host, spawnProcess, children } = makeHost();
    const controller = new ManagedWorkerController(host);

    const startPromise = controller.start({
      apiUrl: 'http://192.168.1.10:8000/',
      accessToken: 'super-secret-jwt',
    });
    await Promise.resolve();
    const child = children[0];
    child.stdout.emit('data', Buffer.from('booting with token super-secret-jwt\n'));

    await vi.advanceTimersByTimeAsync(15);
    const running = await startPromise;

    expect(running.running).toBe(true);
    expect(running.state).toBe('running');
    expect(running.pid).toBe(9876);
    expect(running.apiUrl).toBe('http://192.168.1.10:8000');
    expect(running.recentLogs).toEqual(['booting with token [REDACTED]']);
    expect(spawnProcess).toHaveBeenCalledTimes(1);
    const spawnEnv = (spawnProcess.mock.calls[0] as unknown[])[2] as { env: Record<string, string | undefined> };
    expect(spawnEnv.env.AETHER_MESH_AUTHKEY).toBeUndefined();
    expect(spawnEnv.env.AETHER_MESH_LOGIN_SERVER).toBeUndefined();

    // Same URL reuses existing running process instead of spawning a second worker.
    const reused = await controller.start({
      apiUrl: 'http://192.168.1.10:8000',
      accessToken: 'super-secret-jwt',
    });
    expect(reused.running).toBe(true);
    expect(spawnProcess).toHaveBeenCalledTimes(1);

    const stopped = await controller.stop();
    expect(child.killSignals).toEqual(['SIGTERM']);
    expect(stopped.running).toBe(false);
    expect(stopped.state).toBe('stopped');

    // Unexpected non-zero exit records error state using sanitized tail log.
    const crashPromise = controller.start({
      apiUrl: 'http://192.168.1.10:8000',
      accessToken: 'crash-token',
    });
    await Promise.resolve();
    const crashChild = children[1];
    crashChild.stderr.emit('data', Buffer.from('fatal auth error crash-token\n'));
    crashChild.exitCode = 2;
    crashChild.emit('exit', 2);

    const crashed = await crashPromise;
    expect(crashed.state).toBe('error');
    expect(crashed.exitCode).toBe(2);
    expect(crashed.error).toBe('fatal auth error [REDACTED]');
  });

  it('rejects query strings, hash fragments, and handles split-chunk redaction + late events across restarts', async () => {
    const { host, spawnProcess, children } = makeHost();
    const controller = new ManagedWorkerController(host);

    await expect(
      controller.start({ apiUrl: 'http://127.0.0.1:8000?foo=1', accessToken: 'tok' }),
    ).rejects.toThrow();
    await expect(
      controller.start({ apiUrl: 'http://127.0.0.1:8000#frag', accessToken: 'tok' }),
    ).rejects.toThrow();

    // Start A and split token across two chunks before newline.
    const startA = controller.start({
      apiUrl: 'http://192.168.1.10:8000',
      accessToken: 'split-secret-jwt-99',
    });
    await Promise.resolve();
    const childA = children[0];
    childA.stdout.emit('data', Buffer.from('auth=split-sec'));
    childA.stdout.emit('data', Buffer.from('ret-jwt-99 ready\n'));
    await vi.advanceTimersByTimeAsync(15);
    const statusA = await startA;
    expect(statusA.recentLogs).toEqual(['auth=[REDACTED] ready']);

    // Concurrent restart (start B) + stop serialization: child A stops before child B spawns.
    const startB = controller.start({
      apiUrl: 'http://192.168.1.20:8000',
      accessToken: 'second-secret-jwt',
    });
    await vi.advanceTimersByTimeAsync(15);
    const statusB = await startB;
    expect(spawnProcess).toHaveBeenCalledTimes(2);
    expect(statusB.apiUrl).toBe('http://192.168.1.20:8000');

    // Late buffered stdout chunk and exit from dead child A must NOT touch child B.
    const childB = children[1];
    childA.stdout.emit('data', Buffer.from('ghost-from-A\n'));
    childA.emit('exit', 1);
    childB.stdout.emit('data', Buffer.from('live-from-B second-secret-jwt\n'));
    expect(controller.getStatus().running).toBe(true);
    expect(controller.getStatus().recentLogs).toEqual(['live-from-B [REDACTED]']);

    // Quit check: hasActiveProcess() stays true while stop() is still awaiting child B exit.
    childB.kill = vi.fn(() => {
      // Delay exit to simulate slow SIGTERM shutdown.
      return true;
    });
    const stopPromise = controller.stop();
    await Promise.resolve();
    expect(controller.hasActiveProcess()).toBe(true);
    expect(controller.getStatus().running).toBe(true);

    childB.exitCode = 0;
    childB.emit('exit', 0);
    const finalStatus = await stopPromise;
    expect(controller.hasActiveProcess()).toBe(false);
    expect(finalStatus.running).toBe(false);
    expect(
      (controller as unknown as { activeRedactedTokens: Set<string> }).activeRedactedTokens.size,
    ).toBe(0);
  });

  it('serializes concurrent start() calls so two workers never overlap', async () => {
    const { host, spawnProcess, children } = makeHost();
    const controller = new ManagedWorkerController(host);

    const p1 = controller.start({
      apiUrl: 'http://192.168.1.10:8000',
      accessToken: 'tok-1',
    });
    const p2 = controller.start({
      apiUrl: 'http://192.168.1.20:8000',
      accessToken: 'tok-2',
    });

    await vi.advanceTimersByTimeAsync(100);
    const [s1, s2] = await Promise.all([p1, p2]);
    expect(spawnProcess).toHaveBeenCalledTimes(2);
    expect(children[0].killSignals).toEqual(['SIGTERM']);
    expect(s1.apiUrl).toBe('http://192.168.1.10:8000');
    expect(s2.apiUrl).toBe('http://192.168.1.20:8000');
    expect(controller.getStatus().apiUrl).toBe('http://192.168.1.20:8000');
    expect(controller.isRunning()).toBe(true);
  });

  it('resolves worker/agent.py strictly from resourcesPath in packaged mode', () => {
    const tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'aether-worker-pack-'));
    try {
      const resourcesDir = path.join(tmpRoot, 'resources');
      const packagedWorkerDir = path.join(resourcesDir, 'worker');
      const decoyCwdWorkerDir = path.join(tmpRoot, 'cwd', 'worker');
      fs.mkdirSync(packagedWorkerDir, { recursive: true });
      fs.mkdirSync(decoyCwdWorkerDir, { recursive: true });
      fs.writeFileSync(path.join(packagedWorkerDir, 'agent.py'), '# packaged');
      fs.writeFileSync(path.join(decoyCwdWorkerDir, 'agent.py'), '# decoy');

      const adapter = createNodeWorkerHostAdapter({
        isPackaged: true,
        getAppPath: () => path.join(resourcesDir, 'app.asar'),
        resourcesPath: resourcesDir,
        cwd: () => path.join(tmpRoot, 'cwd'),
        platform: 'linux',
        env: { HOME: path.join(tmpRoot, 'home') },
      });

      const resolved = adapter.resolveWorkerPaths();
      expect(resolved).toEqual({
        workerDir: packagedWorkerDir,
        agentScript: path.join(packagedWorkerDir, 'agent.py'),
        pythonBin: 'python3',
      });

      // Fallback user venv is picked when packaged .venv is absent.
      const fallbackPython = path.join(
        tmpRoot,
        'home',
        '.local',
        'share',
        'aether',
        'worker-venv',
        'bin',
        'python',
      );
      fs.mkdirSync(path.dirname(fallbackPython), { recursive: true });
      fs.writeFileSync(fallbackPython, '');
      expect(adapter.resolveWorkerPaths()?.pythonBin).toBe(fallbackPython);

      // Packaged worker/.venv/bin/python takes priority over fallback user venv.
      const packagedPython = path.join(packagedWorkerDir, '.venv', 'bin', 'python');
      fs.mkdirSync(path.dirname(packagedPython), { recursive: true });
      fs.writeFileSync(packagedPython, '');
      expect(adapter.resolveWorkerPaths()?.pythonBin).toBe(packagedPython);

      // Explicit AETHER_PYTHON takes priority over all venv paths.
      const envOverrideAdapter = createNodeWorkerHostAdapter({
        isPackaged: true,
        getAppPath: () => path.join(resourcesDir, 'app.asar'),
        resourcesPath: resourcesDir,
        cwd: () => path.join(tmpRoot, 'cwd'),
        platform: 'linux',
        env: { HOME: path.join(tmpRoot, 'home'), AETHER_PYTHON: '/custom/bin/python3' },
      });
      expect(envOverrideAdapter.resolveWorkerPaths()?.pythonBin).toBe('/custom/bin/python3');
    } finally {
      fs.rmSync(tmpRoot, { recursive: true, force: true });
    }
  });
});
