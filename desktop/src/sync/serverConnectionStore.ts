import { useSyncExternalStore } from 'react';
import {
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

let snapshot: ServerConnectionSnapshot = {
  savedUrl: getApiBaseUrl(),
  healthResult: null,
  discoveredServers: [],
};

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
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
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
