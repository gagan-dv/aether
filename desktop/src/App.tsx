import { useCallback, useEffect, useRef, useState } from 'react';
import { HomeView } from './components/HomeView';
import { JobsView } from './components/JobsView';
import { LoginView } from './components/LoginView';
import { PeersView } from './components/PeersView';
import { RegisterView } from './components/RegisterView';
import { TopNavBar } from './components/TopNavBar';
import { ClusterSyncProvider, useClusterSync } from './context/ClusterSyncContext';
import { setUnauthorizedHandler } from './services/apiClient';
import { authAndPeersApi } from './services/authAndPeersApi';
import { getApiBaseUrl } from './services/config';
import { workersApi } from './services/workersApi';
import type { ActiveNavId, AppScreen, AuthResponse, User } from './types/aether';
import type { GpuSetupStatus, ManagedWorkerStatus } from './vite-env';

const WORKER_STATUS_POLL_MS = 3000;

interface AuthenticatedShellProps {
  user: User;
  activeNav: ActiveNavId;
  onSelectNav: (nav: ActiveNavId) => void;
  onLogout: () => void;
  isLoggingOut: boolean;
  managedWorkerStatus: ManagedWorkerStatus | null;
  workerActionBusy: boolean;
  onStartManagedWorker?: () => Promise<void>;
  onStopManagedWorker?: () => Promise<void>;
  gpuSetupStatus: GpuSetupStatus | null;
  gpuSetupBusy: boolean;
  onRunGpuSetup?: () => Promise<void>;
  onCancelGpuSetup?: () => Promise<void>;
  requestedJobId: string | null;
  preselectedWorkerId: string | null;
  openSubmitOnMount: boolean;
  onOpenJob: (jobId: string) => void;
  onOpenNewJob: (workerId?: string | null) => void;
  onConsumeJobIntent: () => void;
  onUserUpdated: (user: User) => void;
}

function AuthenticatedShell({
  user,
  activeNav,
  onSelectNav,
  onLogout,
  isLoggingOut,
  managedWorkerStatus,
  workerActionBusy,
  onStartManagedWorker,
  onStopManagedWorker,
  gpuSetupStatus,
  gpuSetupBusy,
  onRunGpuSetup,
  onCancelGpuSetup,
  requestedJobId,
  preselectedWorkerId,
  openSubmitOnMount,
  onOpenJob,
  onOpenNewJob,
  onConsumeJobIntent,
  onUserUpdated,
}: AuthenticatedShellProps) {
  const {
    pendingApprovalCount,
    incomingFriendRequestCount,
    refreshLocalWorker,
  } = useClusterSync();

  const handleStopCallback = useCallback(async () => {
    if (!onStopManagedWorker) return;
    await onStopManagedWorker();
    void refreshLocalWorker();
  }, [onStopManagedWorker, refreshLocalWorker]);
  const handleStop = onStopManagedWorker ? handleStopCallback : undefined;

  return (
    <div className="app-shell">
      <TopNavBar
        user={user}
        activeNav={activeNav}
        pendingApprovalCount={pendingApprovalCount}
        incomingFriendRequestCount={incomingFriendRequestCount}
        onSelectNav={onSelectNav}
        onUserUpdated={onUserUpdated}
        onLogout={onLogout}
        isLoggingOut={isLoggingOut}
      />
      <div className="workspace-frame">
        <div className="workspace-inner">
          {activeNav === 'peers' ? (
            <PeersView
              user={user}
              onSubmitJobToWorker={(workerId) => onOpenNewJob(workerId)}
            />
          ) : activeNav === 'jobs' ? (
            <JobsView
              user={user}
              requestedJobId={requestedJobId}
              preselectedWorkerId={preselectedWorkerId}
              openSubmitOnMount={openSubmitOnMount}
              onConsumeIntent={onConsumeJobIntent}
              onNavigateToPeers={() => onSelectNav('peers')}
            />
          ) : (
            <HomeView
              user={user}
              managedWorkerStatus={managedWorkerStatus}
              workerActionBusy={workerActionBusy}
              onStartManagedWorker={onStartManagedWorker}
              onStopManagedWorker={handleStop}
              gpuSetupStatus={gpuSetupStatus}
              gpuSetupBusy={gpuSetupBusy}
              onRunGpuSetup={onRunGpuSetup}
              onCancelGpuSetup={onCancelGpuSetup}
              onSelectJob={onOpenJob}
              onNewJob={() => onOpenNewJob(null)}
              onSubmitJobToWorker={(workerId) => onOpenNewJob(workerId)}
              onOpenPeers={() => onSelectNav('peers')}
            />
          )}
        </div>
      </div>
    </div>
  );
}

