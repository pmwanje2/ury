import { extractAuthChallenge, isReasonRequiredError } from '../../lib/privileged-actions-api';
import ManagerApproval, { type ManagerApprovalProps, type ManagerApprovalResult } from '../../components/ManagerApproval';
import { isAuthRequiredError, overrideActionErrorMessage } from '../../lib/override-api';
import { coversLimit } from '@ury/core/covers';
import { qtyReductionMessage } from '../../lib/qty-reduction-message';
import { useEffect, useMemo, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { ChevronLeft, ClipboardList, Loader2, UtensilsCrossed } from 'lucide-react';
import { Button, ConfirmDialog, Spinner, cn, showToast } from '@ury/ui';
import { formatCurrency, parseFrappeError as refusalMessage } from '@ury/core';
import { usePOSStore } from '../../store/pos-store';
import { useRootStore, RootState } from '../../store/root-store';
import {
  captainTransfer,
  reprintKot,
  splitBill,
  splitCheckMulti,
  syncOrder,
  SyncOrderRequest,
  tableTransfer,
  reduceOrderItemQty,
  isOrderTypeNotAllowedError,
  isLastItemCannotBeRemovedError,
} from '../../lib/order-api';
import { parseFrappeError } from '../../lib/pos-opening-api';
import { useBillPrint, useBillLabel } from '../../lib/use-bill-print';
import { useOnline } from '../../offline/use-online';
import { submitOrderOfflineAware } from '../../offline/cashier';
import { createOfflinePeerSync } from '../../offline/peer-sync';
import SplitInvoiceDetails from '../components/SplitInvoiceDetails';
import { type SplitMove, loadSplitSiblings, type SplitGroupInvoice, resolvePrintFormat } from '../../lib/invoice-api';
import { getVacantTablesForBranch, Table } from '../../lib/table-api';
import { DINE_IN, TAKE_AWAY, orderTypeLabel } from '../../data/order-types';
import { floorSignOut, isFloorPadActive, isStaySignedIn } from '../../lib/floor-session';
import { useTableOrderContext, OrderDeltaLine } from '../hooks/useTableOrderContext';
import CaptainMenu from '../components/CaptainMenu';
import CaptainOrderLine from '../components/CaptainOrderLine';
import CaptainActionsMenu from '../components/CaptainActionsMenu';
import ProductDialog from '../../components/ProductDialog';
import CommentDialog from '../../components/CommentDialog';
import TableTransferDialog from '../../components/TableTransferDialog';
import CaptainTransferDialog from '../../components/CaptainTransferDialog';
import { CustomerSelect } from '../../components/CustomerSelect';
import { HoldFireControls } from '../../components/HoldFireControls';
import BillSplitDialog, { type BillSplitItem, type MultiSplitRequest } from '../../components/BillSplitDialog';
import BillMergeDialog from '../../components/BillMergeDialog';
import SplitGroupPanel from '../../components/SplitGroupPanel';
import { t } from '../../i18n';

type Mode = 'menu' | 'order';

/**
 * Captain order screen (PLAN.md §7/§8): menu-vs-current-order toggle
 * (mobile-first, one task per screen — no fixed side panel like the
 * Cashier `OrderPanel`), delta-aware order grouping, and Send/Update.
 *
 * Per-table authorization comes from `get_table_order_context()` via
 * `useTableOrderContext` — NOT from `useCaptainContext()`'s session-level
 * `capabilities`, which know nothing about ownership/billed-state for this
 * specific table. This screen re-checks `permissions.view`/`modify` itself
 * (belt-and-suspenders) rather than trusting that `CaptainTables.tsx`'s tap
 * guard was airtight.
 */
export default function CaptainOrder() {
  const { table } = useParams<{ table: string }>();
  const navigate = useNavigate();
  const user = useRootStore((state: RootState) => state.user);

  const {
    context,
    permissions,
    isContextLoading,
    contextError,
    isOrderReady,
    hasEditedDetails,
    alreadyOrderedLines,
    newOrChangedLines,
    reductionPendingLines,
    refetchContext,
    reloadOrder,
  } = useTableOrderContext(table);

  const {
    activeOrders,
    removeFromOrder,
    updateQuantity,
    updateItemComment,
    setSelectedItem,
    isUpdatingOrder,
    orderId,
    posProfile,
    currency: storeCurrency,
    paymentModes,
    orderComment,
    guestLabel,
    setGuestLabel,
    noOfPax,
    setNoOfPax,
    lastModifiedTime,
    selectedRoom,
    selectedCustomer,
    clearTableOrder,
    isOrderInteractionDisabled,
  } = usePOSStore();
  const tillCurrency = posProfile?.currency || storeCurrency;

  const tableOrderType = context?.table?.is_take_away ? TAKE_AWAY : DINE_IN;

  const [mode, setMode] = useState<Mode>('order');
  const [hasSetInitialMode, setHasSetInitialMode] = useState(false);
  const [editingItemUniqueId, setEditingItemUniqueId] = useState<string | null>(null);
  const [noteEditingLine, setNoteEditingLine] = useState<OrderDeltaLine | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [isLeaveDialogOpen, setIsLeaveDialogOpen] = useState(false);

  // Secondary actions (PLAN.md §5/§6/§10): overflow menu state + the two
  // picker dialogs, reused as-is from the Cashier `Table.tsx` flow.
  const [isActionsMenuOpen, setIsActionsMenuOpen] = useState(false);
  const [isReprintingKot, setIsReprintingKot] = useState(false);
  const [isPrintingBill, setIsPrintingBill] = useState(false);
  const [isTransferTableOpen, setIsTransferTableOpen] = useState(false);
  const [splitApproval,setSplitApproval] = useState<ManagerApprovalProps|null>(null);
  const [transferApproval, setTransferApproval] = useState<ManagerApprovalProps | null>(null);
  const [transferDestinations, setTransferDestinations] = useState<Table[]>([]);
  const [isTransferDestinationsLoading, setIsTransferDestinationsLoading] = useState(false);
  const [isTransferCaptainOpen, setIsTransferCaptainOpen] = useState(false);
  const [isSplitBillOpen, setIsSplitBillOpen] = useState(false);
  const [viewingSibling, setViewingSibling] = useState<{ source: string; invoice: SplitGroupInvoice } | null>(null);
  const [printingSplitInvoice, setPrintingSplitInvoice] = useState<string | null>(null);
  const [recombinePrimary, setRecombinePrimary] = useState<string | null>(null);
  const [splitGroupRefreshKey, setSplitGroupRefreshKey] = useState(0);

  const [reducingLineId, setReducingLineId] = useState<string | null>(null);

  // Default to the Order view for a table that already has a baseline
  // order, Menu for a fresh table — matches PLAN §5 ("free table: menu
  // opens directly" / "occupied + mine: open with existing order loaded").
  useEffect(() => {
    if (hasSetInitialMode || !isOrderReady) return;
    setMode(alreadyOrderedLines.length > 0 || reductionPendingLines.length > 0 ? 'order' : 'menu');
    setHasSetInitialMode(true);
  }, [hasSetInitialMode, isOrderReady, alreadyOrderedLines.length, reductionPendingLines.length]);

  const editingItem = useMemo(
    () => (editingItemUniqueId ? activeOrders.find((i) => i.uniqueId === editingItemUniqueId) ?? null : null),
    [editingItemUniqueId, activeOrders]
  );

  const effectiveUnitPrice = (item: typeof activeOrders[0]) => {
    const basePrice =
      !item.selectedVariant &&
      item.promo_rate != null &&
      Number.isFinite(item.promo_rate) &&
      item.promo_rate < item.price
        ? item.promo_rate
        : item.selectedVariant?.price || item.price;
    const addonsTotal = item.selectedAddons?.reduce((sum, addon) => sum + addon.price, 0) || 0;
    return basePrice + addonsTotal;
  };
  const total = activeOrders.reduce((sum, item) => sum + effectiveUnitPrice(item) * item.quantity, 0);
  const isInteractionDisabled = isOrderInteractionDisabled() || isSubmitting;

  const canView = permissions?.view ?? false;
  const canModify = permissions?.modify ?? false;
  const canReduce = permissions?.reduce_items ?? false;
  const canRemove = permissions?.remove_items ?? false;

  const handleDeltaIncrement = (line: OrderDeltaLine) => {
    if (isInteractionDisabled) return;
    updateQuantity(line.uniqueId, line.curQty + 1);
  };

  const handleDeltaDecrement = (line: OrderDeltaLine) => {
    if (isInteractionDisabled) return;
    const newQty = line.curQty - 1;
    if (newQty <= 0) removeFromOrder(line.uniqueId);
    else updateQuantity(line.uniqueId, newQty);
  };

  const handleConfirmedReduce = (line: OrderDeltaLine) => {
    if (isInteractionDisabled) return;
    // reduce_items (without remove_items) only scales the line down, it
    // never fully removes it — that requires remove_items (the Trash
    // control below).
    const floor = canRemove ? 0 : 1;
    const newQty = Math.max(floor, line.curQty - 1);
    if (newQty <= 0) removeFromOrder(line.uniqueId);
    else updateQuantity(line.uniqueId, newQty);
  };

  const handleConfirmedRemove = (line: OrderDeltaLine) => {
    if (isInteractionDisabled) return;
    removeFromOrder(line.uniqueId);
  };

  const handleRestoreReduction = (line: OrderDeltaLine) => {
    if (isInteractionDisabled) return;
    const restored = Math.min(line.curQty + 1, line.baseQty);
    updateQuantity(line.uniqueId, restored);
  };

  const handleEditNewOrChanged = (line: OrderDeltaLine) => {
    if (isInteractionDisabled) return;
    const item = activeOrders.find((i) => i.uniqueId === line.uniqueId);
    if (!item) return;
    setSelectedItem({ ...item, variants: item.variants, addons: item.addons });
    setEditingItemUniqueId(item.uniqueId!);
  };

  const handleEditConfirmedNote = (line: OrderDeltaLine) => {
    if (isInteractionDisabled || !canModify) return;
    setNoteEditingLine(line);
  };

  const handleSaveConfirmedNote = (comment: string) => {
    if (noteEditingLine) {
      updateItemComment(noteEditingLine.uniqueId, comment);
    }
    setNoteEditingLine(null);
  };

  const newCount = newOrChangedLines.reduce((sum, line) => sum + (line.isModifier ? 0 : line.delta), 0);
  const sendLabel = newCount ? t('captain.send_new', { count: newCount }) : t('captain.send_kitchen');

  const handleSend = async () => {
    if (!table) return;
    try {
      if (!posProfile) {
        showToast.error(t('captain.pos_profile_not_found'));
        return;
      }
      if (!user?.name) {
        showToast.error(t('captain.not_logged_in'));
        return;
      }
      if (!canModify) {
        showToast.error(t('captain.no_modify_permission'));
        return;
      }
      if (activeOrders.length === 0) {
        showToast.error(t('captain.add_item_first'));
        return;
      }
      setIsSubmitting(true);

      const orderData: SyncOrderRequest = {
        items: activeOrders.map((item) => ({
          ...(item.invoiceItemName ? { name: item.invoiceItemName } : {}),
          ...(posProfile.ury_enable_hold_fire || item.ury_held ? { ury_held: item.ury_held || 0 } : {}),
          item: item.id,
          item_name: item.name,
          rate: item.selectedVariant?.price || item.price,
          qty: item.quantity,
          comment: item.comment || undefined,
          // Same stable line identity the Cashier OrderPanel sends — see
          // OrderItem.reservationLineKey (B02b).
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
        order_type: tableOrderType,
        table,
        room: selectedRoom || undefined,
        customer: selectedCustomer?.id || (isUpdatingOrder && context?.order?.name === orderId ? context.order.customer : '') || '',
        cashier: posProfile.cashier,
        owner: posProfile.owner,
        mode_of_payment: paymentModes[0],
        last_invoice: isUpdatingOrder ? orderId : null,
        last_modified_time: isUpdatingOrder ? (lastModifiedTime || undefined) : undefined,
        invoice: isUpdatingOrder ? orderId : null,
        waiter: user.name,
        comments: orderComment || undefined,
        // an existing order always sends its label, so clearing the box clears it
        ...(guestLabel?.trim() || isUpdatingOrder ? { guest_label: guestLabel?.trim() ?? '' } : {}),
      };

      const offlineCapableUser = {
        name: user.name,
        roles: Array.isArray((user as { roles?: string[] }).roles) ? (user as { roles?: string[] }).roles! : [],
      };
      const submitted = await submitOrderOfflineAware({
        profile: posProfile,
        user: offlineCapableUser,
        order: {
          pos_profile: posProfile.name,
          customer: orderData.customer,
          cashier: orderData.cashier,
          owner: orderData.owner,
          waiter: orderData.waiter,
          items: orderData.items,
          no_of_pax: orderData.no_of_pax,
          invoice: orderData.invoice ?? null,
          last_invoice: orderData.last_invoice ?? null,
          mode_of_payment: orderData.mode_of_payment,
          order_type: orderData.order_type,
          table: orderData.table,
          room: orderData.room,
          comments: orderData.comments,
        },
        total,
        onlineSubmit: (ids) =>
          syncOrder({
            ...orderData,
            ...(ids ? { client_order_id: ids.clientOrderId, round_id: ids.roundId } : {}),
          }),
      });

      if (submitted.offline) {
        if (posProfile.branch && posProfile.name) {
          const peerSync = createOfflinePeerSync({
            branch: posProfile.branch,
            posProfile: posProfile.name,
            relayUrl: posProfile.custom_offline_peer_relay_url,
          });
          void peerSync
            .broadcast({
              type: 'outbox_snapshot',
              sender: user.name,
              pendingTables: [
                {
                  table: table || '',
                  clientOrderId: submitted.entry.client_order_id,
                  waiter: user.name,
                  itemCount: orderData.items.length,
                  updatedAt: new Date().toISOString(),
                },
              ],
            })
            .finally(() => peerSync.close());
        }
        clearTableOrder();
        showToast.success(t('offline.saved'));
        navigate('/order');
        return;
      }

      const result = submitted.response;

      if (result?.message && typeof result.message === 'object' && 'status' in result.message && result.message.status === 'Failure') {
        showToast.error(refusalMessage(result, t('errors.order_sync_failed')));
        return;
      }

      showToast.success(isUpdatingOrder ? 'Order updated.' : 'Order sent to kitchen.');
      if (posProfile.floor_signout_after_send === 1 && isFloorPadActive() && !isStaySignedIn(user, posProfile)) {
        clearTableOrder();
        await floorSignOut();
        return;
      }
      await refetchContext();
      await reloadOrder();
      setMode('order');
    } catch (error) {
      console.error('Failed to sync order:', error);
      const serverMessages =
        error && typeof error === 'object' && '_server_messages' in error
          ? (error as { _server_messages?: unknown })._server_messages
          : undefined;
      if (typeof serverMessages === 'string') {
        try {
          const messages = JSON.parse(serverMessages);
          const messageObj = JSON.parse(messages[0]);
          showToast.error(messageObj.message || t('captain.api_error'));
        } catch {
          showToast.error(t('captain.api_error'));
        }
      } else if (error instanceof Error) {
        showToast.error(error.message);
      } else {
        showToast.error(t('captain.send_failed'));
      }
    } finally {
      setIsSubmitting(false);
    }
  };

  // Secondary actions operate on the confirmed/baseline invoice for this
  // table (not the in-progress working cart) — `orderId` from `pos-store`
  // (kept in sync with `context.order.name` by `useTableOrderContext`) is
  // the source of truth, matching what `handleSend`'s `last_invoice` uses.
  const invoiceId = orderId ?? context?.order?.name ?? null;

  const hasUnsentChanges = hasEditedDetails || newOrChangedLines.length > 0 || reductionPendingLines.length > 0;
  const handleBack = () => {
    if (hasUnsentChanges) {
      setIsLeaveDialogOpen(true);
      return;
    }
    navigate('/order');
  };
  const orderType = context?.order?.order_type ?? DINE_IN;

  // Reduces a line that is already saved/printed on the server (an
  // "Already Ordered" line) by 1 — separate from `handleConfirmedReduce`
  // above, which only stages a local change to be re-synced on Send/Update.
  // This calls `reduce_order_item_qty` immediately so the reduction (and
  // its partial cancel-KOT) persists right away, matching the same backend
  // path the Cashier Register view uses for a saved order. Only permitted
  // when Order Type is allowed on the POS Profile; that rejection is
  // surfaced distinctly rather than as a generic failure toast.
  const handleReduceConfirmedNow = async (line: OrderDeltaLine) => {
    if (isInteractionDisabled || !invoiceId) return;
    if (!line.invoiceItemName) {
      showToast.error(t('captain.cannot_resolve_item'));
      return;
    }
    setReducingLineId(line.uniqueId);
    try {
      // `reduce_order_item_qty` treats `new_qty` as an ABSOLUTE target against
      // the server/DB qty for this row, so the baseline must come from
      // `line.baseQty` (the server-confirmed quantity) — NOT `line.confirmedQty`,
      // which is `min(baseQty, curQty)` and reflects the locally-staged working
      // cart. Using `confirmedQty` here would send the wrong absolute qty
      // whenever the working cart has already diverged from the server value.
      const newQty = line.baseQty - 1;
      const result = await reduceOrderItemQty(invoiceId, line.invoiceItemName, newQty);
      showToast.success(qtyReductionMessage(line.name, newQty, result.cancel_kot_names));
      await reloadOrder();
    } catch (error) {
      const parsedMessage = parseFrappeError(error) || (error instanceof Error ? error.message : null);
      if (isOrderTypeNotAllowedError(parsedMessage)) {
        showToast.error(t('orders.qty_reduction_not_allowed', { order_type: orderTypeLabel(orderType) }));
      } else if (isLastItemCannotBeRemovedError(parsedMessage)) {
        showToast.error(t('orders.last_item_cannot_remove'));
      } else {
        showToast.error(parsedMessage || 'Failed to reduce item quantity.');
      }
    } finally {
      setReducingLineId(null);
    }
  };

  const canReprintKot = permissions?.reprint_kot ?? false;
  const canTransferTable = permissions?.transfer_table ?? false;
  const canTransferCaptain = permissions?.transfer_captain ?? false;
  const canPrintBill = permissions?.print_bill ?? false;
  const bill = useBillPrint(invoiceId, posProfile?.name, user?.name);
  const printLabel = useBillLabel(canPrintBill ? invoiceId : null, posProfile?.name, bill.revision);
  const online = useOnline();
  const canSplitBill = online && Boolean(permissions?.split_bill);

  const splitItems = useMemo<BillSplitItem[]>(
    () => activeOrders
      .filter((item) => Boolean(item.invoiceItemName))
      .map((item) => {
        const saved = context?.order?.items?.find(row => row.name === item.invoiceItemName);
        const rate = saved?.rate ?? (item.selectedVariant?.price || item.price);
        return {
          name: item.invoiceItemName!,
          item_name: item.name,
          qty: saved?.qty ?? item.quantity,
          rate,
          amount: saved?.amount ?? rate * item.quantity,
          comment: item.comment ?? saved?.comment,
          reservation_line_key: item.reservationLineKey || null,
          custom_seat_no: item.seatNo,
          custom_parent_line_key: item.parentLineKey || null,
          custom_is_modifier: item.isModifier ? 1 : 0,
          custom_modifier_prefix: item.modifierPrefix || null,
        };
      }),
    [activeOrders, context?.order?.items],
  );

  const handleReprintKot = async () => {
    if (!invoiceId) {
      showToast.error(t('captain.no_order_reprint'));
      return;
    }
    setIsReprintingKot(true);
    try {
      await reprintKot(invoiceId);
      showToast.success(t('captain.kot_reprinted'));
    } catch (error) {
      showToast.error(error instanceof Error ? error.message : 'Failed to reprint KOT.');
    } finally {
      setIsReprintingKot(false);
    }
  };

  const handlePrintBill = async () => {
    if (!invoiceId) {
      showToast.error(t('captain.no_order_print'));
      return;
    }
    if (!posProfile) {
      showToast.error(t('captain.pos_profile_not_found'));
      return;
    }
    if (isPrintingBill || printingSplitInvoice) return;
    setIsPrintingBill(true);
    try {
      if (!await bill.print({
        orderId: invoiceId,
        posProfile,
        printFormat: resolvePrintFormat(context?.order ?? {}, posProfile.print_format),
      })) return;
      showToast.success(t('captain.printed'));
    } catch (error) {
      showToast.error(error instanceof Error ? error.message : 'Failed to print bill.');
    } finally {
      setIsPrintingBill(false);
    }
  };

  async function submitSplit(
    send: (invoice: string, approval?: ManagerApprovalResult) => Promise<string>,
    approval?: ManagerApprovalResult,
  ) {
    if (!invoiceId) throw new Error(t('bill_split.split_failed'));
    let created: string;
    try {
      created = await send(invoiceId, approval);
    } catch (error) {
      const challenge = extractAuthChallenge(error);
      if (approval || !challenge?.claim || !(isAuthRequiredError(error) || isReasonRequiredError(error))) throw error;
      setSplitApproval({
        open: true, privilege: 'split_check', posProfile: posProfile?.name || '',
        title: t('privileged_actions.split_check'), summaryLines: [invoiceId],
        reference: {doctype: 'POS Invoice', name: invoiceId}, claim: challenge.claim,
        onCancel: () => setSplitApproval(null),
        onApproved: result => {
          setSplitApproval(null);
          void submitSplit(send, result).catch(err => showToast.error(overrideActionErrorMessage(err)));
        },
      });
      return;
    }
    showToast.success(t('bill_split.split_success', { invoice: created }));
    await refetchContext();
    await reloadOrder();
    setSplitGroupRefreshKey(key => key + 1);
  }

  function handleSplitChecks(payload: MultiSplitRequest) {
    return submitSplit(async (invoice, approval) => {
      const result = await splitCheckMulti(invoice, payload, approval && {
        approvalToken: approval.token, reason: approval.reason, reasonNote: approval.note,
      });
      return result.new_invoices.join(', ');
    });
  }

  function handleSplitBill(payload: {itemsToMove: SplitMove[]; customer?: string; guestLabel?: string}) {
    return submitSplit(async (invoice, approval) => {
      const result = await splitBill(invoice, payload.itemsToMove, payload.customer, payload.guestLabel, approval && {
        approvalToken: approval.token, reason: approval.reason, reasonNote: approval.note,
      });
      return result.new_invoice;
    });
  }

  const handlePrintSplitInvoice = async (invoice: SplitGroupInvoice) => {
    if (!posProfile) {
      showToast.error('POS profile not found.');
      return;
    }
    if (isPrintingBill || printingSplitInvoice) return;
    setPrintingSplitInvoice(invoice.name);
    try {
      if (!await bill.print({
        orderId: invoice.name,
        posProfile,
        printFormat: resolvePrintFormat(invoice, posProfile.print_format),
      })) return;
      showToast.success(t('success.printed'));
    } catch (error) {
      showToast.error(error instanceof Error ? error.message : 'Failed to print bill.');
    } finally {
      setPrintingSplitInvoice(null);
    }
  };

  const handleOpenTransferTable = async () => {
    if (!invoiceId || !table) {
      showToast.error(t('captain.no_order_transfer'));
      return;
    }
    const branch = posProfile?.branch;
    if (!branch) {
      showToast.error(t('captain.cannot_transfer_table'));
      return;
    }
    setTransferDestinations([]);
    setIsTransferDestinationsLoading(true);
    setIsTransferTableOpen(true);
    try {
      const destinations = await getVacantTablesForBranch(branch, table, invoiceId);
      setTransferDestinations(destinations);
    } catch (error) {
      setIsTransferTableOpen(false);
      showToast.error(error instanceof Error ? error.message : 'Failed to load destination tables.');
    } finally {
      setIsTransferDestinationsLoading(false);
    }
  };

  const handleTableTransferConfirm = async (newTable: string, targetProfile?: string, approval?: ManagerApprovalResult) => {
    if (!table || !invoiceId) return;
    const sourceProfile = context?.order?.pos_profile || posProfile?.name;
    try {
      if (targetProfile || approval) {
        const auth = approval && { approvalToken: approval.token, reason: approval.reason, reasonNote: approval.note };
        await tableTransfer(table, newTable, invoiceId, auth, targetProfile);
      } else {
        await tableTransfer(table, newTable, invoiceId);
      }
    } catch (error) {
      if (approval || !sourceProfile || !isAuthRequiredError(error)) throw error;
      setTransferApproval({
        open: true,
        posProfile: sourceProfile,
        privilege: 'transfer_check',
        title: t('privileged_actions.transfer_check'),
        summaryLines: [`${table} → ${newTable}`, `${t('privileged_actions.check_ref')}: ${invoiceId}`],
        reference: { doctype: 'POS Invoice', name: invoiceId },
        claim: targetProfile
          ? { action: 'transfer_check_outlet', from_profile: sourceProfile, to_profile: targetProfile, to_table: newTable, invoice: invoiceId }
          : { action: 'table_transfer', from_table: table, to_table: newTable, invoice: invoiceId },
        onCancel: () => setTransferApproval(null),
        onApproved: result => {
          setTransferApproval(null);
          void handleTableTransferConfirm(newTable, targetProfile, result)
            .catch(err => showToast.error(overrideActionErrorMessage(err, 'tables.transfer_failed')));
        },
      });
      return;
    }
    clearTableOrder();
    showToast.success(t('captain.table_transferred'));
    navigate('/order');
  };

  const currentCaptain = context?.assignment?.waiter ?? '';

  const handleOpenTransferCaptain = () => {
    if (!invoiceId) {
      showToast.error(t('captain.no_order_transfer'));
      return;
    }
    setIsTransferCaptainOpen(true);
  };

  const handleCaptainTransferConfirm = async (newCaptain: string) => {
    if (!invoiceId) return;
    await captainTransfer(currentCaptain, newCaptain, invoiceId);
    clearTableOrder();
    showToast.success(t('captain.captain_transferred'));
    navigate('/order');
  };

  const MIN_PAX = 1;
  const maxCovers = coversLimit(posProfile, tableOrderType);

  const groupSectionLines = (lines: OrderDeltaLine[]) => {
    const parents: OrderDeltaLine[] = [];
    const childrenByParentKey = new Map<string, OrderDeltaLine[]>();
    const standaloneChildren: OrderDeltaLine[] = [];
    const parentKeysInSection = new Set<string>();

    for (const l of lines) {
      if (!l.isModifier) {
        parents.push(l);
        if (l.reservationLineKey) parentKeysInSection.add(l.reservationLineKey);
        parentKeysInSection.add(l.uniqueId);
      }
    }
    for (const l of lines) {
      if (!l.isModifier) continue;
      const pkey = l.parentLineKey || '';
      if (pkey && parentKeysInSection.has(pkey)) {
        const list = childrenByParentKey.get(pkey) || [];
        list.push(l);
        childrenByParentKey.set(pkey, list);
      } else {
        standaloneChildren.push(l);
      }
    }
    return { parents, childrenByParentKey, standaloneChildren };
  };

  // Render order list content — shared between mobile toggle view and tablet side pane
  const OrderListContent = () => (
    <div className="flex-1 overflow-y-auto p-3 space-y-5 pb-32">
      {canModify && (
        // sync_order requires customer server-side (§handleSend) — surfaced
        // here so a Captain can satisfy it before hitting the send-time
        // validation error. Reused as-is from the Cashier OrderPanel.
        <CustomerSelect disabled={isInteractionDisabled} />
      )}

      {canModify && <HoldFireControls disabled={isInteractionDisabled || isSubmitting} />}
      {canModify && (
        <input
          type="text"
          name="guest_label"
          maxLength={40}
          value={guestLabel ?? ''}
          onChange={(e) => setGuestLabel(e.target.value)}
          placeholder={t('cart.guest_label')}
          aria-label={t('cart.guest_label')}
          className="w-full rounded-lg border border-border bg-white px-3 py-3 text-sm"
          disabled={isInteractionDisabled}
        />
      )}

      {!canModify && (
        <div className="flex items-center justify-between bg-white border border-border rounded-lg px-3 py-3">
          <span className="text-sm font-medium text-gray-700">{t('pos_ui.pax')}</span>
          <span className="text-sm text-gray-900">{noOfPax}</span>
        </div>
      )}

      {canModify && (
        <div className="flex items-center justify-between bg-white border border-border rounded-lg px-3 py-3">
          <span className="text-sm font-medium text-gray-700">{t('pos_ui.pax')}</span>
          <div className="flex items-center gap-3">
            <Button
              onClick={() => setNoOfPax(Math.max(MIN_PAX, noOfPax - 1))}
              variant="outline"
              size="icon"
              className="w-8 h-8 rounded-full"
              disabled={isInteractionDisabled || noOfPax <= MIN_PAX}
            >
              -
            </Button>
            <span className="w-6 text-center">{noOfPax}</span>
            <Button
              onClick={() => setNoOfPax(noOfPax + 1)}
              variant="outline"
              size="icon"
              className="w-8 h-8 rounded-full"
              disabled={isInteractionDisabled || noOfPax >= maxCovers}
            >
              +
            </Button>
          </div>
        </div>
      )}

      {activeOrders.length === 0 && alreadyOrderedLines.length === 0 ? (
        <div className="flex flex-col items-center justify-center text-center py-16">
          <ClipboardList className="w-10 h-10 text-gray-300 mb-3" />
          <p className="text-gray-500 text-sm">{t('pos_ui.no_items')}</p>
          {canModify && (
            <Button onClick={() => setMode('menu')} variant="outline" size="sm" className="mt-3 lg:hidden">
              {t('captain.browse_menu')}
            </Button>
          )}
        </div>
      ) : (
        <>
          {newOrChangedLines.length > 0 && (() => {
            const { parents, childrenByParentKey, standaloneChildren } = groupSectionLines(newOrChangedLines);
            return (
              <section>
                <h2 className="text-xs font-semibold text-blue-600 uppercase tracking-wide mb-2 px-1">
                  {t('captain.new_changed')}
                </h2>
                <div className="space-y-2">
                  {parents.map((line) => {
                    const children =
                      (line.reservationLineKey ? childrenByParentKey.get(line.reservationLineKey) : undefined) ||
                      childrenByParentKey.get(line.uniqueId) ||
                      [];
                    return (
                      <div key={`delta-${line.uniqueId}`} className="space-y-1">
                        <CaptainOrderLine
                          currency={tillCurrency}
                          line={line}
                          variant="delta"
                          disabled={isInteractionDisabled}
                          onIncrement={() => handleDeltaIncrement(line)}
                          onDecrement={() => handleDeltaDecrement(line)}
                          onEditNote={() => handleEditNewOrChanged(line)}
                        />
                        {canModify && line.baseQty === 0 && <HoldFireControls lineId={line.uniqueId}
                          disabled={isInteractionDisabled || isSubmitting} />}
                        {children.map((child) => (
                          <CaptainOrderLine
                            key={`delta-child-${child.uniqueId}`}
                            currency={tillCurrency}
                            line={child}
                            variant="delta"
                            disabled={isInteractionDisabled}
                          />
                        ))}
                      </div>
                    );
                  })}
                  {standaloneChildren.map((child) => (
                    <CaptainOrderLine
                      key={`delta-child-${child.uniqueId}`}
                      currency={tillCurrency}
                      line={child}
                      variant="delta"
                      disabled={isInteractionDisabled}
                    />
                  ))}
                </div>
              </section>
            );
          })()}

          {alreadyOrderedLines.length > 0 && (() => {
            const { parents, childrenByParentKey, standaloneChildren } = groupSectionLines(alreadyOrderedLines);
            return (
              <section>
                <h2 className="text-xs font-semibold text-gray-500 uppercase tracking-wide mb-2 px-1">
                  {t('captain.already_ordered')}
                </h2>
                <div className="space-y-2">
                  {parents.map((line) => {
                    const children =
                      (line.reservationLineKey ? childrenByParentKey.get(line.reservationLineKey) : undefined) ||
                      childrenByParentKey.get(line.uniqueId) ||
                      [];
                    return (
                      <div key={`confirmed-${line.uniqueId}`} className="space-y-1">
                        <CaptainOrderLine
                          currency={tillCurrency}
                          line={line}
                          variant="confirmed"
                          disabled={isInteractionDisabled}
                          onDecrement={canModify && canReduce ? () => handleConfirmedReduce(line) : undefined}
                          onRemove={canModify && canRemove ? () => handleConfirmedRemove(line) : undefined}
                          onEditNote={canModify ? () => handleEditConfirmedNote(line) : undefined}
                        />
                        {canModify && <HoldFireControls lineId={line.uniqueId}
                          disabled={isInteractionDisabled || isSubmitting} />}
                        {children.map((child) => (
                          <CaptainOrderLine
                            key={`confirmed-child-${child.uniqueId}`}
                            currency={tillCurrency}
                            line={child}
                            variant="confirmed"
                            disabled={isInteractionDisabled}
                          />
                        ))}
                        {canModify && canReduce && invoiceId && line.confirmedQty > 0 && (
                          <button
                            type="button"
                            onClick={() => handleReduceConfirmedNow(line)}
                            disabled={isInteractionDisabled || reducingLineId === line.uniqueId}
                            className="ms-3 mt-0.5 mb-1 text-xs font-medium text-red-600 hover:text-red-700 disabled:opacity-50 disabled:cursor-not-allowed"
                          >
                            {reducingLineId === line.uniqueId
                              ? t('captain.reducing')
                              : t(activeOrders.some(item => item.uniqueId === line.uniqueId && item.ury_held) ? 'captain.reduce_qty' : 'captain.reduce_notify')}
                          </button>
                        )}
                      </div>
                    );
                  })}
                  {standaloneChildren.map((child) => (
                    <CaptainOrderLine
                      key={`confirmed-child-${child.uniqueId}`}
                      currency={tillCurrency}
                      line={child}
                      variant="confirmed"
                      disabled={isInteractionDisabled}
                    />
                  ))}
                </div>
              </section>
            );
          })()}

          {reductionPendingLines.length > 0 && (() => {
            const { parents, childrenByParentKey, standaloneChildren } = groupSectionLines(reductionPendingLines);
            return (
              <section>
                <h2 className="text-xs font-semibold text-red-600 uppercase tracking-wide mb-2 px-1">
                  {t('captain.reduction_pending')}
                </h2>
                <div className="space-y-2">
                  {parents.map((line) => {
                    const children =
                      (line.reservationLineKey ? childrenByParentKey.get(line.reservationLineKey) : undefined) ||
                      childrenByParentKey.get(line.uniqueId) ||
                      [];
                    return (
                      <div key={`reduction-${line.uniqueId}`} className="space-y-1">
                        <CaptainOrderLine
                          currency={tillCurrency}
                          line={line}
                          variant="reduction"
                          disabled={isInteractionDisabled}
                          onRestore={canModify ? () => handleRestoreReduction(line) : undefined}
                        />
                        {children.map((child) => (
                          <CaptainOrderLine
                            key={`reduction-child-${child.uniqueId}`}
                            currency={tillCurrency}
                            line={child}
                            variant="reduction"
                            disabled={isInteractionDisabled}
                          />
                        ))}
                      </div>
                    );
                  })}
                  {standaloneChildren.map((child) => (
                    <CaptainOrderLine
                      key={`reduction-child-${child.uniqueId}`}
                      currency={tillCurrency}
                      line={child}
                      variant="reduction"
                      disabled={isInteractionDisabled}
                    />
                  ))}
                </div>
              </section>
            );
          })()}
        </>
      )}
    </div>
  );

  if (isContextLoading) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-gray-50">
        <Spinner message={t('captain.loading_table')} />
      </div>
    );
  }

  if (contextError) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-gray-50 p-6">
        <div className="text-center">
          <p className="text-lg font-semibold text-red-600 mb-2">{t('captain.unable_load_table')}</p>
          <p className="text-gray-600 text-sm">{contextError}</p>
          <Button onClick={() => navigate('/order')} variant="outline" className="mt-4">
            {t('captain.back_to_tables')}
          </Button>
        </div>
      </div>
    );
  }

  if (!canView) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-gray-50 p-6">
        <div className="text-center max-w-sm">
          <p className="text-lg font-semibold text-gray-900 mb-2">{t('captain.not_permitted')}</p>
          <p className="text-gray-600 text-sm">
            {t('captain.no_access_table')}
          </p>
          <Button onClick={() => navigate('/order')} variant="outline" className="mt-4">
            {t('captain.back_to_tables')}
          </Button>
        </div>
      </div>
    );
  }

  if (!isOrderReady) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-gray-50">
        <Spinner message={t('captain.loading_table')} />
      </div>
    );
  }

  return (
    <div className="h-dvh overflow-hidden bg-gray-50 flex flex-col">
      {/* Header */}
      <div className="sticky top-0 z-20 bg-header text-header-foreground border-b border-header-border px-3 py-3 flex items-center justify-between">
        <div className="flex items-center gap-2">
          <Button onClick={handleBack} variant="ghost" size="icon" aria-label={t('captain.back_to_tables')}>
            <ChevronLeft className="w-5 h-5" />
          </Button>
          <div>
            <h1 className="font-semibold text-header-title leading-tight">{t('pos_ui.table')} {table}</h1>
            <p className="text-xs text-header-muted">{isUpdatingOrder ? t('pos_ui.updating_order') : t('pos_ui.new_order')}</p>
          </div>
        </div>

        <div className="flex items-center gap-2">
          {canModify && (
            <div className="flex items-center gap-1 bg-gray-100 rounded-full p-1 lg:hidden">
              <button
                onClick={() => setMode('menu')}
                className={cn(
                  'flex items-center gap-1.5 px-3 py-1.5 rounded-full text-sm font-medium',
                  mode === 'menu' ? 'bg-white shadow-sm text-gray-900' : 'text-gray-600'
                )}
              >
                <UtensilsCrossed className="w-4 h-4" />
                {t('captain.menu')}
              </button>
              <button
                onClick={() => setMode('order')}
                className={cn(
                  'flex items-center gap-1.5 px-3 py-1.5 rounded-full text-sm font-medium',
                  mode === 'order' ? 'bg-white shadow-sm text-gray-900' : 'text-gray-600'
                )}
              >
                <ClipboardList className="w-4 h-4" />
                {t('captain.order_tab')}
                {activeOrders.length > 0 && (
                  <span className="ms-0.5 inline-flex items-center justify-center min-w-[1.25rem] h-5 px-1 rounded-full bg-blue-600 text-white text-xs">
                    {activeOrders.length}
                  </span>
                )}
              </button>
            </div>
          )}

          <CaptainActionsMenu
            isOpen={isActionsMenuOpen}
            onOpenChange={setIsActionsMenuOpen}
            showReprintKot={canReprintKot}
            onReprintKot={handleReprintKot}
            isReprintingKot={isReprintingKot}
            showTransferTable={canTransferTable}
            onTransferTable={handleOpenTransferTable}
            showTransferCaptain={canTransferCaptain}
            onTransferCaptain={handleOpenTransferCaptain}
            printLabel={printLabel}
            showPrintBill={canPrintBill}
            onPrintBill={handlePrintBill}
            isPrintingBill={isPrintingBill}
            showSplitBill={canSplitBill}
            onSplitBill={() => setIsSplitBillOpen(true)}
          />
        </div>
      </div>

      {!online && (
        <div className="px-3 pt-2" data-testid="captain-offline-pill">
          <div className="inline-flex items-center rounded-full bg-amber-100 border border-amber-300 px-3 py-1 text-xs font-medium text-amber-900">
            {t('offline.waiter_offline_pill')}
          </div>
        </div>
      )}

      {!canModify && (
        <div className="px-3 pt-3">
          <p className="text-sm text-amber-800 bg-amber-50 border border-amber-200 rounded-lg px-3 py-2">
            {t('captain.view_only')}
          </p>
        </div>
      )}

      {context?.order?.custom_split_group && invoiceId && (
        <div className="px-3 pt-3">
          {viewingSibling?.source === invoiceId && (
            <SplitInvoiceDetails key={viewingSibling.invoice.name} invoice={viewingSibling.invoice} onClose={() => setViewingSibling(null)} />
          )}
          {canSplitBill && recombinePrimary && <BillMergeDialog open mode="recombine" invoiceName={recombinePrimary}
            loadSiblings={loadSplitSiblings} currency={tillCurrency} posProfile={posProfile?.name}
            onOpenChange={open => { if (!open) setRecombinePrimary(null); }}
            onConfirm={async () => { await reloadOrder(); setSplitGroupRefreshKey(key => key + 1); }}/>}
          <SplitGroupPanel
            currency={tillCurrency}
            key={`${invoiceId}-${splitGroupRefreshKey}`}
            invoiceName={invoiceId}
            onOpenInvoice={invoice => setViewingSibling({ source: invoiceId, invoice })}
            billProfile={posProfile?.name}
            printRevision={bill.revision}
            onPrintInvoice={canPrintBill ? handlePrintSplitInvoice : undefined}
            onRecombine={canSplitBill ? plan => setRecombinePrimary(plan.primary) : undefined}
            printingInvoiceName={printingSplitInvoice}
          />
        </div>
      )}

      {/* Mobile layout: toggle-driven single-pane view */}
      <div className="flex-1 min-h-0 flex flex-col overflow-hidden lg:hidden">
        {canModify && mode === 'menu' ? (
          <CaptainMenu canAddItems={canModify} />
        ) : (
          <OrderListContent />
        )}
      </div>

      {/* Tablet layout: side-by-side Menu | Order with primary action */}
      <div className="hidden lg:flex lg:flex-col lg:flex-1 lg:min-h-0 lg:overflow-hidden">
        <div className="flex flex-row gap-4 flex-1 overflow-hidden p-3">
          {canModify && (
            <div className="flex-1 min-h-0 overflow-hidden rounded-lg border border-border bg-white">
              <CaptainMenu canAddItems={canModify} />
            </div>
          )}
          <div className="flex-1 min-h-0 overflow-hidden rounded-lg border border-border bg-white">
            <OrderListContent />
          </div>
        </div>

        {/* Primary action for tablet */}
        {canModify && (
          <div className="bg-white border-t border-border p-3 mx-3 mb-3 rounded-lg">
            <div className="flex items-center justify-between mb-2 px-1">
              <span className="text-sm font-semibold text-gray-700">{t('pos_ui.total')}</span>
              <span className="text-lg font-semibold text-gray-900">{formatCurrency(total, tillCurrency)}</span>
            </div>
            <Button
              onClick={handleSend}
              variant="default"
              size="lg"
              className="w-full h-12 text-base"
              disabled={isInteractionDisabled || !hasUnsentChanges || activeOrders.length === 0}
            >
              {isSubmitting ? (
                <div className="flex items-center gap-2">
                  <Loader2 className="w-4 h-4 animate-spin" />
                  {isUpdatingOrder ? t('captain.updating') : t('captain.sending')}
                </div>
              ) : sendLabel}
            </Button>
          </div>
        )}
      </div>

      {/* Primary action for mobile */}
      {canModify && (
        <div className="sticky bottom-0 lg:hidden bg-white border-t border-border p-3">
          <div className="flex items-center justify-between mb-2 px-1">
            <span className="text-sm font-semibold text-gray-700">{t('pos_ui.total')}</span>
            <span className="text-lg font-semibold text-gray-900">{formatCurrency(total, tillCurrency)}</span>
          </div>
          <Button
            onClick={handleSend}
            variant="default"
            size="lg"
            className="w-full h-12 text-base"
            disabled={isInteractionDisabled || !hasUnsentChanges || activeOrders.length === 0}
          >
            {isSubmitting ? (
              <div className="flex items-center gap-2">
                <Loader2 className="w-4 h-4 animate-spin" />
                {isUpdatingOrder ? t('captain.updating') : t('captain.sending')}
              </div>
            ) : sendLabel}
          </Button>
        </div>
      )}

      {editingItem && (
        <ProductDialog
          onClose={() => {
            setEditingItemUniqueId(null);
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
        isOpen={noteEditingLine !== null}
        onClose={() => setNoteEditingLine(null)}
        onSave={handleSaveConfirmedNote}
        initialComment={noteEditingLine?.comment || ''}
      />

      <TableTransferDialog
        open={isTransferTableOpen}
        onOpenChange={(open) => {
          if (!open) {
            setIsTransferTableOpen(false);
            setTransferDestinations([]);
          }
        }}
        sourceTable={
          table
            ? {
                name: table,
                occupied: 1,
                latest_invoice_time: null,
                is_take_away: 0,
                restaurant_room: context?.table?.restaurant_room ?? selectedRoom ?? '',
                table_shape: 'Rectangle',
              }
            : null
        }
        destinationTables={transferDestinations}
        loading={isTransferDestinationsLoading}
        onConfirm={handleTableTransferConfirm}
      />

      {bill.dialog && <ManagerApproval {...bill.dialog} />}
      {splitApproval && <ManagerApproval {...splitApproval} />}
      {transferApproval && <ManagerApproval {...transferApproval} />}

      <CaptainTransferDialog
        open={isTransferCaptainOpen}
        onOpenChange={setIsTransferCaptainOpen}
        currentCaptain={currentCaptain}
        invoiceName={invoiceId ?? ''}
        onConfirm={handleCaptainTransferConfirm}
      />

      <BillSplitDialog
        open={isSplitBillOpen}
        onOpenChange={setIsSplitBillOpen}
        invoiceName={invoiceId ?? ''}
        items={splitItems}
        checkTotal={context?.order?.rounded_total || context?.order?.grand_total}
        sourceGuestLabel={guestLabel}
        onConfirmMulti={handleSplitChecks}
        currency={tillCurrency}
        sourceCustomer={
          context?.order?.customer
            ? {
                id: context.order.customer,
                name: context.order.customer_name || context.order.customer,
                phone: context.order.mobile_number || '',
              }
            : null
        }
        onConfirm={handleSplitBill}
      />

      <ConfirmDialog
        open={isLeaveDialogOpen}
        onOpenChange={setIsLeaveDialogOpen}
        title={t('unsent_items.title')}
        description={t('unsent_items.description')}
        cancelLabel={t('common.cancel')}
        confirmLabel={t('unsent_items.leave')}
        confirmVariant="danger"
        onConfirm={() => {
          setIsLeaveDialogOpen(false);
          navigate('/order');
        }}
      />
    </div>
  );
}
