export const DEFAULT_API_BASE_URL = (
  import.meta.env.VITE_API_BASE_URL || 'https://api.65.2.80.12.sslip.io'
).replace(/\/+$/, '');

/**
 * Returns the control-plane base URL baked into the build (overridable via VITE_API_BASE_URL).
 */
export function getApiBaseUrl(): string {
  return DEFAULT_API_BASE_URL;
}
