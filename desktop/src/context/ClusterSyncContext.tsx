import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import { ApiError, api } from '../services/api';
import {
  JOB_LIFECYCLE_EVENT_TYPES,
  countPendingApprovals,
  isTerminalJobStatus,
  mergeJobsUnique,
} from '../services/jobsApi';
import {
  fetchMyWorkersRaw,
  toLocalGpuTelemetry,
  toLocalWorkerSummary,
  type BackendMyWorkersResponse,
} from '../services/workersApi';
import type {
  FriendsSnapshot,
  JobDetail,
  JobEvent,
  JobRespondDecision,
  JobStreamConnectionState,
  JobStreamHandlers,
  JobSummary,
  JobsListSnapshot,
  LocalGpuTelemetry,
  LocalWorkerSummary,
  PeerGpu,
  User,
} from '../types/aether';
import { isPendingJobStatus } from '../utils/format';

export const CLUSTER_POLL_INTERVAL_MS = 5000;
const STREAM_REFRESH_DEBOUNCE_MS = 150;

export interface ClusterSyncAdapter {
  listJobs: () => Promise<JobsListSnapshot>;
  getJob: (jobId: string, signal?: AbortSignal) => Promise<JobDetail>;
  getAllJobEvents: (
    jobId: string,
    afterEventId?: string,
    signal?: AbortSignal,
  ) => Promise<{ events: JobEvent[] }>;
  openJobLogStream: (jobId: string, handlers: JobStreamHandlers) => () => void;
  respondToJob: (
    jobId: string,
    decision: JobRespondDecision,
    options?: { approval_id?: string; worker_id?: string },
  ) => Promise<JobDetail>;
  stopJob: (jobId: string) => Promise<JobDetail>;
  getAvailablePeerGpus: () => Promise<PeerGpu[]>;
  getFriendsSnapshot: () => Promise<FriendsSnapshot>;
  getMyWorkersRaw: () => Promise<BackendMyWorkersResponse>;
  toggleGpuSharing: (workerId: string, nextEnabled: boolean) => Promise<LocalGpuTelemetry>;
}

const DEFAULT_ADAPTER: ClusterSyncAdapter = {
  listJobs: () => api.listJobs(),
  getJob: (jobId, signal) => api.getJob(jobId, signal),
  getAllJobEvents: (jobId, afterEventId, signal) =>
    api.getAllJobEvents(jobId, afterEventId, signal),
  openJobLogStream: (jobId, handlers) => api.openJobLogStream(jobId, handlers),
  respondToJob: (jobId, decision, options) =>
    api.respondToJob(jobId, decision, options),
  stopJob: (jobId) => api.stopJob(jobId),
  getAvailablePeerGpus: () => api.getAvailablePeerGpus(),
  getFriendsSnapshot: () => api.getFriendsSnapshot(),
  getMyWorkersRaw: () => fetchMyWorkersRaw(),
  toggleGpuSharing: (workerId, nextEnabled) =>
    api.toggleGpuSharing(workerId, nextEnabled),
};

export interface ClusterSyncContextValue {
  jobsSnapshot: JobsListSnapshot | null;
  allJobs: JobSummary[];
  pendingApprovals: JobSummary[];
  pendingApprovalCount: number;
  peerGpus: PeerGpu[];
  friendsSnapshot: FriendsSnapshot | null;
  incomingFriendRequestCount: number;
  localGpu: LocalGpuTelemetry | null;
  localWorker: LocalWorkerSummary | null;
  isInitialLoading: boolean;
  isRefreshing: boolean;
  jobsError: string | null;
  peersError: string | null;
  workerError: string | null;
  isTogglingSharing: boolean;

  selectedJobId: string | null;
  selectJob: (jobId: string | null) => void;
  jobDetail: JobDetail | null;
  events: JobEvent[];
  streamState: JobStreamConnectionState;
  isLoadingDetail: boolean;
  jobActionError: string | null;
  busyJobIds: Record<string, boolean>;

