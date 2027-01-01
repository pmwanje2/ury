import { floorFetch } from '@ury/core/floor-request';
import { qtyReductionMessage } from '../lib/qty-reduction-message';
import React, { useEffect, useMemo, useRef } from 'react';
import { Clock, User, UserCheck, Receipt, Printer, Pencil, X, GitBranch, GitMerge, Minus, Users, Utensils, Percent } from 'lucide-react';
import { Badge, Button, Card, CardContent, Select, SelectItem } from '@ury/ui';
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription, DialogFooter } from '@ury/ui';
import { showToast } from '@ury/ui';
import { workstation } from '../lib/workstation';
import OrderStatusSidebar from '../components/OrderStatusSidebar';
import { useRootStore } from '../store/root-store';
import { formatCurrency } from '@ury/core';
import { Spinner } from '@ury/ui';
import { Textarea } from '@ury/ui';
import { usePOSStore } from '../store/pos-store';
import SettledBills from './SettledBills';
import { useLocation, useNavigate } from 'react-router-dom';
import PaymentDialog from '../components/PaymentDialog';
import DiscountPanel from '../components/DiscountPanel';
import BillSplitDialog, { type MultiSplitRequest } from '../components/BillSplitDialog';
import { checkStatus, formatShareQty, groupSplitChecks, isSharedLine, recombinePlan, type RecombinePlan } from '../lib/check-display';
import { consolidateOrderPreviewItems } from '../lib/cart-merge';
import BillMergeDialog from '../components/BillMergeDialog';
import OrderActionsMenu from '../components/OrderActionsMenu';
import SplitGroupPanel from '../components/SplitGroupPanel';
import MergedBillPanel from '../components/MergedBillPanel';
import { usePendingBillCopies } from '../lib/pending-bill-copy';
import { useBillLabel, useBillPrint } from '../lib/use-bill-print';
import { printBillCopy, printOrder } from '../lib/print';
import { call, db, getSessionUser, isLinkDown } from '@ury/core';
import { splitBill, splitCheckMulti, cancelOrder, reprintKot } from '../lib/order-api';
import PriceOverrideDialog from '../components/PriceOverrideDialog';
import CheckPrivilegedDialog, { type CheckPrivilegedTab } from '../components/CheckPrivilegedDialog';
import { extractAuthChallenge, isReasonRequiredError } from '../lib/privileged-actions-api';
import { classifyInvoiceTaxes } from '../lib/service-charge';
import {
  getOrdersTabForInvoice,
  loadSplitSiblings,
  getOpenCheckCounts,
  getSplitGroup,
  getCombinedOrderTotals,
  isMergedBill,
  resolvePrintFormat,
  mapSplitGroupInvoiceToPOSInvoice,
  type POSInvoice,
  type SplitGroupInvoice,
} from '../lib/invoice-api';
import { useShowReopenedCheck } from '../lib/open-check';
import {
  reduceOrderItemQty,
  isOrderTypeNotAllowedError,
  isLastItemCannotBeRemovedError,
} from '../lib/order-api';
import { isAuthRequiredError, listReasons, overrideActionErrorMessage, type OverrideReason } from '../lib/override-api';
import ManagerApproval, { type ManagerApprovalResult } from '../components/ManagerApproval';
import VoidItemDialog from '../components/VoidItemDialog';
import ReturnCheckDialog from '../components/ReturnCheckDialog';
import ReopenAdjustCheckDialog from '../components/ReopenAdjustCheckDialog';
import { formatMoneyAmount } from '../lib/void-return-api';
import { parseFrappeError } from '@ury/core';
import { formatMergedTableLabel } from '../lib/table-utils';
import { getActiveLanguage, t } from '../i18n';
import {
  getPrintWarningState,
  formatFrappeDatetime,
  type PrintWarningInput,
} from '../lib/invoice-print-warning';
import { orderTypeLabel } from '../data/order-types';
import { askBeforeDiscard } from '../offline/unsent-order';
import { useSessionOwner } from '../lib/use-session-owner';
import BillRequestStrip, { type BillRequest } from '../components/BillRequestStrip';
import { formatGuestSubtitle, formatStaffDisplayName } from '../lib/order-display';
import { useStaffNames } from '../lib/use-staff-names';
import type { OrderStatusType } from '../data/order-types';
import type { BundleOverride, SelectedModifier } from '../lib/menu-api';

function parseJsonArray<T>(raw: unknown): T[] {
  if (!raw) return [];
  if (Array.isArray(raw)) return raw as T[];
  if (typeof raw === 'string') {
    try {
      const parsed = JSON.parse(raw);
      return Array.isArray(parsed) ? (parsed as T[]) : [];
    } catch {
      return [];
    }
  }
  return [];
}

function getOrderTableLabel(order: Pick<POSInvoice, 'restaurant_table' | 'custom_merged_tables'>) {
  if (!order.restaurant_table) return null;
  return formatMergedTableLabel(order.restaurant_table, order.custom_merged_tables);
}

// The check's guest label leads, so two splits on one walk-in customer
// ("Susan · Walk In", "David · Walk In") are told apart. The customer shows by
// name: on naming-series sites its id is "CUST-0001".
function checkName(order: Pick<POSInvoice, 'customer' | 'customer_name' | 'custom_guest_label'>) {
  return formatGuestSubtitle(order.custom_guest_label, order.customer_name, order.customer);
}

/** The waiter's User full name, else a name the payload carries, else one read from the id. */
function waiterName(order: Pick<POSInvoice, 'waiter' | 'waiter_name'>, staffNames: ReadonlyMap<string, string>) {
  return formatStaffDisplayName((order.waiter && staffNames.get(order.waiter)) || order.waiter_name, order.waiter);
}

function coversLabel(order: Pick<POSInvoice, 'no_of_pax'>) {
  const covers = Number(order.no_of_pax);
  return Number.isFinite(covers) && covers > 0 ? t('order.covers', { count: covers }) : null;
}

function tableAndOrderType(order: Pick<POSInvoice, 'restaurant_table' | 'custom_merged_tables' | 'order_type' | 'no_of_pax' | 'custom_split_group' | 'custom_split_from' | 'split_total'>) {
  const table = getOrderTableLabel(order);
  const type = orderTypeLabel(order.order_type);
  const covers = isSplitBill(order) ? null : coversLabel(order);
  return [table ? `${t('pos_ui.table')} ${table}` : null, type, covers].filter(Boolean).join(' · ');
}

/**
 * Open checks per open queue, re-read whenever the visible queue changes.
 * Counts that cannot be read are simply not shown, and none are read while
 * the queue is not this session's (enabled is false).
 */
function useOpenCheckCounts(enabled: boolean, branch: string | null, refreshKey: string) {
  const [counts, setCounts] = React.useState<Partial<Record<OrderStatusType, number>>>({});
  useEffect(() => {
    if (!enabled) return;
    let active = true;
    getOpenCheckCounts(branch)
      .then((next) => { if (active) setCounts(next); })
      .catch(() => { if (active) setCounts({}); });
    return () => { active = false; };
  }, [enabled, branch, refreshKey]);
  return counts;
}

function isOrderEditable(status: string) {
  return status === 'Draft' || status === 'Unbilled';
}

const OTHER_VOID_REASON = '__other__';
const MIN_VOID_NOTE_LENGTH = 4;

/** POS Profile custom_void_reasons: one reason per line, blanks and repeats dropped. */
function configuredVoidReasons(value: unknown): string[] {
  if (typeof value !== 'string') return [];
  const reasons: string[] = [];
  for (const line of value.split(/\r?\n/)) {
    const reason = line.trim();
    if (!reason || reasons.includes(reason)) continue;
    reasons.push(reason);
  }
  return reasons;
}

function isSplitBill(order: Pick<POSInvoice, 'split_total' | 'custom_split_group' | 'custom_split_from'>) {
  return (
    (order.split_total ?? 0) >= 2 ||
    !!order.custom_split_group ||
    !!order.custom_split_from
  );
}

function LinkTag({ icon: Icon, children }: { icon: React.ComponentType<{ className?: string }>; children: React.ReactNode }) {
  return (
    <Badge size="tag" variant="tagAccent">
      <Icon className="h-2.5 w-2.5" />
      {children}
    </Badge>
  );
}

type OrdersProps = {onRegister?:()=>void; intent?:{action:import('../components/OrderPanel').RegisterAction;invoice:string}; consumeIntent?:()=>void};
export default function Orders({ onRegister, intent, consumeIntent }: OrdersProps = {}) {
  const owner = useSessionOwner();
  const { pathname } = useLocation();
  if (pathname.replace(/\/$/, '') === '/orders/settled') return <SettledBills key={owner} />;
  return <OwnerOrders key={owner} owner={owner} onRegister={onRegister} intent={intent} consumeIntent={consumeIntent} />;
}

