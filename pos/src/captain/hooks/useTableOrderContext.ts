import { useCallback, useEffect, useRef, useState } from 'react';
import { usePOSStore, OrderItem } from '../../store/pos-store';
import { DINE_IN, TAKE_AWAY } from '../../data/order-types';
import type { BundleOverride, SelectedModifier } from '../../lib/menu-api';
import {
  getTableOrderContext,
  TableOrderContext,
  TableOrderPermissions,
} from '../../lib/table-order-context-api';

export interface OrderDeltaLine {
  uniqueId: string;
  id: string;
  name: string;
  price: number;
  originalPrice?: number;
  comment?: string;
  /** Quantity already sent/confirmed on the server for this line (0 if this round's addition). */
  baseQty: number;
  /** Current editable quantity in the working cart (0 if fully removed). */
  curQty: number;
  /** `curQty - baseQty`. Positive = new/increased, negative = reduced/removed. */
  delta: number;
  /**
   * `min(baseQty, curQty)` — the portion still standing as originally sent.
   * This, not `baseQty`, is what "Already Ordered" displays: once a line is
   * reduced below its baseline, only the remaining confirmed portion still
   * belongs in that group; the rest shows as a distinct reduction line.
   */
  confirmedQty: number;
  detailsChanged?: boolean;
  /**
   * The real POS Invoice Item child-table row name for this line, when it
   * has one (i.e. it exists in the server baseline) — the authoritative
   * selector for `reduce_order_item_qty`. Undefined for a brand-new,
   * not-yet-synced line (`baseQty === 0`).
   */
  invoiceItemName?: string;
  reservationLineKey?: string;
  parentLineKey?: string | null;
  isModifier?: boolean;
  lineRole?: 'Standard' | 'Modifier' | 'Combo Header' | 'Combo Upcharge';
  modifierPrefix?: string | null;
  selectedModifiers?: SelectedModifier[];
  bundleOverrides?: BundleOverride[];
}

export interface UseTableOrderContextResult {
  context: TableOrderContext | null;
  permissions: TableOrderPermissions | null;
  isContextLoading: boolean;
  contextError: string | null;
  /** True once the initial table order (baseline) has finished loading into the store. */
  isOrderReady: boolean;
  hasEditedDetails: boolean;
  /** Delta lines for items still at (or above) their originally-sent quantity. */
  alreadyOrderedLines: OrderDeltaLine[];
  /** Delta lines for brand-new items or quantity increases this round (`delta > 0`). */
  newOrChangedLines: OrderDeltaLine[];
  /** Delta lines for quantity reductions/removals against the baseline (`delta < 0`). */
  reductionPendingLines: OrderDeltaLine[];
  /** Re-fetches the per-table permission context (does not reload the order). */
  refetchContext: () => Promise<void>;
  /** Reloads the current order through the existing POS store loader. */
  reloadOrder: () => Promise<void>;
}

function orderDetails(state: ReturnType<typeof usePOSStore.getState>) {
  return JSON.stringify([state.guestLabel, state.noOfPax, state.selectedCustomer?.id, state.orderComment]);
}

/**
 * Fetches `get_table_order_context(table)` — the server-authoritative
 * permission map + order snapshot for THIS Captain on THIS table (PLAN.md
 * §8) — and, when viewing is allowed, wires the table into the existing
 * Cashier `pos-store` (`setSelectedTable`) so `loadTableOrder()`/menu
 * fetching are reused rather than reimplemented.
 *
 * Delta grouping (PLAN.md §7/§8: baselineItems / workingItems / pendingChanges)
 * is computed here, locally, from a snapshot of `pos-store`'s `activeOrders`
 * taken right after the initial load completes ("baseline"), diffed against
 * the live `activeOrders` ("working"). This deliberately does NOT change
 * `pos-store`'s `activeOrders` shape — Cashier `OrderPanel` keeps its flat
 * cart model unchanged. See CaptainOrder.tsx's report notes for why this
 * was kept local instead of adding baseline/working state to the store.
 */
