import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type MutableRefObject,
} from 'react';
import { getErrorMessage, isAbortError } from '../utils/errors';
import {
  JOB_LIFECYCLE_EVENT_TYPES,
  isTerminalJobStatus,
} from '../services/jobsApi';
import type {
  JobDetail,
  JobEvent,
  JobStreamConnectionState,
  JobStreamHandlers,
} from '../types/aether';

const STREAM_REFRESH_DEBOUNCE_MS = 150;

export function appendOrMergeEvents(prev: JobEvent[], incoming: JobEvent[]): JobEvent[] {
  if (incoming.length === 0) return prev;
  if (
    prev.length > 0 &&
    incoming.length === 1 &&
    incoming[0].seq > prev[prev.length - 1].seq
  ) {
    return [...prev, incoming[0]];
  }
  const bySeq = new Map<number, JobEvent>();
  for (const item of prev) bySeq.set(item.seq, item);
  for (const item of incoming) bySeq.set(item.seq, item);
  return Array.from(bySeq.values()).sort((a, b) => a.seq - b.seq);
}

interface SelectedJobStreamAdapter {
  getJob: (jobId: string, signal?: AbortSignal) => Promise<JobDetail>;
  getAllJobEvents: (
    jobId: string,
    afterEventId?: string,
    signal?: AbortSignal,
  ) => Promise<{ events: JobEvent[] }>;
  openJobLogStream: (jobId: string, handlers: JobStreamHandlers) => () => void;
}

interface UseSelectedJobStreamOptions {
  adapter: SelectedJobStreamAdapter;
  mountedRef: MutableRefObject<boolean>;
  refreshJobs: () => Promise<void>;
  refreshPeers: () => Promise<void>;
  onStreamEvent: (event: JobEvent, detail: JobDetail | null) => void;
}

