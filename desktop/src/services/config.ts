import { isAbortError } from '../utils/errors';
import {
  normalizeApiBaseUrl,
  selectDiscoveredServerUrl,
} from '../utils/serverUrl';

export const API_BASE_URL_STORAGE_KEY = 'aether.api_base_url';

export const DEFAULT_API_BASE_URL = (
  import.meta.env.VITE_API_BASE_URL || 'https://api.65.2.80.12.sslip.io'
).replace(/\/+$/, '');

export interface ServerHealthResult {
  ok: boolean;
  status: number;
  latencyMs: number;
  detail?: string;
}

/**
 * Reads the persisted control-plane base URL at call time, falling back to DEFAULT_API_BASE_URL.
 */
export function getApiBaseUrl(): string {
  try {
    const raw = window.localStorage.getItem(API_BASE_URL_STORAGE_KEY);
    if (!raw) {
      return DEFAULT_API_BASE_URL;
    }
    return normalizeApiBaseUrl(raw);
  } catch {
    return DEFAULT_API_BASE_URL;
  }
}

/**
 * Validates and persists a custom control-plane base URL to localStorage.
 */
export function setApiBaseUrl(url: string): string {
  const normalized = normalizeApiBaseUrl(url);
  try {
    window.localStorage.setItem(API_BASE_URL_STORAGE_KEY, normalized);
  } catch {
    throw new Error('Unable to persist server URL to local storage.');
  }
  return normalized;
}

/**
 * Returns true when a valid custom control-plane base URL is persisted in localStorage.
 */
export function hasCustomApiBaseUrl(): boolean {
  try {
    const raw = window.localStorage.getItem(API_BASE_URL_STORAGE_KEY);
    if (!raw) {
      return false;
    }
    normalizeApiBaseUrl(raw);
    return true;
  } catch {
    return false;
  }
}

/**
 * Clears any custom control-plane base URL and returns DEFAULT_API_BASE_URL.
 */
export function resetApiBaseUrl(): string {
  try {
    window.localStorage.removeItem(API_BASE_URL_STORAGE_KEY);
  } catch {
    // Ignore storage access errors when clearing override.
  }
  return DEFAULT_API_BASE_URL;
}

/**
 * Silently scans the LAN for a control plane when no custom server URL is saved,
 * persisting the best discovered URL unless aborted or overridden while scanning.
 */
export async function autoDiscoverLanServerUrl(
  signal?: AbortSignal,
): Promise<string | null> {
  if (typeof window === 'undefined' || signal?.aborted || hasCustomApiBaseUrl()) {
    return null;
  }
  const scanFn = window.aetherDiscovery?.scan;
  if (typeof scanFn !== 'function') {
    return null;
  }

  try {
    const servers = await scanFn();
    if (signal?.aborted || hasCustomApiBaseUrl()) {
      return null;
    }
    const selected = selectDiscoveredServerUrl(servers);
    return selected ? setApiBaseUrl(selected) : null;
  } catch {
    return null;
  }
}

/**
 * Probes GET <baseUrl>/health with a 5000ms AbortSignal timeout and measures round-trip latency.
 */
export async function testServerHealth(
  baseUrl?: string,
): Promise<ServerHealthResult> {
  let target: string;
  try {
    target =
      baseUrl !== undefined ? normalizeApiBaseUrl(baseUrl) : getApiBaseUrl();
  } catch (error) {
    return {
      ok: false,
      status: 0,
      latencyMs: 0,
      detail:
        error instanceof Error
          ? error.message
          : 'Enter a valid http:// or https:// URL.',
    };
  }

  const controller = new AbortController();
  const timeoutId = window.setTimeout(() => controller.abort(), 5000);
  const startedAt = performance.now();

  try {
    const response = await fetch(`${target}/health`, {
      method: 'GET',
      signal: controller.signal,
    });
    const latencyMs = Math.max(1, Math.round(performance.now() - startedAt));

    let detail: string | undefined;
    let bodyStatusOk = true;
    const contentType = response.headers.get('content-type') ?? '';
    if (contentType.includes('application/json')) {
      try {
        const body = (await response.json()) as {
          status?: unknown;
          detail?: unknown;
        };
        if (typeof body.status === 'string' && body.status !== 'ok') {
          bodyStatusOk = false;
          detail = `Unexpected health status: ${body.status}`;
        } else if (typeof body.detail === 'string') {
          detail = body.detail;
        }
      } catch {
        // Ignore malformed JSON on health probe.
      }
    }

    const ok = response.ok && bodyStatusOk;
    return {
      ok,
      status: response.status,
      latencyMs,
      detail: ok ? undefined : (detail ?? `HTTP ${response.status}`),
    };
  } catch (error) {
    const latencyMs = Math.max(1, Math.round(performance.now() - startedAt));
    const isTimeout = isAbortError(error);
    const isHttps = target.startsWith('https://');
    return {
      ok: false,
      status: 0,
      latencyMs,
      detail: isTimeout
        ? 'Timed out after 5000 ms'
        : isHttps
          ? 'Unreachable — check network, DNS, or HTTPS/TLS certificate'
          : 'Unreachable — check server IP, port 8000, and firewall',
    };
  } finally {
    window.clearTimeout(timeoutId);
  }
}
