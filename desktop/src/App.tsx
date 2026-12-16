import { useCallback, useEffect, useState } from 'react';
import { HomeView } from './components/HomeView';
import { JobsView } from './components/JobsView';
import { LoginView } from './components/LoginView';
import { PeersView } from './components/PeersView';
import { RegisterView } from './components/RegisterView';
import { SettingsView } from './components/SettingsView';
import { TopNavBar } from './components/TopNavBar';
import {
  api,
  countPendingApprovals,
  getApiBaseUrl,
  resetApiBaseUrl,
  setApiBaseUrl,
  setUnauthorizedHandler,
} from './services/api';
import type {
  ActiveNavId,
  AppScreen,
  AuthResponse,
  LocalWorkerSummary,
  User,
} from './types/aether';
import type { ManagedWorkerStatus } from './vite-env';

const BADGE_POLL_MS = 10000;
const WORKER_STATUS_POLL_MS = 3000;

export function App() {
  const [screen, setScreen] = useState<AppScreen>('login');
  const [activeNav, setActiveNav] = useState<ActiveNavId>('home');
  const [user, setUser] = useState<User | null>(null);
  const [localWorker, setLocalWorker] = useState<LocalWorkerSummary | null>(
    null,
  );
  const [managedWorkerStatus, setManagedWorkerStatus] =
    useState<ManagedWorkerStatus | null>(null);
  const [workerActionBusy, setWorkerActionBusy] = useState(false);
  const [isHydrating, setIsHydrating] = useState(true);
  const [isLoggingOut, setIsLoggingOut] = useState(false);
  const [pendingApprovalCount, setPendingApprovalCount] = useState(0);
  const [requestedJobId, setRequestedJobId] = useState<string | null>(null);
  const [preselectedWorkerId, setPreselectedWorkerId] = useState<string | null>(
    null,
  );
  const [openSubmitOnMount, setOpenSubmitOnMount] = useState(false);

  const resetSessionState = useCallback(() => {
    setUser(null);
    setLocalWorker(null);
    setPendingApprovalCount(0);
    setRequestedJobId(null);
    setPreselectedWorkerId(null);
    setOpenSubmitOnMount(false);
    setActiveNav('home');
    setScreen('login');
  }, []);

  const refreshLocalWorker = useCallback(async () => {
    try {
      const worker = await api.getMyLocalWorker();
      setLocalWorker(worker);
    } catch {
      // Preserve last known local worker state on transient poll failures.
    }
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
    const accessToken = api.getAccessToken();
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
      window.setTimeout(() => void refreshLocalWorker(), 600);
      window.setTimeout(() => void refreshLocalWorker(), 1800);
    } finally {
      setWorkerActionBusy(false);
    }
  }, [workerActionBusy, refreshLocalWorker]);

  const handleStopManagedWorker = useCallback(async () => {
    const stopFn = window.aetherWorker?.stop;
    if (!stopFn || workerActionBusy) {
      return;
    }
    setWorkerActionBusy(true);
    try {
      const next = await stopFn();
      setManagedWorkerStatus(next);
      void refreshLocalWorker();
    } finally {
      setWorkerActionBusy(false);
    }
  }, [workerActionBusy, refreshLocalWorker]);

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
        const existing = await api.getSession();
        if (active && existing) {
          setUser(existing.user);
          setScreen('home');
          void api
            .getMyLocalWorker()
            .then((worker) => {
              if (active) setLocalWorker(worker);
            })
            .catch(() => undefined);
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

  useEffect(() => {
    if (screen !== 'home' || !user || (activeNav !== 'peers' && activeNav !== 'settings')) {
      return;
    }
    let active = true;
    async function syncPendingBadge() {
      try {
        const snapshot = await api.listJobs();
        if (active) {
          setPendingApprovalCount(countPendingApprovals(snapshot));
        }
      } catch {
        // Keep last badge count if poll fails transiently.
      }
    }
    void syncPendingBadge();
    const intervalId = window.setInterval(() => {
      void syncPendingBadge();
    }, BADGE_POLL_MS);
    return () => {
      active = false;
      window.clearInterval(intervalId);
    };
  }, [screen, user, activeNav]);

  function handleAuthenticated(auth: AuthResponse) {
    setUser(auth.user);
    setLocalWorker(null);
    setPendingApprovalCount(0);
    setRequestedJobId(null);
    setPreselectedWorkerId(null);
    setOpenSubmitOnMount(false);
    setActiveNav('home');
    setScreen('home');
    void refreshLocalWorker();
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
      await api.logout();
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
        await api.logout();
      } finally {
        if (nextUrl === null) {
          resetApiBaseUrl();
        } else {
          setApiBaseUrl(nextUrl);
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
      <div className="app-shell">
        <TopNavBar
          user={user}
          activeNav={activeNav}
          pendingApprovalCount={pendingApprovalCount}
          onSelectNav={setActiveNav}
          onLogout={() => void handleLogout()}
          isLoggingOut={isLoggingOut}
        />
        <div className="workspace-frame">
          <div className="workspace-inner">
            {activeNav === 'peers' ? (
              <PeersView user={user} />
            ) : activeNav === 'jobs' ? (
              <JobsView
                user={user}
                requestedJobId={requestedJobId}
                preselectedWorkerId={preselectedWorkerId}
                openSubmitOnMount={openSubmitOnMount}
                onConsumeIntent={handleConsumeJobIntent}
                onPendingApprovalCountChange={setPendingApprovalCount}
                onNavigateToPeers={() => setActiveNav('peers')}
              />
            ) : activeNav === 'settings' ? (
              <SettingsView
                user={user}
                localWorker={localWorker}
                managedWorkerStatus={managedWorkerStatus}
                workerActionBusy={workerActionBusy}
                onStartManagedWorker={handleStartManagedWorker}
                onStopManagedWorker={handleStopManagedWorker}
                onRefreshLocalWorker={refreshLocalWorker}
                onSwitchServerUrl={handleSwitchServerUrl}
                onUserUpdated={setUser}
              />
            ) : (
              <HomeView
                user={user}
                managedWorkerStatus={managedWorkerStatus}
                workerActionBusy={workerActionBusy}
                onStartManagedWorker={handleStartManagedWorker}
                onStopManagedWorker={handleStopManagedWorker}
                onSelectJob={handleOpenJob}
                onNewJob={() => handleOpenNewJob(null)}
                onSubmitJobToWorker={(workerId) => handleOpenNewJob(workerId)}
                onOpenPeers={() => setActiveNav('peers')}
                onPendingApprovalCountChange={setPendingApprovalCount}
              />
            )}
          </div>
        </div>
      </div>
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
