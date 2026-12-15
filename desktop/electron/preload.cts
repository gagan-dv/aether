import { contextBridge, ipcRenderer } from 'electron';

interface WorkerStartOptions {
  apiUrl: string;
  accessToken: string;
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
