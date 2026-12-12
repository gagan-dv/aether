import { useEffect, useRef, useState } from 'react';
import { Check, Copy } from 'lucide-react';

interface CopyIdControlProps {
  value: string;
  variant?: 'button' | 'pill';
  idleLabel?: string;
  labelPrefix?: string;
}

function copyTextFallback(text: string): boolean {
  const textarea = document.createElement('textarea');
  textarea.value = text;
  textarea.setAttribute('readonly', '');
  textarea.style.position = 'fixed';
  textarea.style.opacity = '0';
  document.body.appendChild(textarea);
  textarea.select();
  let ok = false;
  try {
    ok = document.execCommand('copy');
  } catch {
    ok = false;
  }
  document.body.removeChild(textarea);
  return ok;
}

export function CopyIdControl({
  value,
  variant = 'button',
  idleLabel = 'Copy ID',
  labelPrefix = 'Copy Aether ID',
}: CopyIdControlProps) {
  const [copied, setCopied] = useState(false);
  const timerRef = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      if (timerRef.current !== null) {
        window.clearTimeout(timerRef.current);
      }
    };
  }, []);

  async function handleCopy() {
    let success = false;
    if (navigator.clipboard?.writeText) {
      try {
        await navigator.clipboard.writeText(value);
        success = true;
      } catch {
        success = copyTextFallback(value);
      }
    } else {
      success = copyTextFallback(value);
    }

    if (success) {
      setCopied(true);
      if (timerRef.current !== null) {
        window.clearTimeout(timerRef.current);
      }
      timerRef.current = window.setTimeout(() => {
        setCopied(false);
      }, 1800);
    }
  }

  const className =
    variant === 'pill'
      ? `copy-pill-btn${copied ? ' is-copied' : ''}`
      : `copy-btn-fixed${copied ? ' is-copied' : ''}`;

  return (
    <button
      type="button"
      onClick={() => void handleCopy()}
      className={className}
      aria-label={copied ? `Copied ${value}` : `${labelPrefix} ${value}`}
    >
      {copied ? <Check size={13} strokeWidth={2} aria-hidden="true" /> : <Copy size={13} strokeWidth={1.75} aria-hidden="true" />}
      <span>{copied ? 'Copied' : idleLabel}</span>
    </button>
  );
}
