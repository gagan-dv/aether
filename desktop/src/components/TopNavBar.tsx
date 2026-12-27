import { useEffect, useRef, useState, type FormEvent } from 'react';
import {
  Activity,
  Check,
  Home,
  Loader2,
  LogOut,
  Network,
  Pencil,
  X,
} from 'lucide-react';
import { authAndPeersApi } from '../services/authAndPeersApi';
import type { ActiveNavId, User } from '../types/aether';
import { getErrorMessage } from '../utils/errors';
import { BrandMark } from './BrandMark';
import { CopyIdControl } from './CopyIdControl';

interface TopNavBarProps {
  user: User;
  activeNav: ActiveNavId;
  pendingApprovalCount?: number;
  incomingFriendRequestCount?: number;
  onSelectNav: (nav: ActiveNavId) => void;
  onUserUpdated?: (user: User) => void;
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
 * Edge-to-edge floating top pill navigation bar with inline account name editing and copyable Aether ID.
 */
export function TopNavBar({
  user,
  activeNav,
  pendingApprovalCount = 0,
  incomingFriendRequestCount = 0,
  onSelectNav,
  onUserUpdated,
  onLogout,
  isLoggingOut,
}: TopNavBarProps) {
  const [isEditingName, setIsEditingName] = useState(false);
  const [nameInput, setNameInput] = useState(user.name);
  const [nameError, setNameError] = useState<string | null>(null);
  const [isSavingName, setIsSavingName] = useState(false);
  const [nameSaved, setNameSaved] = useState(false);
  const savedTimerRef = useRef<number | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (!isEditingName) {
      setNameInput(user.name);
    }
  }, [user.name, isEditingName]);

  useEffect(() => {
    if (isEditingName) {
      inputRef.current?.focus();
      inputRef.current?.select();
    }
  }, [isEditingName]);

  useEffect(() => {
    return () => {
      if (savedTimerRef.current !== null) {
        window.clearTimeout(savedTimerRef.current);
        savedTimerRef.current = null;
      }
    };
  }, []);

  function closeEditor() {
    setIsEditingName(false);
    setNameInput(user.name);
    setNameError(null);
  }

  async function handleNameSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (isSavingName) return;
    const trimmed = nameInput.trim();
    if (!trimmed) {
      setNameError('Name cannot be empty.');
      return;
    }
    if (trimmed.length > 120) {
      setNameError('Name must be at most 120 characters.');
      return;
    }
    if (trimmed === user.name) {
      closeEditor();
      return;
    }

    setNameError(null);
    setIsSavingName(true);
    try {
      const updated = await authAndPeersApi.updateProfileName(trimmed);
      onUserUpdated?.(updated);
      setIsEditingName(false);
      setNameSaved(true);
      if (savedTimerRef.current !== null) {
        window.clearTimeout(savedTimerRef.current);
      }
      savedTimerRef.current = window.setTimeout(() => {
        savedTimerRef.current = null;
        setNameSaved(false);
      }, 2000);
    } catch (error) {
      setNameError(getErrorMessage(error, 'Unable to update display name.'));
    } finally {
      setIsSavingName(false);
    }
  }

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
          <div className="top-nav-account-wrap">
            <div className="top-nav-id-pill">
              {isEditingName ? (
                <form
                  className="top-nav-name-form"
                  onSubmit={(e) => void handleNameSubmit(e)}
                  noValidate
                >
                  <input
                    ref={inputRef}
                    type="text"
                    aria-label="Display name"
                    className={`top-nav-name-input${nameError ? ' has-error' : ''}`}
                    value={nameInput}
                    maxLength={120}
                    disabled={isSavingName}
                    onChange={(e) => {
                      setNameInput(e.target.value);
                      setNameError(null);
                    }}
                    onKeyDown={(e) => {
                      if (e.key === 'Escape') {
                        closeEditor();
                      }
                    }}
                  />
                  <button
                    type="submit"
                    className="top-nav-name-action is-save"
                    aria-label="Save display name"
                    disabled={isSavingName}
                  >
                    {isSavingName ? (
                      <Loader2 size={12} className="spin" aria-hidden="true" />
                    ) : (
                      <Check size={12} strokeWidth={2.2} aria-hidden="true" />
                    )}
                  </button>
                  <button
                    type="button"
                    className="top-nav-name-action"
                    aria-label="Cancel editing display name"
                    disabled={isSavingName}
                    onClick={closeEditor}
                  >
                    <X size={12} strokeWidth={2} aria-hidden="true" />
                  </button>
                </form>
              ) : (
                <button
                  type="button"
                  className="top-nav-name-btn"
                  onClick={() => {
                    setNameInput(user.name);
                    setNameError(null);
                    setNameSaved(false);
                    setIsEditingName(true);
                  }}
                  aria-label="Edit display name"
                  title="Edit display name"
                >
                  <span className="top-nav-user-name">{user.name}</span>
                  {nameSaved ? (
                    <Check size={11} strokeWidth={2.4} className="is-saved" aria-hidden="true" />
                  ) : (
                    <Pencil size={11} strokeWidth={1.8} aria-hidden="true" />
                  )}
                </button>
              )}

              <span className="top-nav-id-divider" aria-hidden="true" />
              <span className="top-nav-id-text mono-data">{user.aether_id}</span>
              <CopyIdControl
                value={user.aether_id}
                variant="pill"
                idleLabel="Copy"
              />
            </div>

            {nameError ? (
              <div className="top-nav-name-error" role="alert">
                {nameError}
              </div>
            ) : null}
          </div>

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
