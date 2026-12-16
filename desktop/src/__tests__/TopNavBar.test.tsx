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
  it('renders brand, 4 centered pill tabs, pending count, Copy ID pill, and Logout button', () => {
    const onSelectNav = vi.fn();
    const onLogout = vi.fn();

    render(
      <TopNavBar
        user={user}
        activeNav="home"
        pendingApprovalCount={2}
        onSelectNav={onSelectNav}
        onLogout={onLogout}
        isLoggingOut={false}
      />,
    );

    expect(screen.getByText('Aether')).toBeTruthy();
    expect(screen.getByText('v0.1')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Home' }).getAttribute('aria-current')).toBe('page');
    expect(screen.getByRole('button', { name: 'Peers & GPUs' })).toBeTruthy();
    expect(screen.getByRole('button', { name: /Jobs/ })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Settings' })).toBeTruthy();
    expect(screen.getByText('2')).toBeTruthy();
    expect(screen.getByText('AETH-GAGA-1234')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Copy Aether ID AETH-GAGA-1234' })).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Peers & GPUs' }));
    expect(onSelectNav).toHaveBeenCalledWith('peers');

    fireEvent.click(screen.getByRole('button', { name: 'Logout' }));
    expect(onLogout).toHaveBeenCalledTimes(1);
  });
});
