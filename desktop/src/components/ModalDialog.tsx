import {
  useCallback,
  useEffect,
  useImperativeHandle,
  useRef,
  useState,
  type ReactNode,
  type Ref,
} from 'react';
import { X } from 'lucide-react';
import { trackCardSpotlight } from '../utils/spotlight';

export const MODAL_EXIT_MS = 160;

const FOCUSABLE_SELECTOR =
  'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

const modalStack: symbol[] = [];

function isElementVisible(el: HTMLElement, root: HTMLElement): boolean {
  let current: HTMLElement | null = el;
  while (current) {
    if (
      current.hasAttribute('hidden') ||
      current.hasAttribute('inert') ||
      current.getAttribute('aria-hidden') === 'true'
    ) {
      return false;
    }
    if (typeof window !== 'undefined' && typeof window.getComputedStyle === 'function') {
      const style = window.getComputedStyle(current);
      if (style.display === 'none' || style.visibility === 'hidden') {
        return false;
      }
    }
    if (current === root) break;
    current = current.parentElement;
  }
  return true;
}

function getVisibleFocusables(dialogEl: HTMLElement): HTMLElement[] {
  return Array.from(
    dialogEl.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR),
  ).filter((el) => isElementVisible(el, dialogEl));
}

export interface ModalDialogHandle {
  requestClose: () => void;
}

interface ModalDialogProps {
  isOpen?: boolean;
  title: string;
  titleId: string;
  closeLabel: string;
  closeDisabled?: boolean;
  onClose: () => void;
  size?: 'default' | 'xl';
  backdropClassName?: string;
  dialogClassName?: string;
  headerClassName?: string;
  headerMeta?: ReactNode;
  dialogRef?: Ref<ModalDialogHandle>;
  children: ReactNode;
}

/**
 * Shared accessible modal shell with mousedown-safe backdrop dismissal, Escape key handling,
 * reduced-motion-aware exit transitions, and a required onClose contract.
 */
