import { useCallback, useEffect, useState } from 'react';
import { HomeView } from './components/HomeView';
import { JobsView } from './components/JobsView';
import { LoginView } from './components/LoginView';
import { PeersView } from './components/PeersView';
import { RegisterView } from './components/RegisterView';
import { SettingsView } from './components/SettingsView';
import { Sidebar } from './components/Sidebar';
import {
  api,
  countPendingApprovals,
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

const BADGE_POLL_MS = 10000;

export function App() {
  const [screen, setScreen] = useState<AppScreen>('login');
  const [activeNav, setActiveNav] = useState<ActiveNavId>('home');
  const [user, setUser] = useState<User | null>(null);
  const [localWorker, setLocalWorker] = useState<LocalWorkerSummary | null>(
    null,
  );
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
  }

  async function handleLogout() {
    if (isLoggingOut) return;
    setIsLoggingOut(true);
    try {
      await api.logout();
      resetSessionState();
    } finally {
      setIsLoggingOut(false);
    }
  }

  const handleSwitchServerUrl = useCallback(
    async (nextUrl: string | null) => {
      try {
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
        <Sidebar
          user={user}
          activeNav={activeNav}
          pendingApprovalCount={pendingApprovalCount}
          onSelectNav={setActiveNav}
          onLogout={() => void handleLogout()}
          isLoggingOut={isLoggingOut}
        />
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
            onRefreshLocalWorker={refreshLocalWorker}
            onSwitchServerUrl={handleSwitchServerUrl}
            onUserUpdated={setUser}
          />
        ) : (
          <HomeView
            user={user}
            onSelectJob={handleOpenJob}
            onNewJob={() => handleOpenNewJob(null)}
            onSubmitJobToWorker={(workerId) => handleOpenNewJob(workerId)}
            onOpenPeers={() => setActiveNav('peers')}
            onPendingApprovalCountChange={setPendingApprovalCount}
          />
        )}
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
