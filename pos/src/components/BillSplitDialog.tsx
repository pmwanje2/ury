import { useEffect, useMemo, useState } from 'react';
import { Check, Minus, Plus } from 'lucide-react';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@ury/ui';
import { Button } from '@ury/ui';
import { cn } from '@ury/ui';
import { currencyFractionDigits, formatCurrency, parseFrappeError, siteCurrencyCode } from '@ury/core';
import { t } from '../i18n';
import { CustomerPicker } from './CustomerPicker';
import type { Customer } from '../store/pos-store';

export interface BillSplitItem {
  name: string;
  item_name: string;
  qty: number;
  rate: number;
  amount: number;
  reservation_line_key?: string | null;
  custom_parent_line_key?: string | null;
  custom_is_modifier?: number;
  custom_is_shareable?: number;
  comment?: string | null;
  custom_seat_no?: number;
  is_disposable?: number;
  custom_modifier_prefix?: string | null;
}

export type { MultiSplitRequest } from '../lib/invoice-api';
import type { MultiSplitRequest, SplitMove } from '../lib/invoice-api';
import { approxCheckTotals, evenPanes, manualPaneTotals, scaledUnits, seatPanes, shareAllowed, shareParts } from '../lib/split-math';
import { formatShareQty } from '../lib/check-display';
import { getCheckSeatNames } from '../lib/seat-names';

interface BillSplitDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  invoiceName: string;
  items: BillSplitItem[];
  currency?: string;
  checkTotal?: number;
  sourceGuestLabel?: string;
  sourceCustomer?: Customer | null;
  onConfirmMulti?: (payload: MultiSplitRequest) => Promise<void>;
  onConfirm: (payload: {
    itemsToMove: SplitMove[];
    customer?: string;
    /** Short name for the new check (David, Seat 2); no Customer is created. */
    guestLabel?: string;
  }) => Promise<void>;
}