export function ModalDialog({
  isOpen = true,
  title,
  titleId,
  closeLabel,
  closeDisabled = false,
  onClose,
  size = 'default',
  backdropClassName,
  dialogClassName,
  headerClassName,
  headerMeta,
  dialogRef,
  children,
}: ModalDialogProps) {
  const [isClosing, setIsClosing] = useState(false);
  const closeTimerRef = useRef<number | null>(null);
  const mouseDownOnBackdropRef = useRef(false);
  const dialogElementRef = useRef<HTMLElement | null>(null);
  const previousFocusRef = useRef<HTMLElement | null>(null);
  const modalTokenRef = useRef<symbol>(Symbol('modal-dialog'));
  const isClosingRef = useRef(isClosing);
  isClosingRef.current = isClosing;
  const closeDisabledRef = useRef(closeDisabled);
  closeDisabledRef.current = closeDisabled;
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  useEffect(() => {
    if (!isOpen) {
      if (closeTimerRef.current !== null) {
        window.clearTimeout(closeTimerRef.current);
        closeTimerRef.current = null;
      }
      setIsClosing(false);
    }
  }, [isOpen]);

  useEffect(() => {
    return () => {
      if (closeTimerRef.current !== null) {
        window.clearTimeout(closeTimerRef.current);
      }
    };
  }, []);

  const requestClose = useCallback(() => {
    if (closeDisabledRef.current || closeTimerRef.current !== null) {
      return;
    }
    const reduceMotion =
      typeof window !== 'undefined' &&
      window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
    if (reduceMotion) {
      onCloseRef.current();
      return;
    }
    setIsClosing(true);
    closeTimerRef.current = window.setTimeout(() => {
      closeTimerRef.current = null;
      setIsClosing(false);
      onCloseRef.current();
    }, MODAL_EXIT_MS);
  }, []);

  useImperativeHandle(dialogRef, () => ({ requestClose }), [requestClose]);

  useEffect(() => {
    if (!isOpen) return;
    const token = modalTokenRef.current;
    modalStack.push(token);
    previousFocusRef.current =
      document.activeElement instanceof HTMLElement
        ? document.activeElement
        : null;
    const dialogEl = dialogElementRef.current;
    if (dialogEl && !dialogEl.contains(document.activeElement)) {
      const firstFocusable = getVisibleFocusables(dialogEl)[0];
      (firstFocusable ?? dialogEl).focus({ preventScroll: true });
    }
    return () => {
      const idx = modalStack.lastIndexOf(token);
      if (idx !== -1) {
        modalStack.splice(idx, 1);
      }
      const prev = previousFocusRef.current;
      previousFocusRef.current = null;
      if (prev && prev.isConnected) {
        prev.focus({ preventScroll: true });
      }
    };
  }, [isOpen]);

  useEffect(() => {
    if (!isOpen) return;
    const token = modalTokenRef.current;
    const handleKeyDown = (event: KeyboardEvent) => {
      if (modalStack[modalStack.length - 1] !== token) {
        return;
      }
      if (isClosingRef.current || closeTimerRef.current !== null) {
        if (
          event.key === 'Escape' ||
          event.key === 'Tab' ||
          event.key === 'Enter' ||
          event.key === ' '
        ) {
          event.preventDefault();
          event.stopPropagation();
        }
        return;
      }
      if (event.key === 'Escape' && !closeDisabledRef.current) {
        event.preventDefault();
        requestClose();
        return;
      }
      if (event.key !== 'Tab') {
        return;
      }
      const dialogEl = dialogElementRef.current;
      if (!dialogEl) {
        return;
      }
      const focusables = getVisibleFocusables(dialogEl);
      if (focusables.length === 0) {
        event.preventDefault();
        dialogEl.focus({ preventScroll: true });
        return;
      }
      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      const active = document.activeElement;
      if (event.shiftKey) {
        if (active === first || !dialogEl.contains(active) || active === dialogEl) {
          event.preventDefault();
          last.focus({ preventScroll: true });
        }
      } else if (active === last || !dialogEl.contains(active)) {
        event.preventDefault();
        first.focus({ preventScroll: true });
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [isOpen, requestClose]);

  if (!isOpen) {
    return null;
  }

  const backdropClasses = [
    'modal-backdrop',
    backdropClassName,
    isClosing ? 'is-exiting' : '',
  ]
    .filter(Boolean)
    .join(' ');
  const dialogClasses = [
    'modal-dialog',
    size === 'xl' ? 'is-xl' : '',
    dialogClassName,
    isClosing ? 'is-exiting' : '',
  ]
    .filter(Boolean)
    .join(' ');
  const headerClasses = ['modal-header', headerClassName]
    .filter(Boolean)
    .join(' ');

  return (
    <div
      className={backdropClasses}
      role="presentation"
      onMouseDown={(event) => {
        mouseDownOnBackdropRef.current = event.target === event.currentTarget;
      }}
      onClick={(event) => {
        const shouldClose =
          mouseDownOnBackdropRef.current && event.target === event.currentTarget;
        mouseDownOnBackdropRef.current = false;
        if (shouldClose) {
          requestClose();
        }
      }}
    >
      <section
        ref={dialogElementRef}
        className={dialogClasses}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        tabIndex={-1}
        onMouseMove={trackCardSpotlight}
      >
        <header className={headerClasses}>
          <div className="panel-title-group">
            <h2 id={titleId} className="modal-title">
              {title}
            </h2>
            {headerMeta}
          </div>

          <button
            type="button"
            className="modal-close-btn"
            aria-label={closeLabel}
            disabled={closeDisabled}
            onClick={requestClose}
          >
            <X size={16} strokeWidth={1.75} aria-hidden="true" />
          </button>
        </header>

        {children}
      </section>
    </div>
  );
}
