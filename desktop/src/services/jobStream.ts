import type {
  JobEvent,
  JobStatus,
  JobStreamHandlers,
} from '../types/aether';
import { getApiBaseUrl } from './config';

interface JobEventsPageResult {
  events: JobEvent[];
  job_status: JobStatus;
  next_after_event_id: string | null;
}

export interface JobLogStreamDeps {
  getApiBaseUrl?: () => string;
  apiBaseUrl?: string;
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

function buildJobWsUrl(baseUrl: string, jobId: string, token: string): string {
  const wsBase = baseUrl.replace(/\/+$/, '').replace(/^http(?=:\/\/)/i, 'ws');
  return `${wsBase}/api/v1/jobs/${encodeURIComponent(jobId)}/ws?token=${encodeURIComponent(token)}`;
}

/**
 * Opens an authenticated WebSocket stream for live job events and status updates
 * with dynamic base URL lookup, cursor backfill, stale tracking, and bounded backoff.
 */
export function createJobLogStream(
  deps: JobLogStreamDeps,
  jobId: string,
  handlers: JobStreamHandlers,
): () => void {
  const initialToken = deps.readToken();
  if (!initialToken) {
    deps.notifyUnauthorized();
    handlers.onError?.('Session expired. Sign in again to stream logs.');
    handlers.onConnectionChange?.('closed');
    return () => undefined;
  }

  let closedByCaller = false;
  let reachedTerminal = false;
  let activeSocket: WebSocket | null = null;
  let activeAbortController: AbortController | null = null;
  let reconnectTimer: number | null = null;
  let reconnectAttempts = 0;
  const seenSeqs = new Set<number>();
  let lastEventId: string | undefined;

  const resolveBaseUrl = (): string =>
    deps.getApiBaseUrl?.() ?? deps.apiBaseUrl ?? getApiBaseUrl();

  const clearReconnectTimer = () => {
    if (reconnectTimer !== null) {
      window.clearTimeout(reconnectTimer);
      reconnectTimer = null;
    }
  };

  const detachSocket = (socket: WebSocket) => {
    socket.onopen = null;
    socket.onmessage = null;
    socket.onerror = null;
    socket.onclose = null;
  };

  const emitEvent = (ev: JobEvent) => {
    if (closedByCaller || seenSeqs.has(ev.seq)) {
      return;
    }
    seenSeqs.add(ev.seq);
    lastEventId = ev.event_id;
    handlers.onEvent?.(ev);
  };

  const syncMissedEvents = async (): Promise<boolean> => {
    if (closedByCaller) return false;
    activeAbortController?.abort();
    const controller = new AbortController();
    activeAbortController = controller;

    try {
      const result = await deps.fetchAllEvents(jobId, lastEventId, controller.signal);
      if (closedByCaller) return false;
      for (const ev of result.events) {
        if (closedByCaller) return false;
        emitEvent(ev);
      }
      if (result.next_after_event_id) {
        lastEventId = result.next_after_event_id;
      }
      if (deps.isTerminalStatus(result.job_status)) {
        reachedTerminal = true;
        if (!closedByCaller) {
          handlers.onStatus?.({
            status: result.job_status,
            terminal: true,
            completed_at: null,
          });
          handlers.onConnectionChange?.('closed');
        }
        return true;
      }
    } catch (error) {
      if (closedByCaller) return false;
      const errInfo = deps.isHttpAuthOrAccessError(error);
      if (
        errInfo &&
        (errInfo.status === 401 || errInfo.status === 403 || errInfo.status === 404)
      ) {
        reachedTerminal = true;
        handlers.onError?.(errInfo.message);
        handlers.onConnectionChange?.('closed');
        return true;
      }
    } finally {
      if (activeAbortController === controller) {
        activeAbortController = null;
      }
    }
    return false;
  };

  const connect = () => {
    if (closedByCaller || reachedTerminal) {
      return;
    }
    const token = deps.readToken();
    if (!token) {
      reachedTerminal = true;
      deps.notifyUnauthorized();
      handlers.onError?.('Session expired. Sign in again to stream logs.');
      handlers.onConnectionChange?.('closed');
      return;
    }

    handlers.onConnectionChange?.('reconnecting');
    const wsUrl = buildJobWsUrl(resolveBaseUrl(), jobId, token);
    const socket = new WebSocket(wsUrl);
    activeSocket = socket;

    socket.onopen = () => {
      if (closedByCaller) {
        detachSocket(socket);
        socket.close(1000);
        return;
      }
      reconnectAttempts = 0;
      handlers.onConnectionChange?.('connected');
    };

    socket.onmessage = (messageEvent) => {
      if (closedByCaller) return;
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
      if (!closedByCaller && !reachedTerminal) {
        handlers.onConnectionChange?.('stale');
      }
    };

    socket.onclose = (closeEvent) => {
      detachSocket(socket);
      if (activeSocket === socket) {
        activeSocket = null;
      }
      if (closedByCaller) {
        return;
      }

      const code = closeEvent?.code ?? 1006;
      if (code === 1000) {
        reachedTerminal = true;
        handlers.onConnectionChange?.('closed');
        return;
      }
      if (code === 4401) {
        reachedTerminal = true;
        deps.notifyUnauthorized();
        handlers.onError?.('Session expired or revoked. Sign in again.');
        handlers.onConnectionChange?.('closed');
        return;
      }
      if (code === 4403 || code === 4404 || code === 1008) {
        reachedTerminal = true;
        handlers.onError?.(closeEvent?.reason || 'Log stream closed by server.');
        handlers.onConnectionChange?.('closed');
        return;
      }

      handlers.onConnectionChange?.('stale');
      void syncMissedEvents().then((done) => {
        if (closedByCaller || reachedTerminal || done) return;
        clearReconnectTimer();
        const backoffMs = Math.min(30_000, 1500 * Math.pow(2, Math.min(reconnectAttempts, 5)));
        reconnectAttempts += 1;
        reconnectTimer = window.setTimeout(connect, backoffMs);
      });
    };
  };

  connect();

  return () => {
    closedByCaller = true;
    clearReconnectTimer();
    activeAbortController?.abort();
    activeAbortController = null;
    if (activeSocket !== null) {
      detachSocket(activeSocket);
      activeSocket.close(1000);
      activeSocket = null;
    }
  };
}
