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

export type ConnectionMode = 'lan' | 'remote';
export type DdpHostKind = 'loopback' | 'mesh' | 'lan' | 'remote' | 'auto';

function stripHostBrackets(host: string): string {
  return host.trim().toLowerCase().replace(/^\[|\]$/g, '');
}

function parseIpv4Octets(host: string): [number, number, number, number] | null {
  const parts = host.split('.');
  if (parts.length !== 4) {
    return null;
  }
  const octets = parts.map((part) => (/^\d{1,3}$/.test(part) ? Number(part) : -1));
  if (octets.some((n) => n < 0 || n > 255)) {
    return null;
  }
  return octets as [number, number, number, number];
}

/**
 * Returns true when a host or IP refers to the local loopback interface (handles bracketed IPv6).
 */
export function isLoopbackHost(host: string | null | undefined): boolean {
  if (!host) {
    return false;
  }
  const normalized = stripHostBrackets(host);
  return (
    normalized === '127.0.0.1' ||
    normalized === 'localhost' ||
    normalized === '::1'
  );
}

export function isTailscaleIpv4(host: string | null | undefined): boolean {
  if (!host) {
    return false;
  }
  const normalized = stripHostBrackets(host);
  const octets = parseIpv4Octets(normalized);
  return Boolean(octets && octets[0] === 100 && octets[1] >= 64 && octets[1] <= 127);
}

export function isPrivateLanIpv4(host: string | null | undefined): boolean {
  if (!host) {
    return false;
  }
  const normalized = stripHostBrackets(host);
  if (normalized.endsWith('.local')) {
    return true;
  }
  const octets = parseIpv4Octets(normalized);
  if (!octets) {
    return false;
  }
  return (
    octets[0] === 10 ||
    (octets[0] === 172 && octets[1] >= 16 && octets[1] <= 31) ||
    (octets[0] === 192 && octets[1] === 168)
  );
}

export function inferConnectionMode(url: string): ConnectionMode {
  let hostname = url;
  try {
    hostname = new URL(url).hostname;
  } catch {
    hostname = url;
  }
  return isLoopbackHost(hostname) || isPrivateLanIpv4(hostname) ? 'lan' : 'remote';
}

export function describeDdpHostKind(host: string | null | undefined): DdpHostKind {
  if (!host) {
    return 'auto';
  }
  if (isLoopbackHost(host)) {
    return 'loopback';
  }
  if (isTailscaleIpv4(host)) {
    return 'mesh';
  }
  if (isPrivateLanIpv4(host)) {
    return 'lan';
  }
  return 'remote';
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
