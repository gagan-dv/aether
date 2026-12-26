import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { MODAL_EXIT_MS, ModalDialog } from '../components/ModalDialog';

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe('ModalDialog keyboard, visibility, and stacking guards', () => {
  it('skips hidden ancestors in initial focus and Tab-trap traversal', () => {
    render(
      <ModalDialog title="Trap Test" titleId="trap-title" closeLabel="Close trap" onClose={vi.fn()}>
        <div hidden>
          <button type="button">Hidden Inside Hidden</button>
        </div>
        <div style={{ display: 'none' }}>
          <button type="button">Hidden Display None</button>
        </div>
        <button type="button">Visible Action</button>
      </ModalDialog>,
    );

    const closeBtn = screen.getByRole('button', { name: 'Close trap' });
    const visibleBtn = screen.getByRole('button', { name: 'Visible Action' });
    expect(document.activeElement).toBe(closeBtn);

    fireEvent.keyDown(window, { key: 'Tab', shiftKey: true });
    expect(document.activeElement).toBe(visibleBtn);

    fireEvent.keyDown(window, { key: 'Tab' });
    expect(document.activeElement).toBe(closeBtn);
  });

  it('ignores keyboard navigation/Escape during exit animation and routes keys only to topmost stacked modal', () => {
    const closeBottom = vi.fn();
    const closeTop = vi.fn();

    render(
      <>
        <ModalDialog title="Bottom" titleId="bottom-title" closeLabel="Close bottom" onClose={closeBottom}>
          <button type="button">Bottom Btn</button>
        </ModalDialog>
        <ModalDialog title="Top" titleId="top-title" closeLabel="Close top" onClose={closeTop}>
          <button type="button">Top Btn</button>
        </ModalDialog>
      </>,
    );

    // First Escape closes only the topmost modal.
    fireEvent.keyDown(window, { key: 'Escape' });
    const tabEvent = new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true });
    window.dispatchEvent(tabEvent);
    expect(tabEvent.defaultPrevented).toBe(true);

    // Second Escape during the 160ms exit animation must NOT trigger bottom modal.
    fireEvent.keyDown(window, { key: 'Escape' });
    vi.advanceTimersByTime(MODAL_EXIT_MS + 10);
    expect(closeTop).toHaveBeenCalledTimes(1);
    expect(closeBottom).toHaveBeenCalledTimes(0);
  });
});
