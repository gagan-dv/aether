import { useCallback, useEffect, useState } from 'react';
import { HomeView } from './components/HomeView';
import { JobsView } from './components/JobsView';
import { LoginView } from './components/LoginView';
import { PeersView } from './components/PeersView';
import { RegisterView } from './components/RegisterView';
import { SettingsView } from './components/SettingsView';
import { TopNavBar } from './components/TopNavBar';
import { ClusterSyncProvider, useClusterSync } from './context/ClusterSyncContext';
import { setUnauthorizedHandler } from './services/apiClient';
import { authAndPeersApi } from './services/authAndPeersApi';
import { getApiBaseUrl } from './services/config';
import { resetServerUrl, saveServerUrl } from './sync/serverConnectionStore';
import type { ActiveNavId, AppScreen, AuthResponse, User } from './types/aether';
import type { ManagedWorkerStatus } from './vite-env';

const WORKER_STATUS_POLL_MS = 3000;

interface AuthenticatedShellProps {
  user: User;
  activeNav: ActiveNavId;
  onSelectNav: (nav: ActiveNavId) => void;
  settingsOpen: boolean;
  onOpenSettings: () => void;
  onCloseSettings: () => void;
  onLogout: () => void;
  isLoggingOut: boolean;
  managedWorkerStatus: ManagedWorkerStatus | null;
  workerActionBusy: boolean;
  onStartManagedWorker: (onStarted: () => void) => Promise<void>;
  onStopManagedWorker: (onStopped: () => void) => Promise<void>;
  requestedJobId: string | null;
  preselectedWorkerId: string | null;
  openSubmitOnMount: boolean;
  onOpenJob: (jobId: string) => void;
  onOpenNewJob: (workerId?: string | null) => void;
  onConsumeJobIntent: () => void;
  onSwitchServerUrl: (nextUrl: string | null) => Promise<void>;
  onUserUpdated: (user: User) => void;
}

function AuthenticatedShell({
  user,
  activeNav,
  onSelectNav,
  settingsOpen,
  onOpenSettings,
  onCloseSettings,
  onLogout,
  isLoggingOut,
  managedWorkerStatus,
  workerActionBusy,
  onStartManagedWorker,
  onStopManagedWorker,
  requestedJobId,
  preselectedWorkerId,
  openSubmitOnMount,
  onOpenJob,
  onOpenNewJob,
  onConsumeJobIntent,
  onSwitchServerUrl,
  onUserUpdated,
}: AuthenticatedShellProps) {
  const {
    pendingApprovalCount,
    incomingFriendRequestCount,
    localWorker,
    refreshLocalWorker,
  } = useClusterSync();

  const handleStart = useCallback(
    () =>
      onStartManagedWorker(() => {
        window.setTimeout(() => void refreshLocalWorker(), 600);
        window.setTimeout(() => void refreshLocalWorker(), 1800);
      }),
    [onStartManagedWorker, refreshLocalWorker],
  );

  const handleStop = useCallback(
    () =>
      onStopManagedWorker(() => {
        void refreshLocalWorker();
      }),
    [onStopManagedWorker, refreshLocalWorker],
  );

  return (
    <div className="app-shell">
      <TopNavBar
        user={user}
        activeNav={activeNav}
        settingsOpen={settingsOpen}
        pendingApprovalCount={pendingApprovalCount}
        incomingFriendRequestCount={incomingFriendRequestCount}
        onSelectNav={onSelectNav}
        onOpenSettings={onOpenSettings}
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
              onStartManagedWorker={handleStart}
              onStopManagedWorker={handleStop}
              onSelectJob={onOpenJob}
              onNewJob={() => onOpenNewJob(null)}
              onSubmitJobToWorker={(workerId) => onOpenNewJob(workerId)}
              onOpenPeers={() => onSelectNav('peers')}
            />
          )}
        </div>
      </div>

      {settingsOpen ? (
        <SettingsView
          user={user}
          localWorker={localWorker}
          managedWorkerStatus={managedWorkerStatus}
          workerActionBusy={workerActionBusy}
          onStartManagedWorker={handleStart}
          onStopManagedWorker={handleStop}
          onRefreshLocalWorker={refreshLocalWorker}
          onSwitchServerUrl={onSwitchServerUrl}
          onUserUpdated={onUserUpdated}
          onClose={onCloseSettings}
        />
      ) : null}
    </div>
  );
}

export function App() {
  const [screen, setScreen] = useState<AppScreen>('login');
  const [activeNav, setActiveNav] = useState<ActiveNavId>('home');
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [user, setUser] = useState<User | null>(null);
  const [managedWorkerStatus, setManagedWorkerStatus] =
    useState<ManagedWorkerStatus | null>(null);
  const [workerActionBusy, setWorkerActionBusy] = useState(false);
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
    setSettingsOpen(false);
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

  const handleStartManagedWorker = useCallback(
    async (onStarted: () => void) => {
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
        onStarted();
      } finally {
        setWorkerActionBusy(false);
      }
    },
    [workerActionBusy],
  );

  const handleStopManagedWorker = useCallback(
    async (onStopped: () => void) => {
      const stopFn = window.aetherWorker?.stop;
      if (!stopFn || workerActionBusy) {
        return;
      }
      setWorkerActionBusy(true);
      try {
        const next = await stopFn();
        setManagedWorkerStatus(next);
        onStopped();
      } finally {
        setWorkerActionBusy(false);
      }
    },
    [workerActionBusy],
  );

  useEffect(() => {
    void syncManagedWorkerStatus();
  }, [syncManagedWorkerStatus]);

  useEffect(() => {
    if (
      !managedWorkerStatus ||
      (!managedWorkerStatus.running && managedWorkerStatus.state !== 'starting')
    ) {
      return;
    }
    const intervalId = window.setInterval(() => {
      void syncManagedWorkerStatus();
    }, WORKER_STATUS_POLL_MS);
    return () => window.clearInterval(intervalId);
  }, [managedWorkerStatus, syncManagedWorkerStatus]);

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
    setSettingsOpen(false);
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

  const handleSwitchServerUrl = useCallback(
    async (nextUrl: string | null) => {
      try {
        if (window.aetherWorker) {
          const stopped = await window.aetherWorker.stop().catch(() => null);
          if (stopped) setManagedWorkerStatus(stopped);
        }
        await authAndPeersApi.logout();
      } finally {
        if (nextUrl === null) {
          resetServerUrl();
        } else {
          saveServerUrl(nextUrl);
        }
        resetSessionState();
      }
    },
    [resetSessionState],
  );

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
          settingsOpen={settingsOpen}
          onOpenSettings={() => setSettingsOpen(true)}
          onCloseSettings={() => setSettingsOpen(false)}
          onLogout={() => void handleLogout()}
          isLoggingOut={isLoggingOut}
          managedWorkerStatus={managedWorkerStatus}
          workerActionBusy={workerActionBusy}
          onStartManagedWorker={handleStartManagedWorker}
          onStopManagedWorker={handleStopManagedWorker}
          requestedJobId={requestedJobId}
          preselectedWorkerId={preselectedWorkerId}
          openSubmitOnMount={openSubmitOnMount}
          onOpenJob={handleOpenJob}
          onOpenNewJob={handleOpenNewJob}
          onConsumeJobIntent={handleConsumeJobIntent}
          onSwitchServerUrl={handleSwitchServerUrl}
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
