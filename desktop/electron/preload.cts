import { contextBridge, ipcRenderer } from 'electron';

interface WorkerStartOptions {
  apiUrl: string;
  accessToken: string;
}

interface SetupRunOptions {
  checkOnly?: boolean;
  image?: string;
}

interface StageBundleOptions {
  filename: string;
  bytes: Uint8Array;
}

interface RegisterTransferJobOptions {
  jobId: string;
  transferToken: string;
  bundlePath: string;
  expectedBundleSha256: string;
  outputDir?: string;
}

interface RevealArtifactOptions {
  jobId: string;
  artifactName?: string;
}

contextBridge.exposeInMainWorld('aetherDesktop', {
  platform: process.platform,
  runtime: 'electron',
});

contextBridge.exposeInMainWorld('aetherTransfer', {
  start: () => ipcRenderer.invoke('aether:transfer:start'),
  status: () => ipcRenderer.invoke('aether:transfer:status'),
  stageBundle: (options: StageBundleOptions) =>
    ipcRenderer.invoke('aether:transfer:stageBundle', options),
  registerJob: (options: RegisterTransferJobOptions) =>
    ipcRenderer.invoke('aether:transfer:registerJob', options),
  unregisterJob: (jobId: string) =>
    ipcRenderer.invoke('aether:transfer:unregisterJob', jobId),
  revealArtifact: (options: RevealArtifactOptions) =>
    ipcRenderer.invoke('aether:transfer:revealArtifact', options),
});

contextBridge.exposeInMainWorld('aetherWorker', {
  start: (options: WorkerStartOptions) =>
    ipcRenderer.invoke('aether:worker:start', options),
  stop: () => ipcRenderer.invoke('aether:worker:stop'),
  status: () => ipcRenderer.invoke('aether:worker:status'),
});

contextBridge.exposeInMainWorld('aetherSetup', {
  start: (options?: SetupRunOptions) =>
    ipcRenderer.invoke('aether:setup:start', options),
  cancel: () => ipcRenderer.invoke('aether:setup:cancel'),
  status: () => ipcRenderer.invoke('aether:setup:status'),
  onProgress: (listener: (status: unknown) => void) => {
    const handler = (_event: Electron.IpcRendererEvent, status: unknown) => {
      listener(status);
    };
    ipcRenderer.on('aether:setup:progress', handler);
    return () => {
      ipcRenderer.removeListener('aether:setup:progress', handler);
    };
  },
});
