import React, { useState, useEffect } from 'react';
import duneBg from './assets/dune.png';

export default function App() {
  const [view, setView] = useState('register'); // 'register' | 'login'
  
  // Form fields
  const [firstName, setFirstName] = useState('');
  const [lastName, setLastName] = useState('');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [agreeTerms, setAgreeTerms] = useState(true);
  const [rememberMe, setRememberMe] = useState(false);

  // UI States
  const [showPassword, setShowPassword] = useState(false);
  const [loading, setLoading] = useState(false);
  const [errors, setErrors] = useState({});
  const [notification, setNotification] = useState({ show: false, message: '', type: 'success' });

  // Clear errors and fields when view changes
  useEffect(() => {
    setErrors({});
    setPassword('');
    setEmail('');
    setFirstName('');
    setLastName('');
  }, [view]);

  // Show temporary toast notification
  const triggerNotification = (message, type = 'success') => {
    setNotification({ show: true, message, type });
    setTimeout(() => {
      setNotification((prev) => ({ ...prev, show: false }));
    }, 4000);
  };

  // Form validations
  const validateForm = () => {
    const newErrors = {};
    const emailRegex = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

    if (!email) {
      newErrors.email = 'Email address is required';
    } else if (!emailRegex.test(email)) {
      newErrors.email = 'Please enter a valid email address';
    }

    if (!password) {
      newErrors.password = 'Password is required';
    } else if (password.length < 6) {
      newErrors.password = 'Password must be at least 6 characters long';
    }

    if (view === 'register') {
      if (!firstName.trim()) {
        newErrors.firstName = 'First name is required';
      }
      if (!agreeTerms) {
        newErrors.agreeTerms = 'You must agree to the Terms of Service & Privacy Policy';
      }
    }

    setErrors(newErrors);
    return Object.keys(newErrors).length === 0;
  };

  // Submit Handler
  const handleSubmit = async (e) => {
    e.preventDefault();
    if (!validateForm()) return;

    setLoading(true);

    const payload = {
      email,
      password,
    };

    const url = view === 'register' 
      ? 'http://localhost:8000/api/auth/register' 
      : 'http://localhost:8000/api/auth/login';

    try {
      const response = await fetch(url, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
        },
        body: JSON.stringify(payload),
      });

      const data = await response.json();

      if (response.ok) {
        if (view === 'register') {
          triggerNotification('Account created successfully via Aether API!');
          setTimeout(() => setView('login'), 1500);
        } else {
          triggerNotification('Logged in successfully via Aether API!');
          if (data.access_token) {
            localStorage.setItem('token', data.access_token);
          }
        }
      } else {
        const errorMessage = data.detail || 'An error occurred during authentication';
        triggerNotification(errorMessage, 'error');
      }
    } catch (err) {
      console.warn('Local FastAPI backend not reachable. Using mock response.', err);
      
      // Artificial premium delay
      await new Promise((resolve) => setTimeout(resolve, 800));
      
      if (view === 'register') {
        triggerNotification('Account created successfully! (Sandbox Mock)');
        setTimeout(() => setView('login'), 1500);
      } else {
        triggerNotification('Logged in successfully! (Sandbox Mock)');
      }
    } finally {
      setLoading(false);
    }
  };

  const handleSocialLogin = (platform) => {
    triggerNotification(`Connecting with ${platform}...`);
  };

  return (
    <div className="container">
      {/* Left Visual Pane */}
      <div 
        className="hero-pane" 
        style={{ backgroundImage: `url(${duneBg})` }}
      >
        <div className="hero-header">
          <a href="#" className="logo-amu">Aether</a>
          <a href="https://aether.com" target="_blank" rel="noreferrer" className="back-btn">
            Back to Aether
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round">
              <line x1="5" y1="12" x2="19" y2="12"></line>
              <polyline points="12 5 19 12 12 19"></polyline>
            </svg>
          </a>
        </div>

        <div className="hero-content">
          <h2 className="hero-title" style={{ maxWidth: '320px' }}>
            Decentralized AI Compute,<br />Powered by Shared GPUs
          </h2>
          <div className="slider-indicators">
            <span className="indicator"></span>
            <span className="indicator"></span>
            <span className="indicator active"></span>
          </div>
        </div>
      </div>

      {/* Right Form Pane */}
      <div className="form-pane">
        <div className="form-header">
          <h1 className="form-title">
            {view === 'register' ? 'Create your account' : 'Sign in to Aether'}
          </h1>
          <p className="form-subtitle">
            {view === 'register' ? (
              <>
                Already have an account? 
                <a href="#" className="toggle-link" onClick={() => setView('login')}>Sign in</a>
              </>
            ) : (
              <>
                Don't have an account? 
                <a href="#" className="toggle-link" onClick={() => setView('register')}>Sign up</a>
              </>
            )}
          </p>
        </div>

        <form onSubmit={handleSubmit}>
          <div className="form-group">
            {view === 'register' && (
              <div className="form-row">
                <div className="input-wrapper">
                  <input
                    type="text"
                    className={`form-input ${errors.firstName ? 'error' : ''}`}
                    placeholder="Fletcher"
                    value={firstName}
                    onChange={(e) => setFirstName(e.target.value)}
                  />
                  {errors.firstName && <span className="error-message">{errors.firstName}</span>}
                </div>
                <div className="input-wrapper">
                  <input
                    type="text"
                    className="form-input"
                    placeholder="Last name"
                    value={lastName}
                    onChange={(e) => setLastName(e.target.value)}
                  />
                </div>
              </div>
            )}

            <div className="input-wrapper">
              <input
                type="email"
                className={`form-input ${errors.email ? 'error' : ''}`}
                placeholder="Email Address"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
              />
              {errors.email && <span className="error-message">{errors.email}</span>}
            </div>

            <div className="input-wrapper">
              <input
                type={showPassword ? 'text' : 'password'}
                className={`form-input password-input ${errors.password ? 'error' : ''}`}
                placeholder={view === 'register' ? 'Create Password' : 'Password'}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
              />
              <button
                type="button"
                className="password-toggle-btn"
                onClick={() => setShowPassword(!showPassword)}
                aria-label="Toggle password visibility"
              >
                {showPassword ? (
                  <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                    <path d="M17.94 17.94A10.07 10.07 0 0 1 12 20c-7 0-11-8-11-8a18.45 18.45 0 0 1 5.06-5.94M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.16 3.19m-6.72-1.07a3 3 0 1 1-4.24-4.24"></path>
                    <line x1="1" y1="1" x2="23" y2="23"></line>
                  </svg>
                ) : (
                  <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                    <path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"></path>
                    <circle cx="12" cy="12" r="3"></circle>
                  </svg>
                )}
              </button>
              {errors.password && <span className="error-message">{errors.password}</span>}
            </div>
          </div>

          {view === 'register' ? (
            <label className="checkbox-container">
              <input
                type="checkbox"
                checked={agreeTerms}
                onChange={(e) => setAgreeTerms(e.target.checked)}
              />
              <span className="checkmark"></span>
              I agree to the <a href="#" className="terms-link" onClick={(e) => { e.preventDefault(); triggerNotification('Opening Terms of Service...'); }}>Aether Terms of Service & Privacy Policy</a>
              {errors.agreeTerms && <div className="error-message">{errors.agreeTerms}</div>}
            </label>
          ) : (
            <label className="checkbox-container">
              <input
                type="checkbox"
                checked={rememberMe}
                onChange={(e) => setRememberMe(e.target.checked)}
              />
              <span className="checkmark"></span>
              Keep me logged in
            </label>
          )}

          <button type="submit" className="submit-btn" disabled={loading}>
            {loading ? 'Please wait...' : view === 'register' ? 'Create Account' : 'Sign In'}
          </button>
        </form>

        <div className="divider">
          {view === 'register' ? 'Register with' : 'Sign in with'}
        </div>

        <div className="social-row">
          <button className="social-btn" onClick={() => handleSocialLogin('Google')}>
            <span className="social-icon">
              <svg viewBox="0 0 24 24" width="18" height="18">
                <path fill="#4285F4" d="M22.56 12.25c0-.78-.07-1.53-.2-2.25H12v4.26h5.92c-.26 1.37-1.04 2.53-2.21 3.31v2.77h3.57c2.08-1.92 3.28-4.74 3.28-8.09z" />
                <path fill="#34A853" d="M12 23c2.97 0 5.46-.98 7.28-2.66l-3.57-2.77c-.98.66-2.23 1.06-3.71 1.06-2.86 0-5.29-1.93-6.16-4.53H2.18v2.84C3.99 20.53 7.7 23 12 23z" />
                <path fill="#FBBC05" d="M5.84 14.09c-.22-.66-.35-1.36-.35-2.09s.13-1.43.35-2.09V7.06H2.18C1.43 8.55 1 10.22 1 12s.43 3.45 1.18 4.94l2.85-2.22.81-.63z" />
                <path fill="#EA4335" d="M12 5.38c1.62 0 3.06.56 4.21 1.64l3.15-3.15C17.45 2.09 14.97 1 12 1 7.7 1 3.99 3.47 2.18 7.06l3.66 2.84c.87-2.6 3.3-4.52 6.16-4.52z" />
              </svg>
            </span>
            Google
          </button>
          
          <button className="social-btn" onClick={() => handleSocialLogin('GitHub')}>
            <span className="social-icon">
              <svg viewBox="0 0 24 24" width="18" height="18" fill="currentColor">
                <path d="M12 .297c-6.63 0-12 5.373-12 12 0 5.303 3.438 9.8 8.205 11.385.6.113.82-.258.82-.577 0-.285-.01-1.04-.015-2.04-3.338.724-4.042-1.61-4.042-1.61C4.422 18.07 3.633 17.7 3.633 17.7c-1.087-.744.084-.729.084-.729 1.205.084 1.838 1.236 1.838 1.236 1.07 1.835 2.809 1.305 3.495.998.108-.776.417-1.305.76-1.605-2.665-.3-5.466-1.332-5.466-5.93 0-1.31.465-2.38 1.235-3.22-.135-.303-.54-1.523.105-3.176 0 0 1.005-.322 3.3 1.23.96-.267 1.98-.399 3-.405 1.02.006 2.04.138 3 .405 2.28-1.552 3.285-1.23 3.285-1.23.645 1.653.24 2.873.12 3.176.765.84 1.23 1.91 1.23 3.22 0 4.61-2.805 5.625-5.475 5.92.42.36.81 1.096.81 2.22 0 1.606-.015 2.896-.015 3.286 0 .315.21.69.825.57C20.565 22.092 24 17.592 24 12.297c0-6.627-5.373-12-12-12"/>
              </svg>
            </span>
            GitHub
          </button>
        </div>
      </div>

      {/* Toast Notification Banner */}
      <div className={`notification ${notification.show ? 'show' : ''} ${notification.type === 'error' ? 'error-notif' : ''}`}>
        {notification.type === 'success' ? (
          <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5">
            <polyline points="20 6 9 17 4 12"></polyline>
          </svg>
        ) : (
          <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5">
            <circle cx="12" cy="12" r="10"></circle>
            <line x1="12" y1="8" x2="12" y2="12"></line>
            <line x1="12" y1="16" x2="12.01" y2="16"></line>
          </svg>
        )}
        {notification.message}
      </div>
    </div>
  );
}