function OwnerOrders({ owner, onRegister, intent, consumeIntent }: OrdersProps & {owner:string | null}) {
  const { 
    orders: list, ordersOwner, ordersBranch, ordersOffline,
    orderLoading,
    error,
    selectedStatus,
    pagination,
    selectedOrder: detail,
    selectedOrderItems,
    selectedOrderTaxes,
    selectedOrderDiscounts,
    selectedOrderLoading,
    selectedOrderError,
    fetchOrders,
    setSelectedStatus,
    goToNextPage,
    goToPreviousPage,
    selectOrder,
    clearSelectedOrder,
    orderSearchQuery, queueSort:sort = 'opened', mineOnly:mine = false, setQueueView
  } = useRootStore();

  const [billRequests, setBillRequests] = React.useState<BillRequest[]>([]);
  const sameOwner = !!owner && owner !== 'Guest' && ordersOwner === owner;
  const orders = sameOwner ? list : [];
  const selectedOrder = sameOwner ? detail : null;
  const staffNames = useStaffNames([...orders.map((order) => order.waiter), selectedOrder?.waiter]);
  useEffect(() => {
    if (!selectedOrder || onRegister) return;
    const close = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !document.querySelector('[role="dialog"]')) clearSelectedOrder();
    };
    window.addEventListener('keydown',close);
    return () => window.removeEventListener('keydown',close);
  },[selectedOrder,onRegister,clearSelectedOrder]);
  const openCheckCounts = useOpenCheckCounts(
    sameOwner,
    ordersBranch,
    `${selectedStatus}|${orders.map((order) => `${order.name}:${order.invoice_printed}`).join(',')}`,
  );
  const posStore = usePOSStore();
  const openInvoice = selectedOrder?.status === 'Draft' || selectedOrder?.status === 'Unbilled' ? selectedOrder.name : undefined;
  const bill = useBillPrint(openInvoice, posStore.posProfile?.name, owner);
  const [deliveredBills, setDeliveredBills] = React.useState(0);
  const printLabel = useBillLabel(openInvoice, posStore.posProfile?.name, bill.revision + deliveredBills);

  function onBillPrinted(invoice: string) {
    const time = formatFrappeDatetime(new Date());
    const markPrinted = (row: POSInvoice) => row.name === invoice
      ? {...row, invoice_printed: 1, custom_printing_time: row.custom_printing_time || time} : row;
    useRootStore.setState(state => ({
      selectedOrder: state.selectedOrder && markPrinted(state.selectedOrder),
      orders: state.orders.map(markPrinted),
    }));
    setDeliveredBills(n => n + 1);
  }
  const profileCurrency = posStore.posProfile?.currency;
  const enabledKeys = workstation(posStore.posProfile?.custom_workstation_layout, profileCurrency || '').keys;
  const selectedOrderCurrency = selectedOrder?.currency || profileCurrency;
  const checkMoney = (amount: number, currency = selectedOrderCurrency) =>
    formatCurrency(amount, currency, { fixedPrecision: true });
  const printWarningMinutes = posStore.posProfile?.custom_invoice_warning_time ?? 0;
  const [clockNow, setClockNow] = React.useState(() => Date.now());
  useEffect(() => {
    if (!printWarningMinutes) return;
    const timer = window.setInterval(() => setClockNow(Date.now()), 30_000);
    return () => window.clearInterval(timer);
  }, [printWarningMinutes]);

  const renderPrintWarning = (order: PrintWarningInput) => {
    const warning = getPrintWarningState(order, printWarningMinutes, clockNow);
    if (!warning.exceeded) return null;
    return (
      <Badge variant="outline" className="shrink-0 border-red-500 text-red-600 bg-red-50">
        {warning.elapsedLabel}
      </Badge>
    );
  };
  const navigate = useNavigate();
  const location = useLocation();
  const mounted = useRef(false);
  const copies = usePendingBillCopies();
  const displayedRetry = selectedOrder ? copies.pending(selectedOrder.name) : null;
  const [cancelDialogOpen, setCancelDialogOpen] = React.useState(false);
  const [cancelReason, setCancelReason] = React.useState('');
  const [voidChoice, setVoidChoice] = React.useState('');
  const [otherNote, setOtherNote] = React.useState('');
  const voidReasons = configuredVoidReasons(posStore.posProfile?.custom_void_reasons);
  const [cancelLoading, setCancelLoading] = React.useState(false);
  const [editLoading, setEditLoading] = React.useState(false);
  const [showPaymentDialog, setShowPaymentDialog] = React.useState(false);
  const [showDiscountPanel, setShowDiscountPanel] = React.useState(false);
  const [showSplitDialog, setShowSplitDialog] = React.useState(false);
  const [mergePlan, setMergePlan] = React.useState<RecombinePlan | null>(null);
  const [liveGroup, setLiveGroup] = React.useState<{ name: string; members: SplitGroupInvoice[] } | null>(null);
  const onGroupChange = React.useCallback((name: string, members: SplitGroupInvoice[]) => {
    setLiveGroup({ name, members });
  }, []);
  const currentMembers = liveGroup && liveGroup.name === selectedOrder?.name ? liveGroup.members : [];
  const menuPlan = recombinePlan(currentMembers);
  const [groupRefreshVersion, setGroupRefreshVersion] = React.useState(0);
  const [refreshKey, setRefreshKey] = React.useState(0);
  const openRecombine = (plan: RecombinePlan) => {
    setMergePlan(plan);
    setShowMergeDialog(true);
  };
  const [showMergeDialog, setShowMergeDialog] = React.useState(false);
  const [orderActionsMenuOpen, setOrderActionsMenuOpen] = React.useState(false);
  const [isPrinting, setIsPrinting] = React.useState(false);
  const [canCancelInvoice, setCanCancelInvoice] = React.useState(false);
  const [reducingItemKey, setReducingItemKey] = React.useState<string | null>(null);
  const [pendingVoidApproval, setPendingVoidApproval] = React.useState<{
    order: POSInvoice;
    item: (typeof selectedOrderItems)[number];
    newQty: number;
    displayAmount: number;
    approvalAmount?: number;
    claim: Record<string, unknown>;
  } | null>(null);
  const [pendingCancelApproval, setPendingCancelApproval] = React.useState<{
    order: POSInvoice;
    amount?: number;
    reason: string;
    note: string;
    isWaste: number;
    claim: Record<string, unknown>;
  } | null>(null);
  const [voidDialogItem, setVoidDialogItem] = React.useState<(typeof selectedOrderItems)[number] | null>(null);
  const [showReturnDialog, setShowReturnDialog] = React.useState(false);
  const [showReopenDialog, setShowReopenDialog] = React.useState(false);
  const [priceOverrideItem, setPriceOverrideItem] = React.useState<(typeof selectedOrderItems)[number] | null>(null);
  const [openItemDialogOpen, setOpenItemDialogOpen] = React.useState(false);
  const openMenuItems = React.useMemo(
    () =>
      (posStore.menuItems || [])
        .filter(
          (item) =>
            Number((item as { custom_is_open_priced?: number }).custom_is_open_priced || 0) === 1 ||
            Number((item as { custom_allow_zero_price?: number }).custom_allow_zero_price || 0) === 1,
        )
        .map((item) => ({
          item: item.item || item.id,
          item_name: item.item_name || item.name,
          rate: item.price,
        })),
    [posStore.menuItems],
  );
  const [checkPrivTab, setCheckPrivTab] = React.useState<CheckPrivilegedTab | null>(null);
  const [pendingOrderApproval, setPendingOrderApproval] = React.useState<{
    privilege: 'reprint_bill' | 'reprint_kot' | 'split_check';
    title: string;
    summaryLines: string[];
    referenceName: string;
    claim: Record<string, unknown>;
    requireReason?: boolean;
    retry: (res: ManagerApprovalResult) => Promise<void>;
    discard?: () => void;
  } | null>(null);

  React.useEffect(() => {
    if (selectedOrder?.name) {
      call.get('frappe.client.has_permission', { doctype: 'POS Invoice', docname: selectedOrder.name, perm_type: 'cancel' })
        .then((res: any) => {
          setCanCancelInvoice(res?.message?.has_permission === true);
        })
        .catch(() => {
          setCanCancelInvoice(false);
        });
    } else {
      setCanCancelInvoice(false);
    }
  }, [selectedOrder?.name]);

  const showReopenedCheck = useShowReopenedCheck();
  useEffect(() => {
    const handover = location.state as { floorPaymentCheck?: POSInvoice; openCheck?: POSInvoice } | null;
    const check = handover?.floorPaymentCheck ?? handover?.openCheck;
    const pay = !!handover?.floorPaymentCheck;
    if (!check || !owner) return;
    navigate(location.pathname, { replace: true, state: null });
    const branchMismatch = pay
      ? Boolean(check.branch && check.branch !== posStore.posProfile?.branch)
      : !check.branch || check.branch !== posStore.posProfile?.branch;
    if (!check.name || !isOrderEditable(check.status) || branchMismatch) return;
    const branch = check.branch || posStore.posProfile?.branch;
    const payable = { ...check, branch };
    void selectOrder(payable).then((loaded) => { if (loaded && pay) setShowPaymentDialog(true); });
  }, [location.pathname, location.state, navigate, owner, posStore.posProfile?.branch, selectOrder]);

  const canSplitBill = useMemo(() => {
    if (!selectedOrder || !selectedOrderItems.length) return false;
    if (selectedOrderItems.length === 1 && !selectedOrderItems.some(
      (item) => item.qty > 1 || item.custom_is_shareable === 1,
    )) return false;

    // Tab label (Unbilled/Draft) is a UI filter; doc status is always "Draft" for open bills.
    // Use invoice_printed to distinguish pre-print vs post-print split eligibility.
    const invoicePrinted = String(selectedOrder.invoice_printed);
    return invoicePrinted === '0' || invoicePrinted === '1';
  }, [selectedOrder, selectedOrderItems]);

  const isSecondaryMergedBill = useMemo(() => {
    if (!selectedOrder) return false;
    return orders.some((order) => order.custom_merged_pos_invoice === selectedOrder.name);
  }, [orders, selectedOrder]);

  const canMergeBill = useMemo(() => {
    if (!selectedOrder || selectedOrderItems.length === 0) return false;
    if (!isOrderEditable(selectedOrder.status)) return false;
    if (isMergedBill(selectedOrder)) return false;
    if (isSecondaryMergedBill) return false;
    return true;
  }, [selectedOrder, selectedOrderItems, isSecondaryMergedBill]);

  const selectedOrderTotals = useMemo(() => {
    if (!selectedOrder) {
      return { grandTotal: 0, roundedTotal: 0 };
    }
    return getCombinedOrderTotals(selectedOrder);
  }, [selectedOrder]);

  useEffect(() => {
    setOrderActionsMenuOpen(false);
  }, [selectedOrder?.name]);

  useEffect(() => {
    fetchOrders();
  }, [fetchOrders]);

  useEffect(() => {
    if (!mounted.current) {
      mounted.current = true;
      return; // Skip the first run
    }
    fetchOrders();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [orderSearchQuery]);


  const [ageClock, setAgeClock] = React.useState(Date.now);
  useEffect(() => {
    const timer = setInterval(() => setAgeClock(Date.now()), 60000);
    return () => clearInterval(timer);
  }, []);

  const clock = (value: string) => new Date(value.replace(' ', 'T') + 'Z').toLocaleTimeString(getActiveLanguage(), {
      hourCycle: 'h23', hour: '2-digit', minute: '2-digit', timeZone: 'UTC',
    });
  function printStateLabel(order: POSInvoice) {
    if (!Number(order.invoice_printed)) return t('order.not_printed');
    return order.custom_printing_time ? t('floor.printed', {time: clock(order.custom_printing_time)}) : t('order.printed');
  }
  function billRequested(order: POSInvoice) {
    return billRequests.some(request => request.invoice === order.name ||
      (!request.invoice && request.table && request.table === order.restaurant_table));
  }
  function cardStatus(order: POSInvoice) {
    if (!isOrderEditable(order.status)) return t('order_status_types.'+order.status.toLowerCase().replace(/ /g,'_'));
    if (billRequested(order)) return t('floor.bill_requested');
    if (order.paid_amount && order.paid_amount < order.grand_total) return t('checks.part_paid');
    if (Number(order.invoice_printed)) return printStateLabel(order);
    return t('order_status_types.unbilled');
  }
  function checkTimes(order: POSInvoice, includePrinted=true) {
    const age = order.age_origin_ms === undefined ? order.age_minutes
      : Math.max(order.age_minutes ?? 0, Math.floor((ageClock - order.age_origin_ms) / 60000));
    const warning = posStore.posProfile?.check_age_warning_minutes;
    const critical = posStore.posProfile?.check_age_critical_minutes;
    const color = age !== undefined && critical && age >= critical ? 'text-red-700'
      : age !== undefined && warning && age >= warning ? 'text-amber-700' : '';
    return <>
      {order.creation && <span className="whitespace-nowrap">{t('floor.opened', { time: clock(order.creation) })}</span>}
      {age !== undefined && <span className={`whitespace-nowrap ${color}`}>{Math.floor(age / 60)}:{String(age % 60).padStart(2, '0')}</span>}
      {includePrinted && !!Number(order.invoice_printed) && order.custom_printing_time && <span className="whitespace-nowrap">{t('floor.printed', { time: clock(order.custom_printing_time) })}</span>}
    </>;
  }

  const handleOrderClick = (order: any) => {
    selectOrder(order);
  };

  // The server re-validates the reason (T2a); this only refuses early.
  function voidReasonToSubmit(): string | null {
    if (voidReasons.length === 0) {
      const reason = cancelReason.trim();
      if (reason.length < MIN_VOID_NOTE_LENGTH) {
        showToast.error(t('errors.enter_cancel_reason'));
        return null;
      }
      return reason;
    }
    if (voidChoice === OTHER_VOID_REASON) {
      const note = otherNote.trim();
      if (note.length < MIN_VOID_NOTE_LENGTH) {
        showToast.error(t('errors.enter_cancel_reason'));
        return null;
      }
      return `Other: ${note}`;
    }
    if (!voidReasons.includes(voidChoice)) {
      showToast.error(t('errors.choose_void_reason'));
      return null;
    }
    return voidChoice;
  }

  function openCancelDialog() {
    setCancelReason('');
    setVoidChoice('');
    setOtherNote('');
    setCancelDialogOpen(true);
  }

  function normalizeCancelReasonForClaim(
    rawReason: string,
    rawNote: string,
    posReasons: OverrideReason[],
  ): { code: string; note: string; isWaste: number } {
    let candidate = rawReason.trim();
    let cleanNote = rawNote.trim();
    const isWasteFromText = (code: string, desc: string) => {
      const codeUp = code.trim().toUpperCase();
      const descLow = desc.trim().toLowerCase();
      return codeUp.startsWith('WASTE') || descLow.includes('(waste)') || descLow.startsWith('waste') ? 1 : 0;
    };

    if (posReasons.length > 0) {
      if (candidate.startsWith('Other: ') && !cleanNote) {
        const otherRow = posReasons.find((r) => String(r.code || '').toUpperCase() === 'OTHER');
        if (otherRow) {
          cleanNote = candidate.slice('Other: '.length).trim();
          candidate = otherRow.code;
        }
      }
      let matched = posReasons.find((r) => candidate === r.code || candidate === r.description) ?? null;
      if (!matched) {
        const candLow = candidate.toLowerCase();
        const prefixMatches = posReasons.filter((r) =>
          String(r.description || '').toLowerCase().startsWith(candLow + ' /'),
        );
        if (prefixMatches.length === 1) {
          matched = prefixMatches[0];
        }
      }
      if (!matched) {
        const otherRow = posReasons.find((r) => String(r.code || '').toUpperCase() === 'OTHER');
        if (otherRow && candidate.length >= MIN_VOID_NOTE_LENGTH) {
          matched = otherRow;
          cleanNote = cleanNote || candidate;
        }
      }
      if (matched) {
        const code = String(matched.code);
        const desc = String(matched.description || code);
        return { code, note: cleanNote, isWaste: isWasteFromText(code, desc) };
      }
    }

    return { code: candidate, note: cleanNote, isWaste: isWasteFromText(candidate, candidate) };
  }

  async function handleCancelOrder(approval?: {
    token: string;
    targetOrder?: POSInvoice;
    reason?: string;
    note?: string;
    isWaste?: number;
  }) {
    const order = approval?.targetOrder ?? selectedOrder;
    if (!order) return;
    const reason = approval?.reason ?? voidReasonToSubmit();
    if (!reason) return;
    setCancelLoading(true);
    try {
      if (approval?.token) {
        const payload: Record<string, unknown> = {
          invoice_id: order.name,
          reason,
          approval_token: approval.token,
        };
        if (approval.note) payload.note = approval.note;
        if (approval.isWaste) payload.is_waste = 1;
        await call.post('ury.ury.doctype.ury_order.ury_order.cancel_order', payload);
      } else {
        await cancelOrder(order.name, reason);
      }
      showToast.success(t('success.order_cancelled'));
      setCancelDialogOpen(false);
      setCancelReason('');
      setVoidChoice('');
      setOtherNote('');
      clearSelectedOrder();
      fetchOrders();
    } catch (err) {
      const parsedMessage = parseFrappeError(err) || (err instanceof Error ? err.message : null);
      if (!approval?.token && isAuthRequiredError(parsedMessage || err)) {
        const activeReasons = await listReasons('cancel_check').catch(() => [] as OverrideReason[]);
        const normalized = normalizeCancelReasonForClaim(reason, '', activeReasons);
        setPendingCancelApproval({
          order,
          amount: extractAuthChallenge(err)?.amount ?? undefined,
          reason: normalized.code,
          note: normalized.note,
          isWaste: normalized.isWaste,
          claim: {
            invoice: order.name,
            reason: normalized.code,
            note: normalized.note,
            is_waste: normalized.isWaste,
          },
        });
      } else {
        showToast.error(parseFrappeError(err, t('errors.failed_cancel_order')));
      }
    } finally {
      setCancelLoading(false);
    }
  }

  async function handleCancelApprovalGranted(result: ManagerApprovalResult) {
    const pending = pendingCancelApproval;
    setPendingCancelApproval(null);
    if (!pending) return;
    await handleCancelOrder({
      token: result.token,
      targetOrder: pending.order,
      reason: pending.reason,
      note: pending.note,
      isWaste: pending.isWaste,
    });
  }

  async function handleEditOrder() {
    if (!selectedOrder) return;
    setEditLoading(true);
    try {
      const res = await floorFetch(`/api/method/frappe.client.get?doctype=POS+Invoice&name=${selectedOrder.name}`);
      if (!res.ok) throw Object.assign(new Error(t('errors.failed_fetch_order')), { httpStatus: res.status });
      const data = await res.json();
      const order = data.message;
      const ask = askBeforeDiscard(order?.ury_client_order_id);
      if (ask && !(await ask)) return;
      if (order?.name !== selectedOrder.name || owner !== getSessionUser()) throw new Error(t('errors.failed_edit_order'));
      // Fill POS store
      posStore.resetOrderState();
      posStore.setSelectedOrderType(order.order_type);
      if (order.restaurant_table) {
        posStore.setSelectedTable(order.restaurant_table, order.custom_restaurant_room || null, true);
      }
      posStore.setOrderForUpdate(
        order.name,
        order.customer,
        order.modified,
        (order.items || []).filter((item:any) => Number(item.qty) > 0 && !item.is_disposable).map((item: any) => ({
          invoice_item_name: item.name,
          item_code: item.item_code,
          item_name: item.item_name,
          reservation_line_key: item.reservation_line_key || '',
          qty: Number(item.qty || 0),
          rate: Number(item.rate || 0),
          comment: item.comment || '',
          ury_held: Number(item.ury_held || 0),
        })),
        {message: order},
      );
      if (order.order_type === 'Aggregators') {
        const customer = order.custom_aggregator_id || order.customer;
        if (customer) {
          posStore.setSelectedAggregator({ customer });
          void posStore.fetchAggregatorMenu(customer);
        }
      }
      posStore.setSelectedCustomer({ id: order.customer, name: order.customer_name, phone: order.mobile_number });
      posStore.setGuestLabel(order.custom_guest_label || '');
      if (order.no_of_pax != null && Number(order.no_of_pax) > 0) {
        posStore.setNoOfPax(Number(order.no_of_pax));
      }
      // Fill cart (skip zeroed void lines and auto-generated disposable rows,
      // while preserving modifier & Product Bundle combo linkage/overrides)
      const items = (order.items || [])
        .filter((item: any) => Number(item.qty || 0) > 0 && !item.is_disposable)
        .map((item: any) => ({
        id: item.item_code,
        name: item.item_name,
        price: item.rate,
        quantity: item.qty,
        amount: item.amount,
        image: item.image || null,
        uniqueId: item.name,
        reservationLineKey: item.reservation_line_key || item.name,
        item: item.item_code,
        item_name: item.item_name,
        item_image: null,
        course: item.custom_course || '',
        seatNo: item.custom_seat_no || 0,
        courseOverride: item.custom_course || undefined,
        invoiceItemName: item.name,
        ury_held: item.ury_held || 0,
        fireAt: item.fire_at,
        fireConfirmationPending: !!item.fire_confirmation_pending,
        comment: item.comment || '',
        description: item.description || '',
        special_dish: 0 as 0 | 1,
        tax_rate: 0,
        parentLineKey: item.custom_parent_line_key || null,
        lineRole: item.custom_line_role || 'Standard',
        isModifier: Number(item.custom_is_modifier || 0) === 1,
        modifierPrefix: item.custom_modifier_prefix || null,
        modifierGroup: item.custom_modifier_group || null,
        modifierOption: item.custom_modifier_option || null,
        selectedModifiers: parseJsonArray<SelectedModifier>(item.custom_modifiers_json),
        bundleOverrides: parseJsonArray<BundleOverride>(item.custom_bundle_overrides_json),
        inheritParentRouting: item.custom_inherit_parent_routing !== 0,
        hideUnpricedOnReceipt: Number(item.custom_hide_unpriced_on_receipt || 0) === 1,
        // Authoritative line state that keeps discounted/comped/shared rows out of round consolidation.
        uom: item.uom,
        stock_uom: item.stock_uom,
        discount_percentage: item.discount_percentage,
        discount_amount: item.discount_amount,
        custom_price_overridden: item.custom_price_overridden,
        custom_is_complimentary: item.custom_is_complimentary,
        custom_is_open_item: item.custom_is_open_item,
        custom_kitchen_anchor: item.custom_kitchen_anchor,
        is_free_item: item.is_free_item,
      }));
      for (const cartItem of items) {
        await posStore.addToOrder(cartItem);
      }
      // Redirect to POS page
      if (onRegister) onRegister();
      else navigate('/register');
    } catch (err) {
      showToast.error(parseFrappeError(err, t('errors.failed_edit_order')));
      if (onRegister && (navigator.onLine === false || isLinkDown(err))) onRegister();
    } finally {
      setEditLoading(false);
    }
  }

  // Reduces a saved/printed order's line item by 1 (or removes it at qty 1)
  // via `reduce_order_item_qty` — a partial cancel-KOT is generated
  // server-side for the delta. When the server requires `void_sent_item`
  // authorisation (`POS-AUTH-REQUIRED`), opens `<ManagerApproval>` in place
  // and retries with the single-use approval token without changing session.
  async function handleReduceItemQty(
    item: (typeof selectedOrderItems)[number],
    approval?: { token: string; reason?: string; targetOrder?: POSInvoice; targetQty?: number }
  ) {
    const order = approval?.targetOrder ?? selectedOrder;
    if (!order) return;
    setReducingItemKey(item.name);
    const newQty = approval?.targetQty ?? item.qty - 1;
    try {
      const result = await reduceOrderItemQty(
        order.name,
        item.name,
        newQty,
        approval?.reason,
        approval?.token,
      );
      showToast.success(qtyReductionMessage(item.item_name, newQty, result.cancel_kot_names));
      await selectOrder({ ...order, invoice_printed: 0, custom_printing_time: null });
    } catch (err) {
      const parsedMessage = parseFrappeError(err) || (err instanceof Error ? err.message : null);
      if (!approval?.token && isAuthRequiredError(parsedMessage || err)) {
        const deltaQty = item.qty - newQty;
        let rawAmount = Number(item.rate || 0) * deltaQty;
        // Include proportionally scaled linked child modifiers / combo upcharges
        // to match `ury_pos_invoice_qty_reduction.reduce_order_item_qty` voided_amount.
        const parentLineKey = item.reservation_line_key;
        if (parentLineKey && Number(item.custom_is_modifier || 0) !== 1) {
          for (const child of selectedOrderItems) {
            if (
              child.name === item.name ||
              Number(child.custom_is_modifier || 0) !== 1 ||
              child.custom_parent_line_key !== parentLineKey ||
              Number(child.qty || 0) <= 0
            ) {
              continue;
            }
            const childQty = Number(child.qty || 0);
            let childNewQty = childQty;
            if (newQty === 0) {
              childNewQty = 0;
            } else if (item.qty > 0) {
              const scaled = (childQty * newQty) / item.qty;
              childNewQty = Math.abs(scaled - Math.round(scaled)) < 1e-6 ? Math.round(scaled) : childQty;
            }
            if (childNewQty < childQty) {
              rawAmount += Number(child.rate || 0) * (childQty - childNewQty);
            }
          }
        }
        const amount = Math.round(rawAmount * 10000) / 10000;
        setPendingVoidApproval({
          order,
          item,
          newQty,
          displayAmount: amount,
          approvalAmount: extractAuthChallenge(err)?.amount ?? undefined,
          claim: {
            action: 'reduce_order_item_qty',
            item_row_name: item.name,
            item_code: item.item_code || '',
            from_qty: item.qty,
            to_qty: newQty,
            amount,
            reason: '',
          },
        });
      } else if (isOrderTypeNotAllowedError(parsedMessage)) {
        showToast.error(t('orders.qty_reduction_not_allowed', { order_type: orderTypeLabel(order.order_type) }));
      } else if (isLastItemCannotBeRemovedError(parsedMessage)) {
        showToast.error(t('orders.last_item_cannot_remove'));
      } else {
        showToast.error(overrideActionErrorMessage(err) || parsedMessage || 'Failed to reduce item quantity.');
      }
    } finally {
      setReducingItemKey(null);
    }
  }

  async function handleVoidApprovalGranted(result: ManagerApprovalResult) {
    const pending = pendingVoidApproval;
    setPendingVoidApproval(null);
    if (!pending) return;
    await handleReduceItemQty(pending.item, {
      token: result.token,
      reason: result.reason,
      targetOrder: pending.order,
      targetQty: pending.newQty,
    });
  }

  async function handlePrintOrder(approval?: ManagerApprovalResult, approvedKey?: string) {
    if (!selectedOrder || !posStore.posProfile || isPrinting) return;
    setIsPrinting(true);
    let key: string | undefined;
    try {
      const isOpenBill = selectedOrder.status === 'Draft' || selectedOrder.status === 'Unbilled';
      if (isOpenBill) {
        if (!await bill.print({
          orderId: selectedOrder.name,
          posProfile: posStore.posProfile,
          printFormat: resolvePrintFormat(selectedOrder, posStore.posProfile.print_format),
        })) return;
      } else {
        if (copies.verifySession) await copies.verifySession();
        key = copies.start(selectedOrder.name, displayedRetry, approvedKey);
        const result = await printBillCopy({
          orderId: selectedOrder.name,
          posProfile: posStore.posProfile,
          idempotencyKey: key,
          approvalToken: approval?.token,
          reason: approval?.reason,
          reasonNote: approval?.note,
        });
        if (result.status === 'COMPLETED') copies.discard(selectedOrder.name, key);
      }
      showToast.success(t('success.printed'));
      if (isOpenBill && selectedOrder && typeof selectedOrder === 'object') {
        const wasPrinted = Number(selectedOrder.invoice_printed) === 1;
        selectOrder({
          ...selectedOrder,
          invoice_printed: 1,
          custom_printing_time: wasPrinted
            ? selectedOrder.custom_printing_time ?? null
            : formatFrappeDatetime(new Date()),
        });
        // If order was Unbilled, set to Draft and reload draft orders
        if (selectedStatus === 'Outstanding') {
          await fetchOrders();
        } else if (selectedStatus === 'Unbilled') {
          showToast.info(t('success.order_moved_to_draft'));
          setSelectedStatus('Draft');
          fetchOrders();
        }
      }
    } catch (err: any) {
      if (!openInvoice && !approval?.token && (isAuthRequiredError(err) || isReasonRequiredError(err))) {
        const orderName = selectedOrder.name;
        const requestKey = key;
        const challenge = extractAuthChallenge(err);
        setPendingOrderApproval({
          privilege: 'reprint_bill',
          title: t('privileged_actions.reprint_bill'),
          summaryLines: [`${t('privileged_actions.check_ref')}: ${orderName}`],
          referenceName: orderName,
          claim: challenge?.claim ?? { action: 'reprint_open_bill', invoice: orderName },
          requireReason: true,
          retry: (res) => handlePrintOrder(res, requestKey),
          discard: requestKey ? () => copies.discard(orderName, requestKey) : undefined,
        });
        return;
      }
      if (key && err?.copyStatus === 'CANCELED') copies.discard(selectedOrder.name, key);
      showToast.error(overrideActionErrorMessage(err) || t('errors.print_failed', { reason: err?.message || String(err) }));
    } finally {
      setIsPrinting(false);
    }
  }

  async function handleRefireKot(approval?: ManagerApprovalResult) {
    if (!selectedOrder) return;
    const orderName = selectedOrder.name;
    try {
      await reprintKot(
        orderName,
        approval ? { approvalToken: approval.token, reason: approval.reason, reasonNote: approval.note } : undefined,
      );
      showToast.success(t('privileged_actions.kot_refired'));
    } catch (err) {
      if (!approval?.token && (isAuthRequiredError(err) || isReasonRequiredError(err))) {
        const challenge = extractAuthChallenge(err);
        setPendingOrderApproval({
          privilege: 'reprint_kot',
          title: t('privileged_actions.reprint_kot'),
          summaryLines: [`${t('privileged_actions.check_ref')}: ${orderName}`],
          referenceName: orderName,
          claim: challenge?.claim ?? { action: 'reprint_kot', invoice: orderName },
          requireReason: true,
          retry: (res) => handleRefireKot(res),
        });
        return;
      }
      showToast.error(overrideActionErrorMessage(err));
    }
  }

  async function handleSplitChecks(payload: MultiSplitRequest, approval?: ManagerApprovalResult) {
    if (!selectedOrder) return;
    const source = selectedOrder.name;
    let result;
    try {
      result = await splitCheckMulti(source, payload, approval && {
        approvalToken: approval.token, reason: approval.reason, reasonNote: approval.note,
      });
    } catch (error) {
      const challenge = extractAuthChallenge(error);
      if (!approval?.token && challenge?.claim && (isAuthRequiredError(error) || isReasonRequiredError(error))) {
        setPendingOrderApproval({
          privilege: 'split_check',
          title: t('privileged_actions.split_check'),
          summaryLines: [source],
          referenceName: source,
          claim: challenge.claim,
          retry: (response) => handleSplitChecks(payload, response),
        });
        return;
      }
      throw error;
    }
    setRefreshKey(key => key + 1);
    await fetchOrders();
    showToast.success(t('bill_split.split_success', { invoice: result.new_invoices.join(', ') }));
  }

  async function handleSplitBill(
    payload: {
      itemsToMove: Array<{ name: string; qty: number }>;
      customer?: string;
      guestLabel?: string;
    },
    approval?: ManagerApprovalResult,
  ) {
    if (!selectedOrder) return;
    const sourceName = selectedOrder.name;
    let result;
    try {
      result = await splitBill(
        sourceName,
        payload.itemsToMove,
        payload.customer,
        payload.guestLabel,
        approval ? { approvalToken: approval.token, reason: approval.reason, reasonNote: approval.note } : undefined,
      );
    } catch (err) {
      if (!approval?.token && isAuthRequiredError(err)) {
        const challenge = extractAuthChallenge(err);
        const sortedMoves = [...payload.itemsToMove]
          .sort((a, b) => a.name.localeCompare(b.name))
          .map((row) => [row.name, Math.round(row.qty * 10000) / 10000]);
        setPendingOrderApproval({
          privilege: 'split_check',
          title: t('privileged_actions.split_check'),
          summaryLines: [`${t('privileged_actions.check_ref')}: ${sourceName}`],
          referenceName: sourceName,
          claim: challenge?.claim ?? { action: 'split_bill', source_invoice: sourceName, move_items: sortedMoves },
          retry: (res) => handleSplitBill(payload, res),
        });
        return;
      }
      throw err;
    }
    showToast.success(t('bill_split.split_success', { invoice: result.new_invoice }));

    const childOnUnbilledTab =
      !!selectedOrder.restaurant_table &&
      String(selectedOrder.invoice_printed) === '1';

    if (childOnUnbilledTab && selectedStatus !== 'Outstanding') {
      await setSelectedStatus('Unbilled');
    } else {
      await fetchOrders();
    }

    const splitGroup = await getSplitGroup(result.new_invoice).catch(() => null);
    if (splitGroup?.invoices?.length) {
      const enriched = new Map(
        splitGroup.invoices.map((inv) => [inv.name, mapSplitGroupInvoiceToPOSInvoice(inv)])
      );
      useRootStore.setState((state) => ({
        orders: state.orders.map((o) => enriched.get(o.name) ?? o),
      }));
    }

    const newInvoice = splitGroup?.invoices.find((inv) => inv.name === result.new_invoice);
    if (newInvoice) {
      await selectOrder(mapSplitGroupInvoiceToPOSInvoice(newInvoice));
      return;
    }

    const newOrder = useRootStore.getState().orders.find((o) => o.name === result.new_invoice);
    if (newOrder) {
      await selectOrder(newOrder);
    }
  }

  async function handleMergeBill(primary: string) {
    if (!selectedOrder) return;
    await fetchOrders();
    const updated = useRootStore.getState().orders.find((o) => o.name === primary);
    setRefreshKey(key => key + 1);
    if (updated) {
      await selectOrder(updated);
    } else {
      // Merge can clear the split group and change the print-state queue.
      const invoice = await db.getDoc<POSInvoice>('POS Invoice', primary);
      const tab = getOrdersTabForInvoice(invoice);
      if (tab !== selectedStatus) await setSelectedStatus(tab);
      await selectOrder(invoice);
    }
  }

  async function openSecondaryInvoice(invoiceName: string) {
    const inList = orders.find((o) => o.name === invoiceName);
    if (inList) {
      await selectOrder(inList);
      return;
    }
    await fetchOrders();
    const refreshed = useRootStore.getState().orders.find((o) => o.name === invoiceName);
    if (refreshed) {
      await selectOrder(refreshed);
    }
  }

  async function openRelatedInvoice(sibling: SplitGroupInvoice) {
    const tab = getOrdersTabForInvoice(sibling, {
      paidLimit: posStore.posProfile?.paid_limit,
      viewAllStatus: posStore.posProfile?.view_all_status,
    });

    if (tab !== selectedStatus) {
      await setSelectedStatus(tab);
    }

    const inList = useRootStore.getState().orders.find((o) => o.name === sibling.name);
    await selectOrder(inList ?? mapSplitGroupInvoiceToPOSInvoice(sibling));
  }

  async function selectBillRequest(invoice: POSInvoice) {
    // The store can change before React unmounts the previous branch’s strip.
    const live = useRootStore.getState();
    if (!ordersBranch || live.ordersBranch !== ordersBranch || live.ordersOwner !== owner) return false;
    return selectOrder(invoice);
  }

  const handledIntent = useRef<typeof intent>(undefined);
  useEffect(() => {
    if (!intent || handledIntent.current === intent || selectedOrderLoading || !selectedOrder || selectedOrder.name !== intent.invoice) return;
    handledIntent.current = intent;
    consumeIntent?.();
    if (selectedOrderError || !isOrderEditable(selectedOrder.status)) {
      showToast.error(t(selectedOrderError ? 'checks.load_notice' : 'checks.closed_notice'));
      return;
    }
    if (intent.action === 'print') void handlePrintOrder();
    if (intent.action === 'split') {
      if (canSplitBill) setShowSplitDialog(true);
      else showToast.error(t('checks.split_notice'));
    }
    if (intent.action === 'pay') setShowPaymentDialog(true);
  },[intent,selectedOrder,selectedOrderLoading,selectedOrderError,canSplitBill,consumeIntent]);
  const detailStatus = selectedOrder && cardStatus(selectedOrder);
  const detailPrintState = selectedOrder && printStateLabel(selectedOrder);
  const menuButton = onRegister && (
    <button className="min-h-11 self-start rounded border bg-background px-3" disabled={!ordersOffline && editLoading} onClick={() => {
      if (!ordersOffline && !error && !selectedOrderError && selectedOrder && isOrderEditable(selectedOrder.status)) {
        void handleEditOrder();
      } else {
        onRegister();
      }
    }}>{t('workstation.menu')}</button>
  );

  if (ordersOffline) {
    return <>{menuButton}<p className="p-4 text-center text-amber-800" role="status">{t('offline.orders_unavailable')}</p></>;
  }

  return (
    <div className={onRegister ? "flex h-full flex-col overflow-y-auto p-2" : "flex h-full min-h-0 flex-col gap-3 overflow-y-auto p-3 lg:flex-row lg:overflow-hidden"}>
      {menuButton}
      {!onRegister && <>
      {/* Left Sidebar - Order Types */}
      <div className="flex min-w-0 flex-col bg-white lg:shrink-0">
      <OrderStatusSidebar settledHref="/orders/settled"
        selectedStatus={selectedStatus}
        setSelectedStatus={setSelectedStatus}
        getStatusCount={(status) => openCheckCounts[status]}
      />
      </div>

      {/* Middle Section - Order Cards */}
      <div className="flex min-w-0 flex-none flex-col lg:min-h-0 lg:flex-1">
        <div className="min-h-0 flex-1 overflow-y-auto bg-gray-50 p-4">
          <div className="min-w-0">
          <div className="mb-3 flex flex-wrap items-center gap-2">
            <select className="min-h-11 rounded border px-2" aria-label={t('checks.sort')} value={sort} onChange={e => setQueueView(e.target.value as typeof sort,mine)}>
              {['opened','table','server','amount','printed'].map(key => <option key={key} value={key}>{t('checks.'+key)}</option>)}
            </select>
            {['mine','all'].map(key => <button key={key} type="button" className={`min-h-11 rounded border px-3 ${mine === (key === 'mine') ? 'bg-blue-50' : ''}`}
              aria-pressed={mine === (key === 'mine')} onClick={() => setQueueView(sort,key === 'mine')}>{t('checks.'+key)}</button>)}
          </div>
          <BillRequestStrip serverClock={posStore.posProfile?.shift_clock} clockReceivedAt={posStore.posProfile?.shift_clock_received_at} onRequests={setBillRequests} ordersBranch={sameOwner ? ordersBranch : null} selectOrder={selectBillRequest} />
          {error ? (
            <div className="p-4 text-center">
              <p className="font-semibold text-red-600">{t('orders.failed_to_load')}</p>
              <p className="text-gray-600">{error}</p>
            </div>
          ) : orderLoading ? (
            <div className="flex items-center justify-center h-full">
              <Spinner  message={t('common.loading')} />
            </div>
          ) : orders.length === 0 ? (
            <div className="text-center mt-10">
              <p className="text-gray-500">{t('orders.no_orders_found')}</p>
            </div>
          ) : (
            // As many columns as fit, none narrower than 13rem, so every check
            // number stays readable whatever the screen and the rails beside it.
            <div className="grid grid-cols-[repeat(auto-fill,minmax(min(100%,13rem),1fr))] gap-4">
              {groupSplitChecks(orders).map(group => {
                const cards = group.map((order) => {
                const walkIn = /^\*?walk[ -]?in(?: guest)?$/i.test((order.customer_name || order.customer || '').trim());
                const customerLine = walkIn && (order.restaurant_table || order.custom_guest_label)
                  ? order.custom_guest_label : checkName(order);
                const splitBill = isSplitBill(order);
                const mergedBill = isMergedBill(order);
                const cardTotal = mergedBill
                  ? getCombinedOrderTotals(order).roundedTotal
                  : (order.rounded_total || order.grand_total || 0);

                return (
                <Card 
                  key={order.name} 
                  className={`p-0 bg-white hover:shadow-md transition-shadow flex flex-col overflow-hidden cursor-pointer ${
                    selectedOrder?.name === order.name ? 'ring-2 ring-blue-500 shadow-lg' : ''
                  } ${splitBill || mergedBill ? 'border-s-4 border-s-primary-500' : ''}`}
                  onClick={() => handleOrderClick(order)}
                >
                  <CardContent className="p-0 flex flex-col h-full">
                    <div className="p-3 bg-gray-50 border-b">
                    {/* The total drops under the reference only when both do not fit. */}
                    <div className="flex flex-wrap items-baseline justify-between gap-x-3">
                      {/* Wraps rather than an ellipsis: a touch screen has no hover tooltip. */}
                      <h3 className="min-w-0 break-words text-sm font-semibold text-gray-900" title={order.name}>
                        {order.name}
                      </h3>
                      <span className="ms-auto shrink-0 whitespace-nowrap text-sm font-semibold tabular-nums text-gray-900">
                        {formatCurrency(cardTotal, order.currency || profileCurrency)}
                      </span>
                    </div>
                    <p className="mt-1 min-w-0 break-words text-xs text-gray-500">
                      {tableAndOrderType(order)}
                    </p>
                    <div className="mt-2 flex flex-wrap items-center gap-1.5">
                      <Badge variant={checkStatus(order, billRequested(order))} className="shrink-0"><span aria-hidden="true" className="me-1 h-2 w-2 rounded-full bg-current"/>{cardStatus(order)}</Badge>
                      {renderPrintWarning(order)}
                      {mergedBill && <LinkTag icon={GitMerge}>{t('bill_merge.merged_bill')}</LinkTag>}
                      {splitBill && (
                        <LinkTag icon={GitBranch}>
                          {(order.split_total ?? 0) >= 2
                            ? t('bill_split.split_indicator', {
                                index: order.split_index ?? 0,
                                total: order.split_total ?? 0,
                              })
                            : t('bill_split.split_bill')}
                        </LinkTag>
                      )}
                    </div>

                    {mergedBill && order.custom_merged_pos_invoice && (
                      <p className="mt-2 text-xs text-primary-700">
                        {t('bill_merge.includes_bill', { invoice: order.custom_merged_pos_invoice })}
                      </p>
                    )}
                    {splitBill && order.custom_split_from && (
                      <p className="mt-2 text-xs text-primary-700">
                        {t('bill_split.split_from', { invoice: order.custom_split_from })}
                      </p>
                    )}
                    </div>

                    {/* Content section - matches MenuCard padding and structure */}
                    <div className="flex-1 p-3 flex flex-col">
                      {customerLine && <p className="min-w-0 break-words text-sm text-gray-900">{customerLine}</p>}

                      <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-xs text-gray-500">
                        <Clock className="h-3.5 w-3.5 shrink-0" />
                        {checkTimes(order,false)}
                      </div>
                      {waiterName(order, staffNames) && (
                        <p className="min-w-0 break-words text-xs text-gray-500" title={order.waiter || undefined}>
                          {waiterName(order, staffNames)}
                        </p>
                      )}
                      {order.items_preview?.length ? <div className="mt-2 text-sm text-gray-700">
                        {consolidateOrderPreviewItems(order.items_preview.filter(item => !item.is_disposable && item.qty > 0),
                          item => isSharedLine(item, order)).map((item,i) => {
                          const shared = isSharedLine(item, order);
                          const qty = formatShareQty(item.qty, shared);
                          return <div key={i} className={item.custom_is_modifier ? 'ms-3 text-xs' : ''}>
                            {item.custom_is_modifier ? '+ ' + (item.custom_modifier_prefix || '') : <bdi>{qty}×</bdi>} {item.item_name}
                            {shared && <small className="ms-1 rounded bg-gray-100 px-1"><bdi>{t('bill_split.shared_qty', {qty})}</bdi></small>}
                            {item.comment && <small className="block">{item.comment}</small>}
                          </div>;
                        })}
                      </div> : null}
                    </div>
                  </CardContent>
                </Card>
                );
              });
                if (group.length === 1) return cards[0];
                const first = group[0];
                const groupLabel = first.restaurant_table?.trim()
                  ? `${t('pos_ui.table')} ${first.restaurant_table.trim()}`
                  : orderTypeLabel(first.order_type);
                return <section key={first.name} className="col-span-full rounded-lg border p-2">
                  <h2 className="mb-2 font-semibold">{groupLabel} · {t('bill_split.check_count', {count:group.length})} · {formatCurrency(group.reduce((sum,row) => sum + getCombinedOrderTotals(row).roundedTotal,0), first.currency || profileCurrency)}</h2>
                  <div className="grid grid-cols-[repeat(auto-fill,minmax(min(100%,13rem),1fr))] gap-4">{cards}</div>
                </section>;
              })}
            </div>
          )}
          {/* Pagination Controls */}
          {!orderLoading && (
            <div className="py-4">
              <div className="flex justify-center items-center gap-x-4 max-w-screen-xl mx-auto">
                <Button
                  onClick={goToPreviousPage}
                  disabled={pagination.currentPage === 1}
                  variant="outline"
                  className='w-20'
                  size="xs"
                >
                  {t('orders.pagination.previous')}
                </Button>
                <div className="flex items-center gap-2">
                  <span className="text-sm text-muted-foreground">
                    {t('orders.pagination.page', { number: pagination.currentPage.toString() })}
                  </span>
                </div>
                <Button
                  onClick={goToNextPage}
                  disabled={!pagination.hasNextPage}
                  variant="outline"
                  className='w-20'
                  size="xs"
                >
                  {t('orders.pagination.next')}
                </Button>
              </div>
            </div>
          )}
          </div>
        </div>
      </div>

      </>}
      {/* Right Section - Order Details */}
      {(selectedOrder || onRegister) && <div className="flex min-h-96 min-w-0 flex-col rounded-lg border border-border bg-white lg:min-h-0 lg:w-[38%] order-detail-pane" style={onRegister ? {flex: 1, width: "100%"} : undefined}>
        {!onRegister && <button className="min-h-11 self-end px-3" aria-label={t('common.close')} onClick={clearSelectedOrder}><X size={18}/></button>}
        {!selectedOrder ? (
          <div className="text-center h-full flex flex-col items-center justify-center text-gray-500 p-6">
            <p className="text-lg font-medium mb-2">{t('order.select_to_view')}</p>
            <p className="text-sm">{t('orders.click_to_view')}</p>
          </div>
        ) : selectedOrderLoading ? (
          <div className="flex items-center justify-center h-full">
            <Spinner  message={t('common.loading')} />
          </div>
        ) : selectedOrderError ? (
          <div className="text-center h-full flex flex-col items-center justify-center text-red-500 p-6">
            <p className="text-lg font-medium mb-2">{t('orders.failed_to_load_details')}</p>
            <p className="text-sm">{selectedOrderError}</p>
          </div>
        ) : (
          <>
            {/* Fixed Header */}
            <div className="sticky top-0 start-0 end-0 z-20 border-b border-border bg-white px-6 py-4">
              <div className="flex items-center justify-between gap-2">
                <h2 className="min-w-0 flex-1 break-words text-lg font-semibold text-gray-900">
                  {selectedOrder.name}
                  {onRegister && posStore.posProfile?.active_business_date &&
                    <time className="block text-xs">{posStore.posProfile.active_business_date}</time>}
                </h2>
                <div className="flex shrink-0 items-center gap-2">
                  {isOrderEditable(selectedOrder.status) && (
                    <>
                      <OrderActionsMenu
                        isOpen={orderActionsMenuOpen}
                        onOpenChange={open => {
                          setOrderActionsMenuOpen(open);
                          if (open && (isSplitBill(selectedOrder) || currentMembers.length > 1)) {
                            setGroupRefreshVersion(version => version + 1);
                          }
                        }}
                        showMergeBill={canMergeBill}
                        showRecombine={canMergeBill && !!menuPlan}
                        onRecombine={() => { if (menuPlan) openRecombine(menuPlan); }}
                        onMergeBill={() => { setMergePlan(null); setShowMergeDialog(true); }}
                        showSplitBill={canSplitBill}
                        onSplitBill={() => setShowSplitDialog(true)}
                        showComplimentary={selectedOrderItems.length > 0}
                        onComplimentary={() => setCheckPrivTab('complimentary')}
                        showTaxExempt={selectedOrderItems.length > 0}
                        onTaxExempt={() => setCheckPrivTab('tax_exempt')}
                        showServiceCharge={selectedOrderItems.length > 0}
                        onServiceCharge={() => setCheckPrivTab('service_charge')}
                        showRefireKot={selectedOrderItems.length > 0}
                        onRefireKot={() => void handleRefireKot()}
                      />
                      {openMenuItems.length > 0 && (
                        <button
                          type="button"
                          data-testid="orders-open-item-btn"
                          className="inline-flex min-h-11 items-center gap-1.5 rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-xs font-medium text-amber-800 hover:bg-amber-100 focus:outline-none focus:ring-2 focus:ring-amber-500"
                          onClick={() => setOpenItemDialogOpen(true)}
                        >
                          {t('privileged_actions.open_item')}
                        </button>
                      )}
                      <button
                        type="button"
                        className="inline-flex items-center justify-center rounded-md p-2 bg-gray-100 hover:bg-gray-200 text-gray-700 focus:outline-none focus:ring-2 focus:ring-blue-500"
                        aria-label={t('orders.edit_order')}
                        onClick={handleEditOrder}
                        disabled={editLoading}
                      >
                        <Pencil className="w-4 h-4" />
                        {editLoading && <span className="ms-2 text-xs">{t('common.loading')}</span>}
                      </button>
                      {canCancelInvoice && (
                        <button
                          type="button"
                          className="inline-flex items-center justify-center rounded-md p-2 bg-gray-100 hover:bg-gray-200 text-red-600 focus:outline-none focus:ring-2 focus:ring-red-500"
                          aria-label={t('orders.cancel_order')}
                          onClick={openCancelDialog}
                        >
                          <X className="w-4 h-4" />
                        </button>
                      )}
                    </>
                  )}
                  <Badge variant={checkStatus(selectedOrder, billRequested(selectedOrder))}>
                    <span aria-hidden="true" className="me-1 h-2 w-2 rounded-full bg-current"/>
                    {detailStatus}
                  </Badge>
                </div>
              </div>
              {/* Print state, then split/merge links, on their own row so the check number keeps its line. */}
              <div className="mt-2 flex flex-wrap items-center gap-2">
                {detailPrintState !== detailStatus && <Badge variant="outline">{detailPrintState}</Badge>}
                {(selectedOrder.split_total ?? 0) >= 2 || isSplitBill(selectedOrder) ? (
                  <LinkTag icon={GitBranch}>
                    {(selectedOrder.split_total ?? 0) >= 2
                      ? t('bill_split.split_indicator', {
                          index: selectedOrder.split_index ?? 0,
                          total: selectedOrder.split_total ?? 0,
                        })
                      : t('bill_split.split_bill')}
                  </LinkTag>
                ) : null}
                {isMergedBill(selectedOrder) ? (
                  <LinkTag icon={GitMerge}>
                    {t('bill_merge.merged_bill')}
                  </LinkTag>
                ) : null}
              </div>
              <SplitGroupPanel
                key={`${selectedOrder.name}:${refreshKey}`}
                refreshVersion={groupRefreshVersion}
                onGroupChange={onGroupChange}
                onRecombine={canMergeBill ? openRecombine : undefined}
                invoiceName={selectedOrder.name}
                currency={selectedOrderCurrency}
                onOpenInvoice={openRelatedInvoice}
              />

            </div>
            {/* Cancel Order Dialog */}
            <Dialog open={cancelDialogOpen} onOpenChange={setCancelDialogOpen}>
              <DialogContent>
                <DialogHeader>
                  <DialogTitle>{t('order.cancel_order')}</DialogTitle>
                  <DialogDescription>
                    {voidReasons.length > 0
                      ? t('errors.choose_void_reason')
                      : t('errors.enter_cancel_reason')}
                  </DialogDescription>
                </DialogHeader>
                <div className="px-6 mb-3 space-y-3">
                {voidReasons.length > 0 ? (
                  <>
                    <Select
                      value={voidChoice}
                      onValueChange={setVoidChoice}
                      placeholder={t('order.select_void_reason')}
                      disabled={cancelLoading}
                      autoFocus
                    >
                      {voidReasons.map((reason) => (
                        <SelectItem key={reason} value={reason}>{reason}</SelectItem>
                      ))}
                      <SelectItem value={OTHER_VOID_REASON}>{t('order.void_reason_other')}</SelectItem>
                    </Select>
                    {voidChoice === OTHER_VOID_REASON && (
                      <Textarea
                        placeholder={t('order.enter_cancel_reason')}
                        value={otherNote}
                        onChange={e => setOtherNote(e.target.value)}
                        disabled={cancelLoading}
                      />
                    )}
                  </>
                ) : (
                <Textarea
                  placeholder={t('order.enter_cancel_reason')}
                  value={cancelReason}
                  onChange={e => setCancelReason(e.target.value)}
                  disabled={cancelLoading}
                  autoFocus
                />
                )}
                </div>
                <DialogFooter>
                  <Button variant="outline" onClick={() => setCancelDialogOpen(false)} disabled={cancelLoading}>
                    {t('common.cancel')}
                  </Button>
                  <Button variant="danger" onClick={() => void handleCancelOrder()} disabled={cancelLoading}>
                    {cancelLoading ? t('common.cancelling') : t('common.confirm_cancel')}
                  </Button>
                </DialogFooter>
              </DialogContent>
            </Dialog>
            {/* Scrollable Content Area */}
            <div className="min-h-0 flex-1 overflow-y-auto p-4">
              <div data-testid="check-meta" className="mb-3">
                <div className="grid grid-cols-2 gap-2">
                  {/* First column: check name, open time and order type */}
                  <div className="min-w-0 space-y-1">
                    <div className="flex min-w-0 items-center gap-3 text-sm">
                      <User className="w-4 h-4 shrink-0 text-gray-500" />
                      <span className="min-w-0 break-words text-gray-900 font-medium">{checkName(selectedOrder)}</span>
                    </div>
                    <div className="flex items-center gap-3 text-sm">
                      <Clock className="w-4 h-4 shrink-0 text-gray-500" />
                      {checkTimes(selectedOrder)}
                    </div>
                    <div className="flex min-w-0 items-center gap-3 text-sm">
                      <Utensils className="w-4 h-4 shrink-0 text-gray-500" />
                      <span className="min-w-0 break-words text-gray-600">{orderTypeLabel(selectedOrder.order_type)}</span>
                    </div>
                  </div>
                  {/* Second column: waiter, table and covers */}
                  <div className="min-w-0 space-y-1">
                    {waiterName(selectedOrder, staffNames) && (
                      <div className="flex min-w-0 items-start gap-3 text-sm">
                        <UserCheck className="mt-0.5 w-4 h-4 shrink-0 text-gray-500" />
                        <div className="min-w-0">
                          <p className="break-words text-gray-600">{waiterName(selectedOrder, staffNames)}</p>
                          {/* The user id as text: a touch screen cannot hover for it. */}
                          {selectedOrder.waiter && selectedOrder.waiter !== waiterName(selectedOrder, staffNames) && (
                            <p className="break-all text-xs text-gray-400">{selectedOrder.waiter}</p>
                          )}
                        </div>
                      </div>
                    )}
                    {selectedOrder.restaurant_table && (
                      <div className="flex items-center gap-3 text-sm">
                        <Receipt className="w-4 h-4 shrink-0 text-gray-500" />
                        <span className="text-gray-600">{getOrderTableLabel(selectedOrder)}</span>
                      </div>
                    )}
                    {coversLabel(selectedOrder) && (
                      <div className="flex items-center gap-3 text-sm">
                        <Users className="w-4 h-4 shrink-0 text-gray-500" />
                        <span className="text-gray-600">{coversLabel(selectedOrder)}</span>
                      </div>
                    )}
                  </div>
                </div>
              </div>

              {/* Order Items */}
              <div className="mb-6">
                <h3 className="text-lg font-semibold text-gray-900 mb-4">{t('order.items_title')}</h3>
                <div className="space-y-3">
                  {/* qty === 0 rows are a fully-reduced item kept server-side
                      (zeroed, not deleted -- see ury_pos_invoice_qty_reduction's
                      full-removal note) and must stay hidden here. */}
                  {selectedOrderItems.filter((item) => !item.is_disposable && item.qty > 0).map((item, index) => {
                    const discountPercentage = item.rate < item.price_list_rate
                      ? Math.round(((item.price_list_rate - item.rate) / item.price_list_rate) * 100)
                      : null;
                    const shared = isSharedLine(item, selectedOrder);
                    const displayQty = formatShareQty(item.qty, shared);
                    const isModifierRow = Number(item.custom_is_modifier || 0) === 1;
                    const canReduceQty =
                      !isModifierRow &&
                      String(selectedOrder.invoice_printed) === '1' &&
                      isOrderEditable(selectedOrder.status) &&
                      !isMergedBill(selectedOrder) &&
                      item.qty > 0;
                    const isReducingThisItem = reducingItemKey === item.name;

                    const lineDiscountInfo = selectedOrderDiscounts?.line_discounts?.find(
                      (ld) => ld.row === item.name,
                    );
                    const lineDiscountTotal =
                      lineDiscountInfo?.line_discount_total ??
                      (item.price_list_rate > item.rate
                        ? Math.max(0, (item.price_list_rate - item.rate) * item.qty)
                        : 0);

                    return (
                      <div
                        key={index}
                        className={
                          isModifierRow
                            ? 'ms-4 ps-3 pe-1 py-1.5 border-b border-s-2 border-gray-100 border-s-blue-200 bg-gray-50/70 rounded-e text-xs'
                            : 'py-2 border-b border-gray-100'
                        }
                      >
                        {item.custom_course && !isModifierRow && <h4 className="text-xs font-semibold">{item.custom_course}</h4>}
                        <div className="flex justify-between items-start gap-3">
                          <div className="flex-1">
                            <div className="flex items-center gap-2">
                              <p className={isModifierRow ? 'break-words text-xs font-medium text-gray-700' : 'break-words text-sm font-medium text-gray-900'}>
                                {isModifierRow
                                  ? `+ ${item.custom_modifier_prefix ? `${item.custom_modifier_prefix} ` : ''}${item.item_name}`
                                  : item.item_name}
                              </p>
                              {shared && <Badge><bdi>{t('bill_split.shared_qty', {qty:displayQty})}</bdi></Badge>}
                              {item.custom_seat_no ? <Badge>{t('floor.seat_short', {seat: item.custom_seat_no})}</Badge> : null}
                              {discountPercentage !== null && (
                                <Badge className="shrink-0 bg-emerald-50 text-emerald-700 border-emerald-200 hover:bg-emerald-50 text-xs">
                                  -{discountPercentage}%
                                </Badge>
                              )}
                            </div>
                            {item.comment && <p className="text-xs text-gray-600">{item.comment}</p>}
                            <div className="flex items-center gap-2 mt-0.5">
                              {canReduceQty && (
                                <>
                                  <button
                                    type="button"
                                    onClick={() => handleReduceItemQty(item)}
                                    disabled={isReducingThisItem}
                                    aria-label={t('orders.reduce_item_qty', { item: item.item_name })}
                                    className="flex items-center justify-center w-5 h-5 rounded-full border border-gray-300 text-gray-600 hover:bg-gray-100 disabled:opacity-50 disabled:cursor-not-allowed"
                                  >
                                    {isReducingThisItem ? (
                                      <Spinner className="w-3 h-3" hideMessage message="" />
                                    ) : (
                                      <Minus className="w-3 h-3" />
                                    )}
                                  </button>
                                  {(!onRegister || enabledKeys.includes('void')) && <button
                                    type="button"
                                    onClick={() => setVoidDialogItem(item)}
                                    disabled={isReducingThisItem}
                                    aria-label={`${t('void_return.confirm_void')} ${item.item_name}`}
                                    className="text-xs font-medium text-red-700 hover:underline px-1.5 py-0.5 rounded border border-red-200 bg-red-50 disabled:opacity-50"
                                  >
                                    {t('void_return.confirm_void')}
                                  </button>}
                                </>
                              )}
                              <p className="text-xs text-gray-500">{t('orders.qty_label', { qty: Number.isInteger(item.qty) ? item.qty : '\u2066' + displayQty + '\u2069' })}</p>
                            </div>
                          </div>
                          <div className="shrink-0 text-end tabular-nums">
                            <p className="text-sm font-semibold text-gray-900">
                              {checkMoney(item.amount)}
                            </p>
                            {isOrderEditable(selectedOrder.status) && !isMergedBill(selectedOrder) && (
                              <button
                                type="button"
                                onClick={() => setPriceOverrideItem(item)}
                                className="mt-0.5 text-xs font-medium text-blue-600 hover:underline"
                              >
                                {t('privileged_actions.price_override')}
                              </button>
                            )}
                          </div>
                        </div>
                        {lineDiscountTotal > 0 && (
                          <div
                            data-testid="line-discount-row"
                            className="mt-1 ps-3 flex items-center justify-between gap-2 text-xs text-emerald-700"
                          >
                            <span className="truncate">
                              {t('payment.discount')}
                              {lineDiscountInfo?.discount_percentage
                                ? ` ${lineDiscountInfo.discount_percentage}%`
                                : discountPercentage !== null
                                  ? ` ${discountPercentage}%`
                                  : ''}
                              {lineDiscountInfo?.reason ? ` · ${lineDiscountInfo.reason}` : ''}
                            </span>
                            <span className="shrink-0 font-medium tabular-nums">
                              −{checkMoney(lineDiscountTotal)}
                            </span>
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              </div>

              <MergedBillPanel
                key={refreshKey}
                order={selectedOrder}
                currency={selectedOrderCurrency}
                onOpenSecondary={openSecondaryInvoice}
              />

              {/* Check-level Discount Line (shown before Taxes & Charges with reason) */}
              {((selectedOrder.discount_amount ?? 0) > 0 ||
                (selectedOrder.additional_discount_percentage ?? 0) > 0 ||
                (selectedOrderDiscounts?.discount_amount ?? 0) > 0) && (
                <div className="mb-6" data-testid="check-discount-row">
                  <div className="flex items-start justify-between gap-3 rounded-lg border border-emerald-200 bg-emerald-50/70 px-3 py-2.5">
                    <div className="min-w-0 flex-1">
                      <p className="text-sm font-semibold text-emerald-900">
                        {t('payment.discount')}
                        {(selectedOrderDiscounts?.additional_discount_percentage || selectedOrder.additional_discount_percentage || 0) > 0
                          ? ` (${selectedOrderDiscounts?.additional_discount_percentage || selectedOrder.additional_discount_percentage}%)`
                          : ''}
                        {(selectedOrderDiscounts?.coupon_code || selectedOrder.coupon_code)
                          ? ` · ${selectedOrderDiscounts?.coupon_code || selectedOrder.coupon_code}`
                          : ''}
                      </p>
                      {(selectedOrderDiscounts?.reason_description || selectedOrderDiscounts?.reason) && (
                        <p className="text-xs text-emerald-700">
                          {selectedOrderDiscounts.reason_description || selectedOrderDiscounts.reason}
                          {selectedOrderDiscounts.note ? ` — ${selectedOrderDiscounts.note}` : ''}
                        </p>
                      )}
                    </div>
                    <div className="flex shrink-0 items-center gap-2">
                      <span className="text-sm font-bold text-emerald-900 tabular-nums">
                        −{checkMoney(selectedOrderDiscounts?.discount_amount || selectedOrder.discount_amount || 0)}
                      </span>
                      {isOrderEditable(selectedOrder.status) && (
                        <Button
                          type="button"
                          variant="ghost"
                          size="sm"
                          className="h-7 px-2 text-xs text-rose-700 hover:bg-rose-50 hover:text-rose-800"
                          onClick={() => setShowDiscountPanel(true)}
                        >
                          {t('discount.edit_or_remove')}
                        </Button>
                      )}
                    </div>
                  </div>
                </div>
              )}

              {/* Structured Financial Breakdown: Net -> Discount -> Service Charge -> Tax -> Total */}
              {(() => {
                const { serviceChargeRows, taxRows, tipRows } = classifyInvoiceTaxes(selectedOrderTaxes);
                const subtotalVal = selectedOrder.total || selectedOrder.net_total || 0;
                const discountVal = Number(selectedOrder.discount_amount || 0);
                const isScWaived = Number(selectedOrder.custom_service_charge_waived || 0) === 1;
                const editable = isOrderEditable(selectedOrder.status);
                const hasBreakdown =
                  subtotalVal > 0 ||
                  discountVal > 0 ||
                  serviceChargeRows.length > 0 ||
                  taxRows.length > 0 ||
                  tipRows.length > 0 ||
                  isScWaived;
                if (!hasBreakdown) return null;
                return (
                  <div className="mb-6 rounded-lg border border-gray-200 bg-gray-50/70 p-3.5 space-y-2">
                    <h3 className="text-sm font-semibold text-gray-900">{t('order.taxes_charges')}</h3>
                    <div className="space-y-1.5 text-sm">
                      <div className="flex items-center justify-between gap-2 text-gray-700">
                        <span>{t('privileged_actions.sc_summary_net')}</span>
                        <span className="tabular-nums font-medium">
                          {checkMoney(subtotalVal)}
                        </span>
                      </div>
                      {discountVal > 0 && (
                        <div className="flex items-center justify-between gap-2 text-emerald-700">
                          <span>
                            {t('privileged_actions.sc_summary_discount')}
                            {Number(selectedOrder.additional_discount_percentage || 0) > 0
                              ? ` (${selectedOrder.additional_discount_percentage}%)`
                              : ''}
                          </span>
                          <span className="tabular-nums font-medium">
                            -{checkMoney(discountVal)}
                          </span>
                        </div>
                      )}
                      {serviceChargeRows.map((sc, index) => (
                        <div key={`sc-${index}`} className="flex items-center justify-between gap-2">
                          {editable ? (
                            <button
                              type="button"
                              onClick={() => setCheckPrivTab('service_charge')}
                              className="min-h-11 inline-flex items-center gap-1.5 text-start text-sm font-medium text-blue-700 hover:underline"
                            >
                              <span>{sc.description}</span>
                              {Number(sc.tax_rate || 0) > 0 && !String(sc.description || '').includes('%') && (
                                <span className="rounded bg-blue-50 px-1.5 py-0.5 text-xs text-blue-700">
                                  {sc.tax_rate}%
                                </span>
                              )}
                            </button>
                          ) : (
                            <span className="text-gray-700">{sc.description}</span>
                          )}
                          <span className="tabular-nums font-medium text-gray-900">
                            {checkMoney(sc.tax_amount ?? sc.rate)}
                          </span>
                        </div>
                      ))}
                      {isScWaived && serviceChargeRows.length === 0 && (
                        <div className="flex items-center justify-between gap-2">
                          {editable ? (
                            <button
                              type="button"
                              onClick={() => setCheckPrivTab('service_charge')}
                              className="min-h-11 inline-flex items-center gap-1.5 text-start text-sm text-rose-700 hover:underline"
                            >
                              <span>{t('privileged_actions.service_charge')}</span>
                              <span className="rounded bg-rose-50 px-1.5 py-0.5 text-xs font-medium text-rose-700">
                                {t('privileged_actions.sc_waived_badge')}
                              </span>
                            </button>
                          ) : (
                            <span className="text-rose-700">
                              {t('privileged_actions.service_charge')} ({t('privileged_actions.sc_waived_badge')})
                            </span>
                          )}
                          <span className="tabular-nums text-gray-500">
                            {checkMoney(0)}
                          </span>
                        </div>
                      )}
                      {taxRows.map((tax, index) => (
                        <div key={`tax-${index}`} className="flex items-center justify-between gap-2 text-gray-600">
                          <span className="min-w-0 break-words">{tax.description}</span>
                          <span className="shrink-0 tabular-nums font-medium text-gray-900">
                            {checkMoney(tax.tax_amount ?? tax.rate)}
                          </span>
                        </div>
                      ))}
                      {tipRows.map((tip, index) => (
                        <div key={`tip-${index}`} className="flex items-center justify-between gap-2 text-gray-600">
                          <span className="min-w-0 break-words">{tip.description}</span>
                          <span className="shrink-0 tabular-nums font-medium text-gray-900">
                            {checkMoney(tip.tax_amount ?? tip.rate)}
                          </span>
                        </div>
                      ))}
                    </div>
                  </div>
                );
              })()}

              {/* Settled / Recorded Payments (reference_no & FX tender details) */}
              {selectedOrder.payments && selectedOrder.payments.some((p) => Number(p.amount) > 0) && (
                <div className="mb-6" data-testid="order-payments-summary">
                  <h3 className="text-lg font-semibold text-gray-900 mb-3">{t('payment.payment_methods')}</h3>
                  <div className="space-y-2">
                    {selectedOrder.payments
                      .filter((p) => Number(p.amount) > 0)
                      .map((p, index) => (
                        <div key={`${p.mode_of_payment}-${index}`} className="flex justify-between items-start gap-2 py-1 border-b border-gray-100 text-sm">
                          <div className="min-w-0">
                            <div className="font-medium text-gray-900">{p.mode_of_payment}</div>
                            {p.custom_tender_currency && Number(p.custom_tender_amount) > 0 && (
                              <div className="text-xs text-blue-700 tabular-nums">
                                {checkMoney(Number(p.custom_tender_amount), p.custom_tender_currency)}
                                {Number(p.custom_exchange_rate) > 0 ? ` @ ${p.custom_exchange_rate}` : ''}
                              </div>
                            )}
                            {p.reference_no && (
                              <div className="text-xs text-gray-600 break-all">
                                {t('payment.reference_label', { ref: p.reference_no })}
                                {p.reference_date ? ` · ${p.reference_date}` : ''}
                              </div>
                            )}
                          </div>
                          <span className="font-semibold text-gray-900 shrink-0 tabular-nums">
                            {checkMoney(Number(p.amount))}
                          </span>
                        </div>
                      ))}
                  </div>
                </div>
              )}
            </div>

            {/* Sticky Bottom Section: Print | Split | Settle | Total */}
            <div className="border-t border-border p-6 bg-gray-50 sticky bottom-0 start-0 end-0 z-10">
              <div className="flex flex-wrap items-center gap-3 w-full">
                {/* Print Bill / Receipt Button */}
                <Button
                  variant="outline"
                  className="min-h-11 shrink-0 gap-2"
                  onClick={() => void handlePrintOrder()}
                  disabled={isPrinting}
                >
                  {isPrinting ? <Spinner className="w-5 h-5" hideMessage  message={t('common.loading')} /> : <Printer className="w-5 h-5" />}
                  {openInvoice ? printLabel : t(displayedRetry ? 'order.retry_copy' : 'order.print_receipt')}
                </Button>
                {/* Open-Check Discount Key (Simphony/SAP: sits on the open check, not in PaymentDialog) */}
                {isOrderEditable(selectedOrder.status) && (!onRegister || enabledKeys.includes('discount')) && (
                  <Button
                    type="button"
                    variant="outline"
                    data-testid="open-check-discount-btn"
                    className="min-h-11 shrink-0 gap-1.5"
                    onClick={() => setShowDiscountPanel(true)}
                  >
                    <Percent className="w-4 h-4" />
                    {t('discount.key_label')}
                  </Button>
                )}
                {isOrderEditable(selectedOrder.status) && canSplitBill && (
                  <Button
                    variant="outline"
                    className="min-h-11"
                    onClick={() => setShowSplitDialog(true)}
                  >
                    {t('bill_split.split_bill')}
                  </Button>
                )}
                {/* Payment Button - Only show for Draft, Unbilled, and Recently Paid orders */}
                {isOrderEditable(selectedOrder.status) && (
                  <Button
                    className="min-h-11 flex-1"
                    onClick={() => setShowPaymentDialog(true)}
                  >
                    {t('order.settle_bill')}
                  </Button>
                )}
                {(selectedOrder.status === 'Paid' ||
                  selectedOrder.status === 'Recently Paid' ||
                  selectedOrder.status === 'Consolidated') &&
                  Number(selectedOrder.is_return || 0) !== 1 &&
                  Number(selectedOrder.grand_total || 0) >= 0 &&
                  !isMergedBill(selectedOrder) && (
                    <>
                      <Button
                        type="button"
                        variant="outline"
                        className="min-h-11 shrink-0"
                        onClick={() => setShowReturnDialog(true)}
                      >
                        {t('void_return.return_refund_action')}
                      </Button>
                      {selectedOrder.status !== 'Consolidated' && (
                        <Button
                          type="button"
                          variant="outline"
                          className="min-h-11 shrink-0"
                          onClick={() => setShowReopenDialog(true)}
                        >
                          {t('void_return.reopen_adjust_action')}
                        </Button>
                      )}
                    </>
                  )}
                {/* Total */}
                <span className="ms-auto text-2xl font-bold text-gray-900 whitespace-nowrap tabular-nums">
                  {isMergedBill(selectedOrder) ? (
                    <span className="flex flex-col items-end leading-tight">
                      <span className="text-xs font-medium text-gray-500">{t('bill_merge.combined_total')}</span>
                      <span>{checkMoney(selectedOrderTotals.roundedTotal)}</span>
                    </span>
                  ) : (
                    checkMoney(selectedOrder.rounded_total || selectedOrder.grand_total || 0)
                  )}
                </span>
              </div>
            </div>
          </>
        )}
      </div>}
      {showPaymentDialog && selectedOrder && (
        <PaymentDialog
          order={selectedOrder}
          onBillPrinted={onBillPrinted}
          onClose={() => setShowPaymentDialog(false)}
          grandTotal={selectedOrderTotals.grandTotal}
          roundedTotal={selectedOrderTotals.roundedTotal}
          invoice={selectedOrder.name}
          customer={selectedOrder.customer}
          posProfile={posStore.posProfile?.name || ''}
          table={selectedOrder.restaurant_table || null}
          tableLabel={getOrderTableLabel(selectedOrder)}
          cashier={posStore.posProfile?.cashier || ''}
          owner={posStore.posProfile?.cashier || ''}
          fetchOrders={fetchOrders}
          clearSelectedOrder={clearSelectedOrder}
          discountPercentage={selectedOrderDiscounts?.additional_discount_percentage ?? selectedOrder.additional_discount_percentage}
          discountAmount={selectedOrderDiscounts?.discount_amount ?? selectedOrder.discount_amount}
          lineDiscountTotal={
            selectedOrderDiscounts?.line_discounts?.reduce((sum, ld) => sum + (ld.line_discount_total || 0), 0) ??
            selectedOrderItems
              .filter((item) => !item.is_disposable && item.qty > 0 && item.price_list_rate > item.rate)
              .reduce((sum, item) => sum + Math.max(0, (item.price_list_rate - item.rate) * item.qty), 0)
          }
          discountReason={
            selectedOrderDiscounts?.reason_description ||
            selectedOrderDiscounts?.reason ||
            selectedOrderDiscounts?.line_discounts?.find((ld) => ld.reason)?.reason ||
            null
          }
          discountNote={selectedOrderDiscounts?.note || null}
          couponCode={selectedOrderDiscounts?.coupon_code || selectedOrder.coupon_code || null}
        />
      )}
      {showDiscountPanel && selectedOrder && (
        <DiscountPanel
          open={showDiscountPanel}
          invoice={selectedOrder.name}
          posProfile={posStore.posProfile?.name || ''}
          items={selectedOrderItems}
          currency={posStore.posProfile?.currency || posStore.currency}
          existingDiscounts={selectedOrderDiscounts}
          onClose={() => setShowDiscountPanel(false)}
          onApplied={async (summary) => {
            const updatedOrder: POSInvoice = {
              ...selectedOrder,
              grand_total: summary.grand_total,
              rounded_total: summary.rounded_total,
              net_total: summary.net_total,
              total_taxes_and_charges: summary.tax_total,
              discount_amount: summary.header_discount_amount,
              additional_discount_percentage: summary.additional_discount_percentage ?? (summary.effective_percent > 0 && !summary.header_discount_amount ? summary.effective_percent : (summary.claim?.percent ?? 0)),
              coupon_code: summary.coupon_code,
            };
            await fetchOrders();
            await selectOrder(updatedOrder);
          }}
        />
      )}
      {selectedOrder && (
        <BillMergeDialog
          open={showMergeDialog}
          mode={mergePlan ? 'recombine' : 'merge'}
          primaryPrinted={Number(selectedOrder.invoice_printed) === 1 && (!mergePlan || mergePlan.primary === selectedOrder.name)}
          loadSiblings={mergePlan || currentMembers.length || isSplitBill(selectedOrder) ? loadSplitSiblings : undefined}
          table={selectedOrder.restaurant_table}
          orderType={selectedOrder.order_type}
          onOpenChange={setShowMergeDialog}
          invoiceName={mergePlan?.primary || selectedOrder.name}
          posProfile={posStore.posProfile?.name || selectedOrder.pos_profile || ''}
          currency={selectedOrderCurrency}
          onConfirm={handleMergeBill}
        />
      )}
      {selectedOrder && (
        <BillSplitDialog
          open={showSplitDialog}
          onOpenChange={setShowSplitDialog}
          invoiceName={selectedOrder.name}
          items={selectedOrderItems}
          checkTotal={selectedOrder.rounded_total || selectedOrder.grand_total}
          sourceGuestLabel={selectedOrder.custom_guest_label || undefined}
          currency={selectedOrderCurrency}
          sourceCustomer={
            selectedOrder.customer
              ? { id: selectedOrder.customer, name: selectedOrder.customer_name || selectedOrder.customer, phone: selectedOrder.mobile_number }
              : null
          }
          onConfirm={handleSplitBill}
          onConfirmMulti={handleSplitChecks}
        />
      )}
      {pendingVoidApproval && (
        <ManagerApproval
          open
          posProfile={pendingVoidApproval.order.pos_profile || posStore.posProfile?.name || ''}
          privilege="void_sent_item"
          title={t('manager_approval.void_sent_item_title')}
          summaryLines={[
            t('manager_approval.void_sent_line', {
              item: pendingVoidApproval.item.item_name,
              from: pendingVoidApproval.item.qty,
              to: pendingVoidApproval.newQty,
            }),
            t('manager_approval.amount_line', {
              amount: formatCurrency(
                pendingVoidApproval.displayAmount,
                pendingVoidApproval.order.currency || profileCurrency,
              ),
            }),
            t('manager_approval.check_line', { check: pendingVoidApproval.order.name }),
          ]}
          reference={{ doctype: 'POS Invoice', name: pendingVoidApproval.order.name }}
          claim={pendingVoidApproval.claim}
          amount={pendingVoidApproval.approvalAmount}
          onApproved={(res) => void handleVoidApprovalGranted(res)}
          onCancel={() => setPendingVoidApproval(null)}
        />
      )}
      {pendingCancelApproval && (
        <ManagerApproval
          open
          posProfile={pendingCancelApproval.order.pos_profile || posStore.posProfile?.name || ''}
          privilege="cancel_check"
          title={t('order.cancel_order')}
          summaryLines={[
            `${pendingCancelApproval.order.name} · ${formatCurrency(
              pendingCancelApproval.order.grand_total,
              pendingCancelApproval.order.currency || profileCurrency,
            )}`,
            `${t('void_return.reason_label')}: ${pendingCancelApproval.reason}${pendingCancelApproval.note ? ` — ${pendingCancelApproval.note}` : ''}`,
          ]}
          reference={{ doctype: 'POS Invoice', name: pendingCancelApproval.order.name }}
          claim={pendingCancelApproval.claim}
          amount={pendingCancelApproval.amount}
          requireReason={false}
          onApproved={(res) => void handleCancelApprovalGranted(res)}
          onCancel={() => setPendingCancelApproval(null)}
        />
      )}
      {selectedOrder && voidDialogItem && (
        <VoidItemDialog
          open
          posProfile={selectedOrder.pos_profile || posStore.posProfile?.name || ''}
          invoiceId={selectedOrder.name}
          currency={selectedOrderCurrency || profileCurrency}
          item={voidDialogItem}
          orderItems={selectedOrderItems}
          onCompleted={(result) => {
            setVoidDialogItem(null);
            showToast.success(qtyReductionMessage(voidDialogItem.item_name, result.new_qty, result.cancel_kot_names));
            void selectOrder(selectedOrder);
          }}
          onClose={() => setVoidDialogItem(null)}
        />
      )}
      {selectedOrder && showReturnDialog && (
        <ReturnCheckDialog
          open={showReturnDialog}
          invoiceId={selectedOrder.name}
          originalPosProfile={selectedOrder.pos_profile}
          onCompleted={async (res) => {
            setShowReturnDialog(false);
            showToast.success(
              t('void_return.return_success', {
                return_invoice: res.return_invoice,
                amount: formatMoneyAmount(res.refund_total, res.currency),
              }),
            );
            if (posStore.posProfile && res.return_invoice) {
              try {
                await printOrder({
                  orderId: res.return_invoice,
                  posProfile: posStore.posProfile,
                  printFormat: resolvePrintFormat({}, posStore.posProfile.print_format),
                  skipStatusUpdate: true,
                });
              } catch (err: any) {
                showToast.error(
                  t('payment.receipt_print_failed', { reason: err?.message || String(err) }),
                );
              }
            }
            fetchOrders();
          }}
          onClose={() => setShowReturnDialog(false)}
        />
      )}
      {selectedOrder && showReopenDialog && (
        <ReopenAdjustCheckDialog
          open={showReopenDialog}
          bill={{
            name: selectedOrder.name,
            pos_profile: selectedOrder.pos_profile || posStore.posProfile?.name || '',
            currency: selectedOrderCurrency || profileCurrency,
            grand_total: selectedOrder.grand_total,
            rounded_total: selectedOrder.rounded_total,
            efris_irn: selectedOrder.efris_irn ?? null,
            efris_status: selectedOrder.efris_status ?? null,
            items: selectedOrderItems.map((it) => ({
              item_name: it.item_name,
              qty: it.qty,
              amount: it.amount,
            })),
            payments: (selectedOrder.payments || []).map((p) => ({
              mode_of_payment: p.mode_of_payment,
              amount: p.amount,
            })),
          }}
          availableModes={posStore.paymentModes}
          onCompleted={(res) => {
            setShowReopenDialog(false);
            const target =
              res.action === 'adjust_closed_check'
                ? res.replacement_invoice
                : res.reopened_invoice;
            showToast.success(
              t('void_return.reopen_success', {
                replacement: target,
                reversal: res.reversal_return,
              }),
            );
            fetchOrders();
            // The copy is a new open bill: show it, so that nobody enters the order again and leaves the copy behind.
            if (res.action === 'reopen_closed_check') void showReopenedCheck(target);
          }}
          onClose={() => setShowReopenDialog(false)}
        />
      )}
      {selectedOrder && priceOverrideItem && (
        <PriceOverrideDialog
          open
          onOpenChange={(next) => !next && setPriceOverrideItem(null)}
          mode="override"
          posProfile={posStore.posProfile?.name || ''}
          invoiceName={selectedOrder.name}
          itemRowName={priceOverrideItem.name}
          itemName={priceOverrideItem.item_name}
          currentRate={priceOverrideItem.rate}
          currency={selectedOrderCurrency}
          onSuccess={async () => {
            await fetchOrders();
            await selectOrder(selectedOrder);
          }}
        />
      )}
      {selectedOrder && openItemDialogOpen && openMenuItems.length > 0 && (
        <PriceOverrideDialog
          open
          onOpenChange={setOpenItemDialogOpen}
          mode="open_item"
          posProfile={posStore.posProfile?.name || ''}
          invoiceName={selectedOrder.name}
          itemCode={openMenuItems[0].item}
          itemName={openMenuItems[0].item_name}
          currentRate={0}
          currency={selectedOrderCurrency}
          openItems={openMenuItems}
          onSuccess={async () => {
            await fetchOrders();
            await selectOrder(selectedOrder);
          }}
        />
      )}
      {selectedOrder && checkPrivTab && (
        <CheckPrivilegedDialog
          open
          onOpenChange={(next) => !next && setCheckPrivTab(null)}
          initialTab={checkPrivTab}
          posProfile={posStore.posProfile?.name || ''}
          company={posStore.posProfile?.company || ''}
          invoiceName={selectedOrder.name}
          currency={selectedOrderCurrency}
          isTaxExempt={Number(selectedOrder.custom_tax_exempt || 0) === 1}
          isServiceChargeWaived={Number(selectedOrder.custom_service_charge_waived || 0) === 1}
          onSuccess={async () => {
            await fetchOrders();
            await selectOrder(selectedOrder);
          }}
        />
      )}
      {bill.dialog && <ManagerApproval {...bill.dialog} />}
      {pendingOrderApproval && (
        <ManagerApproval
          open
          posProfile={posStore.posProfile?.name || ''}
          privilege={pendingOrderApproval.privilege}
          title={pendingOrderApproval.title}
          summaryLines={pendingOrderApproval.summaryLines}
          reference={{ doctype: 'POS Invoice', name: pendingOrderApproval.referenceName }}
          claim={pendingOrderApproval.claim}
          requireReason={pendingOrderApproval.requireReason}
          onApproved={(res) => {
            const pending = pendingOrderApproval;
            setPendingOrderApproval(null);
            void pending.retry(res);
          }}
          onCancel={() => {
            pendingOrderApproval.discard?.();
            setPendingOrderApproval(null);
          }}
        />
      )}
    </div>
  );
};
