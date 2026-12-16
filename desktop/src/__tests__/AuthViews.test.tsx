import { cleanup, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { LoginView } from '../components/LoginView';
import { RegisterView } from '../components/RegisterView';
import { getApiBaseUrl, setApiBaseUrl } from '../services/config';

beforeEach(() => {
  window.localStorage.clear();
  delete window.aetherDiscovery;
});

afterEach(() => {
  cleanup();
  window.localStorage.clear();
  delete window.aetherDiscovery;
});

describe('Auth views ServerUrlControl removal and silent LAN discovery', () => {
  it('renders LoginView and RegisterView with no Server URL button or drawer', () => {
    const { unmount } = render(
      <LoginView onCompleteAuth={vi.fn()} onSwitchToRegister={vi.fn()} />,
    );
    expect(screen.queryByRole('button', { name: /Server URL/i })).toBeNull();
    expect(screen.queryByLabelText(/Server URL/i)).toBeNull();
    expect(screen.getByRole('button', { name: 'Sign in' })).toBeTruthy();
    unmount();

    render(<RegisterView onCompleteAuth={vi.fn()} onSwitchToLogin={vi.fn()} />);
    expect(screen.queryByRole('button', { name: /Server URL/i })).toBeNull();
    expect(screen.queryByLabelText(/Server URL/i)).toBeNull();
    expect(screen.getByRole('button', { name: 'Create Node Account' })).toBeTruthy();
  });

  it('silently scans and persists a discovered LAN server on LoginView mount when unset', async () => {
    const scan = vi.fn().mockResolvedValue([
      { ip: '192.168.20.4', port: 8000, url: 'http://192.168.20.4:8000', source: 'udp' as const },
    ]);
    window.aetherDiscovery = { scan };

    render(<LoginView onCompleteAuth={vi.fn()} onSwitchToRegister={vi.fn()} />);

    await waitFor(() => {
      expect(getApiBaseUrl()).toBe('http://192.168.20.4:8000');
    });
    expect(scan).toHaveBeenCalledTimes(1);
    expect(screen.queryByText(/Found on LAN/i)).toBeNull();
    expect(screen.queryByRole('button', { name: /Server URL/i })).toBeNull();
  });

  it('skips silent LAN scan on LoginView mount when a custom server URL is already saved', async () => {
    setApiBaseUrl('http://100.64.0.9:8000');
    const scan = vi.fn().mockResolvedValue([
      { ip: '192.168.20.4', port: 8000, url: 'http://192.168.20.4:8000', source: 'udp' as const },
    ]);
    window.aetherDiscovery = { scan };

    render(<LoginView onCompleteAuth={vi.fn()} onSwitchToRegister={vi.fn()} />);
    await Promise.resolve();

    expect(scan).not.toHaveBeenCalled();
    expect(getApiBaseUrl()).toBe('http://100.64.0.9:8000');
  });
});
