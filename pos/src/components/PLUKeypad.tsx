import { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { t } from '../i18n';
import { parsePLU } from '../lib/workstation';

export function PLUKeypad({ onLookup, onQuantity, multiplier, disabled }: {
  onLookup: (code: string, quantity: number) => boolean;
  onQuantity?: (quantity: number) => void;
  disabled?: boolean;
  multiplier: number;
}) {
  const [entry, setEntry] = useState('');
  const [open, setOpen] = useState(false);
  const [error, setError] = useState(false);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const [coords, setCoords] = useState<{ top: number; left: number; maxHeight: number }>({
    top: 56,
    left: 12,
    maxHeight: 280,
  });

  useEffect(() => {
    if (disabled) setOpen(false);
  }, [disabled]);

  useEffect(() => {
    if (!open || disabled) return;
    const updatePosition = () => {
      const rect = triggerRef.current?.getBoundingClientRect();
      if (!rect) return;
      const panelWidth = 208;
      const viewportW = window.innerWidth || 320;
      const viewportH = window.innerHeight || 600;
      const maxLeft = Math.max(8, viewportW - panelWidth - 8);
      const top = Math.min(Math.max(8, rect.bottom + 4), Math.max(8, viewportH - 168));
      const maxHeight = Math.max(160, viewportH - top - 8);
      setCoords({
        top,
        left: Math.min(Math.max(8, rect.left), maxLeft),
        maxHeight,
      });
    };
    updatePosition();
    window.addEventListener('resize', updatePosition);
    window.addEventListener('scroll', updatePosition, true);
    return () => {
      window.removeEventListener('resize', updatePosition);
      window.removeEventListener('scroll', updatePosition, true);
    };
  }, [open, disabled]);

  const submit = () => {
    const plu = parsePLU(entry);
    if (!plu || !onLookup(plu.code, plu.quantity * multiplier)) { setError(true); return; }
    setOpen(false);
    setEntry('');
    setError(false);
  };

  const popover = open && !disabled ? (
    <div
      style={{ top: coords.top, left: coords.left, maxHeight: coords.maxHeight }}
      className="fixed z-50 grid w-52 overflow-y-auto grid-cols-3 gap-1 rounded border bg-background p-2 text-foreground shadow-lg"
    >
      <input className="col-span-3 min-h-11 border bg-background px-2" dir="ltr" inputMode="numeric"
        aria-label={t('workstation.plu')} value={entry} onChange={e => setEntry(e.target.value)}
        onKeyDown={e => { if (e.key === 'Enter') submit(); if (e.key === 'Escape') setOpen(false); }} />
      {'1234567890'.split('').map(n => <button type="button" key={n} className="min-h-11 rounded border px-2" onClick={() => setEntry(entry + n)}>{n}</button>)}
      {onQuantity && <button type="button" className="min-h-11 rounded border px-2" disabled={!/^[1-9]\d?$/.test(entry)} onClick={() => {
        onQuantity(Number(entry)); setEntry(''); setOpen(false);
      }}>N×</button>}
      <button type="button" className="min-h-11 rounded border px-2" onClick={() => setEntry(entry.slice(0, -1))}>⌫</button>
      <button type="button" className="col-span-3 min-h-11 rounded border bg-primary text-primary-foreground font-medium" onClick={submit}>↵</button>
      {error && <span role="alert" className="col-span-3 text-xs text-red-600">{t('menu.unavailable')}</span>}
    </div>
  ) : null;

  return <div className="relative">
    <button ref={triggerRef} type="button" className="min-h-11 rounded border px-2" disabled={disabled} aria-expanded={open && !disabled} onClick={() => setOpen(!open)}>PLU {multiplier > 1 && multiplier + '×'}</button>
    {popover && (typeof document !== 'undefined' ? createPortal(popover, document.body) : popover)}
  </div>;
}
