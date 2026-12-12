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
