import {OpenVoidLines} from './VoidLines';
import { useShiftState } from '../lib/shift-state';
import { hasTillRole } from '../lib/home-route';
import { checkCovers } from '../lib/check-covers';
import { coversLimit } from '@ury/core/covers';
import { useEffect, useMemo, useRef, useState } from 'react';
import { Trash2, Edit, FrownIcon, Plus, Loader2, MessageSquare, AlertTriangle, ChevronDown, ChevronUp } from 'lucide-react';
import { usePOSStore, type OrderItem } from '../store/pos-store';
import { cn } from '@ury/ui';
import { formatCurrency, parseFrappeError } from '@ury/core';
import { resolveDefaultCustomer } from '@ury/core/default-customer';
import { CustomerSelect } from './CustomerSelect';
import ProductDialog from './ProductDialog';
import OrderTypeSelect from './OrderTypeSelect';
import CommentDialog from './CommentDialog';
import CheckPrivilegedDialog from './CheckPrivilegedDialog';
import { Button, Badge, ConfirmDialog } from '@ury/ui';
import { getOrderKotStatus, type KotItemState } from '../lib/kot-status-api';
import { Spinner } from '@ury/ui';
import { HoldFireControls } from './HoldFireControls';
import { useOutbox } from '../offline/use-outbox';
import { roundItems } from '../offline/outbox';
import { submitOrderOfflineAware } from '../offline/cashier';
import { closedOrder, isTablelessNewOrder, unsentNotice, useUnsentNotice } from '../offline/unsent-order';
import { syncOrder, type SavedInvoice, type SyncOrderRequest } from '../lib/order-api';
import { formatPreviewTaxLabel } from '../lib/tax-preview-label';
import { useOrderPreview } from '../lib/use-order-preview';
import { isReasonRequiredError, listReasons, type OverrideReason, isAuthRequiredError, overrideActionErrorMessage } from '../lib/override-api';
import { extractAuthChallenge } from '../lib/privileged-actions-api';
import VoidItemDialog from './VoidItemDialog';
import { isMergeEligible, resolveItemConsolidationMode, sentQtyFor } from '../lib/cart-merge';
import ManagerApproval, { type ManagerApprovalResult } from './ManagerApproval';
import { useRootStore } from '../store/root-store';
import type { RootState } from '../store/root-store';
import { showToast } from '@ury/ui';
import { DINE_IN, orderTypeLabel } from '../data/order-types';
import { t } from '../i18n';
import { cartQtyForItem, remainingHeadroom } from '../lib/cart-capacity';
import type { MenuAvailability } from '../lib/availability-api';
import {
  estimateServiceCharge,
  resolveActiveServiceChargeRule,
  roundCurrency,
} from '../lib/service-charge';

const KOT_BADGE: Record<KotItemState, { label: string; variant: 'cancelled' | 'warning' | 'info' | 'success' }> = {
  QUEUED: { label: 'order.kot_sent', variant: 'cancelled' },
  IN_PREPARATION: { label: 'order.kot_preparing', variant: 'warning' },
  READY: { label: 'order.kot_ready', variant: 'info' },
  SERVED: { label: 'order.kot_served', variant: 'success' },
};

const EMPTY_AVAILABILITY: MenuAvailability = {};

export type RegisterAction = 'print' | 'pay' | 'split' | 'transfer';

