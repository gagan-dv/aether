import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  API_BASE_URL_STORAGE_KEY,
  DEFAULT_API_BASE_URL,
  getApiBaseUrl,
  normalizeApiBaseUrl,
  resetApiBaseUrl,
  setApiBaseUrl,
  testServerHealth,
} from '../services/config';

describe('server config normalization and persistence', () => {
  beforeEach(() => {
    window.localStorage.clear();
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    window.localStorage.clear();
  });

  it('normalizes valid http and https URLs by trimming whitespace and trailing slashes', () => {
    expect(normalizeApiBaseUrl('  http://127.0.0.1:8000///  ')).toBe(
      'http://127.0.0.1:8000'
    );
    expect(normalizeApiBaseUrl('https://control.aether.ts.net/api/')).toBe(
      'https://control.aether.ts.net/api'
    );
    expect(normalizeApiBaseUrl('http://100.64.0.10:8000')).toBe(
      'http://100.64.0.10:8000'
    );
  });

  it('rejects empty URLs, unsupported schemes, queries, and fragments', () => {
    expect(() => normalizeApiBaseUrl('')).toThrow();
    expect(() => normalizeApiBaseUrl('   ')).toThrow();
    expect(() => normalizeApiBaseUrl('not-a-url')).toThrow();
    expect(() => normalizeApiBaseUrl('ws://127.0.0.1:8000')).toThrow();
    expect(() => normalizeApiBaseUrl('ftp://127.0.0.1:8000')).toThrow();
    expect(() => normalizeApiBaseUrl('http://127.0.0.1:8000?token=1')).toThrow();
    expect(() => normalizeApiBaseUrl('http://127.0.0.1:8000#frag')).toThrow();
  });

  it('persists, reads, falls back cleanly, and resets server URL in localStorage', () => {
    expect(getApiBaseUrl()).toBe(DEFAULT_API_BASE_URL);

    const saved = setApiBaseUrl('http://100.88.1.5:8000/');
    expect(saved).toBe('http://100.88.1.5:8000');
    expect(window.localStorage.getItem(API_BASE_URL_STORAGE_KEY)).toBe(
      'http://100.88.1.5:8000'
    );
    expect(getApiBaseUrl()).toBe('http://100.88.1.5:8000');

    window.localStorage.setItem(API_BASE_URL_STORAGE_KEY, 'not a valid url');
    expect(getApiBaseUrl()).toBe(DEFAULT_API_BASE_URL);

    const reset = resetApiBaseUrl();
    expect(reset).toBe(DEFAULT_API_BASE_URL);
    expect(window.localStorage.getItem(API_BASE_URL_STORAGE_KEY)).toBeNull();
  });

  it('reports latency on healthy responses and descriptive failures on HTTP, status, or network errors', async () => {
    const okFetch = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      headers: new Headers({ 'content-type': 'application/json' }),
      json: async () => ({ status: 'ok' }),
    });
    vi.stubGlobal('fetch', okFetch);

    const okResult = await testServerHealth('http://100.64.0.10:8000/');
    expect(okResult.ok).toBe(true);
    expect(okResult.status).toBe(200);
    expect(okResult.latencyMs).toBeGreaterThanOrEqual(1);
    expect(okFetch).toHaveBeenCalledWith(
      'http://100.64.0.10:8000/health',
      expect.objectContaining({ method: 'GET' })
    );

    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        headers: new Headers({ 'content-type': 'application/json' }),
        json: async () => ({ status: 'degraded' }),
      })
    );
    const degraded = await testServerHealth('http://100.64.0.10:8000');
    expect(degraded.ok).toBe(false);
    expect(degraded.detail).toContain('degraded');

    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({
        ok: false,
        status: 503,
        headers: new Headers({ 'content-type': 'application/json' }),
        json: async () => ({ detail: 'database unavailable' }),
      })
    );
    const httpErr = await testServerHealth('http://100.64.0.10:8000');
    expect(httpErr.ok).toBe(false);
    expect(httpErr.status).toBe(503);
    expect(httpErr.detail).toContain('database unavailable');

    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('ECONNREFUSED')));
    const netErr = await testServerHealth('http://100.64.0.10:8000');
    expect(netErr.ok).toBe(false);
    expect(netErr.status).toBe(0);
    expect(netErr.detail).toBe('Host unreachable');

    vi.stubGlobal(
      'fetch',
      vi.fn().mockRejectedValue(new DOMException('aborted', 'AbortError'))
    );
    const timeoutErr = await testServerHealth('http://100.64.0.10:8000');
    expect(timeoutErr.ok).toBe(false);
    expect(timeoutErr.status).toBe(0);
    expect(timeoutErr.detail).toBe('Timed out after 5000 ms');

    const invalidResult = await testServerHealth('ws://bad-scheme');
    expect(invalidResult.ok).toBe(false);
    expect(invalidResult.status).toBe(0);
    expect(invalidResult.detail).toBeTruthy();
  });
});
