/// <reference types="vite/client" />

export interface ImportMetaEnv {
  readonly VITE_API_BASE_URL?: string;
}

export interface ImportMeta {
  readonly env: ImportMetaEnv;
}

export interface AetherDesktopBridge {
  platform: string;
  runtime: 'electron';
}

export interface ManagedWorkerStartOptions {
  apiUrl: string;
  accessToken: string;
}

export interface ManagedWorkerStatus {
  supported: boolean;
  running: boolean;
  state: 'stopped' | 'starting' | 'running' | 'error';
  pid: number | null;
  apiUrl: string | null;
  startedAt: string | null;
  exitCode: number | null;
  error: string | null;
  recentLogs: string[];
}

export interface AetherWorkerBridge {
  start: (options: ManagedWorkerStartOptions) => Promise<ManagedWorkerStatus>;
  stop: () => Promise<ManagedWorkerStatus>;
  status: () => Promise<ManagedWorkerStatus>;
}

export interface LanDiscoveredServer {
  ip: string;
  port: number;
  url: string;
  hostname?: string;
  source: 'udp' | 'mdns';
}

export interface AetherDiscoveryBridge {
  scan: () => Promise<LanDiscoveredServer[]>;
}

declare global {
  interface Window {
    aetherDesktop?: AetherDesktopBridge;
    aetherWorker?: AetherWorkerBridge;
    aetherDiscovery?: AetherDiscoveryBridge;
  }
}
