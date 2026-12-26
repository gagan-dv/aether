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
import { getErrorMessage } from '../utils/errors';
import { authAndPeersApi } from '../services/authAndPeersApi';
import {
  jobsApi,
  mergeJobsUnique,
} from '../services/jobsApi';
import { workersApi, type LocalWorkerState } from '../services/workersApi';
import { createJobNotificationTracker } from '../sync/notifications';
import { useLocalWorkerInterlock } from '../sync/useLocalWorkerInterlock';
import { useSelectedJobStream } from '../sync/useSelectedJobStream';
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
import { isPendingIncomingApproval } from '../utils/domainPolicy';

export const CLUSTER_POLL_INTERVAL_MS = 5000;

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
  getLocalWorkerState: () => Promise<LocalWorkerState>;
  toggleGpuSharing: (workerId: string, nextEnabled: boolean) => Promise<LocalGpuTelemetry>;
}

const DEFAULT_ADAPTER: ClusterSyncAdapter = {
  listJobs: () => jobsApi.listJobs(),
  getJob: (jobId, signal) => jobsApi.getJob(jobId, signal),
  getAllJobEvents: (jobId, afterEventId, signal) =>
    jobsApi.getAllJobEvents(jobId, afterEventId, signal),
  openJobLogStream: (jobId, handlers) => jobsApi.openJobLogStream(jobId, handlers),
  respondToJob: (jobId, decision, options) =>
    jobsApi.respondToJob(jobId, decision, options),
  stopJob: (jobId) => jobsApi.stopJob(jobId),
  getAvailablePeerGpus: () => workersApi.getAvailablePeerGpus(),
  getFriendsSnapshot: () => authAndPeersApi.getFriendsSnapshot(),
  getLocalWorkerState: () => workersApi.getLocalWorkerState(),
  toggleGpuSharing: (workerId, nextEnabled) =>
    workersApi.toggleGpuSharing(workerId, nextEnabled),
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
  const [isInitialLoading, setIsInitialLoading] = useState(true);
  const [isRefreshing, setIsRefreshing] = useState(false);
  const [jobsError, setJobsError] = useState<string | null>(null);
  const [peersError, setPeersError] = useState<string | null>(null);
  const [busyJobIds, setBusyJobIds] = useState<Record<string, boolean>>({});

  const mountedRef = useRef(true);
  const jobsEpochRef = useRef(0);
  const peersEpochRef = useRef(0);
  const refreshInFlightRef = useRef(0);
  const busyJobIdsRef = useRef<Set<string>>(new Set());
  const onOpenJobRef = useRef(onOpenJob);
  onOpenJobRef.current = onOpenJob;

  const beginRefreshing = useCallback(() => {
    refreshInFlightRef.current += 1;
    setIsRefreshing(true);
  }, []);

  const endRefreshing = useCallback(() => {
    refreshInFlightRef.current = Math.max(0, refreshInFlightRef.current - 1);
    if (mountedRef.current && refreshInFlightRef.current === 0) {
      setIsRefreshing(false);
    }
  }, []);

  const notificationTracker = useMemo(
    () =>
      createJobNotificationTracker(user.id, (jobId) =>
        onOpenJobRef.current?.(jobId),
      ),
    [user.id],
  );

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const refreshJobs = useCallback(async () => {
    const epoch = ++jobsEpochRef.current;
    try {
      const data = await adapter.listJobs();
      if (!mountedRef.current || epoch !== jobsEpochRef.current) return;
      setJobsSnapshot(data);
      setJobsError(null);
      notificationTracker.notifyForSnapshot(data);
    } catch (error) {
      if (!mountedRef.current || epoch !== jobsEpochRef.current) return;
      setJobsError(getErrorMessage(error, 'Unable to load training jobs right now.'));
    }
  }, [adapter, notificationTracker]);

  const refreshPeers = useCallback(
    async (options?: { showRefreshing?: boolean }) => {
      const epoch = ++peersEpochRef.current;
      if (options?.showRefreshing) {
        beginRefreshing();
      }
      try {
        const [friendsRes, gpusRes] = await Promise.allSettled([
          adapter.getFriendsSnapshot(),
          adapter.getAvailablePeerGpus(),
        ]);
        if (!mountedRef.current || epoch !== peersEpochRef.current) return;

        const errors: string[] = [];
        if (friendsRes.status === 'fulfilled') {
          setFriendsSnapshot(friendsRes.value);
        } else {
          errors.push(
            getErrorMessage(friendsRes.reason, 'Unable to load peers right now.'),
          );
        }

        if (gpusRes.status === 'fulfilled') {
          setPeerGpus(gpusRes.value);
        } else {
          errors.push(
            getErrorMessage(gpusRes.reason, 'Unable to load available peer GPUs.'),
          );
        }
        setPeersError(errors.length > 0 ? errors.join(' ') : null);
      } finally {
        if (options?.showRefreshing) {
          endRefreshing();
        }
      }
    },
    [adapter, beginRefreshing, endRefreshing],
  );

  const {
    localGpu,
    localWorker,
    workerError,
    isTogglingSharing,
    refreshLocalWorker,
    toggleLocalGpuSharing,
  } = useLocalWorkerInterlock(adapter, mountedRef);

  const {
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
  } = useSelectedJobStream({
    adapter,
    mountedRef,
    refreshJobs,
    refreshPeers,
    onStreamEvent: notificationTracker.notifyForStreamEvent,
  });

  const refreshCluster = useCallback(
    async (options?: { showRefreshing?: boolean }) => {
      if (options?.showRefreshing) {
        beginRefreshing();
      }
      try {
        await Promise.all([refreshJobs(), refreshPeers(), refreshLocalWorker()]);
      } finally {
        if (mountedRef.current) {
          setIsInitialLoading(false);
        }
        if (options?.showRefreshing) {
          endRefreshing();
        }
      }
    },
    [refreshJobs, refreshPeers, refreshLocalWorker, beginRefreshing, endRefreshing],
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

  const runJobMutation = useCallback(
    async (
      jobId: string,
      fallbackError: string,
      request: () => Promise<JobDetail>,
    ) => {
      if (busyJobIdsRef.current.has(jobId)) return;
      setJobActionError(null);
      markJobBusy(jobId, true);
      try {
        const updated = await request();
        applyJobDetailIfSelected(updated);
        await Promise.all([refreshJobs(), refreshPeers()]);
      } catch (error) {
        if (!mountedRef.current) return;
        setJobActionError(getErrorMessage(error, fallbackError));
      } finally {
        if (mountedRef.current) {
          markJobBusy(jobId, false);
        }
      }
    },
    [applyJobDetailIfSelected, markJobBusy, refreshJobs, refreshPeers, setJobActionError],
  );

  const respondToJob = useCallback(
    (jobId: string, decision: JobRespondDecision, approvalId?: string) =>
      runJobMutation(
        jobId,
        `Unable to ${decision === 'approved' ? 'approve' : 'reject'} job.`,
        () =>
          adapter.respondToJob(
            jobId,
            decision,
            approvalId ? { approval_id: approvalId } : undefined,
          ),
      ),
    [adapter, runJobMutation],
  );

  const stopJob = useCallback(
    (jobId: string) =>
      runJobMutation(jobId, 'Unable to stop job.', () => adapter.stopJob(jobId)),
    [adapter, runJobMutation],
  );

  const registerCreatedJob = useCallback(
    (created: JobDetail) => {
      jobsEpochRef.current += 1;
      showCreatedJob(created);
      void refreshJobs();
      void refreshPeers();
    },
    [refreshJobs, refreshPeers, showCreatedJob],
  );

  const allJobs = useMemo(
    () => (jobsSnapshot ? mergeJobsUnique(jobsSnapshot) : []),
    [jobsSnapshot],
  );

  const pendingApprovals = useMemo(
    () => (jobsSnapshot?.received_jobs ?? []).filter(isPendingIncomingApproval),
    [jobsSnapshot],
  );

  const pendingApprovalCount = pendingApprovals.length;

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
