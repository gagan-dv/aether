/**
 * Pure control-plane URL validation, normalization, and host classification helpers (zero I/O).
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

export function tryNormalizeApiBaseUrl(rawUrl: string): string | null {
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

export function formatHostDisplay(url: string): string {
  try {
    return new URL(url).host;
  } catch {
    return url;
  }
}

export function isNonLoopbackUrlHost(url: string): boolean {
  try {
    const { hostname } = new URL(url);
    return Boolean(hostname) && !isLoopbackHost(hostname);
  } catch {
    return false;
  }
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
