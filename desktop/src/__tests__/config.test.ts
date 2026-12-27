import { afterEach, describe, expect, it, vi } from 'vitest';
import { DEFAULT_API_BASE_URL, getApiBaseUrl } from '../services/config';

describe('baked control-plane config', () => {
  afterEach(() => {
    vi.unstubAllEnvs();
    vi.resetModules();
  });

  it('defaults to https://api.65.2.80.12.sslip.io when VITE_API_BASE_URL is unset and respects build env overrides', async () => {
    const expected = (
      import.meta.env.VITE_API_BASE_URL || 'https://api.65.2.80.12.sslip.io'
    ).replace(/\/+$/, '');
    expect(DEFAULT_API_BASE_URL).toBe(expected);
    expect(getApiBaseUrl()).toBe(DEFAULT_API_BASE_URL);

    vi.stubEnv('VITE_API_BASE_URL', '');
    vi.resetModules();
    const defaultMod = await import('../services/config');
    expect(defaultMod.DEFAULT_API_BASE_URL).toBe('https://api.65.2.80.12.sslip.io');
    expect(defaultMod.getApiBaseUrl()).toBe('https://api.65.2.80.12.sslip.io');

    vi.stubEnv('VITE_API_BASE_URL', 'https://custom.aether.example.com///');
    vi.resetModules();
    const overrideMod = await import('../services/config');
    expect(overrideMod.DEFAULT_API_BASE_URL).toBe('https://custom.aether.example.com');
    expect(overrideMod.getApiBaseUrl()).toBe('https://custom.aether.example.com');
  });
});
