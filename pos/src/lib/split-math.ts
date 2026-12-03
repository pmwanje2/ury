import { currencyFractionDigits, siteCurrencyCode } from '@ury/core';
import type { BillSplitItem } from '../components/BillSplitDialog';
import type { SplitMove } from './invoice-api';

// BigInt division truncates towards zero. Adding half the positive denominator
// to the magnitude makes both positive and negative ties round away from zero.
export function divideHalfUp(numerator: bigint, denominator: bigint): bigint {
  const half = denominator / 2n;
  return (numerator + (numerator < 0n ? -half : half)) / denominator;
}

export function scaledUnits(value: number, places: number): bigint {
  const [mantissa, exponent = '0'] = String(value).toLowerCase().split('e');
  const [whole, fraction = ''] = mantissa.split('.');
  const digits = BigInt(whole + fraction);
  const shift = places + Number(exponent) - fraction.length;
  return shift >= 0 ? digits * 10n ** BigInt(shift) : divideHalfUp(digits, 10n ** BigInt(-shift));
}

export function shareParts(qty: number, divisor: number) {
  return Number(scaledUnits(qty, 4) / BigInt(divisor)) / 10000;
}

export function shareAllowed(item: BillSplitItem, divisor: number) {
  return (
    shareParts(item.qty, divisor) > 0 &&
    (item.custom_is_shareable === undefined ||
      item.custom_is_shareable === 1 ||
      scaledUnits(item.qty, 4) % (10000n * BigInt(divisor)) === 0n)
  );
}

function fractionalMove(item: BillSplitItem, divisor: number): SplitMove {
  return { name: item.name, qty: shareParts(item.qty, divisor), share: '1/' + divisor };
}

export function evenPanes(items: BillSplitItem[], count: number) {
  return Array.from({ length: count - 1 }, () => items.map((item) => fractionalMove(item, count)));
}

export function seatPanes(items: BillSplitItem[], mode: 'keep' | 'share') {
  const seats = [...new Set(items.map((item) => item.custom_seat_no || 0))]
    .filter((seat) => mode === 'keep' || seat > 0)
    .sort((a, b) => a - b);
  return seats.slice(1).map((seat) =>
    items.flatMap((item): SplitMove[] => {
      if (item.custom_seat_no === seat) return [{ name: item.name, qty: item.qty }];
      if (!item.custom_seat_no && mode === 'share' && shareAllowed(item, seats.length)) {
        return [fractionalMove(item, seats.length)];
      }
      return [];
    }),
  );
}

export function manualPaneTotals(
  items: BillSplitItem[],
  panes: SplitMove[][],
  currency?: string,
  mode: 'manual' | 'even' = 'manual',
) {
  const places = currencyFractionDigits(currency || siteCurrencyCode() || '');
  const amounts = new Map(items.map((item) => [item.name, scaledUnits(item.amount, places)]));
  const units = new Map(items.map((item) => [item.name, scaledUnits(item.qty, 4)]));
  const byName = new Map(items.map((item) => [item.name, item]));
  const children = new Map<string, BillSplitItem[]>();
  for (const item of items) {
    if (!item.custom_parent_line_key) continue;
    const siblings = children.get(item.custom_parent_line_key) || [];
    siblings.push(item);
    children.set(item.custom_parent_line_key, siblings);
  }
  const lineMinor = new Map<number, Map<string, bigint>>();
  const usedParts = new Map<string, bigint>();
  const paneMinor = panes.map((pane, index) => {
    const lines = new Map<string, bigint>();
    lineMinor.set(index, lines);
    for (const move of pane) {
      const parent = byName.get(move.name);
      if (!parent) continue;
      const ratio = move.share?.split('/').map(BigInt);
      const prior = usedParts.get(move.name) || 0n;
      if (ratio) usedParts.set(move.name, prior + ratio[0]);
      const seen = new Set<string>();
      function allocate(item: BillSplitItem, moved: bigint): bigint {
        const available = units.get(item.name) || 0n;
        if (!available || seen.has(item.name)) return 0n;
        seen.add(item.name);
        const held = amounts.get(item.name) || 0n;
        // Explicit manual fractions describe the original row. Equal splitting
        // divides the gross still held on the source by the remaining checks.
        const gross = ratio
          ? mode === 'even'
            ? (held * ratio[0]) / (ratio[1] - prior)
            : (scaledUnits(item.amount, places) * ratio[0]) / ratio[1]
          : divideHalfUp(held * moved, available);
        amounts.set(item.name, held - gross);
        units.set(item.name, available - moved);
        let total = gross;
        for (const child of children.get(item.reservation_line_key || item.name) || []) {
          const childQty =
            moved === available
              ? units.get(child.name) || 0n
              : (scaledUnits(child.qty, 4) * moved) / scaledUnits(item.qty, 4);
          total += allocate(child, childQty);
        }
        return total;
      }
      lines.set(move.name, allocate(parent, scaledUnits(move.qty, 4)));
    }
    return [...lines.values()].reduce((a, b) => a + b, 0n);
  });
  return { paneMinor, lineMinor, check1Minor: [...amounts.values()].reduce((a, b) => a + b, 0n) };
}

export function approxCheckTotals(checkTotal: bigint, panes: bigint[], itemsMinor: bigint) {
  let total = checkTotal;
  let subtotal = itemsMinor;
  const children = panes.map((amount) => {
    const part = subtotal ? (total * amount) / subtotal : 0n;
    total -= part;
    subtotal -= amount;
    return part;
  });
  return [total, ...children];
}
