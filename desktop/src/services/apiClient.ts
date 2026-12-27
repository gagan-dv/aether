import type { ApiFieldValidation } from '../types/aether';
import { getApiBaseUrl } from './config';

export type FormField = NonNullable<ApiFieldValidation['field']>;

const VALID_FORM_FIELDS = new Set<string>([
  'name',
  'email',
  'password',
  'confirmPassword',
  'aether_id',
  'job_name',
  'target_worker_id',
  'target_worker_ids',
  'training_mode',
  'ddp_backend',
  'entry_file',
  'requirements_file',
  'archive_filename',
]);

/**
 * Typed service error carrying optional field attribution for inline form feedback.
 */
export class ApiError extends Error {
  readonly code: string;
  readonly field?: FormField;
  readonly status?: number;

  constructor(
    message: string,
    code = 'API_ERROR',
    field?: FormField,
    status?: number,
  ) {
    super(message);
    this.name = 'ApiError';
    this.code = code;
    this.field = field;
    this.status = status;
  }
}

interface BackendErrorDetailItem {
  loc?: Array<string | number>;
  msg?: string;
}

interface BackendErrorPayload {
  detail?: string | BackendErrorDetailItem[];
  code?: string;
  field?: string;
}

const TOKEN_STORAGE_KEY = 'aether.desktop.token.v1';

let inMemoryToken: string | null = null;
let unauthorizedHandler: (() => void) | null = null;
let unauthorizedNotified = false;

/**
 * Registers a callback triggered when an authenticated API or WS session receives 401/4401.
 */
export function setUnauthorizedHandler(
  handler: (() => void) | null,
): () => void {
  unauthorizedHandler = handler;
  return () => {
    if (unauthorizedHandler === handler) {
      unauthorizedHandler = null;
    }
  };
}

export function notifyUnauthorized(): void {
  persistToken(null);
  if (!unauthorizedNotified) {
    unauthorizedNotified = true;
    unauthorizedHandler?.();
  }
}

export function readStoredToken(): string | null {
  if (inMemoryToken) {
    return inMemoryToken;
  }
  try {
    const raw = window.localStorage.getItem(TOKEN_STORAGE_KEY);
    if (raw) {
      inMemoryToken = raw;
      return raw;
    }
  } catch {
    // Ignore storage access failures; fall back to in-memory token.
  }
  return null;
}

export function persistToken(token: string | null): void {
  inMemoryToken = token;
  if (token) {
    unauthorizedNotified = false;
  }
  try {
    if (token) {
      window.localStorage.setItem(TOKEN_STORAGE_KEY, token);
    } else {
      window.localStorage.removeItem(TOKEN_STORAGE_KEY);
    }
  } catch {
    // Token remains stored in memory when storage is restricted.
  }
}

function toFieldKey(rawField?: string): FormField | undefined {
  return rawField && VALID_FORM_FIELDS.has(rawField)
    ? (rawField as FormField)
    : undefined;
}

function parseErrorPayload(
  payload: BackendErrorPayload | null,
  status: number,
): ApiError {
  if (payload && Array.isArray(payload.detail) && payload.detail.length > 0) {
    const first = payload.detail[0];
    const locField = first.loc?.[first.loc.length - 1];
    return new ApiError(
      first.msg ?? 'Validation failed.',
      'VALIDATION_ERROR',
      typeof locField === 'string' ? toFieldKey(locField) : undefined,
      status,
    );
  }

  if (payload && typeof payload.detail === 'string') {
    return new ApiError(
      payload.detail,
      payload.code ?? `HTTP_${status}`,
      toFieldKey(payload.field),
      status,
    );
  }

  if (status === 401) {
    return new ApiError(
      'Authentication failed. Check your credentials or sign in again.',
      'HTTP_401',
      undefined,
      status,
    );
  }
  if (status === 403) {
    return new ApiError(
      'Access denied for this server or resource.',
      'HTTP_403',
      undefined,
      status,
    );
  }
  return new ApiError(
    `Request failed with status ${status}.`,
    `HTTP_${status}`,
    undefined,
    status,
  );
}

export async function requestJson<T>(
  path: string,
  options: RequestInit = {},
  baseUrlOverride?: string,
): Promise<T> {
  const headers = new Headers(options.headers);
  if (options.body && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json');
  }

  const baseUrl = baseUrlOverride ?? getApiBaseUrl();
  let response: Response;
  try {
    response = await fetch(`${baseUrl}${path}`, {
      ...options,
      headers,
    });
  } catch {
    throw new ApiError(
      baseUrl.startsWith('https://')
        ? 'Unable to connect to Aether right now. Check your internet connection and try again.'
        : 'Unable to reach the configured Aether server. Check the server address and try again.',
      'NETWORK_ERROR',
    );
  }

  let body: unknown = null;
  const contentType = response.headers.get('content-type') ?? '';
  if (contentType.includes('application/json')) {
    try {
      body = await response.json();
    } catch {
      body = null;
    }
  }

  if (!response.ok) {
    throw parseErrorPayload(
      (body && typeof body === 'object' ? body : null) as BackendErrorPayload | null,
      response.status,
    );
  }

  return body as T;
}

export async function authorizedRequestJson<T>(
  path: string,
  options: RequestInit = {},
): Promise<T> {
  const token = readStoredToken();
  if (!token) {
    notifyUnauthorized();
    throw new ApiError('Session expired. Sign in again.', 'NOT_AUTHENTICATED', undefined, 401);
  }

  const headers = new Headers(options.headers);
  headers.set('Authorization', `Bearer ${token}`);
  try {
    return await requestJson<T>(path, {
      ...options,
      headers,
    });
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) {
      notifyUnauthorized();
    }
    throw error;
  }
}

export function deriveNodeLabel(name: string): string {
  const slug = name
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '');
  return slug ? `${slug}-node` : 'local-node';
}
