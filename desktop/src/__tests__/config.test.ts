import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  API_BASE_URL_STORAGE_KEY,
  DEFAULT_API_BASE_URL,
  autoDiscoverLanServerUrl,
  getApiBaseUrl,
  hasCustomApiBaseUrl,
  resetApiBaseUrl,
  setApiBaseUrl,
  testServerHealth,
} from '../services/config';
import { isLoopbackHost, normalizeApiBaseUrl } from '../utils/serverUrl';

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

  it('persists, reads, falls back cleanly to the baked cloud URL, and resets server URL in localStorage', async () => {
    const expectedDefault = (
      import.meta.env.VITE_API_BASE_URL || 'https://api.65.2.80.12.sslip.io'
    ).replace(/\/+$/, '');
    expect(DEFAULT_API_BASE_URL).toBe(expectedDefault);
    expect(getApiBaseUrl()).toBe(DEFAULT_API_BASE_URL);

    vi.stubEnv('VITE_API_BASE_URL', '');
    vi.resetModules();
    const freshConfig = await import('../services/config');
    expect(freshConfig.DEFAULT_API_BASE_URL).toBe('https://api.65.2.80.12.sslip.io');
    vi.unstubAllEnvs();
    vi.resetModules();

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
    expect(netErr.detail).toBe('Unreachable — check server IP, port 8000, and firewall');

    const tlsErr = await testServerHealth('https://api.aether.example.com');
    expect(tlsErr.ok).toBe(false);
    expect(tlsErr.status).toBe(0);
    expect(tlsErr.detail).toBe('Unreachable — check network, DNS, or HTTPS/TLS certificate');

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

  it('silently discovers and saves a LAN control plane only when no custom URL is saved', async () => {
    delete window.aetherDiscovery;
    expect(hasCustomApiBaseUrl()).toBe(false);
    expect(await autoDiscoverLanServerUrl()).toBeNull();

    const scanMock = vi.fn().mockResolvedValue([
      { ip: '192.168.1.50', port: 8000, url: 'http://192.168.1.50:8000/', source: 'udp' as const },
    ]);
    window.aetherDiscovery = { scan: scanMock };

    expect(await autoDiscoverLanServerUrl()).toBe('http://192.168.1.50:8000');
    expect(scanMock).toHaveBeenCalledTimes(1);
    expect(hasCustomApiBaseUrl()).toBe(true);
    expect(getApiBaseUrl()).toBe('http://192.168.1.50:8000');

    // Existing custom override is preserved without calling scan again.
    expect(await autoDiscoverLanServerUrl()).toBeNull();
    expect(scanMock).toHaveBeenCalledTimes(1);

    // Failures are swallowed silently.
    resetApiBaseUrl();
    window.aetherDiscovery = { scan: vi.fn().mockRejectedValue(new Error('network down')) };
    expect(await autoDiscoverLanServerUrl()).toBeNull();
    expect(hasCustomApiBaseUrl()).toBe(false);

    // Late discovery responses are ignored when aborted mid-scan.
    const controller = new AbortController();
    window.aetherDiscovery = {
      scan: vi.fn().mockImplementation(async () => {
        controller.abort();
        return [
          { ip: '192.168.1.99', port: 8000, url: 'http://192.168.1.99:8000', source: 'udp' as const },
        ];
      }),
    };
    expect(await autoDiscoverLanServerUrl(controller.signal)).toBeNull();
    expect(hasCustomApiBaseUrl()).toBe(false);
    delete window.aetherDiscovery;
  });

  it('recognizes IPv4, localhost, IPv6, and bracketed IPv6 loopback hosts', () => {
    expect(isLoopbackHost('127.0.0.1')).toBe(true);
    expect(isLoopbackHost('localhost')).toBe(true);
    expect(isLoopbackHost('::1')).toBe(true);
    expect(isLoopbackHost('[::1]')).toBe(true);
    expect(isLoopbackHost('192.168.1.42')).toBe(false);
    expect(isLoopbackHost('100.64.0.10')).toBe(false);
    expect(isLoopbackHost(null)).toBe(false);
  });
});