  refreshCluster: (options?: { showRefreshing?: boolean }) => Promise<void>;
  refreshJobs: () => Promise<void>;
  refreshPeers: (options?: { showRefreshing?: boolean }) => Promise<void>;
  refreshLocalWorker: () => Promise<void>;
  refreshSelectedJob: () => Promise<void>;
  toggleLocalGpuSharing: () => Promise<void>;
  respondToJob: (
    jobId: string,
    decision: JobRespondDecision,
    approvalId?: string,
  ) => Promise<void>;
  stopJob: (jobId: string) => Promise<void>;
  registerCreatedJob: (created: JobDetail) => void;
}

const ClusterSyncContext = createContext<ClusterSyncContextValue | null>(null);

function appendOrMergeEvents(prev: JobEvent[], incoming: JobEvent[]): JobEvent[] {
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

function getErrorMessage(error: unknown, fallback: string): string {
  return error instanceof ApiError ? error.message : fallback;
}

function pickActiveWorker(response: BackendMyWorkersResponse) {
  return (
    response.workers.find((worker) => worker.status === 'online') ??
    response.workers[0] ??
    null
  );
}

function emitNativeNotification(
  title: string,
  body: string,
  tag: string,
  onClick?: () => void,
): void {
  if (typeof Notification === 'undefined') {
    return;
  }
  const show = () => {
    try {
      const notification = new Notification(title, { body, tag });
      if (onClick) {
        notification.onclick = () => {
          if (typeof window !== 'undefined') {
            window.focus?.();
          }
          onClick();
        };
      }
    } catch {
      // Ignore Notification constructor errors in restricted environments.
    }
  };

  if (Notification.permission === 'granted') {
    show();
    return;
  }
  if (Notification.permission === 'default' && typeof Notification.requestPermission === 'function') {
    void Notification.requestPermission()
      .then((permission) => {
        if (permission === 'granted') {
          show();
        }
      })
      .catch(() => undefined);
  }
}

interface ClusterSyncProviderProps {
  user: User;
  onOpenJob?: (jobId: string) => void;
  adapter?: ClusterSyncAdapter;
  pollIntervalMs?: number;
  children: ReactNode;
}

export function ClusterSyncProvider({
  user,
  onOpenJob,
  adapter = DEFAULT_ADAPTER,
  pollIntervalMs = CLUSTER_POLL_INTERVAL_MS,
  children,
}: ClusterSyncProviderProps) {
  const [jobsSnapshot, setJobsSnapshot] = useState<JobsListSnapshot | null>(null);
  const [peerGpus, setPeerGpus] = useState<PeerGpu[]>([]);
  const [friendsSnapshot, setFriendsSnapshot] = useState<FriendsSnapshot | null>(null);
  const [localGpu, setLocalGpu] = useState<LocalGpuTelemetry | null>(null);
  const [localWorker, setLocalWorker] = useState<LocalWorkerSummary | null>(null);

  const [isInitialLoading, setIsInitialLoading] = useState(true);
  const [isRefreshing, setIsRefreshing] = useState(false);
  const [jobsError, setJobsError] = useState<string | null>(null);
  const [peersError, setPeersError] = useState<string | null>(null);
  const [workerError, setWorkerError] = useState<string | null>(null);
  const [isTogglingSharing, setIsTogglingSharing] = useState(false);

  const [selectedJobId, setSelectedJobIdState] = useState<string | null>(null);
  const [jobDetail, setJobDetail] = useState<JobDetail | null>(null);
  const [events, setEvents] = useState<JobEvent[]>([]);
  const [streamState, setStreamState] = useState<JobStreamConnectionState>('closed');
  const [isLoadingDetail, setIsLoadingDetail] = useState(false);
  const [jobActionError, setJobActionError] = useState<string | null>(null);
  const [busyJobIds, setBusyJobIds] = useState<Record<string, boolean>>({});

  const mountedRef = useRef(true);
  const jobsEpochRef = useRef(0);
  const peersEpochRef = useRef(0);
  const workerEpochRef = useRef(0);
  const detailEpochRef = useRef(0);
  const toggleEpochRef = useRef(0);
  const isTogglingRef = useRef(false);
  const busyJobIdsRef = useRef<Set<string>>(new Set());
  const selectedJobIdRef = useRef<string | null>(selectedJobId);
  selectedJobIdRef.current = selectedJobId;
  const localGpuRef = useRef<LocalGpuTelemetry | null>(localGpu);
  localGpuRef.current = localGpu;
  const onOpenJobRef = useRef(onOpenJob);
  onOpenJobRef.current = onOpenJob;

  // Notification deduplication state (seeded on first snapshot so replays never spam).
  const seededNotificationsRef = useRef(false);
  const notifiedApprovalKeysRef = useRef<Set<string>>(new Set());
  const notifiedTerminalKeysRef = useRef<Set<string>>(new Set());
  const notifiedEventIdsRef = useRef<Set<string>>(new Set());

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const notifyForJobsSnapshot = useCallback(
    (snapshot: JobsListSnapshot) => {
      const pendingIncoming = snapshot.received_jobs.filter(
        (job) => isPendingJobStatus(job.status) && job.approval_decision === 'pending',
      );
      const terminalSent = snapshot.sent_jobs.filter(
        (job) => job.status === 'completed' || job.status === 'failed',
      );

      if (!seededNotificationsRef.current) {
        seededNotificationsRef.current = true;
        for (const job of pendingIncoming) {
          notifiedApprovalKeysRef.current.add(`approval:${job.job_id}`);
        }
        for (const job of terminalSent) {
          notifiedTerminalKeysRef.current.add(`terminal:${job.job_id}:${job.status}`);
        }
        return;
      }

      for (const job of pendingIncoming) {
        const key = `approval:${job.job_id}`;
        if (notifiedApprovalKeysRef.current.has(key)) continue;
        notifiedApprovalKeysRef.current.add(key);
        emitNativeNotification(
          'Job Awaiting Approval',
          `${job.sender_name} submitted "${job.job_name}"`,
          key,
          () => onOpenJobRef.current?.(job.job_id),
        );
      }

      for (const job of terminalSent) {
        const key = `terminal:${job.job_id}:${job.status}`;
        if (notifiedTerminalKeysRef.current.has(key)) continue;
        notifiedTerminalKeysRef.current.add(key);
        const label = job.status === 'completed' ? 'Completed' : 'Failed';
        emitNativeNotification(
          `Job ${label}`,
          `"${job.job_name}" ${job.status === 'completed' ? 'finished successfully.' : 'failed during execution.'}`,
          key,
          () => onOpenJobRef.current?.(job.job_id),
        );
      }
    },
    [],
  );

  const notifyForStreamEvent = useCallback(
    (event: JobEvent, detail: JobDetail | null) => {
      if (!event.event_id || notifiedEventIdsRef.current.has(event.event_id)) {
        return;
      }
      notifiedEventIdsRef.current.add(event.event_id);

      if (!seededNotificationsRef.current || !detail) {
        return;
      }
      if (
        (event.event_type === 'job_completed' || event.event_type === 'job_failed') &&
        detail.sender_user_id === user.id
      ) {
        const status = event.event_type === 'job_completed' ? 'completed' : 'failed';
        const key = `terminal:${detail.job_id}:${status}`;
        if (notifiedTerminalKeysRef.current.has(key)) return;
        notifiedTerminalKeysRef.current.add(key);
        emitNativeNotification(
          `Job ${status === 'completed' ? 'Completed' : 'Failed'}`,
          `"${detail.job_name}" ${status === 'completed' ? 'finished successfully.' : 'failed during execution.'}`,
          event.event_id,
          () => onOpenJobRef.current?.(detail.job_id),
        );
      }
    },
    [user.id],
  );

  const refreshJobs = useCallback(async () => {
    const epoch = ++jobsEpochRef.current;
    try {
      const data = await adapter.listJobs();
      if (!mountedRef.current || epoch !== jobsEpochRef.current) return;
      setJobsSnapshot(data);
      setJobsError(null);
      notifyForJobsSnapshot(data);
    } catch (error) {
      if (!mountedRef.current || epoch !== jobsEpochRef.current) return;
      setJobsError(getErrorMessage(error, 'Unable to load training jobs right now.'));
    }
  }, [adapter, notifyForJobsSnapshot]);

  const refreshPeers = useCallback(
    async (options?: { showRefreshing?: boolean }) => {
      const epoch = ++peersEpochRef.current;
      if (options?.showRefreshing) {
        setIsRefreshing(true);
      }
      try {
        const [friendsRes, gpusRes] = await Promise.allSettled([
          adapter.getFriendsSnapshot(),
          adapter.getAvailablePeerGpus(),
        ]);
        if (!mountedRef.current || epoch !== peersEpochRef.current) return;

        if (friendsRes.status === 'fulfilled') {
          setFriendsSnapshot(friendsRes.value);
          setPeersError(null);
        } else {
          setPeersError(
            getErrorMessage(friendsRes.reason, 'Unable to load peers right now.'),
          );
        }

        if (gpusRes.status === 'fulfilled') {
          setPeerGpus(gpusRes.value);
        }
      } finally {
        if (mountedRef.current && options?.showRefreshing && epoch === peersEpochRef.current) {
          setIsRefreshing(false);
        }
      }
    },
    [adapter],
  );

  const refreshLocalWorker = useCallback(async () => {
    if (isTogglingRef.current) return;
    const startToggleEpoch = toggleEpochRef.current;
    const epoch = ++workerEpochRef.current;
    try {
      const raw = await adapter.getMyWorkersRaw();
      if (
        !mountedRef.current ||
        epoch !== workerEpochRef.current ||
        toggleEpochRef.current !== startToggleEpoch
      ) {
        return;
      }
      const activeWorker = pickActiveWorker(raw);
      setLocalGpu(toLocalGpuTelemetry(activeWorker));
      setLocalWorker(toLocalWorkerSummary(activeWorker));
      setWorkerError(null);
    } catch (error) {
      if (!mountedRef.current || epoch !== workerEpochRef.current) return;
      setWorkerError(
        getErrorMessage(
          error,
          'Unable to reach Aether backend for live GPU telemetry.',
        ),
      );
    }
  }, [adapter]);

  const refreshCluster = useCallback(
    async (options?: { showRefreshing?: boolean }) => {
      if (options?.showRefreshing) {
        setIsRefreshing(true);
      }
      try {
        await Promise.all([refreshJobs(), refreshPeers(), refreshLocalWorker()]);
      } finally {
        if (mountedRef.current) {
          setIsInitialLoading(false);
          if (options?.showRefreshing) {
            setIsRefreshing(false);
          }
        }
      }
    },
    [refreshJobs, refreshPeers, refreshLocalWorker],
  );

  // Visibility-aware single cluster polling loop.
  useEffect(() => {
    let intervalId: number | null = null;

    const startPolling = () => {
      if (intervalId !== null) return;
      intervalId = window.setInterval(() => {
        if (typeof document !== 'undefined' && document.visibilityState === 'hidden') {
          return;
        }
        void refreshCluster();
      }, pollIntervalMs);
    };

    const stopPolling = () => {
      if (intervalId !== null) {
        window.clearInterval(intervalId);
        intervalId = null;
      }
    };

    const handleVisibilityChange = () => {
      if (document.visibilityState === 'visible') {
        void refreshCluster();
        startPolling();
      } else {
        stopPolling();
      }
    };

    void refreshCluster();
    if (typeof document === 'undefined' || document.visibilityState !== 'hidden') {
      startPolling();
    }
    if (typeof document !== 'undefined') {
      document.addEventListener('visibilitychange', handleVisibilityChange);
    }

    return () => {
      stopPolling();
      if (typeof document !== 'undefined') {
        document.removeEventListener('visibilitychange', handleVisibilityChange);
      }
    };
  }, [refreshCluster, pollIntervalMs]);

  const refreshDetailById = useCallback(
    async (jobId: string, expectedEpoch?: number) => {
      try {
        const detail = await adapter.getJob(jobId);
        if (
          !mountedRef.current ||
          selectedJobIdRef.current !== jobId ||
          (expectedEpoch !== undefined && expectedEpoch !== detailEpochRef.current)
        ) {
          return;
        }
        setJobDetail(detail);
        setJobActionError(null);
      } catch {
        // Preserve last loaded detail cleanly on transient poll failures.
      }
    },
    [adapter],
  );

  const refreshSelectedJob = useCallback(async () => {
    const activeJobId = selectedJobIdRef.current;
    if (!activeJobId) return;
    await refreshDetailById(activeJobId, detailEpochRef.current);
  }, [refreshDetailById]);

  const jobDetailRef = useRef<JobDetail | null>(jobDetail);
  jobDetailRef.current = jobDetail;

  // Centralized selected job detail fetch + WebSocket log/lifecycle stream with coalesced refresh.
  useEffect(() => {
    const epoch = ++detailEpochRef.current;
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
      if (refreshTimerId !== null) {
        window.clearTimeout(refreshTimerId);
      }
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
        setJobDetail(detail);
        setJobActionError(null);
        setEvents((prev) => appendOrMergeEvents(prev, feedResult.events));

        if (!isTerminalJobStatus(detail.status)) {
          closeStream = adapter.openJobLogStream(selectedJobId, {
            onConnectionChange: (state) => {
              if (active && epoch === detailEpochRef.current) {
                setStreamState(state);
                if (state === 'connected') {
                  setJobActionError((prev) =>
                    prev === 'Log stream interrupted; reconnecting...' ? null : prev,
                  );
                }
              }
            },
            onEvent: (ev) => {
              if (!active || epoch !== detailEpochRef.current) return;
              setEvents((prev) => appendOrMergeEvents(prev, [ev]));
              notifyForStreamEvent(ev, jobDetailRef.current ?? detail);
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
        if (error instanceof DOMException && error.name === 'AbortError') return;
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
  }, [selectedJobId, adapter, refreshDetailById, refreshJobs, refreshPeers, notifyForStreamEvent]);

  const markJobBusy = useCallback((jobId: string, busy: boolean) => {
    if (busy) {
      busyJobIdsRef.current.add(jobId);
    } else {
      busyJobIdsRef.current.delete(jobId);
    }
    setBusyJobIds((prev) => {
      if (busy) return { ...prev, [jobId]: true };
      const next = { ...prev };
      delete next[jobId];
      return next;
    });
  }, []);

  const toggleLocalGpuSharing = useCallback(async () => {
    const previousGpu = localGpuRef.current;
    if (!previousGpu || isTogglingRef.current || !previousGpu.worker_id) {
      return;
    }
    const workerId = previousGpu.worker_id;
    const nextEnabled = !previousGpu.sharing_enabled;
    toggleEpochRef.current += 1;

    setWorkerError(null);
    setLocalGpu((prev) =>
      prev
        ? {
            ...prev,
            sharing_enabled: nextEnabled,
            worker_status:
              prev.worker_status === 'offline'
                ? 'offline'
                : nextEnabled
                  ? 'online_ready'
                  : 'sharing_paused',
          }
        : prev,
    );

    isTogglingRef.current = true;
    setIsTogglingSharing(true);
    try {
      const confirmedGpu = await adapter.toggleGpuSharing(workerId, nextEnabled);
      toggleEpochRef.current += 1;
      if (mountedRef.current) {
        setLocalGpu(confirmedGpu);
        setLocalWorker((prev) =>
          prev && prev.worker_id === workerId
            ? { ...prev, sharing_enabled: confirmedGpu.sharing_enabled }
            : prev,
        );
      }
    } catch (error) {
      toggleEpochRef.current += 1;
      if (mountedRef.current) {
        setLocalGpu(previousGpu);
        setWorkerError(getErrorMessage(error, 'Failed to update GPU sharing state.'));
      }
    } finally {
      isTogglingRef.current = false;
      if (mountedRef.current) {
        setIsTogglingSharing(false);
      }
    }
  }, [adapter]);

  const respondToJob = useCallback(
    async (jobId: string, decision: JobRespondDecision, approvalId?: string) => {
      if (busyJobIdsRef.current.has(jobId)) return;
      setJobActionError(null);
      markJobBusy(jobId, true);
      try {
        const updated = await adapter.respondToJob(
          jobId,
          decision,
          approvalId ? { approval_id: approvalId } : undefined,
        );
        if (mountedRef.current && selectedJobIdRef.current === jobId) {
          setJobDetail(updated);
        }
        await Promise.all([refreshJobs(), refreshPeers()]);
      } catch (error) {
        if (!mountedRef.current) return;
        setJobActionError(
          getErrorMessage(
            error,
            `Unable to ${decision === 'approved' ? 'approve' : 'reject'} job.`,
          ),
        );
      } finally {
        if (mountedRef.current) {
          markJobBusy(jobId, false);
        }
      }
    },
    [adapter, markJobBusy, refreshJobs, refreshPeers],
  );

  const stopJob = useCallback(
    async (jobId: string) => {
      if (busyJobIdsRef.current.has(jobId)) return;
      setJobActionError(null);
      markJobBusy(jobId, true);
      try {
        const updated = await adapter.stopJob(jobId);
        if (mountedRef.current && selectedJobIdRef.current === jobId) {
          setJobDetail(updated);
        }
        await Promise.all([refreshJobs(), refreshPeers()]);
      } catch (error) {
        if (!mountedRef.current) return;
        setJobActionError(getErrorMessage(error, 'Unable to stop job.'));
      } finally {
        if (mountedRef.current) {
          markJobBusy(jobId, false);
        }
      }
    },
    [adapter, markJobBusy, refreshJobs, refreshPeers],
  );

  const registerCreatedJob = useCallback(
    (created: JobDetail) => {
      jobsEpochRef.current += 1;
      setSelectedJobIdState(created.job_id);
      setJobDetail(created);
      void refreshJobs();
      void refreshPeers();
    },
    [refreshJobs, refreshPeers],
  );

  const selectJob = useCallback((jobId: string | null) => {
    setSelectedJobIdState(jobId);
  }, []);

  const allJobs = useMemo(
    () => (jobsSnapshot ? mergeJobsUnique(jobsSnapshot) : []),
    [jobsSnapshot],
  );

  const pendingApprovals = useMemo(
    () =>
      (jobsSnapshot?.received_jobs ?? []).filter(
        (j) => isPendingJobStatus(j.status) && j.approval_decision === 'pending',
      ),
    [jobsSnapshot],
  );

  const pendingApprovalCount = useMemo(
    () => (jobsSnapshot ? countPendingApprovals(jobsSnapshot) : 0),
    [jobsSnapshot],
  );

  const incomingFriendRequestCount = friendsSnapshot?.incoming_requests.length ?? 0;

  const value = useMemo<ClusterSyncContextValue>(
    () => ({
      jobsSnapshot,
      allJobs,
      pendingApprovals,
      pendingApprovalCount,
      peerGpus,
      friendsSnapshot,
      incomingFriendRequestCount,
      localGpu,
      localWorker,
      isInitialLoading,
      isRefreshing,
      jobsError,
      peersError,
      workerError,
      isTogglingSharing,
      selectedJobId,
      selectJob,
      jobDetail,
      events,
      streamState,
      isLoadingDetail,
      jobActionError,
      busyJobIds,
      refreshCluster,
      refreshJobs,
      refreshPeers,
      refreshLocalWorker,
      refreshSelectedJob,
      toggleLocalGpuSharing,
      respondToJob,
      stopJob,
      registerCreatedJob,
    }),
    [
      jobsSnapshot,
      allJobs,
      pendingApprovals,
      pendingApprovalCount,
      peerGpus,
      friendsSnapshot,
      incomingFriendRequestCount,
      localGpu,
      localWorker,
      isInitialLoading,
      isRefreshing,
      jobsError,
      peersError,
      workerError,
      isTogglingSharing,
      selectedJobId,
      selectJob,
      jobDetail,
      events,
      streamState,
      isLoadingDetail,
      jobActionError,
      busyJobIds,
      refreshCluster,
      refreshJobs,
      refreshPeers,
      refreshLocalWorker,
      refreshSelectedJob,
      toggleLocalGpuSharing,
      respondToJob,
      stopJob,
      registerCreatedJob,
    ],
  );

  return (
    <ClusterSyncContext.Provider value={value}>
      {children}
    </ClusterSyncContext.Provider>
  );
}

export function useClusterSync(): ClusterSyncContextValue {
  const ctx = useContext(ClusterSyncContext);
  if (!ctx) {
    throw new Error('useClusterSync must be used within a ClusterSyncProvider.');
  }
  return ctx;
}
