import { clearAppStorage, isLinkDown, purgeOfflineSession } from '@ury/core';
import { logoutWithFloorMarker } from '../lib/floor-session';
import { t } from '../i18n';
import { v4 as uuid } from 'uuid';
import {
  OfflineOutbox,
  canCaptureOfflineOrder,
  canSettleOffline,
  openTableRow,
  offlineTolerance,
  exceedsOfflineTenderLimit,
  resolveOfflineModeConfig,
  withEmptyOutbox,
  purgeEmptyOutbox,
  type OfflineProfile,
  type OfflineUser,
  type OfflineOrder,
  type OfflineEntry,
  type OfflineSettlement,
} from './outbox';
import { gatewayStatusOf } from './gateway';
import { forgetUnsentOrder, holdsSentOrder, isInCart, isTablelessNewOrder, noteAnswer, noteFailedSend, noteSending, unsentOrder } from './unsent-order';
import { readOpenTableCheck } from './open-table-checks';
import { triggerPostReplayFiscalPrint } from '../lib/efris-print';

const queues = new WeakMap<OfflineProfile, WeakMap<OfflineUser, OfflineOutbox>>();
const escape = (value: unknown) => String(value ?? '').replace(/[&<>"']/g, (char) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[char]!);

function stationPrint(entry: OfflineEntry, kind: 'kot' | 'bill'): boolean {
  const popup = window.open('', '_blank');
  if (!popup) return false;
  popup.opener = null;
  const lastRound = entry.rounds[entry.rounds.length - 1];
  const rounds = kind === 'kot' ? [lastRound] : entry.rounds;
  const items = rounds.flatMap((round) => round.items).map((item) =>
    `<li>${escape(item.qty)} × ${escape(item.item_name)} ${escape(item.comment)}</li>`).join('');
  const title = t(kind === 'kot' ? 'offline.kot' : 'offline.provisional');
  popup.document.write(`<html><head><title>${title}</title><style>body{font:16px sans-serif;max-width:360px;margin:24px}li{margin:12px 0}</style></head><body>
    <h1>${title}</h1><p>${escape(entry.order.table || entry.order.order_type)} · ${escape(entry.order.customer)}</p>
    <p>${escape(t('offline.client_order'))}: ${escape(entry.client_order_id)}</p><ul>${items}</ul>
    ${kind === 'bill' ? `<p>${escape(t('payment.total'))}: ${escape(lastRound.expected_total)}</p><p>${escape(entry.settlement?.mode_of_payment)} ${escape(entry.settlement?.reference)}</p>${entry.settlement?.room_number ? `<p>${escape(t('payment.room_folio'))}: ${escape(entry.settlement.room_number)}</p>` : ''}` : ''}
    <p>${escape(t('offline.captured'))}: ${escape(lastRound.captured_at)}</p><p>${escape(t('offline.no_fdn'))}</p></body></html>`);
  popup.document.close(); popup.focus(); popup.print(); return true;
}

export async function assertOfflineActionAllowed(action: string): Promise<void> {
  if (typeof navigator !== 'undefined' && navigator.onLine === false) {
    throw new Error(t('offline.refused', { action }));
  }
}

// Sign-out is refused while the outbox holds pending or Needs review orders.
export async function clearCashierStorage(signOut = false, admittedUser?: string): Promise<void> {
  await withEmptyOutbox(async () => {
    if (signOut && !(await logoutWithFloorMarker(undefined, admittedUser))) throw new Error(t('errors.failed_logout'));
    await purgeEmptyOutbox();
    if (!signOut) {
      clearAppStorage();
      await purgeOfflineSession();
    }
  });
}

export function cashierOutbox(profile: OfflineProfile, user: OfflineUser): OfflineOutbox {
  let users = queues.get(profile); if (!users) { users = new WeakMap(); queues.set(profile, users); }
  let queue = users.get(user);
  if (!queue) {
    queue = new OfflineOutbox({
      profile,
      user,
      print: stationPrint,
      onSettled: async ({ invoice, entry }) => {
        if (entry.settlement?.fiscal_receipt_requested === 0) return;
        await triggerPostReplayFiscalPrint({ invoice, posProfile: profile, cashier: user.name });
      },
    });
    users.set(user, queue);
  }
  return queue;
}

export async function submitOrderOfflineAware<T>({ profile, user, order, total, onlineSubmit, clientOrderId }:
  { profile: OfflineProfile; user: OfflineUser; order: OfflineOrder; total: number;
    onlineSubmit: (ids?: { clientOrderId: string; roundId: string }) => Promise<T>; clientOrderId?: string }) {
  const queue = cashierOutbox(profile, user);
  queue.assertSessionAllowed();
  const own = !clientOrderId && isTablelessNewOrder(order) ? unsentOrder(order) : undefined;
  const online = typeof navigator === 'undefined' || navigator.onLine !== false;
  if (!own?.liveOnly && (!online || !queue.reachable || clientOrderId)) {
    const entry = await queue.capture(order, total, clientOrderId, own);
    if (own) forgetUnsentOrder();
    return { offline: true as const, entry };
  }
  // The id goes out on the live write. A free table keeps that id if the
  // gateway drops the ack. An occupied table reuses its open check id.
  const queueable = canCaptureOfflineOrder(profile, user, order.order_type) && !order.invoice && !order.last_invoice;
  const occupied = queueable && order.table ? await openClientForTable(queue, user.name, order.table) : undefined;
  const ids = own ?? (queueable ? { clientOrderId: occupied || uuid(), roundId: uuid() } : undefined);
  // While this send waited the cart was emptied, changed or filled with another order. The caller must leave it alone.
  const answersLate = () => ((own ? !isInCart(own) : holdsSentOrder()) ? { late: true as const } : {});
  if (own) noteSending();
  try {
    const response = await onlineSubmit(ids);
    const late = answersLate();
    if (own) noteAnswer(own, response);
    return { offline: false as const, response, ...late };
  } catch (error) {
    if (own) noteFailedSend(own, error, { online, queueable });
    // An order that left the cart was discarded, or changed and sent again: its first version must not come back.
    if (!queueable || own?.liveOnly || (own && !isInCart(own)) || !gatewayStatusOf(error)) throw error;
    queue.reachable = false;
    // Same client and round id as the live write, free or occupied table.
    const entry = await queue.capture(order, total, undefined, ids);
    const late = answersLate();
    if (own && !('late' in late)) forgetUnsentOrder();
    return { offline: true as const, entry, ...late };
  }
}

async function openClientForTable(queue: OfflineOutbox, user: string, table: string): Promise<string | undefined> {
  const local = openTableRow(await queue.list(), table);
  return local?.client_order_id || readOpenTableCheck(user, table)?.clientOrderId;
}

export function resolveOfflineTender(
  profile: OfflineProfile,
  modeOfPayment: string,
  amount: number,
  reference?: string,
): OfflineSettlement['kind'] | null {
  const cfg = resolveOfflineModeConfig(profile, modeOfPayment);
  if (!cfg) return null;
  if (cfg.requires_reference && !reference?.trim()) return null;
  if (exceedsOfflineTenderLimit(profile, amount)) return null;
  if (cfg.type === 'Cash') return 'cash';
  return cfg.requires_reference ? 'mobile-money' : 'offline';
}

export async function submitSettlementOfflineAware<T>({ profile, user, invoice, customer, table, cashier, owner,
  clientOrderId, amount, due, modeOfPayment, reference, referenceDate, roomNumber, discount, tip, orderType, fiscalReceiptRequested = 1, serverOnly = false, confirmedOutage = false, queueOnly = false, localInvoice = false, onlineSettle }: {
  profile: OfflineProfile; user: OfflineUser; invoice: string; customer?: string; table?: string | null;
  cashier?: string; owner?: string; clientOrderId?: string | null; amount: number; due: number; modeOfPayment: string;
  reference?: string; referenceDate?: string; roomNumber?: string; discount?: number; tip?: number; orderType?: string;
  serverOnly?: boolean; confirmedOutage?: boolean; queueOnly?: boolean; localInvoice?: boolean;
  fiscalReceiptRequested?: 0 | 1;
  onlineSettle: (ids?: { clientOrderId: string; roundId: string }) => Promise<T>;
}) {
  const queue = cashierOutbox(profile, user);
  queue.assertSessionAllowed();
  const kind = resolveOfflineTender(profile, modeOfPayment, amount, reference);
  // Discounts, tips, and over-HALO tenders stay online: the outbox replays none of them.
  const haloLimit = Number(
    (profile as { payment_mode_meta?: Record<string, { halo_max_amount?: number }> })
      .payment_mode_meta?.[modeOfPayment]?.halo_max_amount,
  ) || 0;
  const exceedsHalo = haloLimit > 0 && amount > haloLimit + 1e-6;
  // A short named-account settlement leaves a balance owed and stays online-only.
  const queueable = !serverOnly && !!kind && canSettleOffline(profile, user) && !(discount && discount > 0)
    && !(tip && tip > 0) && !exceedsHalo && Number.isFinite(due) && amount >= due - offlineTolerance(profile.currency);
  if (!queueable) {
    if (queueOnly) throw new Error(t('offline.tender_not_allowed', {mode: modeOfPayment}));
    if (confirmedOutage) await assertOfflineActionAllowed('online invoice settlement');
    return { offline: false as const, response: await onlineSettle() };
  }
  const existing = clientOrderId
    ? (await queue.list()).find((row) => row.client_order_id === clientOrderId && row.state === 'pending')
    : undefined;
  const ids = {
    clientOrderId: existing?.client_order_id || clientOrderId || uuid(),
    roundId: existing?.rounds[existing.rounds.length - 1]?.round_id || uuid(),
  };
  if (!queueOnly && (!confirmedOutage || navigator.onLine)) {
    try {
      return { offline: false as const, response: await onlineSettle(ids) };
    } catch (error) {
      if (!(confirmedOutage ? isLinkDown(error) : gatewayStatusOf(error))) throw error;
    }
  }
  queue.reachable = false;
  const cleanedRoom = roomNumber?.trim() || undefined;
  const settlement: OfflineSettlement = {
    kind: kind!, mode_of_payment: modeOfPayment, amount, reference, fiscal_receipt_requested: fiscalReceiptRequested,
    ...(referenceDate ? { reference_date: referenceDate } : {}),
    ...(cleanedRoom ? { room_number: cleanedRoom } : {}),
  };
  if (localInvoice) {
    // settle() re-reads the entry under the outbox lock and checks its outstanding total.
    if (!existing || existing.server_invoice || existing.client_order_id !== invoice) {
      throw new Error(t('offline.invoice_mismatch'));
    }
    return {offline: true as const, entry: await queue.settle(existing.client_order_id, settlement)};
  }
  if (existing && !existing.settlement && !existing.next_round) {
    const entry = await queue.settle(existing.client_order_id, settlement);
    return { offline: true as const, entry };
  }
  const entry = await queue.queueGatewaySettlement({
    clientOrderId: ids.clientOrderId, roundId: ids.roundId, invoice, customer, table, cashier, owner, orderType, settlement,
  });
  return { offline: true as const, entry };
}

export const settleOfflineOrder = ({ profile, user, clientOrderId, kind, modeOfPayment, amount, reference }:
  { profile: OfflineProfile; user: OfflineUser; clientOrderId: string; kind: OfflineSettlement['kind']; modeOfPayment: string; amount: number; reference?: string }) =>
  cashierOutbox(profile, user).settle(clientOrderId, { kind, mode_of_payment: modeOfPayment, amount, reference });
