import {
  Activity,
  Home,
  LogOut,
  Network,
  Settings,
} from 'lucide-react';
import type { ActiveNavId, User } from '../types/aether';
import { BrandMark } from './BrandMark';
import { CopyIdControl } from './CopyIdControl';

interface TopNavBarProps {
  user: User;
  activeNav: ActiveNavId;
  settingsOpen?: boolean;
  pendingApprovalCount?: number;
  incomingFriendRequestCount?: number;
  onSelectNav: (nav: ActiveNavId) => void;
  onOpenSettings: () => void;
  onLogout: () => void;
  isLoggingOut: boolean;
}

interface TopNavItem {
  id: ActiveNavId;
  label: string;
  icon: typeof Home;
}

const NAV_ITEMS: TopNavItem[] = [
  { id: 'home', label: 'Home', icon: Home },
  { id: 'peers', label: 'Peers & GPUs', icon: Network },
  { id: 'jobs', label: 'Jobs', icon: Activity },
];

/**
 * Edge-to-edge floating top pill navigation bar.
 */
export function TopNavBar({
  user,
  activeNav,
  settingsOpen = false,
  pendingApprovalCount = 0,
  incomingFriendRequestCount = 0,
  onSelectNav,
  onOpenSettings,
  onLogout,
  isLoggingOut,
}: TopNavBarProps) {
  return (
    <header className="top-nav-shell">
      <div className="top-nav-bar">
        <div className="top-nav-left">
          <div className="brand-lockup">
            <BrandMark />
            <span className="brand-name">Aether</span>
          </div>
          <span className="node-env-tag">v0.1</span>
        </div>

        <nav className="top-nav-pill" aria-label="Primary navigation">
          {NAV_ITEMS.map((item) => {
            const Icon = item.icon;
            const isActive = item.id === activeNav;
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => onSelectNav(item.id)}
                aria-current={isActive ? 'page' : undefined}
                title={item.label}
                className={`top-nav-tab${isActive ? ' is-active' : ''}`}
              >
                <Icon size={14} strokeWidth={1.75} aria-hidden="true" />
                <span>{item.label}</span>
                {item.id === 'peers' && incomingFriendRequestCount > 0 ? (
                  <span
                    className="nav-count-pill is-peers mono-data"
                    title={`${incomingFriendRequestCount} incoming friend request${incomingFriendRequestCount === 1 ? '' : 's'}`}
                  >
                    {incomingFriendRequestCount}
                  </span>
                ) : null}
                {item.id === 'jobs' && pendingApprovalCount > 0 ? (
                  <span
                    className="nav-count-pill mono-data"
                    title={`${pendingApprovalCount} incoming job${pendingApprovalCount === 1 ? '' : 's'} awaiting approval`}
                  >
                    {pendingApprovalCount}
                  </span>
                ) : null}
              </button>
            );
          })}
        </nav>

        <div className="top-nav-right">
          <div className="top-nav-id-pill">
            <span className="top-nav-id-text mono-data">{user.aether_id}</span>
            <CopyIdControl
              value={user.aether_id}
              variant="pill"
              idleLabel="Copy"
            />
          </div>

          <button
            type="button"
            className={`top-nav-settings-btn${settingsOpen ? ' is-active' : ''}`}
            onClick={onOpenSettings}
            aria-label="Settings"
            aria-haspopup="dialog"
            aria-expanded={settingsOpen}
            title="Settings"
          >
            <Settings size={15} strokeWidth={1.75} aria-hidden="true" />
          </button>

          <button
            type="button"
            className="top-nav-logout-btn"
            onClick={onLogout}
            disabled={isLoggingOut}
            aria-label={isLoggingOut ? 'Signing out...' : 'Logout'}
            title={isLoggingOut ? 'Signing out...' : 'Logout'}
          >
            <LogOut size={14} strokeWidth={1.75} aria-hidden="true" />
            <span>{isLoggingOut ? 'Signing out...' : 'Logout'}</span>
          </button>
        </div>
      </div>
    </header>
  );
}
