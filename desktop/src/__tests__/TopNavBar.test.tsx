import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { TopNavBar } from '../components/TopNavBar';
import { authAndPeersApi } from '../services/authAndPeersApi';
import type { User } from '../types/aether';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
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
  it('renders brand, 2 centered pill tabs, actionable count badges, account name + Copy ID pill, Logout, and NO Settings or Peers tab', () => {
    const onSelectNav = vi.fn();
    const onLogout = vi.fn();

    const { container } = render(
      <TopNavBar
        user={user}
        activeNav="home"
        pendingApprovalCount={2}
        incomingFriendRequestCount={3}
        onSelectNav={onSelectNav}
        onLogout={onLogout}
        isLoggingOut={false}
      />,
    );

    expect(screen.getByText('Aether')).toBeTruthy();
    expect(screen.getByText('v0.1')).toBeTruthy();
    const centerNav = container.querySelector('.top-nav-pill');
    expect(centerNav?.querySelectorAll('button')).toHaveLength(2);
    expect(centerNav?.textContent).not.toContain('Settings');
    expect(centerNav?.textContent).not.toContain('Peers & GPUs');
    expect(screen.queryByRole('button', { name: 'Settings' })).toBeNull();
    expect(screen.queryByRole('button', { name: /Peers & GPUs/ })).toBeNull();
    expect(screen.getByRole('button', { name: /Home/ }).getAttribute('aria-current')).toBe('page');
    expect(screen.getByRole('button', { name: /Jobs/ })).toBeTruthy();
    expect(screen.getByText('2')).toBeTruthy();
    expect(screen.getByText('3')).toBeTruthy();
    expect(screen.getByTitle('3 incoming friend requests')).toBeTruthy();
    expect(screen.getByTitle('2 incoming jobs awaiting approval')).toBeTruthy();
    expect(screen.getByText('Gagan')).toBeTruthy();
    expect(screen.getByText('AETH-GAGA-1234')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Copy Aether ID AETH-GAGA-1234' })).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: /Jobs/ }));
    expect(onSelectNav).toHaveBeenCalledWith('jobs');

    fireEvent.click(screen.getByRole('button', { name: 'Logout' }));
    expect(onLogout).toHaveBeenCalledTimes(1);
  });

  it('supports inline display name editing with validation and Cancel/Escape', async () => {
    const updatedUser: User = { ...user, name: 'Gagan V' };
    const updateSpy = vi
      .spyOn(authAndPeersApi, 'updateProfileName')
      .mockResolvedValue(updatedUser);
    const onUserUpdated = vi.fn();

    render(
      <TopNavBar
        user={user}
        activeNav="home"
        onSelectNav={vi.fn()}
        onUserUpdated={onUserUpdated}
        onLogout={vi.fn()}
        isLoggingOut={false}
      />,
    );

    // Reject empty name.
    fireEvent.click(screen.getByRole('button', { name: 'Edit display name' }));
    const input = screen.getByLabelText('Display name') as HTMLInputElement;
    fireEvent.change(input, { target: { value: '   ' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save display name' }));
    expect(screen.getByRole('alert').textContent).toBe('Name cannot be empty.');
    expect(updateSpy).not.toHaveBeenCalled();

    // Cancel via Escape restores original view.
    fireEvent.keyDown(input, { key: 'Escape' });
    expect(screen.queryByLabelText('Display name')).toBeNull();
    expect(screen.getByText('Gagan')).toBeTruthy();

    // Save valid updated name.
    fireEvent.click(screen.getByRole('button', { name: 'Edit display name' }));
    fireEvent.change(screen.getByLabelText('Display name'), { target: { value: 'Gagan V' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save display name' }));

    await waitFor(() => {
      expect(updateSpy).toHaveBeenCalledWith('Gagan V');
      expect(onUserUpdated).toHaveBeenCalledWith(updatedUser);
    });
    expect(screen.queryByLabelText('Display name')).toBeNull();
  });

  it('hides count pills when counts are zero', () => {
    render(
      <TopNavBar
        user={user}
        activeNav="home"
        pendingApprovalCount={0}
        incomingFriendRequestCount={0}
        onSelectNav={vi.fn()}
        onLogout={vi.fn()}
        isLoggingOut={false}
      />,
    );

    expect(screen.getByRole('button', { name: 'Home' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Jobs' })).toBeTruthy();
    expect(screen.queryByTitle(/incoming friend request/i)).toBeNull();
    expect(screen.queryByTitle(/awaiting approval/i)).toBeNull();
  });
});
