export const API_BASE_URL_STORAGE_KEY = 'aether.api_base_url';

export const DEFAULT_API_BASE_URL = (
  import.meta.env.VITE_API_BASE_URL || 'http://127.0.0.1:8000'
).replace(/\/+$/, '');

export interface ServerHealthResult {
  ok: boolean;
  status: number;
  latencyMs: number;
  detail?: string;
}

/**
 * Validates and normalizes an http:// or https:// control-plane base URL without trailing slashes.
 */
export function normalizeApiBaseUrl(rawUrl: string): string {
  const trimmed = rawUrl.trim().replace(/\/+$/, '');
  if (!trimmed) {
    throw new Error('Enter a server URL (e.g. http://127.0.0.1:8000).');
  }

  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    throw new Error('Enter a valid http:// or https:// URL.');
  }

  if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
    throw new Error('Server URL must start with http:// or https://.');
  }
  if (!parsed.hostname) {
    throw new Error('Server URL must include a hostname or IP address.');
  }
  if (parsed.search || parsed.hash) {
    throw new Error('Server URL must not include query parameters or fragments.');
  }

  return parsed.toString().replace(/\/+$/, '');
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

function tryNormalizeApiBaseUrl(rawUrl: string): string | null {
  try {
    return normalizeApiBaseUrl(rawUrl);
  } catch {
    return null;
  }
}

/**
 * Returns true when a host or IP refers to the local loopback interface (handles bracketed IPv6).
 */
export function isLoopbackHost(host: string | null | undefined): boolean {
  if (!host) {
    return false;
  }
  const normalized = host.trim().toLowerCase().replace(/^\[|\]$/g, '');
  return (
    normalized === '127.0.0.1' ||
    normalized === 'localhost' ||
    normalized === '::1'
  );
}

/**
 * Picks the best valid discovered control-plane URL, preferring non-loopback LAN hosts.
 */
export function selectDiscoveredServerUrl(servers: unknown): string | null {
  if (!Array.isArray(servers) || servers.length === 0) {
    return null;
  }

  let firstLoopback: string | null = null;
  for (const entry of servers) {
    const rawUrl = (entry as { url?: unknown } | null)?.url;
    if (typeof rawUrl !== 'string') {
      continue;
    }
    const normalized = tryNormalizeApiBaseUrl(rawUrl);
    if (!normalized) {
      continue;
    }
    const hostname = new URL(normalized).hostname;
    if (!isLoopbackHost(hostname)) {
      return normalized;
    }
    firstLoopback ??= normalized;
  }
  return firstLoopback;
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
    const isTimeout =
      error instanceof DOMException && error.name === 'AbortError';
    return {
      ok: false,
      status: 0,
      latencyMs,
      detail: isTimeout ? 'Timed out after 5000 ms' : 'Host unreachable',
    };
  } finally {
    window.clearTimeout(timeoutId);
  }
}
