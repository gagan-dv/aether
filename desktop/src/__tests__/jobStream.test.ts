import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createJobLogStream } from '../services/jobStream';

class FakeWebSocket {
  static readonly CONNECTING = 0;
  static readonly OPEN = 1;
  static readonly CLOSING = 2;
  static readonly CLOSED = 3;
  static instances: FakeWebSocket[] = [];

  readyState = FakeWebSocket.CONNECTING;
  onopen: (() => void) | null = null;
  onmessage: ((ev: MessageEvent) => void) | null = null;
  onerror: (() => void) | null = null;
  onclose: ((ev: { code?: number; reason?: string }) => void) | null = null;
  close = vi.fn((_code?: number) => {
    this.readyState = FakeWebSocket.CLOSED;
  });

  constructor(public readonly url: string) {
    FakeWebSocket.instances.push(this);
  }
}

beforeEach(() => {
  vi.useFakeTimers();
  FakeWebSocket.instances = [];
  vi.stubGlobal('WebSocket', FakeWebSocket);
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe('createJobLogStream stale socket protection', () => {
  it('closes only the stale socket on stale onopen without terminating the active socket', async () => {
    const dispose = createJobLogStream(
      {
        getApiBaseUrl: () => 'http://127.0.0.1:8000',
        readToken: () => 'tok-1',
        notifyUnauthorized: vi.fn(),
        isTerminalStatus: () => false,
        fetchAllEvents: vi.fn().mockResolvedValue({
          events: [],
          job_status: 'running',
          next_after_event_id: null,
        }),
        isHttpAuthOrAccessError: () => null,
      },
      'job-ws-1',
      {},
    );

    const staleSocket = FakeWebSocket.instances[0];
    const savedStaleOnOpen = staleSocket.onopen;

    // Simulate close -> backfill -> reconnect spawning a fresh activeSocket.
    staleSocket.onclose?.({ code: 1006 });
    await Promise.resolve();
    await Promise.resolve();
    await vi.advanceTimersByTimeAsync(1600);

    expect(FakeWebSocket.instances).toHaveLength(2);
    const liveSocket = FakeWebSocket.instances[1];
    liveSocket.readyState = FakeWebSocket.OPEN;

    // Late onopen fires for staleSocket — only staleSocket may be closed.
    savedStaleOnOpen?.();
    expect(staleSocket.close).toHaveBeenCalledWith(1000);
    expect(liveSocket.close).not.toHaveBeenCalled();

    dispose();
    expect(liveSocket.close).toHaveBeenCalledWith(1000);
  });
});
