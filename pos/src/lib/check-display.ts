import type { POSInvoice, POSInvoiceItem } from './invoice-api';

const glyphs: Record<string, string> = {
  '1/2':'½', '1/3':'⅓', '2/3':'⅔', '1/4':'¼', '3/4':'¾',
  '1/5':'⅕', '2/5':'⅖', '3/5':'⅗', '4/5':'⅘', '1/6':'⅙', '5/6':'⅚',
  '1/8':'⅛', '3/8':'⅜', '5/8':'⅝', '7/8':'⅞',
};

export function formatShareQty(qty: number): string {
  if (Number.isInteger(qty)) return String(qty);
  const magnitude = Math.abs(qty);
  const whole = Math.floor(magnitude);
  const fraction = magnitude - whole;
  // Preserve exact hundredths on weighed quantities, while accepting rounded split allocations.
  const exactHundredths = Number(qty.toFixed(2)) === qty;
  for (let d = 2; d <= 20; d++) {
    const n = Math.round(fraction * d);
    const tolerance = exactHundredths ? Number.EPSILON : 0.0001 * d;
    if (n > 0 && n < d && Math.abs(fraction - n / d) <= tolerance) {
      const ratio = n + '/' + d;
      return (qty < 0 ? '-' : '') + (whole || '') + (glyphs[ratio] ?? ratio);
    }
  }
  return String(Number(qty.toFixed(4)));
}

export function isSharedLine(row: Pick<POSInvoiceItem,'qty'|'custom_is_modifier'|'custom_is_shareable'|'custom_origin_invoice_item'>) {
  return !Number(row.custom_is_modifier) && !Number.isInteger(row.qty)
    && (Boolean(row.custom_origin_invoice_item) || Number(row.custom_is_shareable) === 1);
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
  for (const order of orders) {
    const split = order.custom_split_group || order.custom_split_from || (order.split_total && order.split_total > 1);
    const key = split && order.restaurant_table ? 'table:' + order.restaurant_table : 'invoice:' + order.name;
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
