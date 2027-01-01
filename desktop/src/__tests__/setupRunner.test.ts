import { EventEmitter } from 'node:events';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  WorkerSetupRunner,
  createNodeSetupHostAdapter,
  parseSetupProgressLine,
  validateSetupOptions,
  type SetupChildProcessLike,
  type SetupHostAdapter,
} from '../../electron/setupRunner';

class FakeSetupChild extends EventEmitter implements SetupChildProcessLike {
  pid = 4321;
  exitCode: number | null = null;
  stdout = new EventEmitter();
  stderr = new EventEmitter();
  killSignals: Array<NodeJS.Signals | number | undefined> = [];

  kill(signal?: NodeJS.Signals | number): boolean {
    this.killSignals.push(signal);
    this.exitCode = 143;
    queueMicrotask(() => this.emit('exit', 143));
    return true;
  }
}

function makeHost(scriptPath: string | null = '/opt/Aether/resources/scripts/setup-worker.sh') {
  const children: FakeSetupChild[] = [];
  const spawnProcess = vi.fn(() => {
    const child = new FakeSetupChild();
    children.push(child);
    return child;
  });
  const host: SetupHostAdapter = {
    resolveScriptPath: vi.fn(() => scriptPath),
    spawnProcess,
    platform: 'linux',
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

describe('setupRunner progress parser, allowlist validation, and IPC runner', () => {
  it('parses step, progress, no-gpu, check, and error lines accurately', () => {
    expect(parseSetupProgressLine('[STEP 2/5] Checking Docker Engine...')).toEqual({
      step: 2,
      totalSteps: 5,
      label: 'Checking Docker Engine...',
    });
    expect(parseSetupProgressLine('[PROGRESS 125%] Done')).toEqual({
      percent: 100,
      label: 'Done',
    });
    expect(parseSetupProgressLine('[NO_GPU] No NVIDIA GPU detected.')).toEqual({
      noGpuDetected: true,
      label: 'No NVIDIA GPU detected.',
    });
    expect(parseSetupProgressLine('[CHECK_MISSING] docker')).toEqual({
      missingItem: 'docker',
    });
    expect(parseSetupProgressLine('[CHECK_OK] docker')).toEqual({
      okItem: 'docker',
    });
    expect(parseSetupProgressLine('[ERROR] Pull failed')).toEqual({
      errorMessage: 'Pull failed',
    });
  });

  it('rejects shell metacharacters and invalid flags in setup options', () => {
    expect(validateSetupOptions()).toEqual({ checkOnly: false });
    expect(
      validateSetupOptions({ checkOnly: true, image: 'ghcr.io/gagan-dv/aether-trainer:latest' }),
    ).toEqual({ checkOnly: true, image: 'ghcr.io/gagan-dv/aether-trainer:latest' });
    expect(() => validateSetupOptions({ image: 'ghcr.io/a; rm -rf /' })).toThrow();
    expect(() => validateSetupOptions({ image: '--evil-flag' })).toThrow();
    expect(() => validateSetupOptions({ image: 'bad image $(id)' })).toThrow();
    expect(() => validateSetupOptions('bad' as unknown as { checkOnly: boolean })).toThrow();
  });

  it('runs pkexec with shell=false, streams chunked progress, and finishes completed', async () => {
    const { host, spawnProcess, children } = makeHost();
    const runner = new WorkerSetupRunner(host);
    const events: number[] = [];
    runner.onProgress((st) => events.push(st.percent));

    await runner.start({ checkOnly: false });
    expect(spawnProcess).toHaveBeenCalledWith(
      'pkexec',
      ['/opt/Aether/resources/scripts/setup-worker.sh'],
      expect.objectContaining({ shell: false }),
    );

    const child = children[0];
    child.stdout.emit('data', '[STEP 1/5] Checking GPU\n[PROGR');
    child.stdout.emit('data', 'ESS 40%] Installing Docker\n');
    child.exitCode = 0;
    child.emit('exit', 0);

    const final = runner.getStatus();
    expect(final.state).toBe('completed');
    expect(final.step).toBe(1);
    expect(final.totalSteps).toBe(5);
    expect(final.percent).toBe(100);
    expect(events).toContain(40);
    expect(final.error).toBeNull();
  });

  it('handles --check-only unprivileged via bash and records missing/no-gpu states', async () => {
    const { host, spawnProcess, children } = makeHost('/repo/scripts/setup-worker.sh');
    const runner = new WorkerSetupRunner(host);

    await runner.start({ checkOnly: true });
    expect(spawnProcess).toHaveBeenCalledWith(
      'bash',
      ['/repo/scripts/setup-worker.sh', '--check-only'],
      expect.objectContaining({ shell: false }),
    );

    const child = children[0];
    child.stdout.emit(
      'data',
      '[CHECK_MISSING] docker\n[CHECK_MISSING] nvidia-container-toolkit\n[CHECK_OK] docker\n',
    );
    child.exitCode = 0;
    child.emit('exit', 0);
    expect(runner.getStatus().missingItems).toEqual(['nvidia-container-toolkit']);

    await runner.start({ checkOnly: false });
    const child2 = children[1];
    child2.stdout.emit('data', '[NO_GPU] No NVIDIA GPU detected.\n');
    child2.exitCode = 0;
    child2.emit('exit', 0);
    expect(runner.getStatus().state).toBe('skipped_no_gpu');
    expect(runner.getStatus().noGpuDetected).toBe(true);
  });

  it('maps pkexec exit 126/127 clearly and supports graceful cancellation', async () => {
    const { host, children } = makeHost();
    const runner = new WorkerSetupRunner(host);

    await runner.start({ checkOnly: false });
    children[0].exitCode = 126;
    children[0].emit('exit', 126);
    expect(runner.getStatus().state).toBe('cancelled');
    expect(runner.getStatus().error).toContain('dismissed');

    await runner.start({ checkOnly: false });
    children[1].exitCode = 127;
    children[1].emit('exit', 127);
    expect(runner.getStatus().state).toBe('error');
    expect(runner.getStatus().error).toContain('pkexec');

    await runner.start({ checkOnly: false });
    const cancelled = await runner.cancel();
    expect(children[2].killSignals).toContain('SIGTERM');
    expect(cancelled.state).toBe('cancelled');
    expect(cancelled.running).toBe(false);
  });

  it('resolves setup-worker.sh from resourcesPath/scripts in packaged mode', () => {
    const tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'aether-setup-pack-'));
    try {
      const resourcesDir = path.join(tmpRoot, 'resources');
      const scriptFile = path.join(resourcesDir, 'scripts', 'setup-worker.sh');
      fs.mkdirSync(path.dirname(scriptFile), { recursive: true });
      fs.writeFileSync(scriptFile, '#!/bin/sh\nexit 0\n');

      const packaged = createNodeSetupHostAdapter({
        isPackaged: true,
        getAppPath: () => path.join(resourcesDir, 'app.asar'),
        resourcesPath: resourcesDir,
        platform: 'linux',
      });
      expect(packaged.resolveScriptPath()).toBe(fs.realpathSync(scriptFile));

      const nonLinux = createNodeSetupHostAdapter({
        isPackaged: true,
        getAppPath: () => path.join(resourcesDir, 'app.asar'),
        resourcesPath: resourcesDir,
        platform: 'win32',
      });
      expect(nonLinux.resolveScriptPath()).toBeNull();
    } finally {
      fs.rmSync(tmpRoot, { recursive: true, force: true });
    }
  });
});
