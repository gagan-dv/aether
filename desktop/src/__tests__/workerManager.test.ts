import { EventEmitter } from 'node:events';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  ManagedWorkerController,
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
    const crashChild = children[1];
    crashChild.stderr.emit('data', Buffer.from('fatal auth error crash-token\n'));
    crashChild.exitCode = 2;
    crashChild.emit('exit', 2);

    const crashed = await crashPromise;
    expect(crashed.state).toBe('error');
    expect(crashed.exitCode).toBe(2);
    expect(crashed.error).toBe('fatal auth error [REDACTED]');
  });
});
