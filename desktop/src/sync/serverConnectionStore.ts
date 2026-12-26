import { useSyncExternalStore } from 'react';
import {
  API_BASE_URL_STORAGE_KEY,
  getApiBaseUrl,
  resetApiBaseUrl,
  setApiBaseUrl,
  type ServerHealthResult,
} from '../services/config';
import type { LanDiscoveredServer } from '../vite-env';

export interface ServerConnectionSnapshot {
  savedUrl: string;
  healthResult: ServerHealthResult | null;
  discoveredServers: LanDiscoveredServer[];
}

type Listener = () => void;

const listeners = new Set<Listener>();
let storageListenerAttached = false;

let snapshot: ServerConnectionSnapshot = {
  savedUrl: getApiBaseUrl(),
  healthResult: null,
  discoveredServers: [],
};

function handleStorageEvent(event: StorageEvent): void {
  if (event.key === API_BASE_URL_STORAGE_KEY || event.key === null) {
    syncSavedServerUrl();
  }
}

function ensureStorageListener(): void {
  if (storageListenerAttached || typeof window === 'undefined') {
    return;
  }
  storageListenerAttached = true;
  window.addEventListener('storage', handleStorageEvent);
}

function emit(): void {
  for (const listener of listeners) {
    listener();
  }
}

function updateSnapshot(patch: Partial<ServerConnectionSnapshot>): void {
  snapshot = { ...snapshot, ...patch };
  emit();
}

export function subscribeServerConnection(listener: Listener): () => void {
  ensureStorageListener();
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
    if (listeners.size === 0 && storageListenerAttached && typeof window !== 'undefined') {
      window.removeEventListener('storage', handleStorageEvent);
      storageListenerAttached = false;
    }
  };
}

export function getServerConnectionSnapshot(): ServerConnectionSnapshot {
  return snapshot;
}

export function syncSavedServerUrl(): string {
  const current = getApiBaseUrl();
  if (snapshot.savedUrl !== current) {
    updateSnapshot({ savedUrl: current });
  }
  return current;
}

export function saveServerUrl(url: string): string {
  const persisted = setApiBaseUrl(url);
  updateSnapshot({ savedUrl: persisted });
  return persisted;
}

export function resetServerUrl(): string {
  const restored = resetApiBaseUrl();
  updateSnapshot({ savedUrl: restored, healthResult: null });
  return restored;
}

export function setServerHealthResult(result: ServerHealthResult | null): void {
  updateSnapshot({ healthResult: result });
}

export function setDiscoveredLanServers(servers: LanDiscoveredServer[]): void {
  updateSnapshot({ discoveredServers: servers });
}

export function resetServerConnectionStore(): void {
  snapshot = {
    savedUrl: getApiBaseUrl(),
    healthResult: null,
    discoveredServers: [],
  };
  emit();
}

/**
 * Shared control-plane connection snapshot consumed directly by ServerUrlControl and SettingsView.
 */
export function useServerConnection(): ServerConnectionSnapshot {
  return useSyncExternalStore(
    subscribeServerConnection,
    getServerConnectionSnapshot,
    getServerConnectionSnapshot,
  );
}
