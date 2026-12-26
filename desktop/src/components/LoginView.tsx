import { useEffect, useRef, useState, type FormEvent } from 'react';
import { AlertCircle, Loader2 } from 'lucide-react';
import { ApiError } from '../services/apiClient';
import { authAndPeersApi } from '../services/authAndPeersApi';
import { autoDiscoverLanServerUrl } from '../services/config';
import type { AuthResponse } from '../types/aether';
import { trackCardSpotlight } from '../utils/spotlight';
import { BrandMark } from './BrandMark';
import { RunningGpusBackdrop } from './RunningGpusBackdrop';

interface LoginViewProps {
  onCompleteAuth: (auth: AuthResponse) => void;
  onSwitchToRegister: () => void;
}

type FieldKey = 'email' | 'password';
type FieldErrors = Partial<Record<FieldKey, string>>;

function isLoginFieldKey(field: string | undefined): field is FieldKey {
  return field === 'email' || field === 'password';
}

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
  const discoveryAbortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    discoveryAbortRef.current = controller;
    void autoDiscoverLanServerUrl(controller.signal);
    return () => {
      controller.abort();
      if (discoveryAbortRef.current === controller) {
        discoveryAbortRef.current = null;
      }
    };
  }, []);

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

    discoveryAbortRef.current?.abort();
    setIsSubmitting(true);
    try {
      const response = await authAndPeersApi.login({
        email: email.trim(),
        password,
      });
      onCompleteAuth(response);
    } catch (error) {
      if (error instanceof ApiError) {
        if (isLoginFieldKey(error.field)) {
          const targetField = error.field;
          setFieldErrors((prev) => ({
            ...prev,
            [targetField]: error.message,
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

  return (
    <main className="auth-stage">
      <RunningGpusBackdrop />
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
        </div>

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
