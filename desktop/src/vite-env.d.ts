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

declare global {
  interface Window {
    aetherDesktop?: AetherDesktopBridge;
  }
}