const LegacyBillSplitDialog = ({
  open,
  onOpenChange,
  invoiceName,
  items,
  currency,
  sourceCustomer,
  onConfirm,
}: BillSplitDialogProps) => {
  const [moveQtyByRow, setMoveQtyByRow] = useState<Record<string, number>>({});
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [sameAsOriginal, setSameAsOriginal] = useState(true);
  const [selectedCustomer, setSelectedCustomer] = useState<Customer | null>(null);
  const [guestLabel, setGuestLabel] = useState('');

  useEffect(() => {
    if (open) {
      setSameAsOriginal(true);
      setSelectedCustomer(sourceCustomer ?? null);
      setMoveQtyByRow({});
      setGuestLabel('');
      setError(null);
    }
  }, [open, sourceCustomer, invoiceName]);

  const resetState = () => {
    setMoveQtyByRow({});
    setError(null);
    setSameAsOriginal(true);
    setSelectedCustomer(sourceCustomer ?? null);
  };

  const handleOpenChange = (next: boolean) => {
    if (isSubmitting) return;
    if (!next) resetState();
    onOpenChange(next);
  };

  const totals = useMemo(() => {
    let moving = 0;
    let staying = 0;

    for (const item of items) {
      const moveQty = moveQtyByRow[item.name] ?? 0;
      const stayQty = item.qty - moveQty;
      moving += moveQty * item.rate;
      staying += stayQty * item.rate;
    }

    return { moving, staying };
  }, [items, moveQtyByRow]);

  const hasValidSelection = useMemo(() => {
    if (totals.moving <= 0) return false;
    if (totals.staying <= 0) return false;
    return items.every((item) => (moveQtyByRow[item.name] ?? 0) <= item.qty);
  }, [items, moveQtyByRow, totals.moving, totals.staying]);

  const linkedChildrenOf = (parent: BillSplitItem) => {
    const pkey = parent.reservation_line_key || parent.name;
    if (!pkey) return [];
    return items.filter(
      (row) => Number(row.custom_is_modifier || 0) === 1 && row.custom_parent_line_key === pkey
    );
  };

  const toggleItem = (item: BillSplitItem, checked: boolean) => {
    if (Number(item.custom_is_modifier || 0) === 1) return;
    setMoveQtyByRow((prev) => {
      const next = { ...prev, [item.name]: checked ? item.qty : 0 };
      for (const child of linkedChildrenOf(item)) {
        next[child.name] = checked ? child.qty : 0;
      }
      return next;
    });
    setError(null);
  };

  const adjustQty = (item: BillSplitItem, delta: number) => {
    if (Number(item.custom_is_modifier || 0) === 1) return;
    setMoveQtyByRow((prev) => {
      const current = prev[item.name] ?? 0;
      const nextQty = Math.min(item.qty, Math.max(0, current + delta));
      const next = { ...prev, [item.name]: nextQty };
      const ratio = item.qty > 0 ? nextQty / item.qty : 0;
      for (const child of linkedChildrenOf(item)) {
        next[child.name] = nextQty === 0 ? 0 : Math.min(child.qty, Math.round(child.qty * ratio * 1000) / 1000);
      }
      return next;
    });
    setError(null);
  };

  const handleConfirm = async () => {
    if (!hasValidSelection) {
      setError(t('bill_split.cannot_move_all_items'));
      return;
    }

    const itemsToMove = items
      .map((item) => ({ name: item.name, qty: moveQtyByRow[item.name] ?? 0 }))
      .filter((row) => row.qty > 0);

    const customerId = sameAsOriginal ? sourceCustomer?.id : selectedCustomer?.id;
    if (!sameAsOriginal && !customerId) {
      setError(t('bill_split.customer_required'));
      return;
    }

    setIsSubmitting(true);
    setError(null);
    try {
      await onConfirm({
        itemsToMove,
        customer: sameAsOriginal ? undefined : customerId,
        guestLabel: guestLabel.trim() || undefined,
      });
      resetState();
      onOpenChange(false);
    } catch (err) {
      setError(parseFrappeError(err, t('bill_split.split_failed')));
    } finally {
      setIsSubmitting(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent
        variant="large"
        size="lg"
        onClose={() => handleOpenChange(false)}
        className="max-h-dialog-max-h overflow-y-auto"
      >
        <DialogHeader>
          <DialogTitle>{t('bill_split.split_bill')}</DialogTitle>
          <DialogDescription>
            {t('bill_split.select_items', { invoice: invoiceName })}
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-3 px-6 pb-2">
          {items.map((item) => {
            const moveQty = moveQtyByRow[item.name] ?? 0;
            const isSelected = moveQty > 0;
            const isModifier = Number(item.custom_is_modifier || 0) === 1;

            if (isModifier) {
              return (
                <div
                  key={item.name}
                  className={cn(
                    'ms-6 rounded-md border border-s-2 border-s-blue-200 bg-gray-50/70 px-3 py-2 text-xs',
                    isSelected ? 'border-primary/40 bg-primary-50/30' : 'border-border'
                  )}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-medium text-gray-700">
                      + {item.custom_modifier_prefix ? `${item.custom_modifier_prefix} ` : ''}
                      {item.item_name} ({item.qty})
                    </span>
                    <span className="font-semibold text-gray-700">
                      {formatCurrency(item.amount, currency)}
                    </span>
                  </div>
                </div>
              );
            }

            return (
              <div
                key={item.name}
                role="button"
                tabIndex={isSubmitting ? -1 : 0}
                onClick={() => !isSubmitting && toggleItem(item, !isSelected)}
                onKeyDown={(e) => {
                  if (isSubmitting) return;
                  if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault();
                    toggleItem(item, !isSelected);
                  }
                }}
                className={cn(
                  'rounded-lg border p-3 transition-colors',
                  isSubmitting ? 'cursor-default' : 'cursor-pointer',
                  isSelected ? 'border-primary bg-primary-50/40' : 'border-border hover:border-border'
                )}
              >
                <div className="flex items-start gap-3">
                  <div
                    className={cn(
                      'mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded border',
                      isSelected ? 'border-foreground bg-foreground text-background' : 'border-border bg-white'
                    )}
                    aria-hidden
                  >
                    {isSelected && <Check className="h-3 w-3" strokeWidth={3} />}
                  </div>
                  <div className="min-w-0 flex-1">
                    <div className="flex items-start justify-between gap-2">
                      <div>
                        <p className="font-medium text-gray-900">{item.item_name}</p>
                        <p className="text-xs text-gray-500">
                          {t('bill_split.available_qty', { qty: item.qty })}
                        </p>
                      </div>
                      <span className="text-sm font-semibold text-gray-900">
                        {formatCurrency(item.amount, currency)}
                      </span>
                    </div>

                    {isSelected && item.qty > 1 && (
                      <div
                        className="mt-3 flex items-center gap-2"
                        onClick={(e) => e.stopPropagation()}
                        onKeyDown={(e) => e.stopPropagation()}
                      >
                        <span className="text-xs font-medium text-gray-600">
                          {t('bill_split.move_qty')}
                        </span>
                        <Button
                          type="button"
                          variant="outline"
                          size="icon"
                          className="h-7 w-7"
                          onClick={(e) => {
                            e.stopPropagation();
                            adjustQty(item, -1);
                          }}
                          disabled={isSubmitting || moveQty <= 0}
                        >
                          <Minus className="h-3 w-3" />
                        </Button>
                        <span className="w-8 text-center text-sm font-semibold">{moveQty}</span>
                        <Button
                          type="button"
                          variant="outline"
                          size="icon"
                          className="h-7 w-7"
                          onClick={(e) => {
                            e.stopPropagation();
                            adjustQty(item, 1);
                          }}
                          disabled={isSubmitting || moveQty >= item.qty}
                        >
                          <Plus className="h-3 w-3" />
                        </Button>
                      </div>
                    )}
                  </div>
                </div>
              </div>
            );
          })}
        </div>

        <div className="mx-6 mb-4 space-y-3 rounded-lg border border-border p-4">
          <p className="text-sm font-medium text-gray-900">{t('bill_split.customer_for_new_bill')}</p>
          <label className="flex items-center gap-2 text-sm text-gray-700">
            <input
              type="checkbox"
              checked={sameAsOriginal}
              onChange={(e) => {
                setSameAsOriginal(e.target.checked);
                if (e.target.checked) {
                  setSelectedCustomer(sourceCustomer ?? null);
                }
              }}
              disabled={isSubmitting}
            />
            {t('bill_split.same_as_original')}
          </label>
          {!sameAsOriginal && (
            <CustomerPicker
              value={selectedCustomer}
              onChange={setSelectedCustomer}
              disabled={isSubmitting}
            />
          )}
          <label className="block space-y-1 text-sm text-gray-700">
            <span>{t('bill_split.guest_label')}</span>
            <input
              type="text"
              name="guest_label"
              maxLength={40}
              value={guestLabel}
              onChange={(e) => setGuestLabel(e.target.value)}
              placeholder={t('bill_split.guest_label_placeholder')}
              className="w-full rounded-md border border-border px-3 py-2 text-sm"
              disabled={isSubmitting}
            />
          </label>
        </div>

        <div className="mx-6 mb-2 grid grid-cols-2 gap-3 rounded-lg bg-gray-50 p-4 text-sm">
          <div>
            <p className="text-gray-500">{t('bill_split.stays_on_bill')}</p>
            <p className="font-semibold text-gray-900">{formatCurrency(totals.staying, currency)}</p>
          </div>
          <div>
            <p className="text-gray-500">{t('bill_split.moves_to_new_bill')}</p>
            <p className="font-semibold text-primary">{formatCurrency(totals.moving, currency)}</p>
          </div>
        </div>

        {error && <p className="px-6 pb-2 text-sm text-red-600">{error}</p>}

        <DialogFooter>
          <Button variant="outline" onClick={() => handleOpenChange(false)} disabled={isSubmitting}>
            {t('common.cancel')}
          </Button>
          <Button onClick={handleConfirm} disabled={isSubmitting || !hasValidSelection}>
            {isSubmitting ? t('common.loading') : t('bill_split.split_confirm')}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
};

function BillSplitDialog(props: BillSplitDialogProps) {
  return props.onConfirmMulti && props.open
    ? <MultiCheckDialog key={props.invoiceName} {...props} onConfirmMulti={props.onConfirmMulti} />
    : <LegacyBillSplitDialog {...props} />;
}

const fractionLabel = (d: number) => ({ 2: '½', 3: '⅓', 4: '¼' })[d] || '1/' + d;
const checkName = (n: number) => t('floor.check_number', { check: n });
const card = 'min-w-0 space-y-3 rounded-lg border bg-background p-3';
const control = 'min-h-11 rounded-md border px-3 text-sm';

function MultiCheckDialog({
  items,
  currency,
  invoiceName,
  sourceGuestLabel,
  checkTotal,
  onOpenChange,
  onConfirm,
  onConfirmMulti,
}: BillSplitDialogProps & { onConfirmMulti: NonNullable<BillSplitDialogProps['onConfirmMulti']> }) {
  const [mode, setMode] = useState<MultiSplitRequest['mode']>('manual');
  const [count, setCount] = useState('2');
  const [panes, setPanes] = useState<SplitMove[][]>([[]]);
  const [active, setActive] = useState(0);
  const [custom, setCustom] = useState('');
  const [manualLabels, setManualLabels] = useState<string[]>([]);
  const [evenLabels, setEvenLabels] = useState<string[]>([]);
  const labels = mode === 'even' ? evenLabels : manualLabels;
  const setLabels = mode === 'even' ? setEvenLabels : setManualLabels;
  const [editing, setEditing] = useState(-1);
  const [same, setSame] = useState(true);
  const [customer, setCustomer] = useState<Customer | null>(null);
  const [seatMode, setSeatMode] = useState<'keep' | 'share'>('keep');
  const [names, setNames] = useState<Record<number, string>>({});
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (mode !== 'by_seat') return;
    let live = true;
    getCheckSeatNames(invoiceName)
      .then((result) => {
        if (live) setNames(result);
      })
      .catch(() => {});
    return () => {
      live = false;
    };
  }, [mode, invoiceName]);
  const parents = items.filter((i) => !i.custom_parent_line_key && !i.custom_is_modifier && !i.is_disposable);
  const seats = [...new Set(parents.map((i) => i.custom_seat_no || 0))].sort((a, b) => a - b);
  const occupied = seats.filter(Boolean);
  const n = Number(count);
  const validCount = Number.isInteger(n) && n >= 2 && n <= 20;
  const plan =
    mode === 'manual'
      ? panes
      : mode === 'even'
        ? validCount
          ? evenPanes(parents, n)
          : []
        : seatPanes(parents, seatMode);
  const totals = manualPaneTotals(items, plan, currency, mode === 'even' ? 'even' : 'manual');
  const places = currencyFractionDigits(currency || siteCurrencyCode() || '');
  const money = (m: bigint) => formatCurrency(Number(m) / 10 ** places, currency);
  const minor = [totals.check1Minor, ...totals.paneMinor];
  const subtotal = minor.reduce((a, b) => a + b, 0n);
  const billed = checkTotal === undefined ? subtotal : scaledUnits(checkTotal, places);
  const approx = billed !== subtotal ? approxCheckTotals(billed, totals.paneMinor, subtotal) : null;
  const remaining = (item: BillSplitItem) =>
    Number(
      plan.reduce(
        (q, p) => q - scaledUnits(p.find((m) => m.name === item.name)?.qty || 0, 4),
        scaledUnits(item.qty, 4),
      ),
    ) / 10000;
  const reason =
    mode === 'manual' && !parents.some((i) => remaining(i) > 0)
      ? t('bill_split.cannot_move_all_items')
      : mode === 'manual' && panes.some((p) => !p.length)
        ? t('bill_split.empty_check')
        : mode === 'manual' && panes.length === 1 && !same && !customer
          ? t('bill_split.customer_required')
          : '';
  const tabs = ['manual', 'by_seat', 'even'] as const;
  const canSubmit = !reason && (mode === 'even' ? validCount : mode === 'by_seat' ? plan.length > 0 : true);
  function hasShare(name: string) {
    return panes.some(pane => pane.some(move => move.name === name && move.share));
  }
  function setQty(index: number, item: BillSplitItem, next: number) {
    if (next > 0 && hasShare(item.name)) return;
    const current = panes[index].find((m) => m.name === item.name)?.qty || 0;
    const available = scaledUnits(current, 4) + scaledUnits(remaining(item), 4);
    const requested = scaledUnits(Math.max(0, next), 4);
    const qty = Number(requested < available ? requested : available) / 10000;
    setPanes(
      panes.map((p, i) =>
        i === index
          ? [...p.filter((m) => m.name !== item.name), ...(qty ? [{ name: item.name, qty }] : [])]
          : p,
      ),
    );
  }
  function applyShare(item: BillSplitItem, d: number) {
    if (!Number.isInteger(d) || d < 2 || d > 20 || !shareAllowed(item, d)) return;
    setPanes(
      Array.from({ length: Math.max(panes.length, d - 1) }, (_, i) => [
        ...(panes[i] || []).filter((m) => m.name !== item.name),
        ...(i < d - 1 ? [{ name: item.name, qty: shareParts(item.qty, d), share: '1/' + d }] : []),
      ]),
    );
  }
  async function submit() {
    setBusy(true);
    setError('');
    const guestLabels = plan.map((_, i) => {
      const label = mode === 'by_seat' ? names[occupied[i + 1]] : labels[i];
      return label?.trim() || null;
    });
    const named = guestLabels.some(Boolean) ? { guestLabels } : {};
    try {
      if (mode === 'manual' && plan.length === 1)
        await onConfirm({
          itemsToMove: plan[0],
          customer: same ? undefined : customer?.id,
          guestLabel: guestLabels[0] || undefined,
        });
      else if (mode === 'even') await onConfirmMulti({ mode, splitCount: n, ...named });
      else if (mode === 'by_seat' && seatMode === 'keep') await onConfirmMulti({ mode });
      else await onConfirmMulti({ mode: 'manual', splits: plan, ...named });
      onOpenChange(false);
    } catch (err) {
      setError(parseFrappeError(err, t('bill_split.split_failed')));
    } finally {
      setBusy(false);
    }
  }
  function details(item: BillSplitItem, ancestors: string[] = []): React.ReactNode {
    if (ancestors.includes(item.name)) return null;
    return (
      <>
        {items
          .filter((i) => i.custom_parent_line_key === (item.reservation_line_key || item.name))
          .map((i) => (
            <small className="block ms-3" key={i.name}>
              + {i.custom_modifier_prefix} {i.item_name}
              {details(i, [...ancestors,item.name])}
            </small>
          ))}
        {item.comment && <small className="block ms-3">{item.comment}</small>}
      </>
    );
  }
  function total(i: number) {
    return (
      <div className="tabular-nums" aria-live={i === 0 ? 'polite' : undefined}>
        {i === 0 && <span>{t('bill_split.remaining_total')} </span>}
        {approx && <span>{t('bill_split.items_subtotal')} </span>}
        <span>{money(minor[i])}</span>
        {approx && (
          <p>
            {t('bill_split.approx_total')} {money(approx[i])}
          </p>
        )}
      </div>
    );
  }
  const wholeTotals = manualPaneTotals(
    items,
    [parents.map((i) => ({ name: i.name, qty: i.qty }))],
    currency,
  ).lineMinor.get(0)!;
  return (
    <Dialog
      open
      onOpenChange={(v) => {
        if (!busy) onOpenChange(v);
      }}
    >
      <DialogContent variant="large" size="lg" className="max-h-dialog-max-h overflow-y-auto">
        <DialogHeader>
          <DialogTitle>{t('bill_split.split_bill')}</DialogTitle>
          <DialogDescription>{invoiceName}</DialogDescription>
        </DialogHeader>
        <fieldset disabled={busy} className="min-w-0 space-y-4 px-4">
          <div role="tablist" className="grid grid-cols-3 gap-1 rounded-lg bg-muted p-1">
            {tabs.map((tab, i) => (
              <button
                key={tab}
                role="tab"
                id={'split-' + tab}
                aria-controls="split-panel"
                aria-selected={mode === tab}
                tabIndex={mode === tab ? 0 : -1}
                className={cn('min-h-11 rounded-md font-semibold', mode === tab && 'bg-background shadow')}
                onClick={() => setMode(tab)}
                onKeyDown={(e) => {
                  const dir = document.dir === 'rtl' ? -1 : 1;
                  const j =
                    e.key === 'Home'
                      ? 0
                      : e.key === 'End'
                        ? 2
                        : e.key === 'ArrowRight'
                          ? (i + dir + 3) % 3
                          : e.key === 'ArrowLeft'
                            ? (i - dir + 3) % 3
                            : -1;
                  if (j < 0) return;
                  e.preventDefault();
                  setMode(tabs[j]);
                  document.getElementById('split-' + tabs[j])?.focus();
                }}
              >
                {t('floor.split_' + tab)}
              </button>
            ))}
          </div>
          <div role="tabpanel" id="split-panel" aria-labelledby={'split-' + mode}>
            {mode === 'manual' ? (
              <div className="grid gap-3 md:grid-cols-[minmax(0,1fr)_minmax(0,1.4fr)]">
                <section className={cn(card, 'self-start md:sticky md:top-0')}>
                  <h3>
                    {checkName(1)} · {t('bill_split.original_bill')}
                  </h3>
                  {sourceGuestLabel} {total(0)}
                  <span id="move-hint" className="sr-only">
                    {t('bill_split.move_one')}
                  </span>
                  <span id="share-restriction" className="sr-only">{t('bill_split.share_not_allowed')}</span>
                  <span id="clear-share-hint" className="sr-only">{t('bill_split.clear_shares_first')}</span>
                  {parents.map((item) => {
                    const shared = hasShare(item.name);
                    const left = remaining(item);
                    const allocated = [...totals.lineMinor.values()].reduce(
                      (s, m) => s + (m.get(item.name) || 0n),
                      0n,
                    );
                    return (
                      <div key={item.name} className="border-t py-2">
                        <button
                          role="button"
                          className="min-h-[44px] w-full text-start disabled:opacity-50"
                          disabled={left <= 0 || shared}
                          aria-disabled={left <= 0 || shared}
                          aria-describedby={shared ? 'clear-share-hint' : 'move-hint'}
                          onClick={() =>
                            setQty(
                              active,
                              item,
                              (panes[active].find((m) => m.name === item.name)?.qty || 0) + Math.min(1, left),
                            )
                          }
                        >
                          <span id={'line-' + item.name}>
                            {formatShareQty(left, shared)} × {item.item_name}
                          </span>
                          {details(item)} <span>{money((wholeTotals.get(item.name) || 0n) - allocated)}</span>
                          <span aria-hidden className="ms-2 inline-block rtl:rotate-180">→</span>
                        </button>
                        <div className="flex flex-wrap gap-1" aria-label={t('floor.share')}>
                          {[2, 3, 4].map((d) => (
                            <button
                              className={control}
                              key={d}
                              aria-describedby={shareAllowed(item,d) ? 'line-' + item.name : 'line-' + item.name + ' share-restriction'}
                              disabled={!shareAllowed(item, d)}
                              title={!shareAllowed(item, d) ? t('bill_split.share_not_allowed') : undefined}
                              onClick={() => applyShare(item, d)}
                            >
                              {fractionLabel(d)}
                            </button>
                          ))}
                          <button
                            className={control}
                            aria-describedby={'line-' + item.name}
                            onClick={() => setCustom(custom === item.name ? '' : item.name)}
                          >
                            {t('bill_split.other')}
                          </button>
                          {custom === item.name && (
                            <input
                              type="number"
                              step={1}
                              min={2}
                              max={20}
                              className="min-h-11" aria-label={t('bill_split.share_count')}
                              onChange={(e) => applyShare(item, Number(e.target.value))}
                            />
                          )}
                        </div>
                      </div>
                    );
                  })}
                </section>
                <div className="flex snap-x gap-2 overflow-x-auto">
                  {panes.map((pane, i) => (
                    <section
                      key={i}
                      className={cn(
                        card,
                        'w-72 max-w-full shrink-0 snap-start',
                        i === active && 'border-primary',
                      )}
                    >
                      <div className="flex justify-between">
                        <button
                          className={control}
                          aria-pressed={i === active}
                          title={t('bill_split.active_check')}
                          onClick={() => setActive(i)}
                        >
                          {checkName(i + 2)}
                        </button>
                        <button
                          className={control}
                          disabled={panes.length === 1}
                          aria-label={t('bill_split.remove_check_n', { check: i + 2 })}
                          onClick={() => {
                            setPanes(panes.filter((_, j) => i !== j));
                            setLabels(panes.map((_, j) => labels[j] || '').filter((_, j) => j !== i));
                            setActive(Math.max(0, active - (i <= active ? 1 : 0)));
                            setEditing(-1);
                          }}
                        >
                          ✕
                        </button>
                      </div>
                      <button className={control} onClick={() => setEditing(editing === i ? -1 : i)}>
                        {labels[i] || t('bill_split.guest_chip_add')}
                      </button>
                      {editing === i && (
                        <div>
                          <input
                            autoFocus
                            className="min-h-11" aria-label={t('bill_split.guest_chip_label')}
                            maxLength={40}
                            value={labels[i] || ''}
                            onChange={(e) =>
                              setLabels(panes.map((_, j) => (i === j ? e.target.value : labels[j] || '')))
                            }
                          />
                          {panes.length === 1 && (
                            <div>
                              {t('bill_split.customer_for_new_bill')}
                              <label>
                                <input
                                  type="checkbox"
                                  checked={same}
                                  onChange={(e) => setSame(e.target.checked)}
                                />
                                {t('bill_split.same_as_original')}
                              </label>
                              {!same && <CustomerPicker value={customer} onChange={setCustomer} />}
                            </div>
                          )}
                        </div>
                      )}
                      {total(i + 1)}
                      {!pane.length && <p>{t('bill_split.tap_items_hint')}</p>}
                      {pane.map((move) => {
                        const item = parents.find((p) => p.name === move.name)!;
                        const max = Number(scaledUnits(move.qty,4) + scaledUnits(remaining(item),4)) / 10000;
                        return (
                          <div key={item.name}>
                            <span>
                              {formatShareQty(move.qty, Boolean(move.share))} × {item.item_name}
                            </span>
                            {details(item)}
                            {pane.length > 1 && (
                              <span>{money(totals.lineMinor.get(i)!.get(item.name)!)}</span>
                            )}
                            {move.share ? (
                              <button className={control} onClick={() => setQty(i, item, 0)}>
                                {fractionLabel(Number(move.share.split('/')[1]))} {t('floor.share')} ✕
                              </button>
                            ) : (
                              <div>
                                <button
                                  className={control}
                                  aria-label={t('bill_split.return_one') + ' · ' + item.item_name}
                                  onClick={() => setQty(i, item, move.qty - 1)}
                                >
                                  −
                                </button>
                                <input
                                  type="number"
                                  step={1}
                                  inputMode="numeric"
                                  min={0}
                                  max={max}
                                  value={move.qty}
                                  className="min-h-11 w-16 text-center"
                                  aria-label={item.item_name + ' · ' + checkName(i + 2)}
                                  onChange={(e) => setQty(i, item, Math.trunc(Number(e.target.value)))}
                                />
                                <button
                                  className={control}
                                  disabled={move.qty >= max}
                                  aria-label={t('bill_split.add_one') + ' · ' + item.item_name}
                                  onClick={() => setQty(i, item, move.qty + 1)}
                                >
                                  +
                                </button>
                              </div>
                            )}
                          </div>
                        );
                      })}
                    </section>
                  ))}
                  <button
                    className={cn(control, 'shrink-0 snap-start')}
                    disabled={panes.length >= 19}
                    onClick={() => {
                      setPanes([...panes, []]);
                      setActive(panes.length);
                    }}
                  >
                    + {t('floor.add_check')}
                  </button>
                </div>
              </div>
            ) : (
              <>
                {mode === 'even' ? (
                  <div className="flex items-center gap-2">
                    <button className={control} disabled={n <= 2} onClick={() => setCount(String(n - 1))}>
                      −
                    </button>
                    <input
                      className="min-h-11" aria-label={t('floor.split_count')}
                      type="number"
                      min={2}
                      max={20}
                      step={1}
                      value={count}
                      onChange={(e) => setCount(e.target.value)}
                    />
                    <button className={control} disabled={n >= 20} onClick={() => setCount(String(n + 1))}>
                      +
                    </button>
                  </div>
                ) : (
                  seats.includes(0) && (
                    <div>
                      {t('bill_split.seat_items_without_seat')}
                      {(['keep', 'share'] as const).map((s) => (
                        <button
                          key={s}
                          className={control}
                          aria-pressed={seatMode === s}
                          disabled={s === 'share' && occupied.length < 2}
                          onClick={() => setSeatMode(s)}
                        >
                          {t(
                            s === 'keep' ? 'bill_split.seat_keep_on_check1' : 'bill_split.seat_share_equally',
                          )}
                        </button>
                      ))}
                    </div>
                  )
                )}
                <div className="grid gap-2 sm:grid-cols-2">
                  {minor.map((amount, i) => {
                    const seat = (seatMode === 'keep' ? seats : occupied)[i];
                    const delta = amount - totals.paneMinor.reduce((a, b) => (a < b ? a : b), amount);
                    return (
                      <section className={card} key={i}>
                        <h3>
                          {checkName(i + 1)}{' '}
                          {mode === 'by_seat' &&
                            (names[seat] ||
                              (seat ? t('floor.seat_number', { seat }) : t('floor.table_shared')))}
                        </h3>
                        {mode === 'even' && i > 0 && (
                          <label>
                            {t('bill_split.guest_chip_label')}
                            <input
                              className="min-h-11" maxLength={40}
                              value={labels[i - 1] || ''}
                              onChange={(event) =>
                                setEvenLabels(
                                  plan.map((_, j) => (j === i - 1 ? event.target.value : labels[j] || '')),
                                )
                              }
                            />
                          </label>
                        )}
                        {total(i)}
                        {mode === 'even' && i === 0 && delta > 0n && (
                          <small>
                            {t('bill_split.rounding_on_check1', {
                              amount: '+' + Number(delta) / 10 ** places,
                            })}
                          </small>
                        )}
                        {parents.map((item) => {
                          const moved = i
                            ? plan[i - 1].find((m) => m.name === item.name)?.qty
                            : remaining(item);
                          return moved ? (
                            <p key={item.name}>
                              {mode === 'even' ? fractionLabel(n) : formatShareQty(moved, seatMode === 'share' && !item.custom_seat_no)} × {item.item_name}
                              {mode === 'by_seat' &&
                                seatMode === 'share' &&
                                !item.custom_seat_no &&
                                !shareAllowed(item, occupied.length) && (
                                  <small> {t('bill_split.seat_stays_whole')}</small>
                                )}
                            </p>
                          ) : null;
                        })}
                      </section>
                    );
                  })}
                </div>
              </>
            )}
          </div>
          {reason && <p>{reason}</p>}
          {error && <p role="alert">{error}</p>}
        </fieldset>
        <DialogFooter>
          <Button variant="outline" disabled={busy} onClick={() => onOpenChange(false)}>
            {t('common.cancel')}
          </Button>
          <Button disabled={busy || !canSubmit} onClick={() => void submit()}>
            {t('bill_split.confirm_split')}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
export default BillSplitDialog;