export const useTableOrderContext = (table: string | undefined): UseTableOrderContextResult => {
  const [context, setContext] = useState<TableOrderContext | null>(null);
  const [isContextLoading, setIsContextLoading] = useState(true);
  const [contextError, setContextError] = useState<string | null>(null);
  const [baselineItems, setBaselineItems] = useState<OrderItem[] | null>(null);
  const [baselineDetails, setBaselineDetails] = useState('');
  const details = usePOSStore(orderDetails);
  const activeOrders = usePOSStore((s) => s.activeOrders);
  const originalSentItems = usePOSStore((s) => s.originalSentItems);
  const activeTable = useRef<string | undefined>(undefined);
  const loadVersion = useRef(0);
  const viewAllowed = useRef(false);

  const reloadOrder = useCallback(async () => {
    if (!table || activeTable.current !== table || !viewAllowed.current) return;
    const version = ++loadVersion.current;
    setBaselineItems(null);
    try {
      await usePOSStore.getState().loadTableOrder(table, true);
    } catch (err) {
      if (version === loadVersion.current) {
        setContextError((err as Error).message || 'Failed to load table order.');
      }
      return;
    }
    if (version !== loadVersion.current || activeTable.current !== table) return;
    const state = usePOSStore.getState();
    setBaselineItems(state.activeOrders.slice());
    setBaselineDetails(orderDetails(state));
  }, [table]);

  const fetchContext = useCallback(async () => {
    if (!table || activeTable.current !== table) return;
    setIsContextLoading(true);
    setContextError(null);
    try {
      const result = await getTableOrderContext(table);
      if (activeTable.current !== table) return;
      viewAllowed.current = result.permissions.view;
      setContext(result);
    } catch (err) {
      if (activeTable.current !== table) return;
      viewAllowed.current = false;
      setContextError((err as Error).message || 'Failed to load table order context.');
      setContext(null);
    } finally {
      if (activeTable.current === table) setIsContextLoading(false);
    }
  }, [table]);

  useEffect(() => {
    let cancelled = false;
    activeTable.current = table;
    viewAllowed.current = false;
    setBaselineItems(null);
    setContext(null);
    setContextError(null);
    setIsContextLoading(Boolean(table));
    if (!table) return;

    (async () => {
      try {
        const result = await getTableOrderContext(table);
        if (cancelled) return;
        setContext(result);
        viewAllowed.current = result.permissions.view;
        if (result.permissions.view) {
          const state = usePOSStore.getState();
          const type = result.table?.is_take_away ? TAKE_AWAY : DINE_IN;
          if (state.selectedOrderType !== type) state.setSelectedOrderType(type);
          state.setSelectedTable(table, result.table?.restaurant_room ?? null, true);
          await reloadOrder();
        }
      } catch (err) {
        if (!cancelled) setContextError((err as Error).message || 'Failed to load table order context.');
      } finally {
        if (!cancelled) setIsContextLoading(false);
      }
    })();

    return () => {
      cancelled = true;
      activeTable.current = undefined;
      ++loadVersion.current;
      usePOSStore.getState().clearTableOrder();
    };
  }, [table, reloadOrder]);

  const isOrderReady = baselineItems !== null;

  const deltaLines: OrderDeltaLine[] = [];
  if (baselineItems) {
    // Fire Now updates the confirmed hold state independently of the round's cart edits.
    const confirmedHeld = new Map(originalSentItems.map(item => [item.invoice_item_name, item.ury_held]));
    const baselineMap = new Map(baselineItems.map((b) => [b.uniqueId!, b]));
    const currentMap = new Map(activeOrders.map((i) => [i.uniqueId!, i]));
    const uniqueIds = new Set<string>([...baselineMap.keys(), ...currentMap.keys()]);

    uniqueIds.forEach((uid) => {
      const base = baselineMap.get(uid);
      const cur = currentMap.get(uid);
      const heldAtServer = base?.invoiceItemName ? confirmedHeld.get(base.invoiceItemName) : undefined;
      const baseQty = base?.quantity ?? 0;
      const curQty = cur?.quantity ?? 0;
      const source = cur ?? base!;
      const hasPromo =
        cur != null &&
        !cur.selectedVariant &&
        cur.promo_rate != null &&
        Number.isFinite(cur.promo_rate) &&
        cur.promo_rate < cur.price;
      const addonsTotal = cur?.selectedAddons?.reduce((sum, addon) => sum + addon.price, 0) || 0;
      const listUnit = (cur?.selectedVariant?.price || cur?.price) ?? base?.price ?? 0;
      const baseListPrice = listUnit + addonsTotal;
      const effectivePrice = (hasPromo ? cur!.promo_rate! : listUnit) + addonsTotal;
      deltaLines.push({
        uniqueId: uid,
        detailsChanged: Boolean(base && cur && (
          (base.comment || '') !== (cur.comment || '') ||
          (heldAtServer ?? base.ury_held) !== cur.ury_held ||
          base.seatNo !== cur.seatNo ||
          base.courseOverride !== cur.courseOverride
        )),
        id: source.id,
        name: source.name,
        price: effectivePrice,
        ...(hasPromo ? { originalPrice: baseListPrice } : {}),
        comment: cur?.comment ?? base?.comment,
        baseQty,
        curQty,
        delta: curQty - baseQty,
        confirmedQty: Math.min(baseQty, curQty),
        invoiceItemName: base?.invoiceItemName ?? cur?.invoiceItemName,
        reservationLineKey: cur?.reservationLineKey ?? base?.reservationLineKey,
        parentLineKey: cur?.parentLineKey ?? base?.parentLineKey ?? null,
        isModifier: Boolean(cur?.isModifier ?? base?.isModifier),
        lineRole: cur?.lineRole ?? base?.lineRole,
        modifierPrefix: cur?.modifierPrefix ?? base?.modifierPrefix ?? null,
        selectedModifiers: cur?.selectedModifiers ?? base?.selectedModifiers,
        bundleOverrides: cur?.bundleOverrides ?? base?.bundleOverrides,
      });
    });
  }

  return {
    context,
    permissions: context?.permissions ?? null,
    isContextLoading,
    contextError,
    isOrderReady,
    hasEditedDetails: isOrderReady && (baselineDetails !== details || deltaLines.some(line => line.detailsChanged)),
    alreadyOrderedLines: deltaLines.filter((l) => l.confirmedQty > 0),
    newOrChangedLines: deltaLines.filter((l) => l.delta > 0),
    reductionPendingLines: deltaLines.filter((l) => l.delta < 0),
    refetchContext: fetchContext,
    reloadOrder,
  };
};

export default useTableOrderContext;
