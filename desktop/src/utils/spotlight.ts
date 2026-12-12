import type { MouseEvent } from 'react';

export function trackCardSpotlight(event: MouseEvent<HTMLElement>): void {
  const el = event.currentTarget;
  const rect = el.getBoundingClientRect();
  el.style.setProperty('--mouse-x', `${(event.clientX - rect.left).toFixed(1)}px`);
  el.style.setProperty('--mouse-y', `${(event.clientY - rect.top).toFixed(1)}px`);
}
