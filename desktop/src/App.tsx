import { useEffect, useState } from 'react';
import { HomeView } from './components/HomeView';
import { LoginView } from './components/LoginView';
import { PeersView } from './components/PeersView';
import { RegisterView } from './components/RegisterView';
import { Sidebar } from './components/Sidebar';
import { api } from './services/api';
import type { ActiveNavId, AppScreen, AuthResponse, User } from './types/aether';

export function App() {
  const [screen, setScreen] = useState<AppScreen>('login');
  const [activeNav, setActiveNav] = useState<ActiveNavId>('home');
  const [user, setUser] = useState<User | null>(null);
  const [isHydrating, setIsHydrating] = useState(true);
  const [isLoggingOut, setIsLoggingOut] = useState(false);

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

  function handleAuthenticated(auth: AuthResponse) {
    setUser(auth.user);
    setActiveNav('home');
    setScreen('home');
  }

  async function handleLogout() {
    if (isLoggingOut) return;
    setIsLoggingOut(true);
    try {
      await api.logout();
      setUser(null);
      setActiveNav('home');
      setScreen('login');
    } finally {
      setIsLoggingOut(false);
    }
  }

  if (isHydrating) {
    return <main className="auth-stage" aria-busy="true" />;
  }

  if (screen === 'home' && user) {
    return (
      <div className="app-shell">
        <Sidebar
          user={user}
          activeNav={activeNav}
          onSelectNav={setActiveNav}
          onLogout={() => void handleLogout()}
          isLoggingOut={isLoggingOut}
        />
        {activeNav === 'peers' ? <PeersView user={user} /> : <HomeView />}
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
