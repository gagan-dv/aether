import { useCallback, useEffect, useState } from 'react';
import { HomeView } from './components/HomeView';
import { JobsView } from './components/JobsView';
import { LoginView } from './components/LoginView';
import { PeersView } from './components/PeersView';
import { RegisterView } from './components/RegisterView';
import { Sidebar } from './components/Sidebar';
import { api, countPendingApprovals, setUnauthorizedHandler } from './services/api';
import type { ActiveNavId, AppScreen, AuthResponse, User } from './types/aether';

const BADGE_POLL_MS = 10000;

export function App() {
  const [screen, setScreen] = useState<AppScreen>('login');
  const [activeNav, setActiveNav] = useState<ActiveNavId>('home');
  const [user, setUser] = useState<User | null>(null);
  const [isHydrating, setIsHydrating] = useState(true);
  const [isLoggingOut, setIsLoggingOut] = useState(false);
  const [pendingApprovalCount, setPendingApprovalCount] = useState(0);
  const [requestedJobId, setRequestedJobId] = useState<string | null>(null);
  const [preselectedWorkerId, setPreselectedWorkerId] = useState<string | null>(null);
  const [openSubmitOnMount, setOpenSubmitOnMount] = useState(false);

  useEffect(() => {
    let active = true;
    async function restoreSession() {
      try {
        const existing = await api.getSession();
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
      setUser(null);
      setPendingApprovalCount(0);
      setRequestedJobId(null);
      setPreselectedWorkerId(null);
      setOpenSubmitOnMount(false);
      setActiveNav('home');
      setScreen('login');
    });
  }, []);

  useEffect(() => {
    if (screen !== 'home' || !user || activeNav !== 'peers') {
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
    setPendingApprovalCount(0);
    setRequestedJobId(null);
    setPreselectedWorkerId(null);
    setOpenSubmitOnMount(false);
    setActiveNav('home');
    setScreen('home');
  }

  async function handleLogout() {
    if (isLoggingOut) return;
    setIsLoggingOut(true);
    try {
      await api.logout();
      setUser(null);
      setPendingApprovalCount(0);
      setRequestedJobId(null);
      setPreselectedWorkerId(null);
      setOpenSubmitOnMount(false);
      setActiveNav('home');
      setScreen('login');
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
