/// <reference types="vite/client" />

export interface AetherDesktopBridge {
  platform: string;
  runtime: 'electron';
}

declare global {
  interface Window {
    aetherDesktop?: AetherDesktopBridge;
  }
}