export function App() {
  const [screen, setScreen] = useState<AppScreen>('login');
  const [activeNav, setActiveNav] = useState<ActiveNavId>('home');
  const [user, setUser] = useState<User | null>(null);
  const [managedWorkerStatus, setManagedWorkerStatus] =
    useState<ManagedWorkerStatus | null>(null);
  const [workerActionBusy, setWorkerActionBusy] = useState(false);
  const [gpuSetupStatus, setGpuSetupStatus] = useState<GpuSetupStatus | null>(null);
  const [gpuSetupBusy, setGpuSetupBusy] = useState(false);
  const lastSetupStateRef = useRef<GpuSetupStatus['state']>('idle');
  const [isHydrating, setIsHydrating] = useState(true);
  const [isLoggingOut, setIsLoggingOut] = useState(false);
  const [requestedJobId, setRequestedJobId] = useState<string | null>(null);
  const [preselectedWorkerId, setPreselectedWorkerId] = useState<string | null>(
    null,
  );
  const [openSubmitOnMount, setOpenSubmitOnMount] = useState(false);

  const resetSessionState = useCallback(() => {
    setUser(null);
    setRequestedJobId(null);
    setPreselectedWorkerId(null);
    setOpenSubmitOnMount(false);
    setActiveNav('home');
    setScreen('login');
  }, []);

  const syncManagedWorkerStatus = useCallback(async () => {
    const getStatus = window.aetherWorker?.status;
    if (!getStatus) return;
    try {
      const next = await getStatus();
      setManagedWorkerStatus(next);
    } catch {
      // Ignore IPC transient status errors cleanly.
    }
  }, []);

  const handleStartManagedWorker = useCallback(async () => {
    const startFn = window.aetherWorker?.start;
    const accessToken = authAndPeersApi.getAccessToken();
    if (!startFn || !accessToken || workerActionBusy) {
      return;
    }
    setWorkerActionBusy(true);
    try {
      const next = await startFn({
        apiUrl: getApiBaseUrl(),
        accessToken,
      });
      setManagedWorkerStatus(next);
    } finally {
      setWorkerActionBusy(false);
    }
  }, [workerActionBusy]);

  const handleStopManagedWorker = useCallback(async () => {
    const stopFn = window.aetherWorker?.stop;
    if (!stopFn || workerActionBusy) {
      return;
    }
    setWorkerActionBusy(true);
    try {
      const next = await stopFn();
      setManagedWorkerStatus(next);
    } finally {
      setWorkerActionBusy(false);
    }
  }, [workerActionBusy]);

  const isWorkerActive = Boolean(
    managedWorkerStatus?.running || managedWorkerStatus?.state === 'starting',
  );
  const hasDesktopWorkerBridge =
    typeof window !== 'undefined' && Boolean(window.aetherWorker);
  const hasDesktopSetupBridge =
    typeof window !== 'undefined' && Boolean(window.aetherSetup);

  const handleRunGpuSetup = useCallback(async () => {
    const startSetup = window.aetherSetup?.start;
    if (!startSetup || gpuSetupBusy) {
      return;
    }
    setGpuSetupBusy(true);
    try {
      let meshLoginServer: string | undefined;
      let meshAuthKey: string | undefined;
      try {
        const meshCreds = await workersApi.requestMeshAuthKey();
        meshLoginServer = meshCreds.login_server;
        meshAuthKey = meshCreds.auth_key;
      } catch {
        // Proceed cleanly without mesh enrollment if Headscale is not configured (e.g. 503).
      }
      const next = await startSetup({
        checkOnly: false,
        meshLoginServer,
        meshAuthKey,
      });
      setGpuSetupStatus(next);
    } finally {
      setGpuSetupBusy(false);
    }
  }, [gpuSetupBusy]);

  const handleCancelGpuSetup = useCallback(async () => {
    const cancelSetup = window.aetherSetup?.cancel;
    if (!cancelSetup) {
      return;
    }
    const next = await cancelSetup();
    setGpuSetupStatus(next);
  }, []);

  useEffect(() => {
    const setupBridge = window.aetherSetup;
    if (!setupBridge) {
      return;
    }
    void setupBridge.status().then((initial) => {
      lastSetupStateRef.current = initial.state;
      setGpuSetupStatus(initial);
    }).catch(() => undefined);

    return setupBridge.onProgress((next) => {
      const prev = lastSetupStateRef.current;
      lastSetupStateRef.current = next.state;
      setGpuSetupStatus(next);
      if (
        prev === 'running' &&
        next.state === 'completed' &&
        !next.checkOnly &&
        !next.noGpuDetected
      ) {
        void handleStartManagedWorker();
      }
    });
  }, [handleStartManagedWorker]);

  useEffect(() => {
    void syncManagedWorkerStatus();
  }, [syncManagedWorkerStatus]);

  useEffect(() => {
    if (!isWorkerActive) {
      return;
    }
    const intervalId = window.setInterval(() => {
      void syncManagedWorkerStatus();
    }, WORKER_STATUS_POLL_MS);
    return () => window.clearInterval(intervalId);
  }, [isWorkerActive, syncManagedWorkerStatus]);

  useEffect(() => {
    let active = true;
    async function restoreSession() {
      try {
        const existing = await authAndPeersApi.getSession();
        if (active && existing) {
          setUser(existing.user);
          setScreen('home');
        }
      } finally {
        if (active) {
          setIsHydrating(false);
        }
      }
    }
    void restoreSession();
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    return setUnauthorizedHandler(() => {
      void window.aetherWorker?.stop().then(setManagedWorkerStatus).catch(() => undefined);
      resetSessionState();
    });
  }, [resetSessionState]);

  function handleAuthenticated(auth: AuthResponse) {
    setUser(auth.user);
    setRequestedJobId(null);
    setPreselectedWorkerId(null);
    setOpenSubmitOnMount(false);
    setActiveNav('home');
    setScreen('home');
    void syncManagedWorkerStatus();
  }

  async function handleLogout() {
    if (isLoggingOut) return;
    setIsLoggingOut(true);
    try {
      if (window.aetherWorker) {
        const stopped = await window.aetherWorker.stop().catch(() => null);
        if (stopped) setManagedWorkerStatus(stopped);
      }
      await authAndPeersApi.logout();
      resetSessionState();
    } finally {
      setIsLoggingOut(false);
    }
  }

  const handleOpenJob = useCallback((jobId: string) => {
    setRequestedJobId(jobId);
    setPreselectedWorkerId(null);
    setOpenSubmitOnMount(false);
    setActiveNav('jobs');
  }, []);

  const handleOpenNewJob = useCallback((workerId: string | null = null) => {
    setRequestedJobId(null);
    setPreselectedWorkerId(workerId);
    setOpenSubmitOnMount(true);
    setActiveNav('jobs');
  }, []);

  const handleConsumeJobIntent = useCallback(() => {
    setRequestedJobId(null);
    setPreselectedWorkerId(null);
    setOpenSubmitOnMount(false);
  }, []);

  if (isHydrating) {
    return <main className="auth-stage" aria-busy="true" />;
  }

  if (screen === 'home' && user) {
    return (
      <ClusterSyncProvider
        key={user.id}
        user={user}
        onOpenJob={handleOpenJob}
      >
        <AuthenticatedShell
          user={user}
          activeNav={activeNav}
          onSelectNav={setActiveNav}
          onLogout={() => void handleLogout()}
          isLoggingOut={isLoggingOut}
          managedWorkerStatus={managedWorkerStatus}
          workerActionBusy={workerActionBusy}
          onStartManagedWorker={
            hasDesktopWorkerBridge ? handleStartManagedWorker : undefined
          }
          onStopManagedWorker={
            hasDesktopWorkerBridge ? handleStopManagedWorker : undefined
          }
          gpuSetupStatus={gpuSetupStatus}
          gpuSetupBusy={gpuSetupBusy}
          onRunGpuSetup={hasDesktopSetupBridge ? handleRunGpuSetup : undefined}
          onCancelGpuSetup={
            hasDesktopSetupBridge ? handleCancelGpuSetup : undefined
          }
          requestedJobId={requestedJobId}
          preselectedWorkerId={preselectedWorkerId}
          openSubmitOnMount={openSubmitOnMount}
          onOpenJob={handleOpenJob}
          onOpenNewJob={handleOpenNewJob}
          onConsumeJobIntent={handleConsumeJobIntent}
          onUserUpdated={setUser}
        />
      </ClusterSyncProvider>
    );
  }

  if (screen === 'register') {
    return (
      <RegisterView
        onCompleteAuth={handleAuthenticated}
        onSwitchToLogin={() => setScreen('login')}
      />
    );
  }

  return (
    <LoginView
      onCompleteAuth={handleAuthenticated}
      onSwitchToRegister={() => setScreen('register')}
    />
  );
}

export default App;
