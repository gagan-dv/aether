import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from '../App';
import { persistToken, readStoredToken } from '../services/apiClient';
import {
  getServerConnectionSnapshot,
  resetServerConnectionStore,
} from '../sync/serverConnectionStore';
import { API_BASE_URL_STORAGE_KEY } from '../services/config';

const USER_A = {
  id: 'u-alice',
  name: 'Alice',
  email: 'alice@aether.dev',
  aether_id: 'AETH-ALIC-1111',
  node_label: 'alice-node',
  created_at: '2026-12-16T00:00:00Z',
};

function makeJsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

describe('App server switch JWT revocation isolation', () => {
  beforeEach(() => {
    window.localStorage.clear();
    persistToken(null);
    resetServerConnectionStore();
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    window.localStorage.clear();
    persistToken(null);
    resetServerConnectionStore();
    delete window.aetherWorker;
  });

  it('revokes tokA strictly on Server A, never sends tokA to Server B, and aborts cleanly if saveServerUrl throws', async () => {
    window.localStorage.setItem(API_BASE_URL_STORAGE_KEY, 'http://server-a.local:8000');
    persistToken('tokA');
    resetServerConnectionStore();

    const requests: Array<{ url: string; auth: string | null }> = [];
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
      const headers = new Headers(init?.headers);
      requests.push({ url, auth: headers.get('Authorization') });

      if (url.endsWith('/api/v1/auth/me')) return makeJsonResponse(USER_A);
      if (url.endsWith('/api/v1/jobs')) return makeJsonResponse({ sent_jobs: [], received_jobs: [] });
      if (url.endsWith('/api/v1/friends')) return makeJsonResponse({ friends: [], incoming_requests: [], outgoing_requests: [] });
      if (url.endsWith('/api/v1/gpus/available')) return makeJsonResponse({ gpus: [] });
      if (url.endsWith('/api/v1/workers/me')) return makeJsonResponse({ workers: [], heartbeat_timeout_seconds: 30 });
      if (url.endsWith('/api/v1/auth/logout')) return makeJsonResponse({ detail: 'Logged out' });
      return makeJsonResponse({ status: 'ok' });
    });

    const stopMock = vi.fn().mockImplementation(
      () => new Promise((resolve) => window.setTimeout(() => resolve({ supported: true, running: false, state: 'stopped', pid: null, apiUrl: null, startedAt: null, exitCode: null, error: null, recentLogs: [] }), 20)),
    );
    window.aetherWorker = {
      start: vi.fn(),
      stop: stopMock,
      status: vi.fn().mockResolvedValue({ supported: true, running: false, state: 'stopped', pid: null, apiUrl: null, startedAt: null, exitCode: null, error: null, recentLogs: [] }),
    };

    render(<App />);
    await screen.findByRole('button', { name: 'Settings' });

    // 1. Storage failure leaves current session & token completely intact.
    fireEvent.click(screen.getByRole('button', { name: 'Settings' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Advanced / Developer' }));
    const serverInput = await screen.findByLabelText('Server URL');
    const setItemSpy = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('QuotaExceeded');
    });
    fireEvent.change(serverInput, { target: { value: 'http://server-b.local:8000' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await screen.findByText(/Unable to persist server URL/i);
    expect(readStoredToken()).toBe('tokA');
    expect(getServerConnectionSnapshot().savedUrl).toBe('http://server-a.local:8000');
    expect(screen.getByRole('dialog', { name: 'Settings' })).toBeTruthy();

    // 2. Successful switch clears tokA immediately, stops worker, and sends logout ONLY to Server A.
    setItemSpy.mockRestore();
    requests.length = 0;
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));

    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Sign in to Aether' })).toBeTruthy();
    });
    await waitFor(() => {
      expect(requests.some((r) => r.url === 'http://server-a.local:8000/api/v1/auth/logout')).toBe(true);
    });

    expect(readStoredToken()).toBeNull();
    expect(getServerConnectionSnapshot().savedUrl).toBe('http://server-b.local:8000');
    expect(stopMock).toHaveBeenCalledTimes(1);
    const logoutReq = requests.find((r) => r.url.endsWith('/api/v1/auth/logout'));
    expect(logoutReq).toEqual({
      url: 'http://server-a.local:8000/api/v1/auth/logout',
      auth: 'Bearer tokA',
    });
    expect(requests.filter((r) => r.url.startsWith('http://server-b.local:8000'))).toEqual([]);
  });
});
