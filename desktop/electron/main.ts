import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { app, BrowserWindow, ipcMain } from 'electron';
import {
  MeshTransferManager,
  type RegisterTransferJobOptions,
  type RevealArtifactOptions,
  type StageBundleOptions,
} from './meshTransferManager.js';
import {
  WorkerSetupRunner,
  createNodeSetupHostAdapter,
  type SetupRunOptions,
} from './setupRunner.js';
import {
  ManagedWorkerController,
  createNodeWorkerHostAdapter,
  type WorkerStartOptions,
} from './workerManager.js';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const workerController = new ManagedWorkerController(
  createNodeWorkerHostAdapter({
    isPackaged: app.isPackaged,
    getAppPath: () => app.getAppPath(),
    resourcesPath: process.resourcesPath,
    fallbackDir: __dirname,
  }),
);
const setupRunner = new WorkerSetupRunner(
  createNodeSetupHostAdapter({
    isPackaged: app.isPackaged,
    getAppPath: () => app.getAppPath(),
    resourcesPath: process.resourcesPath,
    fallbackDir: __dirname,
  }),
);
const meshTransferManager = new MeshTransferManager({
  isPackaged: app.isPackaged,
  getAppPath: () => app.getAppPath(),
  resourcesPath: process.resourcesPath,
  fallbackDir: __dirname,
});
let isQuittingAfterCleanup = false;
let setupUnsubscribe: (() => void) | null = null;

function registerIpcHandlers(): void {
  ipcMain.handle('aether:worker:start', (_event, options: WorkerStartOptions) =>
    workerController.start(options),
  );
  ipcMain.handle('aether:worker:stop', () => workerController.stop());
  ipcMain.handle('aether:worker:status', () => workerController.getStatus());
  ipcMain.handle('aether:setup:start', (_event, options?: SetupRunOptions) =>
    setupRunner.start(options),
  );
  ipcMain.handle('aether:setup:cancel', () => setupRunner.cancel());
  ipcMain.handle('aether:setup:status', () => setupRunner.getStatus());
  ipcMain.handle('aether:transfer:start', () => meshTransferManager.start());
  ipcMain.handle('aether:transfer:status', () => meshTransferManager.getStatus());
  ipcMain.handle('aether:transfer:stageBundle', (_event, options: StageBundleOptions) =>
    meshTransferManager.stageBundle(options),
  );
  ipcMain.handle('aether:transfer:registerJob', (_event, options: RegisterTransferJobOptions) =>
    meshTransferManager.registerJob(options),
  );
  ipcMain.handle('aether:transfer:unregisterJob', (_event, jobId: string) =>
    meshTransferManager.unregisterJob(jobId),
  );
  ipcMain.handle('aether:transfer:revealArtifact', (_event, options: RevealArtifactOptions) =>
    meshTransferManager.revealArtifact(options),
  );
}

function createMainWindow(): void {
  const win = new BrowserWindow({
    width: 1280,
    height: 800,
    minWidth: 960,
    minHeight: 680,
    backgroundColor: '#1E1F29',
    title: 'Aether',
    autoHideMenuBar: true,
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      webSecurity: true,
      allowRunningInsecureContent: false,
      zoomFactor: 1.0,
    },
  });

  win.webContents.on('did-finish-load', () => {
    win.webContents.setZoomFactor(1.0);
    void win.webContents.setVisualZoomLevelLimits(1, 1);
  });

  win.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
  win.webContents.on('will-navigate', (event, targetUrl) => {
    const devUrl = app.isPackaged ? undefined : process.env.VITE_DEV_SERVER_URL;
    const isDevTarget = devUrl ? targetUrl.startsWith(devUrl) : false;
    const isLocalFile = targetUrl.startsWith('file://');
    if (!isDevTarget && !isLocalFile) {
      event.preventDefault();
    }
  });

  const downloadDirOverride = process.env.AETHER_DOWNLOAD_DIR;
  if (downloadDirOverride) {
    fs.mkdirSync(downloadDirOverride, { recursive: true });
    win.webContents.session.on('will-download', (_event, item) => {
      const safeName = path.basename(item.getFilename() || 'artifact.bin');
      item.setSavePath(path.join(downloadDirOverride, safeName));
    });
  }

  setupUnsubscribe?.();
  setupUnsubscribe = setupRunner.onProgress((status) => {
    if (!win.isDestroyed() && !win.webContents.isDestroyed()) {
      win.webContents.send('aether:setup:progress', status);
    }
  });
  win.on('closed', () => {
    setupUnsubscribe?.();
    setupUnsubscribe = null;
  });

  const devUrl = app.isPackaged ? undefined : process.env.VITE_DEV_SERVER_URL;
  if (devUrl) {
    void win.loadURL(devUrl);
  } else {
    const distHtml = app.isPackaged
      ? path.join(app.getAppPath(), 'dist', 'index.html')
      : path.join(__dirname, '../dist/index.html');
    void win.loadFile(distHtml);
  }
}

app.whenReady().then(() => {
  registerIpcHandlers();
  createMainWindow();

  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) {
      createMainWindow();
    }
  });
});

app.on('before-quit', (event) => {
  if (
    !isQuittingAfterCleanup &&
    (workerController.hasActiveProcess() ||
      setupRunner.hasActiveProcess() ||
      meshTransferManager.hasActiveProcess())
  ) {
    event.preventDefault();
    isQuittingAfterCleanup = true;
    void Promise.allSettled([
      workerController.stop(),
      setupRunner.cancel(),
      meshTransferManager.stop(),
    ]).finally(() => {
      app.quit();
    });
  }
});

app.on('window-all-closed', () => {
  if (process.platform !== 'darwin') {
    app.quit();
  }
});