const OrderPanel = ({ onCheckAction, onCashierCheck, onRoundSent, availabilityMap: availabilityByItem = EMPTY_AVAILABILITY }: {
  onCheckAction?: (action: RegisterAction, invoice: string) => Promise<void>;
  onCashierCheck?: (invoice: SavedInvoice) => void;
  onRoundSent?: (invoice: string, round: OrderItem[]) => void;
  availabilityMap?: MenuAvailability;
}) => {
  const { 
    activeOrders, pendingErrorCorrects,
    activeSeat = 0,
    categories = [],
    categoriesDerived,
    setActiveSeat,
    setLinePlacement,
    removeFromOrder, 
    updateQuantity, 
    addConfiguredItems,
    setSelectedItem,
    orderLoading,
    isOrderInteractionDisabled,
    isUpdatingOrder,
    posProfile,
    latestShift,
    currency: storeCurrency,
    selectedOrderType,
    selectedTable,
    selectedRoom,
    tableOrder, editCustomer,
    selectedCustomer,
    selectedAggregator,
    resetOrderState,
    paymentModes,
    orderId,
    originalSentItems = [],
    orderComment,
    setOrderComment,
    guestLabel, seatNames = {}, dirtySeatNames = {}, setSeatName,
    setGuestLabel,
    noOfPax,
    setNoOfPax,
    lastModifiedTime
  } = usePOSStore();
  const [voidLine, setVoidLine] = useState<OrderItem | null>(null);
  const [reasonRequest, setReasonRequest] = useState<SyncOrderRequest | null>(null);
  const [reasonChoices, setReasonChoices] = useState<OverrideReason[]>([]);
  const [reason, setReason] = useState('');
  const [reasonNote, setReasonNote] = useState('');
  const sentQtyOf = (row: OrderItem) => sentQtyFor(row, originalSentItems);
  const unsent = activeOrders.filter(row => !row.invoiceItemName);
  // Sent lines that grew this round: only the units above the sent floor are unsent.
  const unsentDelta = activeOrders.filter(row => row.invoiceItemName && !row.isModifier && row.quantity > sentQtyOf(row));
  const [actionPending, setActionPending] = useState(false);
  const loaded = tableOrder?.message?.name === orderId ? tableOrder?.message : null;
  const dirty = unsent.length > 0 || unsentDelta.length > 0 || activeOrders.length !== originalSentItems.length ||
    originalSentItems.some(sent => {
      const row = activeOrders.find(item => item.invoiceItemName === sent.invoice_item_name);
      return !row || row.quantity !== sent.qty || row.price !== sent.rate || (row.comment || '') !== sent.comment;
    }) || !!Object.keys(dirtySeatNames).length || Boolean(loaded && (
      (guestLabel || '') !== (loaded.custom_guest_label || '') || (orderComment || '') !== (loaded.custom_comments || '') ||
      noOfPax !== checkCovers(loaded) || selectedOrderType !== loaded.order_type || selectedCustomer?.id !== loaded.customer));
  function repeatSent(item: OrderItem) {
    const fresh = (row: OrderItem, quantity: number) => ({
      ...row, quantity, invoiceItemName: undefined, reservationLineKey: undefined,
      uniqueId: undefined, parentLineKey: undefined, ury_held: 0, fireAt: undefined, fireConfirmationPending: false,
    });
    const key = item.reservationLineKey || item.uniqueId;
    const children = activeOrders.filter(row => key && row.parentLineKey === key);
    void addConfiguredItems(fresh(item, 1), children.map(row => fresh(row, row.quantity / item.quantity)));
  }
  // Round-aware consolidation: a clean sent line grows in place online; the KOT engine fires only the delta.
  function canGrowSent(item: OrderItem) {
    const key = item.reservationLineKey || item.uniqueId;
    return resolveItemConsolidationMode(posProfile?.item_consolidation_mode) === 'Consolidate Matching Lines'
      && !outbox.offline && navigator.onLine !== false && !item.ury_held && !item.fireAt && isMergeEligible(item)
      && activeOrders.every(row => !key || row.parentLineKey !== key || isMergeEligible({ ...row, isModifier: false }));
  }
  const shift = latestShift && latestShift.profile === posProfile ? latestShift.data : posProfile;
  const shiftState = useShiftState(shift);
  const shiftExpired = shiftState === 'expired' || shiftState === 'closed';
  const activeCurrency = posProfile?.currency || storeCurrency;
  const checkMoney = (amount: number) => formatCurrency(amount, activeCurrency, { fixedPrecision: true });
  const [extraSeatLimit, setExtraSeatLimit] = useState(0);
  const namedSeats = Object.entries(seatNames)
    .filter(([seat, name]) => /^[1-9][0-9]?$/.test(seat) && name.trim())
    .map(([seat]) => Number(seat));
  const seatLimit = Math.max(noOfPax || 1, activeSeat, extraSeatLimit, ...namedSeats,
    ...activeOrders.map((line) => line.seatNo || 0));
  const seats = Array.from({ length: Math.min(99, seatLimit) + 1 }, (_, index) => index);
  const user = useRootStore((state: RootState) => state.user);
  const outbox = useOutbox(posProfile, user);
  const [offlineTarget, setOfflineTarget] = useState('');
  const target = outbox.rows.find((row) => row.client_order_id === offlineTarget && row.state === 'pending');
  const [editingItem, setEditingItem] = useState<typeof activeOrders[0] | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const notice = useUnsentNotice();
  // Discarding forgets the order key, so entering a saved order again would make a second bill.
  const maybeSaved = !!notice && ['resend', 'change_saved', 'not_kept_offline'].includes(notice.state);
  const [confirmDiscard, setConfirmDiscard] = useState(false);
  const discardUnsent = () => {
    unsentDelta.forEach(row => updateQuantity(row.uniqueId!, sentQtyOf(row)));
    unsent.forEach(row => removeFromOrder(row.uniqueId!));
    setConfirmDiscard(false);
  };
  const removeLine = (line: typeof activeOrders[0]) => {
    const key = line.reservationLineKey || line.uniqueId;
    const emptiesCart = activeOrders.every(row => row === line || row.parentLineKey === key);
    if (maybeSaved && emptiesCart) setConfirmDiscard(true);
    else removeFromOrder(line.uniqueId!);
  };
  const [showCommentDialog, setShowCommentDialog] = useState(false);
  const [detailsOpen, setDetailsOpen] = useState(false);
  const [seatNameOpen, setSeatNameOpen] = useState(false);
  const [openPlacementId, setOpenPlacementId] = useState<string | null>(null);
  const [mobileSummaryOpen, setMobileSummaryOpen] = useState(false);
  const prevOrderCountRef = useRef(activeOrders.length);
  useEffect(() => {
    // Auto-collapse Order details as soon as items enter an empty cart so the live check tape stays front-and-center.
    if (prevOrderCountRef.current === 0 && activeOrders.length > 0) {
      setDetailsOpen(false);
    }
    prevOrderCountRef.current = activeOrders.length;
  }, [activeOrders.length]);
  const [showServiceChargeDialog, setShowServiceChargeDialog] = useState(false);
  const [pendingSyncVoidApproval, setPendingSyncVoidApproval] = useState<{
    privilege: 'void_sent_item' | 'reduce_sent_qty' | 'guest_count_change' | 'order_type_change' | 'pickup_other_check';
    orderData: SyncOrderRequest;
    amount?: number;
    claim: Record<string, unknown>;
    summaryLines: string[];
  } | null>(null);

  // Read-only kitchen state per item_code for a running (saved) order.
  const [kotState, setKotState] = useState<Record<string, KotItemState>>({});
  useEffect(() => {
    if (!orderId) {
      setKotState({});
      return;
    }
    let cancelled = false;
    const load = () =>
      getOrderKotStatus(orderId)
        .then((r) => !cancelled && setKotState(r.items))
        .catch(() => {});
    load();
    const timer = setInterval(load, 15000);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [orderId, lastModifiedTime]);

  const calculateItemTotal = (item: typeof activeOrders[0]) => {
    const basePrice = item.selectedVariant?.price ?? item.price;
    const addonsTotal = item.selectedAddons?.reduce((sum, addon) => sum + addon.price, 0) || 0;
    return (basePrice + addonsTotal) * item.quantity;
  };

  const total = activeOrders.reduce(
    (sum, item) => sum + calculateItemTotal(item),
    0
  );
  const activeServiceChargeRule = resolveActiveServiceChargeRule(posProfile, selectedOrderType, noOfPax);
  const estimatedServiceCharge = estimateServiceCharge(total, activeServiceChargeRule, activeCurrency);
  const estimatedTotal = roundCurrency(total + estimatedServiceCharge, activeCurrency);
  const serviceChargeMeta = activeServiceChargeRule
    ? [
        activeServiceChargeRule.charge_mode === 'Fixed Amount'
          ? t('privileged_actions.sc_fixed_label')
          : `${activeServiceChargeRule.rate || 0}%`,
        activeServiceChargeRule.order_type === '*' ? null : orderTypeLabel(activeServiceChargeRule.order_type),
        (activeServiceChargeRule.min_pax || 0) > 0
          ? t('privileged_actions.sc_pax_threshold', { count: activeServiceChargeRule.min_pax })
          : null,
      ]
        .filter(Boolean)
        .join(' · ')
    : '';

  const defaultPreviewCustomer =
    !selectedCustomer?.id && posProfile && (selectedOrderType === DINE_IN || selectedOrderType === 'Take Away')
      ? resolveDefaultCustomer(selectedOrderType, posProfile)?.id
      : undefined;
  const previewCustomer =
    selectedOrderType === 'Aggregators'
      ? selectedAggregator?.customer
      : selectedCustomer?.id || defaultPreviewCustomer || undefined;
  const previewItems = useMemo(
    () =>
      activeOrders.map((item) => ({
        ...(item.invoiceItemName ? { name: item.invoiceItemName } : {}),
        item: item.id,
        item_name: item.name,
        qty: item.quantity,
        rate: item.selectedVariant?.price ?? item.price,
        ...(item.reservationLineKey || item.uniqueId
          ? { reservation_line_key: item.reservationLineKey || item.uniqueId }
          : {}),
        ...(item.parentLineKey ? { custom_parent_line_key: item.parentLineKey } : {}),
        ...(item.lineRole ? { custom_line_role: item.lineRole } : {}),
        ...(item.isModifier ? { custom_is_modifier: 1 } : {}),
        ...(item.modifierPrefix ? { custom_modifier_prefix: item.modifierPrefix } : {}),
        ...(item.modifierGroup ? { custom_modifier_group: item.modifierGroup } : {}),
        ...(item.modifierOption ? { custom_modifier_option: item.modifierOption } : {}),
        ...(item.selectedModifiers && item.selectedModifiers.length > 0
          ? { custom_modifiers_json: JSON.stringify(item.selectedModifiers) }
          : {}),
        ...(item.bundleOverrides && item.bundleOverrides.length > 0
          ? { custom_bundle_overrides_json: JSON.stringify(item.bundleOverrides) }
          : {}),
        ...(item.inheritParentRouting !== undefined
          ? { custom_inherit_parent_routing: item.inheritParentRouting ? 1 : 0 }
          : {}),
        ...(item.hideUnpricedOnReceipt ? { custom_hide_unpriced_on_receipt: 1 } : {}),
      })),
    [activeOrders],
  );
  const { preview: orderPreview, loading: previewLoading } = useOrderPreview({
    enabled: activeOrders.length > 0 && Boolean(posProfile?.name),
    offline: Boolean(outbox.offline),
    debounceMs: 150,
    posProfile: posProfile?.name,
    orderType: selectedOrderType,
    customer: previewCustomer,
    items: previewItems,
    noOfPax,
    invoiceName: isUpdatingOrder ? orderId : undefined,
    room: selectedRoom,
    table: selectedTable,
  });
  const hasServerPreview = !outbox.offline && Boolean(orderPreview);
  const isServiceChargePreviewRow = (row: { description?: string; custom_pos_charge_kind?: string }) => {
    const kind = (row.custom_pos_charge_kind || '').trim();
    if (kind) return kind === 'Service Charge';
    const desc = (row.description || '').toLowerCase();
    return (
      desc.includes('service charge') &&
      !desc.includes('on service charge') &&
      !desc.includes('vat') &&
      !desc.includes('tax')
    );
  };
  const serverServiceChargeRows = useMemo(
    () => (hasServerPreview && orderPreview ? orderPreview.tax_rows.filter(isServiceChargePreviewRow) : []),
    [hasServerPreview, orderPreview],
  );
  const serverServiceChargeTotal = useMemo(
    () => serverServiceChargeRows.reduce((sum, row) => sum + Number(row.tax_amount || 0), 0),
    [serverServiceChargeRows],
  );
  const showClientServiceChargeEstimate =
    !hasServerPreview && Boolean(activeServiceChargeRule) && estimatedServiceCharge > 0;
  const displayTotal = hasServerPreview && orderPreview
    ? (orderPreview.rounded_total || orderPreview.grand_total)
    : estimatedTotal;
  const effectiveItemLineTotal = (item: typeof activeOrders[0], idx: number) => {
    const baseTotal = roundCurrency(calculateItemTotal(item), activeCurrency);
    const previewRow = !outbox.offline ? orderPreview?.item_taxes?.[idx] : undefined;
    if (previewRow && previewRow.item_code === item.id) {
      // Use authoritative server selling rate (`rate`) so VAT-inclusive items display their
      // menu selling total rather than stripping tax into a false discount strikethrough.
      if (previewRow.rate != null && Number.isFinite(previewRow.rate)) {
        const addonsTotal = item.selectedAddons?.reduce((sum, addon) => sum + addon.price, 0) || 0;
        return roundCurrency((previewRow.rate + addonsTotal) * item.quantity, activeCurrency);
      }
      if (previewRow.net_amount != null && Number.isFinite(previewRow.net_amount)) {
        return roundCurrency(previewRow.net_amount, activeCurrency);
      }
    }
    if (!item.selectedVariant && item.promo_rate != null && Number.isFinite(item.promo_rate) && item.promo_rate < item.price) {
      const addonsTotal = item.selectedAddons?.reduce((sum, addon) => sum + addon.price, 0) || 0;
      return roundCurrency((item.promo_rate + addonsTotal) * item.quantity, activeCurrency);
    }
    return baseTotal;
  };

  const handleEdit = (item: typeof activeOrders[0]) => {
    const menuItem = {
      ...item,
      variants: item.variants,
      addons: item.addons,
    };
    setSelectedItem(menuItem);
    setEditingItem(item);
  };

  const handleCommentSave = (comment: string) => {
    setOrderComment(comment);
  };

  const buildSyncVoidClaim = (orderData: SyncOrderRequest) => {
    const beforeMap = new Map<string, { item_code: string; line_key: string; qty: number; rate: number }>();
    const afterMap = new Map<string, number>();

    for (const row of originalSentItems) {
      if (Number(row.ury_held || 0) === 1) continue;
      const lineKey = row.reservation_line_key || '';
      const composite = JSON.stringify([row.item_code, row.comment || '', lineKey]);
      const prev = beforeMap.get(composite);
      if (prev) {
        prev.qty += Number(row.qty || 0);
      } else {
        beforeMap.set(composite, {
          item_code: row.item_code,
          line_key: lineKey,
          qty: Number(row.qty || 0),
          rate: Number(row.rate || 0),
        });
      }
    }

    for (const row of orderData.items) {
      if (Number(row.ury_held || 0) === 1) continue;
      const lineKey = row.reservation_line_key || '';
      const composite = JSON.stringify([row.item, row.comment || '', lineKey]);
      afterMap.set(composite, (afterMap.get(composite) || 0) + Number(row.qty || 0));
    }

    const sortedKeys = Array.from(beforeMap.keys()).sort();
    const lines: Array<{
      item_code: string;
      reservation_line_key: string;
      from_qty: number;
      to_qty: number;
      delta: number;
    }> = [];
    let amount = 0;

    for (const composite of sortedKeys) {
      const before = beforeMap.get(composite)!;
      const afterQty = afterMap.get(composite) || 0;
      if (afterQty < before.qty) {
        const delta = before.qty - afterQty;
        amount += before.rate * delta;
        lines.push({
          item_code: before.item_code,
          reservation_line_key: before.line_key,
          from_qty: before.qty,
          to_qty: afterQty,
          delta,
        });
      }
    }

    const roundedAmount = Math.round(amount * 10000) / 10000;
    return {
      amount: roundedAmount,
      linesCount: lines.length,
      claim: lines.length ? {
        action: 'sync_order_void_sent_item',
        lines,
        amount: roundedAmount,
        reason: orderData.void_reason || '',
      } : undefined,
    };
  };

  const submitSyncPayload = async (orderData: SyncOrderRequest, allowPromptOnAuthRequired: boolean) => {
    if (!posProfile || !user?.name || shiftExpired) return;
    setIsSubmitting(true);
    // Only a new order without a table keeps its key and line keys from one try to the next.
    const ownOrder = !target && isTablelessNewOrder({ ...orderData, invoice: orderData.invoice ?? null, last_invoice: orderData.last_invoice ?? null });
    try {
      const submission = await submitOrderOfflineAware({
        profile: posProfile,
        user,
        order: target ? { ...target.order, error_corrects:orderData.error_corrects, seat_names: orderData.seat_names, items: orderData.items } : orderData,
        total: total + (target ? target.rounds[target.rounds.length - 1].expected_total : 0),
        clientOrderId: target?.client_order_id,
        onlineSubmit: (ids) =>
          syncOrder({
            ...orderData,
            ...(ids && {
              client_order_id: ids.clientOrderId,
              round_id: ids.roundId,
              items: ownOrder ? orderData.items : roundItems(orderData.items, ids.roundId),
            }),
          }),
      });
      const result = submission.offline ? null : submission.response;

      // sync_order returns { status: 'Failure' } instead of throwing when the
      // write is rejected (stale last_modified_time, table already occupied,
      // or the invoice was already billed by another user).
      if (
        result?.message &&
        typeof result.message === 'object' &&
        'status' in result.message &&
        result.message.status === 'Failure'
      ) {
        throw new Error(parseFrappeError(result, t('errors.order_sync_failed')));
      }

      if (ownOrder && closedOrder(result)) return; // the notice above Send says so

      // Reset all states after successful order submission
      resetOrderState();
      setOfflineTarget('');
      showToast.success(
        submission.offline
          ? t('offline.saved')
          : isUpdatingOrder
            ? t('success.order_updated')
            : t('success.order_created'),
      );
      if (result?.message && 'name' in result.message && hasTillRole(user, posProfile)) {
        const previous = new Map(originalSentItems.map(row => [row.reservation_line_key, row.qty]));
        const round = activeOrders.map(line => ({
          ...line, quantity: line.quantity - (previous.get(line.reservationLineKey || '') || 0),
        })).filter(line => line.quantity > 0 && !line.ury_held);
        if (round.length) onRoundSent?.(result.message.name, round);
        onCashierCheck?.(result.message);
      }
    } catch (error) {
      if (ownOrder && (closedOrder(null, error) || unsentNotice()?.state === 'not_kept_offline')) return;
      if (isUpdatingOrder && orderId && !orderData.void_reason && isReasonRequiredError(error)) {
        const choices = await listReasons('void_sent_item').catch(() => []);
        setReasonChoices(choices);
        setReason('');
        setReasonNote('');
        setReasonRequest(orderData);
        return;
      }
      if (allowPromptOnAuthRequired && isUpdatingOrder && orderId && isAuthRequiredError(error)) {
        const challenge = extractAuthChallenge(error);
        const voidInfo = buildSyncVoidClaim(orderData);
        const existing = tableOrder?.message?.name === orderId ? tableOrder.message : null;
        let privilege = challenge?.privilege;
        if (!privilege) {
          if (voidInfo.linesCount) privilege = 'void_sent_item';
          else if (existing?.order_type && existing.order_type !== orderData.order_type) privilege = 'order_type_change';
          else if (existing?.no_of_pax && Number(existing.no_of_pax) !== Number(orderData.no_of_pax)) privilege = 'guest_count_change';
          else if (existing?.waiter && existing.waiter !== user.name) privilege = 'pickup_other_check';
          else privilege = 'void_sent_item';
        }

        const serverClaim = challenge?.claim && Object.keys(challenge.claim).length ? challenge.claim : undefined;
        let claim: Record<string, unknown> | undefined;
        const summaryLines: string[] = [];
        const amount = challenge?.amount ?? undefined;
        switch (privilege) {
          case 'pickup_other_check':
            claim = serverClaim ?? (existing?.waiter ? {action: privilege, invoice: orderId, owner_waiter: existing.waiter} : undefined);
            if (claim?.owner_waiter) summaryLines.push(String(claim.owner_waiter));
            break;
          case 'order_type_change':
            claim = serverClaim ?? (existing?.order_type ? {action: privilege, invoice: orderId, from_order_type: existing.order_type, to_order_type: orderData.order_type} : undefined);
            if (claim) summaryLines.push(`${claim.from_order_type} → ${claim.to_order_type}`);
            break;
          case 'guest_count_change':
            claim = serverClaim ?? (existing?.no_of_pax ? {action: privilege, invoice: orderId, from_pax: Number(existing.no_of_pax), to_pax: Number(orderData.no_of_pax)} : undefined);
            if (claim) summaryLines.push(`${claim.from_pax} → ${claim.to_pax}`);
            break;
          case 'void_sent_item':
          case 'reduce_sent_qty': {
            const rows = [serverClaim?.reductions, serverClaim?.lines].find(rows => Array.isArray(rows) && rows.length);
            const count = Array.isArray(rows) ? rows.length : voidInfo.linesCount;
            if (count) {
              claim = serverClaim ?? voidInfo.claim;
              summaryLines.push(t(privilege === 'reduce_sent_qty' ? 'manager_approval.reduce_sent_summary' : 'manager_approval.void_sent_order_summary', {count}));
              const displayAmount = amount ?? (voidInfo.linesCount ? voidInfo.amount : undefined);
              if (displayAmount !== undefined) {
                const currency = amount === undefined ? activeCurrency : posProfile.approval_currency || activeCurrency;
                summaryLines.push(t('manager_approval.amount_line', {amount: formatCurrency(displayAmount, currency)}));
              }
            }
            break;
          }
          default:
            showToast.error(overrideActionErrorMessage(error, 'errors.failed_process_order'));
            return;
        }
        if (!claim) {
          showToast.error(t('errors.reload_stale_order'));
          return;
        }
        summaryLines.push(t('manager_approval.check_line', {check: orderId}));
        setPendingSyncVoidApproval({privilege, orderData, amount, claim, summaryLines});
        return;
      }
      console.error('Failed to sync order:', error);
      showToast.error(overrideActionErrorMessage(error, 'errors.failed_process_order'));
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleSyncVoidApproved = async (res: ManagerApprovalResult) => {
    const pending = pendingSyncVoidApproval;
    setPendingSyncVoidApproval(null);
    if (!pending) return;
    const tokenPatch: Partial<SyncOrderRequest> =
      pending.privilege === 'guest_count_change'
        ? { guest_count_approval_token: res.token, privilege_reason: res.reason, privilege_reason_note: res.note }
        : pending.privilege === 'order_type_change'
          ? { order_type_approval_token: res.token, privilege_reason: res.reason, privilege_reason_note: res.note }
          : pending.privilege === 'pickup_other_check'
            ? { pickup_approval_token: res.token, privilege_reason: res.reason, privilege_reason_note: res.note }
            : { approval_token: res.token, void_reason: pending.orderData.void_reason || res.reason, void_note: pending.orderData.void_note || res.note };
    await submitSyncPayload(
      {
        ...pending.orderData,
        ...tokenPatch,
      },
      false,
    );
  };

  const handleSubmit = async () => {
    try {
      if (!posProfile) {
        throw new Error(t('errors.pos_profile_not_found'));
      }

      if (!user?.name) {
        throw new Error(t('errors.user_not_logged_in'));
      }

      const routine = selectedOrderType === DINE_IN || selectedOrderType === 'Take Away';
      const invoiceCustomer = isUpdatingOrder && orderId ? (
        editCustomer?.invoice === orderId ? editCustomer.customer :
          tableOrder?.message?.name === orderId ? tableOrder.message.customer : null
      ) : null;
      const customer = selectedCustomer?.id || invoiceCustomer || (!isUpdatingOrder && outbox.offline && routine
        ? resolveDefaultCustomer(selectedOrderType, posProfile)?.id : '');
      // Validate customer/aggregator details
      if (!target && selectedOrderType === 'Aggregators') {
        if (!selectedAggregator?.customer) {
          showToast.error(t('errors.select_aggregator'));
          return;
        }
      } else if (!target && !customer && (!routine || outbox.offline)) {
        showToast.error(t('errors.select_customer'));
        return;
      }

      // Validate table selection for dine-in orders
      if (!target && selectedOrderType === DINE_IN && !selectedTable) {
        showToast.error(t('errors.select_table', { order_type: orderTypeLabel(DINE_IN) }));
        return;
      }

      const orderData: SyncOrderRequest = {
        ...(pendingErrorCorrects?.length && {error_corrects:pendingErrorCorrects}),
        items: activeOrders.map(item => ({
          ...(item.invoiceItemName ? { name: item.invoiceItemName } : {}),
          ...(posProfile.ury_enable_hold_fire || item.ury_held ? { ury_held: item.ury_held || 0 } : {}),
          item: item.id,
          item_name: item.name,
          rate: item.selectedVariant?.price || item.price,
          qty: item.quantity,
          comment: item.comment || undefined,
          // Stable line identity — without it the server cannot tell a
          // quantity change on an existing line from a remove + re-add, and
          // a 1 -> 2 bump cancels the original KOT and re-fires a full one
          // instead of raising a +1 delta (B02b).
          reservation_line_key: item.reservationLineKey || item.uniqueId,
          ...(item.seatNo ? { custom_seat_no: item.seatNo } : {}),
          ...(item.courseOverride ? { custom_course: item.courseOverride } : {}),
          ...(item.parentLineKey ? { custom_parent_line_key: item.parentLineKey } : {}),
          ...(item.lineRole ? { custom_line_role: item.lineRole } : {}),
          ...(item.isModifier ? { custom_is_modifier: 1 } : {}),
          ...(item.modifierPrefix ? { custom_modifier_prefix: item.modifierPrefix } : {}),
          ...(item.modifierGroup ? { custom_modifier_group: item.modifierGroup } : {}),
          ...(item.modifierOption ? { custom_modifier_option: item.modifierOption } : {}),
          ...(item.selectedModifiers && item.selectedModifiers.length > 0
            ? { custom_modifiers_json: JSON.stringify(item.selectedModifiers) }
            : {}),
          ...(item.bundleOverrides && item.bundleOverrides.length > 0
            ? { custom_bundle_overrides_json: JSON.stringify(item.bundleOverrides) }
            : {}),
          ...(item.inheritParentRouting !== undefined
            ? { custom_inherit_parent_routing: item.inheritParentRouting ? 1 : 0 }
            : {}),
          ...(item.hideUnpricedOnReceipt ? { custom_hide_unpriced_on_receipt: 1 } : {}),
        })),
        no_of_pax: noOfPax,
        pos_profile: posProfile.name,
        order_type: selectedOrderType,
        table: selectedTable || undefined,
        room: selectedRoom || undefined,
        customer: selectedOrderType === 'Aggregators' ? selectedAggregator?.customer : customer,
        aggregator_id: selectedOrderType === 'Aggregators' ? selectedAggregator?.customer : undefined,
        cashier: posProfile.cashier,
        owner: posProfile.owner,
        mode_of_payment: paymentModes[0],
        last_invoice: isUpdatingOrder ? orderId : null,
        last_modified_time: isUpdatingOrder ? (lastModifiedTime || undefined) : undefined,
        invoice: isUpdatingOrder ? orderId : null,
        waiter: user.name,
        comments: orderComment || undefined,
        // an existing order always sends its label, so clearing the box clears it
        ...(selectedOrderType === DINE_IN && Object.keys(dirtySeatNames).length ? { seat_names: dirtySeatNames } : {}),
        ...(guestLabel?.trim() || isUpdatingOrder ? { guest_label: guestLabel?.trim() ?? '' } : {}),
      };

      await submitSyncPayload(orderData, true);
    } catch (error) {
      console.error('Failed to sync order:', error);
      showToast.error(parseFrappeError(error, t('errors.failed_process_order')));
    }
  };

  const MIN_PAX = 1;
  const maxCovers = coversLimit(posProfile, selectedOrderType);

  const handlePaxDecrement = () => {
    setNoOfPax(Math.max(MIN_PAX, noOfPax - 1));
  };

  const handlePaxIncrement = () => {
    setNoOfPax(noOfPax + 1);
  };

  const EmptyCartUI = () => (
    <div className="flex-1 flex flex-col items-center justify-center p-8 text-center">
      <div className="w-24 h-24 bg-gray-100 rounded-full flex items-center justify-center mb-6">
        <FrownIcon className="w-12 h-12 text-gray-400" />
      </div>
      
      <h3 className="text-lg font-semibold text-gray-900 mb-2">
        {t('cart.empty_title')}
      </h3>

      <p className="text-gray-500 text-sm mb-6 max-w-xs leading-relaxed">
        {t('cart.empty_subtitle')}
      </p>

      <div className="flex items-center gap-2 text-blue-600 bg-blue-50 px-4 py-2 rounded-lg">
        <Plus className="w-4 h-4" />
        <span className="text-sm font-medium">{t('cart.click_to_add')}</span>
      </div>

      <div className="mt-4 text-xs text-gray-400">
        {t('cart.double_click_hint')}
      </div>
    </div>
  );

  const LoadingOrderUI = () => (
    <div className="h-96">
      <Spinner message={t('cart.loading_order')} />
    </div>
  );

  const isInteractionDisabled = isOrderInteractionDisabled() || isSubmitting;

  const nonZeroServerServiceChargeRows = useMemo(
    () => serverServiceChargeRows.filter((row) => Math.abs(Number(row.tax_amount || 0)) > 0),
    [serverServiceChargeRows],
  );
  const nonServiceChargeTaxRows = useMemo(
    () => (hasServerPreview && orderPreview ? orderPreview.tax_rows.filter((row) => !isServiceChargePreviewRow(row)) : []),
    [hasServerPreview, orderPreview],
  );
  const summarySubtotal = hasServerPreview && orderPreview
    ? (orderPreview.subtotal ?? orderPreview.net_total)
    : total;
  const activeCustomerDisplay = selectedOrderType === 'Aggregators'
    ? (selectedAggregator?.name || selectedCustomer?.name || '')
    : (selectedCustomer?.name || '');

  return (
    <div data-testid="order-panel" className="min-h-0 w-full flex-1 overflow-y-auto border-t border-border bg-background text-foreground lg:flex lg:h-full lg:w-96 lg:flex-none lg:flex-col lg:overflow-y-auto lg:border-s lg:border-t-0">
      <div className="shrink-0 border-b border-border px-3 py-2.5">
        {outbox.queue && outbox.offline && <label className="block text-xs mb-2">{t('offline.round_target')}
          <select data-testid="offline-round-target" className="block w-full rounded border p-1 text-xs" value={offlineTarget} disabled={isInteractionDisabled || outbox.replaying} onChange={(event) => {
            const id = event.target.value;
            const entry = outbox.rows.find((row) => row.client_order_id === id);
            const names = Object.assign({}, entry?.order.seat_names, ...(entry?.rounds.map((r) => r.seat_names) ?? []));
            usePOSStore.getState().loadOfflineSeatNames(names);
            setOfflineTarget(id);
          }}>
            <option value="">{t('offline.new_order')}</option>
            {outbox.rows.filter((row) => row.state === 'pending' && !row.settlement && row.next_round === 0).map((row) => <option key={row.client_order_id} value={row.client_order_id}>{row.order.customer} · {row.client_order_id.slice(0, 8)}</option>)}
          </select>
        </label>}

        {/* Compact check context strip (Oracle Simphony / SAP CCO check header) */}
        <button
          type="button"
          data-testid="order-details-toggle"
          aria-expanded={detailsOpen}
          onClick={() => {
            setDetailsOpen((prev) => {
              const next = !prev;
              if (next) setMobileSummaryOpen(false);
              return next;
            });
          }}
          className="w-full rounded-md border border-border/80 bg-gray-50/70 px-2.5 py-2 text-start transition-colors hover:bg-gray-100/80"
        >
          <div className="flex items-center justify-between gap-2">
            <div className="flex min-w-0 flex-wrap items-center gap-1.5 text-xs font-semibold text-foreground">
              <span className="inline-flex items-center rounded bg-blue-50 px-1.5 py-0.5 text-blue-800">
                {orderTypeLabel(selectedOrderType)}
              </span>
              {selectedOrderType === DINE_IN && (
                selectedTable ? (
                  <span className="inline-flex items-center rounded bg-gray-200/80 px-1.5 py-0.5 text-gray-900">
                    {selectedTable}
                  </span>
                ) : (
                  <span className="inline-flex items-center rounded bg-amber-100 px-1.5 py-0.5 text-amber-900">
                    {t('cart.select_table')}
                  </span>
                )
              )}
              <span className="text-gray-600 font-medium">
                {noOfPax} {t('cart.pax')}
              </span>
              {orderId && (
                <span className="truncate text-gray-500 font-normal">
                  {t('workstation.check')} {orderId}
                </span>
              )}
            </div>
            <span className="inline-flex shrink-0 items-center gap-1 text-xs font-medium text-blue-700">
              <span>{t('cart.order_details')}</span>
              {detailsOpen ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
            </span>
          </div>
          {(activeCustomerDisplay || guestLabel?.trim() || posProfile?.active_business_date) && (
            <div className="mt-1 flex items-center gap-1.5 truncate text-xs text-muted-foreground">
              {activeCustomerDisplay && <span className="truncate">{activeCustomerDisplay}</span>}
              {guestLabel?.trim() && <span className="shrink-0 font-medium text-foreground">· {guestLabel.trim()}</span>}
              {posProfile?.active_business_date && (
                <time className="ms-auto shrink-0 text-[11px] text-gray-400">{posProfile.active_business_date}</time>
              )}
            </div>
          )}
        </button>

        {detailsOpen && (
          <div
            data-testid="order-details-drawer"
            className="mt-2 max-h-[38vh] overflow-y-auto rounded-md border border-border bg-white p-3 space-y-2.5"
          >
            <OrderTypeSelect disabled={isInteractionDisabled} />
            <div><CustomerSelect disabled={isInteractionDisabled} /></div>
            <input
              type="text"
              name="guest_label"
              maxLength={40}
              value={guestLabel ?? ''}
              onChange={(e) => setGuestLabel(e.target.value)}
              placeholder={t('cart.guest_label')}
              aria-label={t('cart.guest_label')}
              className="w-full rounded-md border border-border px-3 py-1.5 text-sm"
              disabled={isInteractionDisabled}
            />
            <div className="flex items-center justify-between">
              <span className="text-sm font-medium text-gray-700">{t('cart.pax')}</span>
              <div className="flex items-center gap-2">
                <Button
                  onClick={handlePaxDecrement}
                  variant="outline"
                  size="icon"
                  className="w-8 h-8 rounded-full"
                  disabled={isInteractionDisabled || noOfPax <= MIN_PAX}
                >
                  -
                </Button>
                <span className="w-6 text-center">{noOfPax}</span>
                <Button
                  onClick={handlePaxIncrement}
                  variant="outline"
                  size="icon"
                  className="w-8 h-8 rounded-full"
                  disabled={isInteractionDisabled || noOfPax >= maxCovers}
                >
                  +
                </Button>
              </div>
            </div>
          </div>
        )}

        {selectedOrderType === DINE_IN && setActiveSeat && (
          <div className="mt-2 space-y-1.5">
            <div className="flex items-center gap-1 overflow-x-auto pb-0.5" role="group" aria-label={t('floor.seat')}>
              {seats.map((seat) => (
                <Button key={seat} type="button" variant={activeSeat === seat ? 'default' : 'outline'}
                  aria-pressed={activeSeat === seat} disabled={isInteractionDisabled}
                  className="h-8 min-w-8 shrink-0 px-2.5 text-xs"
                  onClick={() => { setActiveSeat(seat); if (seat === 0) setSeatNameOpen(false); }}>
                  {seat ? t('floor.seat_short', { seat }) : t('floor.table_shared')}
                  {seatNames[seat]?.trim() && ` · ${seatNames[seat].trim()}`}
                </Button>
              ))}
              <Button type="button" variant="outline" className="h-8 min-w-8 shrink-0 px-2 text-xs" aria-label={t('floor.add_seat')}
                disabled={isInteractionDisabled || seatLimit >= 99}
                onClick={() => { setExtraSeatLimit(seatLimit + 1); setActiveSeat(seatLimit + 1); }}>+</Button>
              {activeSeat > 0 && setSeatName && (
                <Button
                  type="button"
                  variant="ghost"
                  data-testid="seat-name-toggle"
                  aria-expanded={seatNameOpen}
                  className="h-8 shrink-0 px-2 text-xs text-blue-700"
                  disabled={isInteractionDisabled}
                  onClick={() => setSeatNameOpen((prev) => !prev)}
                >
                  {t('cart.name_seat', { seat: activeSeat })}
                </Button>
              )}
            </div>
            {activeSeat > 0 && seatNameOpen && setSeatName && (
              <input
                className="w-full rounded-md border border-border px-2.5 py-1 text-xs"
                aria-label={t('floor.seat_guest_name', { seat: activeSeat })}
                placeholder={t('floor.seat_guest_name', { seat: activeSeat })}
                maxLength={40} disabled={isInteractionDisabled} value={seatNames[activeSeat] || ''}
                onChange={(event) => setSeatName(activeSeat, event.target.value)}
              />
            )}
          </div>
        )}
      </div>
      
      {orderLoading ? (
        <LoadingOrderUI />
      ) : activeOrders.length === 0 ? (
        <><EmptyCartUI /><Button disabled>{t('checks.send')}</Button></>
      ) : (
        <>
          <div data-testid="order-items-list" className="min-h-[220px] flex-1 overflow-y-auto px-4">
            <HoldFireControls disabled={isInteractionDisabled || isSubmitting} />
            {activeOrders.map((item, idx) => {
              const baseLineTotal = roundCurrency(calculateItemTotal(item), activeCurrency);
              const lineTotal = roundCurrency(effectiveItemLineTotal(item, idx), activeCurrency);
              const canEditPlacement = Boolean(
                !item.invoiceItemName &&
                setLinePlacement &&
                (selectedOrderType === DINE_IN || (!categoriesDerived && categories.length > 0))
              );
              const isPlacementOpen = openPlacementId === item.uniqueId;
              if (item.isModifier) {
                return (
                  <div
                    key={item.uniqueId}
                    data-testid={`modifier-child-${item.uniqueId}`}
                    className={cn(
                      'ms-4 flex items-center justify-between border-b border-s-2 border-gray-100 border-s-blue-200 bg-gray-50/70 py-1.5 ps-3 pe-1 text-xs',
                      isInteractionDisabled && 'opacity-50'
                    )}
                  >
                    <div className="min-w-0 flex-1">
                      <p className="font-medium text-gray-700 truncate">
                        + {item.modifierPrefix ? `${item.modifierPrefix} ` : ''}
                        {item.name}
                      </p>
                      <p className="text-gray-500">
                        {item.quantity} × {checkMoney(item.price)}
                      </p>
                    </div>
                    <span className="ms-2 shrink-0 flex items-center gap-1 font-medium text-gray-700 tabular-nums">
                      <span>{checkMoney(lineTotal)}</span>
                      {lineTotal < baseLineTotal && (
                        <span className="text-[11px] text-gray-400 line-through">
                          {checkMoney(baseLineTotal)}
                        </span>
                      )}
                    </span>
                  </div>
                );
              }

              return (
                <div
                  key={item.uniqueId}
                  className={cn(
                    "flex flex-col py-2.5 border-b border-gray-100",
                    isInteractionDisabled && "opacity-50"
                  )}
                >
                  {(item.courseOverride || item.course) && (idx === 0 || (activeOrders[idx-1].courseOverride || activeOrders[idx-1].course) !== (item.courseOverride || item.course)) &&
                    <h4 className="mb-1 text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">{item.courseOverride || item.course}</h4>}
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <h3 className="font-medium text-foreground text-sm leading-snug">{item.name}</h3>
                        {item.seatNo ? <Badge size="sm">{t('floor.seat_short', { seat: item.seatNo })}{seatNames[item.seatNo]?.trim() && ` · ${seatNames[item.seatNo].trim()}`}</Badge> : null}
                        {item.invoiceItemName && item.quantity > sentQtyOf(item) && (
                          <Badge size="sm" variant="outline" data-testid="sent-split-badge">
                            {t('cart.sent_split', { sent: sentQtyOf(item), added: Math.round((item.quantity - sentQtyOf(item)) * 1000) / 1000 })}
                          </Badge>
                        )}
                        {item.invoiceItemName && !item.ury_held && orderId && kotState[item.item] && (
                          <Badge
                            size="sm"
                            variant={KOT_BADGE[kotState[item.item]].variant}
                            data-testid="kot-status-badge"
                          >
                            {t(KOT_BADGE[kotState[item.item]].label)}
                          </Badge>
                        )}
                      </div>
                      {item.selectedVariant && (
                        <p className="text-xs text-gray-600">{item.selectedVariant.name}</p>
                      )}
                      {item.selectedAddons && item.selectedAddons.length > 0 && (
                        <p className="text-xs text-gray-500">
                          {item.selectedAddons.map(addon => addon.name).join(', ')}
                        </p>
                      )}
                      {item.selectedModifiers && item.selectedModifiers.length > 0 && (
                        <div className="mt-1 flex flex-wrap gap-1">
                          {item.selectedModifiers.map((mod) => (
                            <span
                              key={`${mod.group}-${mod.option_code}-${mod.prefix || ''}`}
                              className="inline-flex items-center rounded bg-blue-50 px-1.5 py-0.5 text-xs text-blue-800"
                            >
                              {mod.prefix ? `${mod.prefix} ` : ''}
                              {mod.label}
                            </span>
                          ))}
                        </div>
                      )}
                      {item.bundleOverrides && item.bundleOverrides.length > 0 && (
                        <div className="mt-1 flex flex-wrap gap-1">
                          {item.bundleOverrides.map((ov) => (
                            <span
                              key={`${ov.group}-${ov.chosen_item}`}
                              className="inline-flex items-center rounded bg-emerald-50 px-1.5 py-0.5 text-xs text-emerald-800"
                            >
                              {ov.label}
                            </span>
                          ))}
                        </div>
                      )}
                    </div>

                    <div className="shrink-0 text-end tabular-nums">
                      <p className="text-sm font-semibold text-foreground">{checkMoney(lineTotal)}</p>
                      {lineTotal < baseLineTotal && (
                        <p className="text-xs text-gray-400 line-through">
                          {checkMoney(baseLineTotal)}
                        </p>
                      )}
                    </div>
                  </div>

                  <div className="mt-1.5 flex items-center justify-between gap-2">
                    <div className="flex items-center gap-1.5">
                      {item.quantity > sentQtyOf(item) && <Button
                        onClick={() => {
                          // Unsent units come off freely; the sent floor needs Void + Manager PIN.
                          const newQuantity = Math.max(sentQtyOf(item), Math.round((item.quantity - 1) * 1000) / 1000);
                          if (newQuantity <= 0) {
                            removeLine(item);
                          } else {
                            updateQuantity(item.uniqueId!, newQuantity);
                          }
                        }}
                        variant="outline"
                        size="icon"
                        className="w-7 h-7 rounded-full"
                        disabled={isInteractionDisabled}
                      >
                        -
                      </Button>}
                      <span className="w-6 text-center text-sm font-medium tabular-nums">{item.quantity}</span>
                      {(() => {
                        const headroom = remainingHeadroom(
                          availabilityByItem[item.item],
                          cartQtyForItem(activeOrders, item.item),
                        );
                        const atCapacity = headroom !== undefined && headroom <= 0;
                        return (
                          <Button
                            onClick={() => item.invoiceItemName && !canGrowSent(item) ? repeatSent(item) : updateQuantity(item.uniqueId!, Math.round((item.quantity + 1) * 1000) / 1000)}
                            variant="outline"
                            size="icon"
                            className="w-7 h-7 rounded-full"
                            disabled={isInteractionDisabled || atCapacity}
                            title={atCapacity ? t('cart.insufficient_capacity') : undefined}
                          >
                            +
                          </Button>
                        );
                      })()}
                      {canEditPlacement && (
                        <button
                          type="button"
                          data-testid={`line-placement-toggle-${item.uniqueId}`}
                          aria-expanded={isPlacementOpen}
                          disabled={isInteractionDisabled}
                          onClick={() => setOpenPlacementId(isPlacementOpen ? null : item.uniqueId!)}
                          className="ms-1 inline-flex h-7 items-center gap-1 rounded border border-border bg-gray-50 px-2 text-xs text-gray-700 hover:bg-gray-100 disabled:opacity-50"
                        >
                          <span className="max-w-[7rem] truncate">
                            {item.courseOverride || item.course || t('floor.course')}
                          </span>
                          {isPlacementOpen ? <ChevronUp className="h-3 w-3 shrink-0" /> : <ChevronDown className="h-3 w-3 shrink-0" />}
                        </button>
                      )}
                    </div>

                    <div className="flex items-center gap-0.5">
                      {item.invoiceItemName ? item.quantity <= sentQtyOf(item) && <Button disabled={isInteractionDisabled} onClick={() => setVoidLine(item)}>{t('floor.void_item')}</Button> : <>
                      <Button
                        onClick={() => handleEdit(item)}
                        variant="ghost"
                        size="icon"
                        className="h-7 w-7 text-blue-600 hover:text-blue-700"
                        title={item.has_modifiers || item.is_combo_meal ? t('cart.modify') : t('cart.edit_item')}
                        disabled={isInteractionDisabled}
                      >
                        <Edit className="w-3.5 h-3.5" />
                      </Button>
                      <Button
                        onClick={() => removeLine(item)}
                        variant="ghost"
                        size="icon"
                        className="h-7 w-7 text-red-500 hover:text-red-600"
                        disabled={isInteractionDisabled}
                      >
                        <Trash2 className="w-4 h-4" />
                      </Button></>}
                    </div>
                  </div>

                  {canEditPlacement && isPlacementOpen && setLinePlacement && (
                    <div className="mt-2 flex flex-wrap gap-1.5 rounded-md bg-gray-50 p-2">
                      {selectedOrderType === DINE_IN && (
                        <select
                          aria-label={t('floor.seat')}
                          className="min-h-9 flex-1 rounded-md border bg-background px-2 text-xs text-foreground"
                          value={item.seatNo || 0}
                          disabled={isInteractionDisabled}
                          onChange={(event) => setLinePlacement(item.uniqueId!, { seatNo: Number(event.target.value) })}
                        >
                          {seats.map((seat) => (
                            <option key={seat} value={seat}>
                              {seat ? t('floor.seat_short', { seat }) : t('floor.table_shared')}
                            </option>
                          ))}
                        </select>
                      )}
                      {!categoriesDerived && categories.length > 0 && (
                        <select
                          aria-label={t('floor.course')}
                          className="min-h-9 flex-1 rounded-md border bg-background px-2 text-xs text-foreground"
                          value={item.courseOverride || ''}
                          disabled={isInteractionDisabled}
                          onChange={(event) => setLinePlacement(item.uniqueId!, { courseOverride: event.target.value || undefined })}
                        >
                          <option value="">{t('floor.course')}{item.course ? ` · ${item.course}` : ''}</option>
                          {categories.map((course) => <option key={course.name} value={course.name}>{course.label}</option>)}
                        </select>
                      )}
                    </div>
                  )}
                  <HoldFireControls lineId={item.uniqueId} disabled={isInteractionDisabled || isSubmitting} />
                </div>
              );
            })}
            {!!activeOrders.length && orderId && <OpenVoidLines invoice={orderId} revision={lastModifiedTime} currency={posProfile?.currency} />}
            {(unsent.length > 0 || unsentDelta.length > 0) && (
              <Button
                onClick={() => maybeSaved ? setConfirmDiscard(true) : discardUnsent()}
                variant="ghost"
                size="sm"
                className="w-full text-gray-600 hover:text-gray-800 my-2"
                disabled={isInteractionDisabled}
              >
                {t('floor.discard_unsent')}
              </Button>
            )}
          </div>
          
          <div
            data-testid="order-tax-preview-footer"
            className="sticky bottom-0 px-4 py-3 border-t border-border flex-shrink-0 bg-white lg:static"
          >
            {outbox.offline && (
              <div
                data-testid="offline-estimate-badge"
                className="mb-2 rounded-md border border-amber-200 bg-amber-50 px-2.5 py-1.5 text-xs font-medium text-amber-800"
              >
                {t('cart.offline_estimate')}
              </div>
            )}

            {/* Non-zero Service Charge row stays immediately visible & clickable for manager override */}
            {showClientServiceChargeEstimate && activeServiceChargeRule && (
              <div
                data-testid="order-panel-sc-row"
                className="mb-1.5 flex items-center justify-between gap-2 text-xs text-gray-700"
              >
                {orderId ? (
                  <button
                    type="button"
                    onClick={() => setShowServiceChargeDialog(true)}
                    className="min-w-0 break-words text-start text-blue-700 hover:underline"
                  >
                    {activeServiceChargeRule.description || t('privileged_actions.service_charge')}
                    {serviceChargeMeta ? ` (${serviceChargeMeta})` : ''}
                  </button>
                ) : (
                  <span className="min-w-0 break-words">
                    {activeServiceChargeRule.description || t('privileged_actions.service_charge')}
                    {serviceChargeMeta ? ` (${serviceChargeMeta})` : ''}
                  </span>
                )}
                <span className="shrink-0 tabular-nums font-medium">
                  {checkMoney(estimatedServiceCharge)}
                </span>
              </div>
            )}
            {hasServerPreview && orderPreview && nonZeroServerServiceChargeRows.map((scRow, idx) => {
              const rowLabel = formatPreviewTaxLabel(scRow, orderPreview.net_total, t('privileged_actions.service_charge'));
              return (
                <div
                  key={`${scRow.description}-${idx}`}
                  data-testid="order-panel-sc-row"
                  className="mb-1.5 flex items-center justify-between gap-2 text-xs text-gray-700 tabular-nums"
                >
                  {orderId ? (
                    <button
                      type="button"
                      onClick={() => setShowServiceChargeDialog(true)}
                      className="min-w-0 break-words pe-2 text-start text-blue-700 hover:underline"
                    >
                      {rowLabel}
                    </button>
                  ) : (
                    <span className="break-words pe-2">{rowLabel}</span>
                  )}
                  <span className="shrink-0 font-medium">{checkMoney(scRow.tax_amount)}</span>
                </div>
              );
            })}

            {/* Unified compact tax & breakdown toggle (desktop + mobile) */}
            {(hasServerPreview || showClientServiceChargeEstimate) ? (
              <div className="mb-2">
                <button
                  type="button"
                  data-testid="mobile-summary-toggle"
                  aria-expanded={mobileSummaryOpen}
                  onClick={() => {
                    setMobileSummaryOpen((prev) => {
                      const next = !prev;
                      if (next) setDetailsOpen(false);
                      return next;
                    });
                  }}
                  className="min-h-11 w-full flex items-center justify-between gap-2 rounded-md border border-gray-200 bg-gray-50/80 px-2.5 py-1.5 text-start text-xs hover:bg-gray-100/80"
                >
                  <div className="flex min-w-0 flex-1 flex-col items-start gap-1 break-words text-gray-600 tabular-nums">
                    <span>
                      {t(hasServerPreview ? 'payment.subtotal' : 'privileged_actions.sc_summary_net')}: {checkMoney(summarySubtotal)}
                    </span>
                    {hasServerPreview && orderPreview && Number(orderPreview.discount_amount || 0) > 0 && (
                      <span className="text-emerald-700">
                        {t('cart.discount')}: -{checkMoney(orderPreview.discount_amount)}
                      </span>
                    )}
                    {hasServerPreview && orderPreview && nonServiceChargeTaxRows.map((taxRow, idx) => (
                      <span key={`${taxRow.description}-${idx}`}>
                        {formatPreviewTaxLabel(taxRow, orderPreview.net_total, t('cart.tax'))}: {checkMoney(taxRow.tax_amount)}
                      </span>
                    ))}
                  </div>
                  <span className="flex shrink-0 items-center gap-1 font-medium text-blue-700">
                    <span>{t('cart.toggle_breakdown')}</span>
                    {mobileSummaryOpen ? <ChevronUp className="w-3.5 h-3.5" /> : <ChevronDown className="w-3.5 h-3.5" />}
                  </span>
                </button>
                {mobileSummaryOpen && (
                  <div className="mt-1.5 max-h-[24vh] overflow-y-auto rounded-md border border-gray-200 bg-white p-2.5 space-y-1 text-xs">
                    <div className="flex items-center justify-between text-gray-600">
                      <span>{t(hasServerPreview ? 'payment.subtotal' : 'privileged_actions.sc_summary_net')}</span>
                      <span className="tabular-nums">{checkMoney(summarySubtotal)}</span>
                    </div>
                    {hasServerPreview && orderPreview && (
                      <div className="flex items-center justify-between text-emerald-700 tabular-nums">
                        <span>{t('cart.discount')}</span>
                        <span>-{checkMoney(orderPreview.discount_amount)}</span>
                      </div>
                    )}
                    {showClientServiceChargeEstimate && activeServiceChargeRule && (
                      <div className="flex items-center justify-between gap-2 text-gray-700">
                        <span className="min-w-0 break-words">
                          {activeServiceChargeRule.description || t('privileged_actions.service_charge')}
                          {serviceChargeMeta ? ` (${serviceChargeMeta})` : ''}
                        </span>
                        <span className="shrink-0 tabular-nums font-medium">
                          {checkMoney(estimatedServiceCharge)}
                        </span>
                      </div>
                    )}
                    {hasServerPreview && orderPreview && !serverServiceChargeRows.length && (
                      <div className="flex justify-between text-gray-600 tabular-nums">
                        <span>{t('privileged_actions.service_charge')}</span>
                        <span>{checkMoney(0)}</span>
                      </div>
                    )}
                    {hasServerPreview && orderPreview && !nonServiceChargeTaxRows.length && (
                      <div className="flex justify-between text-gray-600 tabular-nums">
                        <span>{t('cart.tax')}</span>
                        <span>{checkMoney(0)}</span>
                      </div>
                    )}
                    {hasServerPreview && orderPreview && orderPreview.tax_rows.map((taxRow, idx) => {
                      const isScRow = isServiceChargePreviewRow(taxRow);
                      const isZeroScRow = isScRow && Math.abs(Number(taxRow.tax_amount || 0)) === 0;
                      const rowLabel = formatPreviewTaxLabel(taxRow, orderPreview.net_total, t('cart.tax'));
                      return (
                        <div
                          key={`${taxRow.description}-${idx}`}
                          data-testid={isZeroScRow ? 'order-panel-sc-row' : undefined}
                          className="flex items-center justify-between gap-2 text-gray-600 tabular-nums"
                        >
                          {isScRow && orderId ? (
                            <button
                              type="button"
                              onClick={() => setShowServiceChargeDialog(true)}
                              className="min-w-0 break-words text-start text-blue-700 hover:underline"
                            >
                              {rowLabel}
                            </button>
                          ) : (
                            <span className="min-w-0 break-words">{rowLabel}</span>
                          )}
                          <span className="shrink-0">{checkMoney(taxRow.tax_amount)}</span>
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>
            ) : !outbox.offline && previewLoading ? (
              <p className="mb-2 text-xs text-gray-400">{t('cart.tax_preview_loading')}</p>
            ) : null}

            {!outbox.offline && orderPreview?.efris_warnings && orderPreview.efris_warnings.length > 0 && (
              <div
                data-testid="efris-readiness-alert"
                role="alert"
                className="mb-2 rounded-md border border-amber-300 bg-amber-50 p-2 text-xs text-amber-900"
              >
                <div className="flex items-start gap-1.5">
                  <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-700" aria-hidden />
                  <div className="space-y-0.5">
                    {orderPreview.efris_warnings.map((w, idx) => (
                      <p key={`${w.item_code}-${idx}`}>{w.message}</p>
                    ))}
                  </div>
                </div>
              </div>
            )}

            <div className="flex justify-between items-center mb-2.5">
              <div className="flex items-center gap-2">
                <Button
                  onClick={() => setShowCommentDialog(true)}
                  variant="ghost"
                  size="sm"
                  className={cn(
                    "h-8 w-8 p-0",
                    orderComment ? "text-blue-600" : "text-gray-500 hover:text-gray-700"
                  )}
                  disabled={isInteractionDisabled}
                  title={orderComment ? t('cart.edit_comment') : t('cart.add_comment')}
                >
                  <MessageSquare className="w-4 h-4" />
                </Button>
                <span className="text-lg font-semibold">{t('cart.total')}</span>
              </div>
              <span className="text-lg font-semibold tabular-nums">{checkMoney(displayTotal)}</span>
            </div>
            {shiftState === 'lagging' && <p className="rounded bg-amber-100 px-2 text-amber-900">{t('floor.day_close')}</p>}
            {shiftState === 'expiring' && <p className="rounded bg-red-100 px-2 text-red-800">{t('floor.expires', { time: shift?.shift_post_until?.slice(11, 16) ?? '' })}</p>}
            {shiftExpired && <p role="alert" className="rounded bg-red-100 p-2 text-red-900">{t('floor.expired_send')}</p>}
            {notice && <p role="alert" className="mb-2 rounded bg-red-100 p-2 text-red-900">{t(`unsent_order.${notice.state}`, {
              bill: 'bill' in notice ? notice.bill : '', discard: t('floor.discard_unsent'),
              send: t('checks.send'), orders: t('footer.orders') })}</p>}
            <div className="grid grid-cols-2 gap-1">
              <Button className="col-span-2 min-h-11" onClick={handleSubmit} disabled={!dirty || actionPending || isInteractionDisabled || shiftExpired}>
                {isSubmitting && <Loader2 className="me-2 size-4 animate-spin" />}
                {t('checks.send')}
              </Button>
              {(['print','pay','split','transfer'] as const).map(action => <Button key={action} variant="outline"
                title={dirty ? t('checks.send_first') : undefined}
                disabled={dirty || !orderId || !onCheckAction || !hasTillRole(user,posProfile) || outbox.offline || isInteractionDisabled || actionPending || (action === 'transfer' && !selectedTable)}
                onClick={async () => {
                  if (!orderId || !onCheckAction) return;
                  setActionPending(true);
                  try { await onCheckAction(action,orderId); }
                  catch (error) { showToast.error(overrideActionErrorMessage(error)); }
                  finally { setActionPending(false); }
                }}>{t('checks.'+action)}</Button>)}
              {dirty && <span className="col-span-2 text-xs text-gray-600">{t('checks.send_first')}</span>}
            </div>
          </div>
        </>
      )}

      {confirmDiscard && <ConfirmDialog open onOpenChange={setConfirmDiscard} title={t('floor.discard_unsent')}
        description={t('unsent_order.confirm_discard', { orders: t('footer.orders') })} cancelLabel={t('common.cancel')}
        confirmLabel={t('floor.discard_unsent')} confirmVariant="danger" onConfirm={discardUnsent} />}

      {reasonRequest && <div role="dialog" aria-label={t('floor.reason_required')} className="fixed inset-0 z-50 grid place-items-center bg-black/40">
        <form className="space-y-3 rounded bg-white p-4" onSubmit={event => {
          event.preventDefault();
          setReasonRequest(null);
          void submitSyncPayload({ ...reasonRequest, void_reason: reason.trim(), void_note: reasonNote.trim() }, true);
        }}>
          <label>{t('floor.reason')}{reasonChoices.length ? <select required value={reason} onChange={event => setReason(event.target.value)}>
            <option value="">{t('privileged_actions.select_reason')}</option>
            {reasonChoices.map(row => <option key={row.code} value={row.code}>{row.description}</option>)}
          </select> : <input required value={reason} onChange={event => setReason(event.target.value)} />}</label>
          {reasonChoices.some(row => row.code === reason && Number(row.requires_note)) && <label>{t('manager_approval.note')}<input required value={reasonNote} onChange={event => setReasonNote(event.target.value)} /></label>}
          <button type="button" onClick={() => setReasonRequest(null)}>{t('common.cancel')}</button>
          <button disabled={!reason.trim()}>{t('floor.apply_reason')}</button>
        </form>
      </div>}
      {!activeOrders.length && orderId && <OpenVoidLines invoice={orderId} revision={lastModifiedTime} currency={posProfile?.currency} />}
      {voidLine?.invoiceItemName && orderId && posProfile && <VoidItemDialog open invoiceId={orderId} posProfile={posProfile.name}
        currency={activeCurrency} item={{ name: voidLine.invoiceItemName, item_code: voidLine.item, item_name: voidLine.name,
          qty: voidLine.quantity, rate: voidLine.price, reservation_line_key: voidLine.reservationLineKey }}
        orderItems={activeOrders.map(row => ({ name: row.invoiceItemName || '', qty: row.quantity, rate: row.price,
          custom_is_modifier: Number(!!row.isModifier), custom_parent_line_key: row.parentLineKey }))}
        onClose={() => setVoidLine(null)} onCompleted={result => {
          setVoidLine(null);
          usePOSStore.setState(state => {
            if (state.orderId !== result.invoice) return state;
            const qty = result.changed_quantities;
            return {
              lastModifiedTime: state.lastModifiedTime === result.previous_modified ? result.modified : state.lastModifiedTime,
              activeOrders: state.activeOrders.map(row => row.invoiceItemName && row.invoiceItemName in qty
                ? { ...row, quantity: qty[row.invoiceItemName] } : row).filter(row => row.quantity > 0),
              originalSentItems: state.originalSentItems.map(row => row.invoice_item_name && row.invoice_item_name in qty
                ? { ...row, qty: qty[row.invoice_item_name] } : row).filter(row => row.qty > 0),
            };
          });
        }} />}
      {editingItem && (
        <ProductDialog
          onClose={() => {
            setEditingItem(null);
            setSelectedItem(null);
          }}
          editMode
          initialVariant={editingItem.selectedVariant}
          initialAddons={editingItem.selectedAddons}
          initialQuantity={editingItem.quantity}
          itemToReplace={editingItem}
        />
      )}

      <CommentDialog
        isOpen={showCommentDialog}
        onClose={() => setShowCommentDialog(false)}
        onSave={handleCommentSave}
        initialComment={orderComment}
      />

      {showServiceChargeDialog && orderId && posProfile && (
        <CheckPrivilegedDialog
          open
          onOpenChange={setShowServiceChargeDialog}
          initialTab="service_charge"
          posProfile={posProfile.name}
          company={posProfile.company || ''}
          invoiceName={orderId}
          currency={activeCurrency || undefined}
          onSuccess={() => setShowServiceChargeDialog(false)}
        />
      )}

      {pendingSyncVoidApproval && orderId && posProfile && (
        <ManagerApproval
          open
          posProfile={posProfile.name}
          privilege={pendingSyncVoidApproval.privilege}
          title={
            pendingSyncVoidApproval.privilege === 'void_sent_item'
              ? t('manager_approval.void_sent_item_title')
              : t(`privileged_actions.${pendingSyncVoidApproval.privilege}`)
          }
          summaryLines={pendingSyncVoidApproval.summaryLines}
          reference={{ doctype: 'POS Invoice', name: orderId }}
          claim={pendingSyncVoidApproval.claim}
          amount={pendingSyncVoidApproval.amount}
          onApproved={(res) => void handleSyncVoidApproved(res)}
          onCancel={() => setPendingSyncVoidApproval(null)}
        />
      )}
    </div>
  );
};

export default OrderPanel;