export function useSelectedJobStream({
  adapter,
  mountedRef,
  refreshJobs,
  refreshPeers,
  onStreamEvent,
}: UseSelectedJobStreamOptions) {
  const [selectedJobId, setSelectedJobIdState] = useState<string | null>(null);
  const [jobDetail, setJobDetail] = useState<JobDetail | null>(null);
  const [events, setEvents] = useState<JobEvent[]>([]);
  const [streamState, setStreamState] = useState<JobStreamConnectionState>('closed');
  const [isLoadingDetail, setIsLoadingDetail] = useState(false);
  const [jobActionError, setJobActionError] = useState<string | null>(null);

  const detailEpochRef = useRef(0);
  const detailVersionRef = useRef(0);
  const selectedJobIdRef = useRef<string | null>(selectedJobId);
  selectedJobIdRef.current = selectedJobId;
  const jobDetailRef = useRef<JobDetail | null>(jobDetail);
  jobDetailRef.current = jobDetail;
  const onStreamEventRef = useRef(onStreamEvent);
  onStreamEventRef.current = onStreamEvent;

  const refreshDetailById = useCallback(
    async (jobId: string, expectedEpoch?: number) => {
      const startVersion = detailVersionRef.current;
      try {
        const detail = await adapter.getJob(jobId);
        if (
          !mountedRef.current ||
          selectedJobIdRef.current !== jobId ||
          detailVersionRef.current !== startVersion ||
          (expectedEpoch !== undefined && expectedEpoch !== detailEpochRef.current)
        ) {
          return;
        }
        setJobDetail(detail);
      } catch {
        // Preserve last loaded detail cleanly on transient poll failures.
      }
    },
    [adapter, mountedRef],
  );

  const refreshSelectedJob = useCallback(async () => {
    const activeJobId = selectedJobIdRef.current;
    if (!activeJobId) return;
    await refreshDetailById(activeJobId, detailEpochRef.current);
  }, [refreshDetailById]);

  useEffect(() => {
    const epoch = ++detailEpochRef.current;
    const loadStartVersion = detailVersionRef.current;
    if (!selectedJobId) {
      setJobDetail(null);
      setEvents([]);
      setStreamState('closed');
      setJobActionError(null);
      setIsLoadingDetail(false);
      return;
    }

    let active = true;
    let closeStream: (() => void) | null = null;
    let refreshTimerId: number | null = null;
    const abortController = new AbortController();

    const clearPendingRefresh = () => {
      if (refreshTimerId !== null) {
        window.clearTimeout(refreshTimerId);
        refreshTimerId = null;
      }
    };

    const runStreamRefresh = () => {
      clearPendingRefresh();
      if (!active || epoch !== detailEpochRef.current) return;
      void refreshDetailById(selectedJobId, epoch);
      void refreshJobs();
      void refreshPeers();
    };

    const scheduleStreamRefresh = () => {
      clearPendingRefresh();
      refreshTimerId = window.setTimeout(
        runStreamRefresh,
        STREAM_REFRESH_DEBOUNCE_MS,
      );
    };

    setJobActionError(null);
    setJobDetail((prev) => (prev?.job_id === selectedJobId ? prev : null));
    setEvents([]);
    setStreamState('closed');
    setIsLoadingDetail(true);

    void Promise.all([
      adapter.getJob(selectedJobId, abortController.signal),
      adapter.getAllJobEvents(selectedJobId, undefined, abortController.signal),
    ])
      .then(([detail, feedResult]) => {
        if (!active || epoch !== detailEpochRef.current) return;
        if (detailVersionRef.current === loadStartVersion) {
          setJobDetail(detail);
        }
        setJobActionError(null);
        setEvents((prev) => appendOrMergeEvents(prev, feedResult.events));

        if (!isTerminalJobStatus(detail.status)) {
          closeStream = adapter.openJobLogStream(selectedJobId, {
            onConnectionChange: (state) => {
              if (active && epoch === detailEpochRef.current) {
                setStreamState(state);
              }
            },
            onEvent: (ev) => {
              if (!active || epoch !== detailEpochRef.current) return;
              setEvents((prev) => appendOrMergeEvents(prev, [ev]));
              onStreamEventRef.current(ev, jobDetailRef.current ?? detail);
              if (JOB_LIFECYCLE_EVENT_TYPES.has(ev.event_type)) {
                scheduleStreamRefresh();
              }
            },
            onStatus: () => {
              runStreamRefresh();
            },
            onError: (message) => {
              if (active && epoch === detailEpochRef.current) {
                setJobActionError(message);
              }
            },
          });
        } else {
          setStreamState('closed');
        }
      })
      .catch((error) => {
        if (!active || epoch !== detailEpochRef.current) return;
        if (isAbortError(error)) return;
        setJobActionError(getErrorMessage(error, 'Unable to load job details.'));
      })
      .finally(() => {
        if (active && epoch === detailEpochRef.current) {
          setIsLoadingDetail(false);
        }
      });

    return () => {
      active = false;
      clearPendingRefresh();
      abortController.abort();
      closeStream?.();
    };
  }, [selectedJobId, adapter, refreshDetailById, refreshJobs, refreshPeers]);

  const selectJob = useCallback((jobId: string | null) => {
    setSelectedJobIdState(jobId);
  }, []);

  const applyJobDetailIfSelected = useCallback((updated: JobDetail) => {
    if (mountedRef.current && selectedJobIdRef.current === updated.job_id) {
      detailVersionRef.current += 1;
      setJobDetail(updated);
    }
  }, [mountedRef]);

  const showCreatedJob = useCallback((created: JobDetail) => {
    detailVersionRef.current += 1;
    setSelectedJobIdState(created.job_id);
    setJobDetail(created);
  }, []);

  return {
    selectedJobId,
    selectJob,
    jobDetail,
    events,
    streamState,
    isLoadingDetail,
    jobActionError,
    setJobActionError,
    refreshSelectedJob,
    applyJobDetailIfSelected,
    showCreatedJob,
  };
}
