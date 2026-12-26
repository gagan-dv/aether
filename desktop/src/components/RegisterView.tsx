import { useState, type FormEvent } from 'react';
import { AlertCircle, ArrowRight, CheckCircle2, Loader2 } from 'lucide-react';
import { ApiError } from '../services/apiClient';
import { authAndPeersApi } from '../services/authAndPeersApi';
import type { AuthResponse } from '../types/aether';
import { trackCardSpotlight } from '../utils/spotlight';
import { BrandMark } from './BrandMark';
import { CopyIdControl } from './CopyIdControl';

interface RegisterViewProps {
  onCompleteAuth: (auth: AuthResponse) => void;
  onSwitchToLogin: () => void;
}

type FieldKey = 'name' | 'email' | 'password' | 'confirmPassword';
type FieldErrors = Partial<Record<FieldKey, string>>;

function isRegisterFieldKey(field: string | undefined): field is FieldKey {
  return (
    field === 'name' ||
    field === 'email' ||
    field === 'password' ||
    field === 'confirmPassword'
  );
}

function validateRegisterFields(values: Record<FieldKey, string>): FieldErrors {
  const errors: FieldErrors = {};

  if (values.name.trim().length < 2) {
    errors.name = 'Display name must be at least 2 characters.';
  }

  const emailTrimmed = values.email.trim();
  if (!emailTrimmed || !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(emailTrimmed)) {
    errors.email = 'Enter a valid email address.';
  }

  if (values.password.length < 8) {
    errors.password = 'Password must be at least 8 characters.';
  }

  if (!values.confirmPassword) {
    errors.confirmPassword = 'Confirm your password.';
  } else if (values.confirmPassword !== values.password) {
    errors.confirmPassword = 'Passwords do not match.';
  }

  return errors;
}

