import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import App from './App';
import './styles/fonts.css';
import './styles/tokens.css';
import './styles/base.css';
import './styles/auth.css';
import './styles/nav.css';
import './styles/home.css';
import './styles/peers.css';
import './styles/jobs.css';
import './styles/jobs-inspector.css';
import './styles/modals.css';
import './styles/interactions.css';

const rootEl = document.getElementById('root');
if (!rootEl) {
  throw new Error('Root mount element #root not found.');
}

createRoot(rootEl).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
