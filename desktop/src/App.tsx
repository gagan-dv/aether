import { useEffect, useState } from 'react';
import { HomeView } from './components/HomeView';
import { LoginView } from './components/LoginView';
import { RegisterView } from './components/RegisterView';
import { api } from './services/api';
import type { AppScreen, AuthResponse, User } from './types/aether';

export function App() {
  const [screen, setScreen] = useState<AppScreen>('login');
  const [user, setUser] = useState<User | null>(null);
  const [isHydrating, setIsHydrating] = useState(true);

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
    setScreen('home');
  }

  async function handleLogout() {
    await api.logout();
    setUser(null);
    setScreen('login');
  }

  if (isHydrating) {
    return <main className="auth-stage" aria-busy="true" />;
  }

  if (screen === 'home' && user) {
    return <HomeView user={user} onLogout={handleLogout} />;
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
