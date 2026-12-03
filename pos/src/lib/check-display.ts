import units from '../../../ury/ury/print_format/measured_units.json';
import type { POSInvoice, POSInvoiceItem } from './invoice-api';

const glyphs: Record<string, string> = {
  '1/2':'½', '1/3':'⅓', '2/3':'⅔', '1/4':'¼', '3/4':'¾',
  '1/5':'⅕', '2/5':'⅖', '3/5':'⅗', '4/5':'⅘', '1/6':'⅙', '5/6':'⅚',
  '1/8':'⅛', '3/8':'⅜', '5/8':'⅝', '7/8':'⅞',
};

function gcd(a: number, b: number): number {
  return b === 0 ? a : gcd(b, a % b);
}

export function formatShareQty(qty: number, shared: boolean): string {
  if (!shared) return String(Number(qty.toFixed(4)));
  if (Number.isInteger(qty)) return String(qty);
  const magnitude = Math.abs(qty);
  const whole = Math.floor(magnitude);
  // Preserve exact hundredths on weighed quantities, while accepting rounded split allocations.
  const exactHundredths = Number(qty.toFixed(2)) === qty;
  const fraction = exactHundredths ? (Math.round(magnitude * 100) % 100) / 100 : magnitude - whole;
  for (let d = 2; d <= 20; d++) {
    const n = Math.round(fraction * d);
    const tolerance = exactHundredths ? Number.EPSILON : 0.0001 * d;
    if (n > 0 && n < d && Math.abs(fraction - n / d) <= tolerance) {
      const divisor = gcd(n, d);
      const ratio = (n / divisor) + '/' + (d / divisor);
      const suffix = glyphs[ratio] ?? (whole ? ' ' : '') + ratio;
      return (qty < 0 ? '-' : '') + (whole || '') + suffix;
    }
  }
  return String(Number(qty.toFixed(4)));
}

type SplitContext = Pick<POSInvoice, 'custom_split_group' | 'custom_split_from'>;
type Portion = Pick<POSInvoiceItem, 'qty' | 'uom' | 'stock_uom' | 'custom_is_modifier' | 'custom_origin_invoice_item'>;
const measuredUnits = new Set(units);

export function isSharedLine(row: Portion, invoice: SplitContext) {
  const unit = (row.uom || row.stock_uom || '').trim().toLowerCase();
  return Boolean(invoice.custom_split_group || invoice.custom_split_from)
    && !Number(row.custom_is_modifier) && !Number.isInteger(row.qty)
    && !!unit && !measuredUnits.has(unit);
}

/** Resolve legacy children against a visible parent's group (which may differ from its name). */
export function splitGroupKeys(orders: POSInvoice[]) {
  const byName = new Map<string, string>();
  for (const order of orders) {
    if (order.custom_split_group) {
      byName.set(order.name, order.custom_split_group);
      if (order.custom_split_from) byName.set(order.custom_split_from, order.custom_split_group);
    }
  }
  const keys = new Map<string, string>();
  for (const order of orders) {
    const parent = order.custom_split_from;
    const group = order.custom_split_group || (parent && (byName.get(parent) || parent));
    if (group) {
      keys.set(order.name, group);
      if (parent) keys.set(parent, group);
    }
  }
  return keys;
}

type Member = {
  name: string;
  docstatus: number;
  order_type: string;
  split_index: number;
  is_original: boolean;
};
export function recombinePlan(invoices: Member[]) {
  const open = invoices.filter(row => row.docstatus === 0);
  if (open.length < 2 || open.some(row => row.order_type !== open[0].order_type)) return null;
  const primary = open.find(row => row.is_original)
    ?? open.reduce((a, b) => a.split_index < b.split_index ? a : b);
  return {
    primary: primary.name,
    secondaries: open.filter(row => row !== primary).map(row => row.name).sort(),
  };
}
export type RecombinePlan = NonNullable<ReturnType<typeof recombinePlan>>;

export function groupSplitChecks(orders: POSInvoice[]) {
  const groups = new Map<string, POSInvoice[]>();
  const keys = splitGroupKeys(orders);
  for (const order of orders) {
    const split = keys.get(order.name);
    const key = split ? JSON.stringify([order.restaurant_table, split]) : 'invoice:' + order.name;
    const group = groups.get(key);
    if (group) group.push(order);
    else groups.set(key, [order]);
  }
  return [...groups.values()];
}

export function checkStatus(order: Pick<POSInvoice,'status'|'paid_amount'|'grand_total'|'invoice_printed'>, requested = false) {
  if (order.status === 'Return') return 'danger';
  if (['Paid','Recently Paid','Consolidated'].includes(order.status)) return 'success';
  if (requested || (order.paid_amount && order.paid_amount < order.grand_total)) return 'warning';
  return Number(order.invoice_printed) ? 'info' : 'secondary';
}
