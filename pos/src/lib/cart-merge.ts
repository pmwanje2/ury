// Round-aware cart line consolidation (SAP CCO `aggregateItems` / Oracle
// Simphony). Two cart lines may share one row only when every commercial,
// kitchen and financial attribute matches. Growing a sent line is KOT-safe
// because the server diffs by `reservation_line_key` and fires only the delta.

export const ITEM_CONSOLIDATION_MODES = [
  'Consolidate Matching Lines',
  'Unfired Only',
  'Separate Per Round',
] as const;

export type ItemConsolidationMode = (typeof ITEM_CONSOLIDATION_MODES)[number];

export const DEFAULT_ITEM_CONSOLIDATION_MODE: ItemConsolidationMode = 'Consolidate Matching Lines';

export function resolveItemConsolidationMode(value: unknown): ItemConsolidationMode {
  return ITEM_CONSOLIDATION_MODES.includes(value as ItemConsolidationMode)
    ? (value as ItemConsolidationMode)
    : DEFAULT_ITEM_CONSOLIDATION_MODE;
}

type Priced = { id: string; price?: number };

export interface MergeLine {
  id: string;
  item?: string;
  price: number;
  quantity: number;
  promo_rate?: number | null;
  uom?: string | null;
  stock_uom?: string | null;
  selectedVariant?: Priced | null;
  selectedAddons?: Priced[] | null;
  selectedModifiers?: { group?: string; option_code?: string; prefix?: string | null }[] | null;
  bundleOverrides?: { group?: string; slot_item?: string; chosen_item?: string; option_code?: string; qty?: number }[] | null;
  comment?: string | null;
  seatNo?: number | null;
  course?: string | null;
  courseOverride?: string | null;
  ury_held?: number | null;
  fireAt?: string | null;
  modifierGroup?: string | null;
  modifierOption?: string | null;
  modifierPrefix?: string | null;
  lineRole?: string | null;
  isModifier?: boolean;
  invoiceItemName?: string;
  reservationLineKey?: string;
  discount_percentage?: number | null;
  discount_amount?: number | null;
  custom_price_overridden?: number | null;
  custom_is_complimentary?: number | null;
  custom_is_open_item?: number | null;
  custom_kitchen_anchor?: string | null;
  is_free_item?: number | null;
}

const round3 = (value: number) => Math.round(value * 1000) / 1000;
const sorted = <T>(rows: T[]) => rows.map((row) => JSON.stringify(row)).sort();

export function effectiveUnitRate(item: MergeLine): number {
  return Number(item.selectedVariant?.price ?? item.promo_rate ?? item.price ?? 0);
}

export function cartMergeKey(item: MergeLine, childModifiers: MergeLine[] = []): string {
  const uom = item.uom && item.uom !== item.stock_uom ? item.uom : '';
  const parentQty = item.quantity || 1;
  return JSON.stringify([
    item.id,
    item.item || item.id,
    uom,
    effectiveUnitRate(item),
    item.selectedVariant?.id ?? '',
    sorted((item.selectedAddons ?? []).map((addon) => [addon.id, Number(addon.price ?? 0)])),
    sorted((item.selectedModifiers ?? []).map((mod) => [mod.group ?? '', mod.option_code ?? '', mod.prefix ?? ''])),
    sorted((item.bundleOverrides ?? []).map((row) => [
      row.group ?? '', row.slot_item ?? '', row.chosen_item ?? '', row.option_code ?? '', Number(row.qty ?? 1),
    ])),
    sorted(childModifiers.map((child) => [
      child.item || child.id, child.modifierGroup ?? '', child.modifierOption ?? '', child.modifierPrefix ?? '',
      child.lineRole ?? '', round3(child.quantity / parentQty), Number(child.price ?? 0),
    ])),
    (item.comment ?? '').trim(),
    item.seatNo || 0,
    item.courseOverride || item.course || '',
    item.ury_held ? 1 : 0,
    item.fireAt || '',
  ]);
}

export function isMergeEligible(item: MergeLine): boolean {
  return !(
    Number(item.discount_percentage || 0) > 0 ||
    Number(item.discount_amount || 0) > 0 ||
    Number(item.custom_price_overridden || 0) === 1 ||
    Number(item.custom_is_complimentary || 0) === 1 ||
    Number(item.custom_is_open_item || 0) === 1 ||
    Number(item.is_free_item || 0) === 1 ||
    Boolean(item.custom_kitchen_anchor) ||
    Boolean(item.isModifier)
  );
}

export interface SentLineRecord {
  invoice_item_name?: string;
  reservation_line_key?: string;
  qty: number;
}

/** Quantity already fired to the kitchen for this cart line (0 for a new line). */
export function sentQtyFor(
  item: Pick<MergeLine, 'quantity' | 'invoiceItemName' | 'reservationLineKey'>,
  originalSentItems: SentLineRecord[],
): number {
  const record =
    (item.invoiceItemName && originalSentItems.find((row) => row.invoice_item_name === item.invoiceItemName)) ||
    (item.reservationLineKey && originalSentItems.find((row) => row.reservation_line_key === item.reservationLineKey));
  if (record) return Number(record.qty) || 0;
  // A saved row with no sent record is treated as fully sent: reductions stay governed.
  return item.invoiceItemName ? item.quantity : 0;
}

export interface OrderPreviewRow {
  item_code?: string;
  item_name?: string;
  qty: number;
  rate?: number;
  comment?: string | null;
  custom_is_complimentary?: number | null;
  custom_is_modifier?: number | null;
  custom_parent_line_key?: string | null;
  reservation_line_key?: string | null;
}

/** Collapse legacy per-round duplicates on an order card into one line per dish. */
export function consolidateOrderPreviewItems<T extends OrderPreviewRow>(
  items: T[],
  isShared: (row: T) => boolean = () => false,
): T[] {
  const parents = new Set(items.map((row) => row.custom_parent_line_key).filter(Boolean));
  const merged: T[] = [];
  const byKey = new Map<string, number>();
  for (const row of items) {
    const standalone = !Number(row.custom_is_modifier || 0) &&
      !(row.reservation_line_key && parents.has(row.reservation_line_key));
    if (!standalone) {
      merged.push(row);
      continue;
    }
    const key = JSON.stringify([
      row.item_code ?? row.item_name ?? '', Number(row.rate ?? 0), (row.comment ?? '').trim(),
      Number(row.custom_is_complimentary || 0), isShared(row),
    ]);
    const at = byKey.get(key);
    if (at === undefined) {
      byKey.set(key, merged.length);
      merged.push({ ...row });
    } else {
      merged[at] = { ...merged[at], qty: round3(Number(merged[at].qty) + Number(row.qty)) };
    }
  }
  return merged;
}
