import {
  Activity,
  Cpu,
  Home,
  LogOut,
  Network,
  Settings,
} from 'lucide-react';
import type { ActiveNavId, SidebarNavId, User } from '../types/aether';
import { BrandMark } from './BrandMark';
import { CopyIdControl } from './CopyIdControl';

interface SidebarProps {
  user: User;
  activeNav: ActiveNavId;
  onSelectNav: (nav: ActiveNavId) => void;
  onLogout: () => void;
  isLoggingOut: boolean;
}

type SidebarNavItem =
  | { id: ActiveNavId; label: string; enabled: true; icon: typeof Home }
  | {
      id: Exclude<SidebarNavId, ActiveNavId>;
      label: string;
      enabled: false;
      icon: typeof Home;
    };

const NAV_ITEMS: SidebarNavItem[] = [
  { id: 'home', label: 'Home', enabled: true, icon: Home },
  { id: 'peers', label: 'Peers & GPUs', enabled: true, icon: Network },
  { id: 'jobs', label: 'Jobs', enabled: false, icon: Activity },
  { id: 'settings', label: 'Settings', enabled: false, icon: Settings },
];

export function Sidebar({
  user,
  activeNav,
  onSelectNav,
  onLogout,
  isLoggingOut,
}: SidebarProps) {
  return (
    <aside className="sidebar" aria-label="Primary navigation">
      <div>
        <div className="sidebar-brand">
          <div className="brand-lockup">
            <BrandMark />
            <span className="brand-name">Aether</span>
          </div>
          <span className="node-env-tag">v0.1</span>
        </div>

        <nav className="sidebar-nav">
          {NAV_ITEMS.map((item) => {
            const Icon = item.icon;
            const isActive = item.id === activeNav;
            return (
              <button
                key={item.id}
                type="button"
                disabled={!item.enabled}
                onClick={
                  item.enabled ? () => onSelectNav(item.id) : undefined
                }
                aria-current={isActive ? 'page' : undefined}
                title={
                  item.enabled
                    ? item.label
                    : `${item.label} view is coming in a later milestone`
                }
                className={`nav-btn${isActive ? ' is-active' : ''}${
                  !item.enabled ? ' is-stub' : ''
                }`}
              >
                <span className="nav-btn-left">
                  <Icon size={15} strokeWidth={1.75} aria-hidden="true" />
                  <span>{item.label}</span>
                </span>
                {!item.enabled ? (
                  <span className="nav-soon-pill">Soon</span>
                ) : null}
              </button>
            );
          })}
        </nav>
      </div>

      <div className="sidebar-footer">
        <div className="sidebar-user-meta">
          <span className="sidebar-user-name">{user.name}</span>
          <span className="sidebar-user-node">
            <Cpu
              size={11}
              strokeWidth={1.75}
              style={{ display: 'inline', verticalAlign: '-1px', marginRight: '5px' }}
              aria-hidden="true"
            />
            {user.node_label}
          </span>
        </div>

        <div className="sidebar-id-pill">
          <span className="sidebar-id-text mono-data">{user.aether_id}</span>
          <CopyIdControl
            value={user.aether_id}
            variant="pill"
            idleLabel="Copy"
          />
        </div>

        <button
          type="button"
          className="logout-btn"
          onClick={onLogout}
          disabled={isLoggingOut}
        >
          <LogOut size={14} strokeWidth={1.75} aria-hidden="true" />
          <span>{isLoggingOut ? 'Signing out...' : 'Logout'}</span>
        </button>
      </div>
    </aside>
  );
}
