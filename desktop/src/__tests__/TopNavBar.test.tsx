import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { TopNavBar } from '../components/TopNavBar';
import type { User } from '../types/aether';

afterEach(() => {
  cleanup();
});

const user: User = {
  id: 'u-1',
  name: 'Gagan',
  email: 'gagan@aether.dev',
  aether_id: 'AETH-GAGA-1234',
  node_label: 'gagan-node',
  created_at: '2026-12-16T00:00:00Z',
};

describe('TopNavBar', () => {
  it('renders brand, 3 centered pill tabs, actionable count badges, Copy ID pill, Settings gear button, and Logout button', () => {
    const onSelectNav = vi.fn();
    const onOpenSettings = vi.fn();
    const onLogout = vi.fn();

    const { container } = render(
      <TopNavBar
        user={user}
        activeNav="home"
        settingsOpen={false}
        pendingApprovalCount={2}
        incomingFriendRequestCount={3}
        onSelectNav={onSelectNav}
        onOpenSettings={onOpenSettings}
        onLogout={onLogout}
        isLoggingOut={false}
      />,
    );

    expect(screen.getByText('Aether')).toBeTruthy();
    expect(screen.getByText('v0.1')).toBeTruthy();
    const centerNav = container.querySelector('.top-nav-pill');
    expect(centerNav?.querySelectorAll('button')).toHaveLength(3);
    expect(centerNav?.textContent).not.toContain('Settings');
    expect(screen.getByRole('button', { name: 'Home' }).getAttribute('aria-current')).toBe('page');
    expect(screen.getByRole('button', { name: /Peers & GPUs/ })).toBeTruthy();
    expect(screen.getByRole('button', { name: /Jobs/ })).toBeTruthy();
    const settingsBtn = screen.getByRole('button', { name: 'Settings' });
    expect(settingsBtn.getAttribute('aria-haspopup')).toBe('dialog');
    expect(settingsBtn.getAttribute('aria-expanded')).toBe('false');
    expect(screen.getByText('2')).toBeTruthy();
    expect(screen.getByText('3')).toBeTruthy();
    expect(screen.getByTitle('3 incoming friend requests')).toBeTruthy();
    expect(screen.getByTitle('2 incoming jobs awaiting approval')).toBeTruthy();
    expect(screen.getByText('AETH-GAGA-1234')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Copy Aether ID AETH-GAGA-1234' })).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: /Peers & GPUs/ }));
    expect(onSelectNav).toHaveBeenCalledWith('peers');

    fireEvent.click(settingsBtn);
    expect(onOpenSettings).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole('button', { name: 'Logout' }));
    expect(onLogout).toHaveBeenCalledTimes(1);
  });

  it('hides count pills when counts are zero', () => {
    render(
      <TopNavBar
        user={user}
        activeNav="home"
        pendingApprovalCount={0}
        incomingFriendRequestCount={0}
        onSelectNav={vi.fn()}
        onOpenSettings={vi.fn()}
        onLogout={vi.fn()}
        isLoggingOut={false}
      />,
    );

    expect(screen.getByRole('button', { name: 'Peers & GPUs' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Jobs' })).toBeTruthy();
    expect(screen.queryByTitle(/incoming friend request/i)).toBeNull();
    expect(screen.queryByTitle(/awaiting approval/i)).toBeNull();
  });
});
