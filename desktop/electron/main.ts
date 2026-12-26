import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { app, BrowserWindow, ipcMain } from 'electron';
import { scanLanControlPlanes } from './lanDiscovery.js';
import {
  ManagedWorkerController,
  createNodeWorkerHostAdapter,
  type WorkerStartOptions,
} from './workerManager.js';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const workerController = new ManagedWorkerController(
  createNodeWorkerHostAdapter({
    getAppPath: () => app.getAppPath(),
    resourcesPath: process.resourcesPath,
    fallbackDir: __dirname,
  }),
);
let isQuittingAfterCleanup = false;

function registerIpcHandlers(): void {
  ipcMain.handle('aether:worker:start', (_event, options: WorkerStartOptions) =>
    workerController.start(options),
  );
  ipcMain.handle('aether:worker:stop', () => workerController.stop());
  ipcMain.handle('aether:worker:status', () => workerController.getStatus());
  ipcMain.handle('aether:discovery:scan', () => scanLanControlPlanes());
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
  if (!isQuittingAfterCleanup && workerController.hasActiveProcess()) {
    event.preventDefault();
    isQuittingAfterCleanup = true;
    void workerController.stop().finally(() => {
      app.quit();
    });
  }
});

app.on('window-all-closed', () => {
  if (process.platform !== 'darwin') {
    app.quit();
  }
});
