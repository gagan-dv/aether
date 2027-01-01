import { spawn, type SpawnOptions } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';

export interface ManagedReadableStreamLike {
  on(event: 'data', listener: (chunk: Buffer | string) => void): unknown;
}

export interface ManagedChildProcessLike {
  pid?: number;
  exitCode: number | null;
  stdout: ManagedReadableStreamLike | null;
  stderr: ManagedReadableStreamLike | null;
  once(event: 'error', listener: (err: Error) => void): unknown;
  once(event: 'exit', listener: (code: number | null) => void): unknown;
  on(event: 'exit', listener: (code: number | null) => void): unknown;
  kill(signal?: NodeJS.Signals | number): boolean;
}

export interface DesktopHostPathOptions {
  isPackaged?: boolean;
  getAppPath: () => string;
  resourcesPath?: string;
  fallbackDir?: string;
  cwd?: () => string;
}

export interface LineStreamBuffer {
  handleChunk: (stream: 'stdout' | 'stderr', chunk: Buffer | string) => void;
  flush: () => void;
  attach: (child: Pick<ManagedChildProcessLike, 'stdout' | 'stderr'>) => void;
}

export function spawnDesktopSubprocess(
  command: string,
  args: string[],
  options: SpawnOptions,
): ReturnType<typeof spawn> {
  return spawn(command, args, options);
}

/**
 * Resolves ordered dev/packaged resource paths without trusting renderer input.
 */
export function buildHostResourceCandidates(
  options: DesktopHostPathOptions,
  relativeSegments: string[],
  extraOptions?: {
    packagedFallbacks?: string[];
    includeAppPathDirect?: boolean;
    includeResourcesInDev?: boolean;
  },
): string[] {
  const candidates: string[] = [];
  if (options.isPackaged) {
    if (typeof options.resourcesPath === 'string' && options.resourcesPath) {
      candidates.push(path.join(options.resourcesPath, ...relativeSegments));
    }
    for (const fallback of extraOptions?.packagedFallbacks ?? []) {
      candidates.push(fallback);
    }
    return candidates;
  }

  const getCwd = options.cwd ?? (() => process.cwd());
  const cwd = getCwd();
  const appPath = options.getAppPath();
  const fallbackDir = options.fallbackDir ?? cwd;

  candidates.push(path.resolve(appPath, '..', ...relativeSegments));
  if (extraOptions?.includeAppPathDirect) {
    candidates.push(path.resolve(appPath, ...relativeSegments));
  }
  candidates.push(
    path.resolve(fallbackDir, '..', '..', ...relativeSegments),
    path.resolve(cwd, '..', ...relativeSegments),
    path.resolve(cwd, ...relativeSegments),
  );
  if (
    extraOptions?.includeResourcesInDev &&
    typeof options.resourcesPath === 'string' &&
    options.resourcesPath
  ) {
    candidates.push(path.join(options.resourcesPath, ...relativeSegments));
  }
  return candidates;
}

/**
 * Returns the canonical realpath of the first regular file matching expectedBasename.
 */
export function resolveFirstRegularFile(
  candidates: readonly string[],
  expectedBasename?: string,
): string | null {
  for (const candidate of candidates) {
    try {
      if (fs.existsSync(candidate) && fs.statSync(candidate).isFile()) {
        const real = fs.realpathSync(candidate);
        if (!expectedBasename || path.basename(real) === expectedBasename) {
          return real;
        }
      }
    } catch {
      continue;
    }
  }
  return null;
}

/**
 * Buffers chunked stdout/stderr streams into newline-delimited lines and flushes tails cleanly.
 */
export function createProcessLineBuffer(options: {
  onLine: (line: string) => void;
  isActive?: () => boolean;
}): LineStreamBuffer {
  let stdoutBuffer = '';
  let stderrBuffer = '';

  const emitLines = (lines: string[]) => {
    for (const line of lines) {
      options.onLine(line);
    }
  };

  const handleChunk = (stream: 'stdout' | 'stderr', buf: Buffer | string) => {
    if (options.isActive && !options.isActive()) return;
    const combined = (stream === 'stdout' ? stdoutBuffer : stderrBuffer) + buf.toString('utf-8');
    const parts = combined.split(/\r?\n/);
    const trailing = parts.pop() ?? '';
    if (stream === 'stdout') {
      stdoutBuffer = trailing;
    } else {
      stderrBuffer = trailing;
    }
    emitLines(parts);
  };

  const flush = () => {
    const trailing: string[] = [];
    if (stdoutBuffer) {
      trailing.push(stdoutBuffer);
      stdoutBuffer = '';
    }
    if (stderrBuffer) {
      trailing.push(stderrBuffer);
      stderrBuffer = '';
    }
    emitLines(trailing);
  };

  const attach = (child: Pick<ManagedChildProcessLike, 'stdout' | 'stderr'>) => {
    child.stdout?.on('data', (buf) => handleChunk('stdout', buf));
    child.stderr?.on('data', (buf) => handleChunk('stderr', buf));
  };

  return { handleChunk, flush, attach };
}

/**
 * Appends lines to a bounded ring buffer keeping only the most recent maxLines entries.
 */
export function appendCappedLogLines(
  existing: readonly string[],
  incoming: readonly string[],
  maxLines: number,
): string[] {
  if (incoming.length === 0) {
    return [...existing];
  }
  const combined = [...existing, ...incoming];
  return combined.length > maxLines ? combined.slice(-maxLines) : combined;
}

/**
 * Sends SIGTERM (or default kill on win32) and escalates to SIGKILL after graceMs.
 */
export function terminateManagedChild<T>(options: {
  child: ManagedChildProcessLike;
  platform: NodeJS.Platform;
  graceMs: number;
  onFinalize: () => T;
}): Promise<T> {
  return new Promise<T>((resolve) => {
    let finished = false;
    const finalize = () => {
      if (finished) return;
      finished = true;
      clearTimeout(forceTimer);
      resolve(options.onFinalize());
    };

    const forceTimer = setTimeout(() => {
      if (options.child.exitCode === null) {
        try {
          options.child.kill('SIGKILL');
        } catch {
          // Process already gone.
        }
      }
      finalize();
    }, options.graceMs);

    options.child.once('exit', () => finalize());
    try {
      if (options.platform === 'win32') {
        options.child.kill();
      } else {
        options.child.kill('SIGTERM');
      }
    } catch {
      finalize();
    }
  });
}
