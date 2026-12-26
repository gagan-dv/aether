import type {
  JobEvent,
  JobStatus,
  JobStreamHandlers,
} from '../types/aether';

interface JobEventsPageResult {
  events: JobEvent[];
  job_status: JobStatus;
  next_after_event_id: string | null;
}

export interface JobLogStreamDeps {
  getApiBaseUrl: () => string;
  readToken: () => string | null;
  notifyUnauthorized: () => void;
  isTerminalStatus: (status: JobStatus) => boolean;
  fetchAllEvents: (
    jobId: string,
    initialAfterEventId?: string,
    signal?: AbortSignal,
  ) => Promise<JobEventsPageResult>;
  isHttpAuthOrAccessError: (error: unknown) => { status?: number; message: string } | null;
}

const MAX_BACKOFF_MS = 30_000;
const BASE_BACKOFF_MS = 1_500;

function buildJobWsUrl(baseUrl: string, jobId: string, token: string): string {
  const wsBase = baseUrl.replace(/\/+$/, '').replace(/^http(?=:\/\/)/i, 'ws');
  return `${wsBase}/api/v1/jobs/${encodeURIComponent(jobId)}/ws?token=${encodeURIComponent(token)}`;
}

/**
 * Opens an authenticated WebSocket stream for live job events and status updates
 * with deterministic timer/socket disposal, cursor backfill, and bounded backoff.
 */
export function createJobLogStream(
  deps: JobLogStreamDeps,
  jobId: string,
  handlers: JobStreamHandlers,
): () => void {
  let disposed = false;
  let reachedTerminal = false;
  let activeSocket: WebSocket | null = null;
  let syncAbort: AbortController | null = null;
  let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  let reconnectAttempts = 0;
  let lastEventId: string | undefined;
  const seenSeqs = new Set<number>();

  const clearReconnectTimer = () => {
    if (reconnectTimer !== null) {
      globalThis.clearTimeout(reconnectTimer);
      reconnectTimer = null;
    }
  };

  const closeSocketSafely = (socket: WebSocket, closeCode?: number) => {
    socket.onopen = null;
    socket.onmessage = null;
    socket.onerror = null;
    socket.onclose = null;
    if (closeCode !== undefined && socket.readyState < WebSocket.CLOSING) {
      try {
        socket.close(closeCode);
      } catch {
        // Ignore close failures on tearing down sockets.
      }
    }
  };

  const cleanupSocket = (closeCode?: number) => {
    const socket = activeSocket;
    activeSocket = null;
    if (!socket) return;
    closeSocketSafely(socket, closeCode);
  };

  const abortSync = () => {
    if (syncAbort) {
      syncAbort.abort();
      syncAbort = null;
    }
  };

  const terminate = (notifyClosed: boolean, errorMessage?: string) => {
    reachedTerminal = true;
    clearReconnectTimer();
    abortSync();
    cleanupSocket();
    if (!disposed) {
      if (errorMessage) {
        handlers.onError?.(errorMessage);
      }
      if (notifyClosed) {
        handlers.onConnectionChange?.('closed');
      }
    }
  };

  const emitEvent = (ev: JobEvent) => {
    if (disposed || seenSeqs.has(ev.seq)) {
      return;
    }
    seenSeqs.add(ev.seq);
    lastEventId = ev.event_id;
    handlers.onEvent?.(ev);
  };

  const syncMissedEvents = async (): Promise<boolean> => {
    if (disposed || reachedTerminal) return true;
    abortSync();
    const controller = new AbortController();
    syncAbort = controller;

    try {
      const result = await deps.fetchAllEvents(jobId, lastEventId, controller.signal);
      if (disposed || controller.signal.aborted) return true;
      for (const ev of result.events) {
        if (disposed) return true;
        emitEvent(ev);
      }
      if (result.next_after_event_id) {
        lastEventId = result.next_after_event_id;
      }
      if (deps.isTerminalStatus(result.job_status)) {
        handlers.onStatus?.({
          status: result.job_status,
          terminal: true,
          completed_at: null,
        });
        terminate(true);
        return true;
      }
      return false;
    } catch (error) {
      if (disposed || controller.signal.aborted) return true;
      const errInfo = deps.isHttpAuthOrAccessError(error);
      if (
        errInfo &&
        (errInfo.status === 401 || errInfo.status === 403 || errInfo.status === 404)
      ) {
        if (errInfo.status === 401) {
          deps.notifyUnauthorized();
        }
        terminate(true, errInfo.message);
        return true;
      }
      return false;
    } finally {
      if (syncAbort === controller) {
        syncAbort = null;
      }
    }
  };

  const scheduleReconnect = () => {
    if (disposed || reachedTerminal) return;
    clearReconnectTimer();
    const delayMs = Math.min(
      MAX_BACKOFF_MS,
      BASE_BACKOFF_MS * Math.pow(2, Math.min(reconnectAttempts, 5)),
    );
    reconnectAttempts += 1;
    reconnectTimer = globalThis.setTimeout(() => {
      reconnectTimer = null;
      connect();
    }, delayMs);
  };

  const connect = () => {
    if (disposed || reachedTerminal) return;

    const token = deps.readToken();
    if (!token) {
      deps.notifyUnauthorized();
      terminate(true, 'Session expired. Sign in again to stream logs.');
      return;
    }

    handlers.onConnectionChange?.('reconnecting');
    const baseUrl = deps.getApiBaseUrl();
    const socket = new WebSocket(buildJobWsUrl(baseUrl, jobId, token));
    activeSocket = socket;

    socket.onopen = () => {
      if (disposed || activeSocket !== socket) {
        closeSocketSafely(socket, 1000);
        return;
      }
      reconnectAttempts = 0;
      handlers.onConnectionChange?.('connected');
    };

    socket.onmessage = (messageEvent) => {
      if (disposed || activeSocket !== socket) return;
      try {
        const frame = JSON.parse(String(messageEvent.data)) as
          | ({ type: 'event' } & JobEvent)
          | {
              type: 'status';
              status: JobStatus;
              terminal?: boolean;
              completed_at?: string | null;
            };

        if (frame.type === 'event') {
          emitEvent(frame);
        } else if (frame.type === 'status') {
          handlers.onStatus?.({
            status: frame.status,
            terminal: Boolean(frame.terminal || deps.isTerminalStatus(frame.status)),
            completed_at: frame.completed_at ?? null,
          });
        }
      } catch {
        // Ignore malformed non-JSON frame defensively.
      }
    };

    socket.onerror = () => {
      if (!disposed && !reachedTerminal && activeSocket === socket) {
        handlers.onConnectionChange?.('stale');
      }
    };

    socket.onclose = (closeEvent) => {
      if (activeSocket !== socket) return;
      cleanupSocket();
      if (disposed || reachedTerminal) return;

      const code = closeEvent?.code ?? 1006;
      if (code === 1000) {
        terminate(true);
        return;
      }
      if (code === 4401) {
        deps.notifyUnauthorized();
        terminate(true, 'Session expired or revoked. Sign in again.');
        return;
      }
      if (code === 4403 || code === 4404 || code === 1008) {
        terminate(true, closeEvent?.reason || 'Log stream closed by server.');
        return;
      }

      handlers.onConnectionChange?.('stale');
      void syncMissedEvents().then((shouldStop) => {
        if (!shouldStop && !disposed && !reachedTerminal) {
          scheduleReconnect();
        }
      });
    };
  };

  connect();

  return () => {
    disposed = true;
    clearReconnectTimer();
    abortSync();
    cleanupSocket(1000);
  };
}