export function RegisterView({
  onCompleteAuth,
  onSwitchToLogin,
}: RegisterViewProps) {
  const [name, setName] = useState('');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [touched, setTouched] = useState<Partial<Record<FieldKey, boolean>>>({});
  const [fieldErrors, setFieldErrors] = useState<FieldErrors>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [issuedAuth, setIssuedAuth] = useState<AuthResponse | null>(null);

  const values: Record<FieldKey, string> = {
    name,
    email,
    password,
    confirmPassword,
  };

  function handleBlur(field: FieldKey) {
    const nextTouched = { ...touched, [field]: true };
    setTouched(nextTouched);
    const allErrors = validateRegisterFields(values);
    setFieldErrors((prev) => ({
      ...prev,
      [field]: allErrors[field],
    }));
  }

  function handleFieldChange(field: FieldKey, nextValue: string) {
    const updatedValues = { ...values, [field]: nextValue };
    if (field === 'name') setName(nextValue);
    if (field === 'email') setEmail(nextValue);
    if (field === 'password') setPassword(nextValue);
    if (field === 'confirmPassword') setConfirmPassword(nextValue);

    setFormError(null);
    if (touched[field] || fieldErrors[field]) {
      const allErrors = validateRegisterFields(updatedValues);
      setFieldErrors((prev) => ({
        ...prev,
        [field]: allErrors[field],
        ...(field === 'password' && (touched.confirmPassword || prev.confirmPassword)
          ? { confirmPassword: allErrors.confirmPassword }
          : {}),
      }));
    }
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setFormError(null);

    const allTouched: Record<FieldKey, boolean> = {
      name: true,
      email: true,
      password: true,
      confirmPassword: true,
    };
    setTouched(allTouched);

    const errors = validateRegisterFields(values);
    setFieldErrors(errors);
    if (Object.keys(errors).length > 0) {
      return;
    }

    setIsSubmitting(true);
    try {
      const response = await authAndPeersApi.register({
        name: name.trim(),
        email: email.trim(),
        password,
      });
      setIssuedAuth(response);
    } catch (error) {
      if (error instanceof ApiError) {
        if (isRegisterFieldKey(error.field)) {
          const targetField = error.field;
          setFieldErrors((prev) => ({
            ...prev,
            [targetField]: error.message,
          }));
        } else {
          setFormError(error.message);
        }
      } else {
        setFormError('Unable to register right now. Please try again.');
      }
    } finally {
      setIsSubmitting(false);
    }
  }

  return (
    <main className="auth-stage">
      <section
        className="auth-plate"
        onMouseMove={trackCardSpotlight}
        aria-label="Node registration"
      >
        <div className="auth-brand-row">
          <div className="brand-lockup">
            <BrandMark />
            <span className="brand-name">Aether</span>
          </div>
        </div>

        {issuedAuth ? (
          <div className="issued-panel" aria-live="polite">
            <div className="auth-heading-group">
              <div className="auth-title-row">
                <h1 className="auth-heading">Aether ID Issued</h1>
                <span className="issued-status-pill">
                  <CheckCircle2 size={13} strokeWidth={2} aria-hidden="true" />
                  <span>Node Ready</span>
                </span>
              </div>
              <p className="auth-subtitle">
                Registered as {issuedAuth.user.name} ({issuedAuth.user.email}).
              </p>
            </div>

            <div className="issued-id-box">
              <span className="issued-id-value mono-data">
                {issuedAuth.user.aether_id}
              </span>
              <CopyIdControl value={issuedAuth.user.aether_id} />
            </div>

            <p className="issued-note">
              Friends use this exact Aether ID to trust your machine and connect
              to shared GPUs on the peer mesh.
            </p>

            <button
              type="button"
              className="btn-primary"
              onClick={() => onCompleteAuth(issuedAuth)}
            >
              <span>Continue to Home</span>
              <ArrowRight size={15} strokeWidth={2} aria-hidden="true" />
            </button>
          </div>
        ) : (
          <>
            <div className="auth-heading-group">
              <h1 className="auth-heading">Register node</h1>
            </div>

            <form className="auth-form" onSubmit={(e) => void handleSubmit(e)} noValidate>
              <div className="field-group">
                <label className="field-label" htmlFor="reg-name">
                  Full name
                </label>
                <input
                  id="reg-name"
                  type="text"
                  autoComplete="name"
                  placeholder="Your display name"
                  value={name}
                  disabled={isSubmitting}
                  onChange={(e) => handleFieldChange('name', e.target.value)}
                  onBlur={() => handleBlur('name')}
                  className={`field-input${fieldErrors.name ? ' has-error' : ''}`}
                  aria-invalid={Boolean(fieldErrors.name)}
                />
                <div className="field-error-slot" role="alert">
                  {fieldErrors.name ?? ''}
                </div>
              </div>

              <div className="field-group">
                <label className="field-label" htmlFor="reg-email">
                  Email
                </label>
                <input
                  id="reg-email"
                  type="email"
                  autoComplete="email"
                  placeholder="you@example.com"
                  value={email}
                  disabled={isSubmitting}
                  onChange={(e) => handleFieldChange('email', e.target.value)}
                  onBlur={() => handleBlur('email')}
                  className={`field-input${fieldErrors.email ? ' has-error' : ''}`}
                  aria-invalid={Boolean(fieldErrors.email)}
                />
                <div className="field-error-slot" role="alert">
                  {fieldErrors.email ?? ''}
                </div>
              </div>

              <div className="field-group">
                <label className="field-label" htmlFor="reg-password">
                  Password
                </label>
                <input
                  id="reg-password"
                  type="password"
                  autoComplete="new-password"
                  placeholder="Minimum 8 characters"
                  value={password}
                  disabled={isSubmitting}
                  onChange={(e) => handleFieldChange('password', e.target.value)}
                  onBlur={() => handleBlur('password')}
                  className={`field-input${fieldErrors.password ? ' has-error' : ''}`}
                  aria-invalid={Boolean(fieldErrors.password)}
                />
                <div className="field-error-slot" role="alert">
                  {fieldErrors.password ?? ''}
                </div>
              </div>

              <div className="field-group">
                <label className="field-label" htmlFor="reg-confirm-password">
                  Confirm password
                </label>
                <input
                  id="reg-confirm-password"
                  type="password"
                  autoComplete="new-password"
                  placeholder="Re-enter password"
                  value={confirmPassword}
                  disabled={isSubmitting}
                  onChange={(e) =>
                    handleFieldChange('confirmPassword', e.target.value)
                  }
                  onBlur={() => handleBlur('confirmPassword')}
                  className={`field-input${
                    fieldErrors.confirmPassword ? ' has-error' : ''
                  }`}
                  aria-invalid={Boolean(fieldErrors.confirmPassword)}
                />
                <div className="field-error-slot" role="alert">
                  {fieldErrors.confirmPassword ?? ''}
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

              <button
                type="submit"
                className="btn-primary"
                disabled={isSubmitting}
              >
                {isSubmitting ? (
                  <>
                    <Loader2 size={15} className="spin" aria-hidden="true" />
                    <span>Generating Aether ID...</span>
                  </>
                ) : (
                  <span>Create Node Account</span>
                )}
              </button>
            </form>

            <div className="auth-footer">
              <span>Already registered?</span>
              <button
                type="button"
                className="auth-switch-link"
                onClick={onSwitchToLogin}
                disabled={isSubmitting}
              >
                Sign in
              </button>
            </div>
          </>
        )}
      </section>
    </main>
  );
}
