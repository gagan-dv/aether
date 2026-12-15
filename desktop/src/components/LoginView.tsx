import { useState, type FormEvent } from 'react';
import { AlertCircle, Loader2, Server } from 'lucide-react';
import {
  ApiError,
  DEFAULT_API_BASE_URL,
  api,
  getApiBaseUrl,
} from '../services/api';
import type { AuthResponse } from '../types/aether';
import { trackCardSpotlight } from '../utils/spotlight';
import { BrandMark } from './BrandMark';
import { ServerUrlControl } from './ServerUrlControl';

interface LoginViewProps {
  onCompleteAuth: (auth: AuthResponse) => void;
  onSwitchToRegister: () => void;
}

type FieldKey = 'email' | 'password';
type FieldErrors = Partial<Record<FieldKey, string>>;

function validateLoginFields(email: string, password: string): FieldErrors {
  const errors: FieldErrors = {};
  const trimmed = email.trim();

  if (!trimmed || !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(trimmed)) {
    errors.email = 'Enter a valid email address.';
  }
  if (!password) {
    errors.password = 'Enter your password.';
  }
  return errors;
}

export function LoginView({
  onCompleteAuth,
  onSwitchToRegister,
}: LoginViewProps) {
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [touched, setTouched] = useState<Partial<Record<FieldKey, boolean>>>({});
  const [fieldErrors, setFieldErrors] = useState<FieldErrors>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);

  const [showServerPanel, setShowServerPanel] = useState(false);
  const [activeServerUrl, setActiveServerUrl] = useState(() => getApiBaseUrl());

  function handleBlur(field: FieldKey) {
    setTouched((prev) => ({ ...prev, [field]: true }));
    const errors = validateLoginFields(email, password);
    setFieldErrors((prev) => ({
      ...prev,
      [field]: errors[field],
    }));
  }

  function handleChange(field: FieldKey, value: string) {
    const nextEmail = field === 'email' ? value : email;
    const nextPassword = field === 'password' ? value : password;
    if (field === 'email') setEmail(value);
    if (field === 'password') setPassword(value);

    setFormError(null);
    if (touched[field] || fieldErrors[field]) {
      const errors = validateLoginFields(nextEmail, nextPassword);
      setFieldErrors((prev) => ({
        ...prev,
        [field]: errors[field],
      }));
    }
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setFormError(null);
    setTouched({ email: true, password: true });

    const errors = validateLoginFields(email, password);
    setFieldErrors(errors);
    if (Object.keys(errors).length > 0) {
      return;
    }

    setIsSubmitting(true);
    try {
      const response = await api.login({
        email: email.trim(),
        password,
      });
      onCompleteAuth(response);
    } catch (error) {
      if (error instanceof ApiError) {
        if (error.field && (error.field === 'email' || error.field === 'password')) {
          setFieldErrors((prev) => ({
            ...prev,
            [error.field as FieldKey]: error.message,
          }));
        } else {
          setFormError(error.message);
        }
      } else {
        setFormError('Unable to sign in right now. Please try again.');
      }
    } finally {
      setIsSubmitting(false);
    }
  }

  const isCustomHost = activeServerUrl !== DEFAULT_API_BASE_URL;

  return (
    <main className="auth-stage">
      <section
        className="auth-plate"
        onMouseMove={trackCardSpotlight}
        aria-label="Node sign in"
      >
        <div className="auth-brand-row">
          <div className="brand-lockup">
            <BrandMark />
            <span className="brand-name">Aether</span>
          </div>

          <button
            type="button"
            className={`auth-server-toggle${
              showServerPanel || isCustomHost ? ' is-active' : ''
            }`}
            aria-expanded={showServerPanel}
            aria-controls="login-server-panel"
            disabled={isSubmitting}
            onClick={() => {
              setShowServerPanel((prev) => !prev);
            }}
          >
            <Server size={13} strokeWidth={1.75} aria-hidden="true" />
            <span>Server URL</span>
          </button>
        </div>

        {showServerPanel ? (
          <ServerUrlControl
            inputId="login-server-url"
            panelId="login-server-panel"
            variant="drawer"
            disabled={isSubmitting}
            onActiveUrlChange={(url) => {
              setActiveServerUrl(url);
              setFormError(null);
            }}
          />
        ) : null}

        <div className="auth-heading-group">
          <h1 className="auth-heading">Sign in to Aether</h1>
        </div>

        <form className="auth-form" onSubmit={(e) => void handleSubmit(e)} noValidate>
          <div className="field-group">
            <label className="field-label" htmlFor="login-email">
              Email
            </label>
            <input
              id="login-email"
              type="email"
              autoComplete="email"
              placeholder="you@example.com"
              value={email}
              disabled={isSubmitting}
              onChange={(e) => handleChange('email', e.target.value)}
              onBlur={() => handleBlur('email')}
              className={`field-input${fieldErrors.email ? ' has-error' : ''}`}
              aria-invalid={Boolean(fieldErrors.email)}
            />
            <div className="field-error-slot" role="alert">
              {fieldErrors.email ?? ''}
            </div>
          </div>

          <div className="field-group">
            <label className="field-label" htmlFor="login-password">
              Password
            </label>
            <input
              id="login-password"
              type="password"
              autoComplete="current-password"
              placeholder="Enter password"
              value={password}
              disabled={isSubmitting}
              onChange={(e) => handleChange('password', e.target.value)}
              onBlur={() => handleBlur('password')}
              className={`field-input${fieldErrors.password ? ' has-error' : ''}`}
              aria-invalid={Boolean(fieldErrors.password)}
            />
            <div className="field-error-slot" role="alert">
              {fieldErrors.password ?? ''}
            </div>
          </div>

          <div className="form-alert-slot" aria-live="polite">
            {formError ? (
              <div className="form-alert" role="alert">
                <AlertCircle size={15} strokeWidth={1.75} aria-hidden="true" />
                <span>{formError}</span>
              </div>
            ) : null}
          </div>

          <button type="submit" className="btn-primary" disabled={isSubmitting}>
            {isSubmitting ? (
              <>
                <Loader2 size={15} className="spin" aria-hidden="true" />
                <span>Signing in...</span>
              </>
            ) : (
              <span>Sign in</span>
            )}
          </button>
        </form>

        <div className="auth-footer">
          <span>New workstation?</span>
          <button
            type="button"
            className="auth-switch-link"
            onClick={onSwitchToRegister}
            disabled={isSubmitting}
          >
            Register node
          </button>
        </div>
      </section>
    </main>
  );
}
