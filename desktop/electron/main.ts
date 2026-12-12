import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { app, BrowserWindow } from 'electron';

const __dirname = path.dirname(fileURLToPath(import.meta.url));

function createMainWindow(): void {
  const win = new BrowserWindow({
    width: 1280,
    height: 800,
    minWidth: 960,
    minHeight: 680,
    backgroundColor: '#06070B',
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
    const downloadDirOverride = process.env.AETHER_DOWNLOAD_DIR;
  if (downloadDirOverride) {
    fs.mkdirSync(downloadDirOverride, { recursive: true });
    win.webContents.session.on('will-download', (_event, item) => {
      const safeName = path.basename(item.getFilename() || 'artifact.bin');
      item.setSavePath(path.join(downloadDirOverride, safeName));
    });
  }

  const devUrl = process.env.VITE_DEV_SERVER_URL;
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

  const devUrl = process.env.VITE_DEV_SERVER_URL;
  if (devUrl) {
    void win.loadURL(devUrl);
  } else {
    void win.loadFile(path.join(__dirname, '../dist/index.html'));
  }
}

app.whenReady().then(() => {
  createMainWindow();

  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) {
      createMainWindow();
    }
  });
});

app.on('window-all-closed', () => {
  if (process.platform !== 'darwin') {
    app.quit();
  }
});
