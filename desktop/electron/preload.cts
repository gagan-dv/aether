import { contextBridge, ipcRenderer } from 'electron';

interface WorkerStartOptions {
  apiUrl: string;
  accessToken: string;
}

interface SetupRunOptions {
  checkOnly?: boolean;
  image?: string;
  meshLoginServer?: string;
  meshAuthKey?: string;
}

contextBridge.exposeInMainWorld('aetherDesktop', {
  platform: process.platform,
  runtime: 'electron',
});

contextBridge.exposeInMainWorld('aetherWorker', {
  start: (options: WorkerStartOptions) =>
    ipcRenderer.invoke('aether:worker:start', options),
  stop: () => ipcRenderer.invoke('aether:worker:stop'),
  status: () => ipcRenderer.invoke('aether:worker:status'),
});

contextBridge.exposeInMainWorld('aetherDiscovery', {
  scan: () => ipcRenderer.invoke('aether:discovery:scan'),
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
