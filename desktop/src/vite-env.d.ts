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

export interface GpuSetupRunOptions {
  checkOnly?: boolean;
  image?: string;
}

export type GpuSetupState =
  | 'idle'
  | 'running'
  | 'completed'
  | 'skipped_no_gpu'
  | 'cancelled'
  | 'error';

export interface GpuSetupStatus {
  supported: boolean;
  running: boolean;
  state: GpuSetupState;
  step: number;
  totalSteps: number;
  percent: number;
  label: string;
  noGpuDetected: boolean;
  missingItems: string[];
  checkOnly: boolean;
  exitCode: number | null;
  error: string | null;
  recentLogs: string[];
}

export interface AetherSetupBridge {
  start: (options?: GpuSetupRunOptions) => Promise<GpuSetupStatus>;
  cancel: () => Promise<GpuSetupStatus>;
  status: () => Promise<GpuSetupStatus>;
  onProgress: (listener: (status: GpuSetupStatus) => void) => () => void;
}

export interface MeshTransferStatus {
  supported: boolean;
  running: boolean;
  bindHost: string | null;
  transferBaseUrl: string | null;
  error: string | null;
}

export interface AetherTransferBridge {
  start: () => Promise<MeshTransferStatus>;
  status: () => Promise<MeshTransferStatus>;
  stageBundle: (options: { filename: string; bytes: Uint8Array }) => Promise<{ bundlePath: string }>;
  registerJob: (options: {
    jobId: string;
    transferToken: string;
    bundlePath: string;
    expectedBundleSha256: string;
    outputDir?: string;
  }) => Promise<{ outputDir: string; transferBaseUrl: string }>;
  unregisterJob: (jobId: string) => Promise<void>;
  revealArtifact: (options: {
    jobId: string;
    artifactName?: string;
  }) => Promise<{ revealed: boolean; path: string }>;
}

declare global {
  interface Window {
    aetherDesktop?: AetherDesktopBridge;
    aetherWorker?: AetherWorkerBridge;
    aetherSetup?: AetherSetupBridge;
    aetherTransfer?: AetherTransferBridge;
  }
}
