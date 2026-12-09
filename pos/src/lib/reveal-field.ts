export function revealField(id: string) {
  const el = document.getElementById(id);
  if (!(el instanceof HTMLElement)) return;
  const reduce = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
  if (typeof el.scrollIntoView === 'function') {
    el.scrollIntoView({ behavior: reduce ? 'auto' : 'smooth', block: 'center' });
  }
  el.focus({ preventScroll: true });
}
