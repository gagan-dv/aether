import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { LoginView } from '../components/LoginView';
import { RegisterView } from '../components/RegisterView';
import { DEFAULT_API_BASE_URL, getApiBaseUrl } from '../services/config';

beforeEach(() => {
  window.localStorage.clear();
});

afterEach(() => {
  cleanup();
  window.localStorage.clear();
});

describe('Auth views zero-config consumer flow', () => {
  it('renders LoginView and RegisterView with no Server URL, LAN/Remote picker, or discovery controls', () => {
    const { unmount } = render(
      <LoginView onCompleteAuth={vi.fn()} onSwitchToRegister={vi.fn()} />,
    );
    expect(screen.queryByRole('button', { name: /Server URL/i })).toBeNull();
    expect(screen.queryByLabelText(/Server URL/i)).toBeNull();
    expect(screen.queryByRole('tab', { name: /Same Wi-Fi/i })).toBeNull();
    expect(screen.queryByRole('tab', { name: /Different Wi-Fi/i })).toBeNull();
    expect(screen.getByRole('button', { name: 'Sign in' })).toBeTruthy();
    expect(getApiBaseUrl()).toBe(DEFAULT_API_BASE_URL);
    expect(screen.queryByText(/Found on LAN/i)).toBeNull();
    unmount();

    render(<RegisterView onCompleteAuth={vi.fn()} onSwitchToLogin={vi.fn()} />);
    expect(screen.queryByRole('button', { name: /Server URL/i })).toBeNull();
    expect(screen.queryByLabelText(/Server URL/i)).toBeNull();
    expect(screen.queryByRole('tab', { name: /Same Wi-Fi/i })).toBeNull();
    expect(screen.getByRole('button', { name: 'Create Node Account' })).toBeTruthy();
  });
});
