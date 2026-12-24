import { useSyncExternalStore } from 'react';
import { isLinkDown, parseFrappeError } from '@ury/core';
import { v4 as uuid } from 'uuid';
import type { OfflineOrder } from './outbox';

export type ClosedOrder = { state: 'paid' | 'cancelled'; bill: string } | { state: 'closed' };
/** What the cashier must know about the cart: send it again, change the saved bill, or wait for the link. */
export type UnsentNotice = { state: 'resend' | 'change_saved' | 'not_kept_offline' } | ClosedOrder;

// The server finds a table's open bill by the table. A new order without a table has only the key it
// carries, so the cart keeps one key until it is emptied: after a lost answer the same order must not
// become a second bill. The key is forgotten once the order is confirmed, queued or cleared away.
interface UnsentOrder {
  clientOrderId: string;
  roundId: string;
  content: string;
  /** An answer was lost, so the server may have this order. */
  maybeSaved: boolean;
  /** Changed since then. The outbox adds a whole round, so it would add the saved items again. */
  liveOnly: boolean;
  notice: UnsentNotice | null;
}
let unsent: UnsentOrder | null = null;
const listeners = new Set<() => void>();
function keep(next: UnsentOrder | null): void {
  if (next === unsent) return;
  unsent = next;
  listeners.forEach((listener) => listener());
}
const subscribe = (listener: () => void) => { listeners.add(listener); return () => { listeners.delete(listener); }; };

export function forgetUnsentOrder(): void { keep(null); }
/** An edit takes a line out and puts it back. That is still the same order, also when it is the only line. */
export function editUnsentOrder(edit: () => void): void {
  const before = unsent;
  edit();
  keep(before);
}
export const unsentNotice = (): UnsentNotice | null => unsent?.notice ?? null;
export function useUnsentNotice(): UnsentNotice | null { return useSyncExternalStore(subscribe, unsentNotice); }

export function isTablelessNewOrder(order: Pick<OfflineOrder, 'table' | 'invoice' | 'last_invoice'>): boolean {
  return !order.table && !order.invoice && !order.last_invoice;
}

/** The same key for the whole cart, and a new round each time its content changed. */
export function unsentOrder(order: OfflineOrder): Readonly<UnsentOrder> {
  const content = JSON.stringify(order);
  if (!unsent) {
    keep({ clientOrderId: uuid(), roundId: uuid(), content, maybeSaved: false, liveOnly: false, notice: null });
  } else if (unsent.content !== content) {
    keep({ ...unsent, roundId: uuid(), content, liveOnly: unsent.maybeSaved });
  }
  return unsent!;
}

// One question for whatever empties the cart. DiscardUnsentQuestion shows it in the till's frame.
let answerQuestion: ((discard: boolean) => void) | null = null;
/**
 * Call this before anything empties the cart. Null in normal service, so nobody waits. While the order
 * may already be saved it is the cashier's answer: true to discard it. The bill of this very order
 * replaces the cart without losing anything, so opening that one (`openedKey`) does not ask.
 */
export function askBeforeDiscard(openedKey?: string | null): Promise<boolean> | null {
  const state = unsent?.notice?.state;
  if (state !== 'resend' && state !== 'change_saved' && state !== 'not_kept_offline') return null;
  if (openedKey === unsent!.clientOrderId) return null;
  answerDiscard(false);
  return new Promise((resolve) => { answerQuestion = resolve; listeners.forEach((listener) => listener()); });
}
export function answerDiscard(discard: boolean): void {
  const answer = answerQuestion;
  answerQuestion = null;
  answer?.(discard);
  listeners.forEach((listener) => listener());
}
export function useDiscardQuestion(): boolean { return useSyncExternalStore(subscribe, () => !!answerQuestion); }

/** A 4xx is the server's own refusal and saved nothing. After any other failure of a sent order it may be saved. */
export function noteFailedSend(sent: Readonly<UnsentOrder>, error: unknown, { online, queueable }: { online: boolean; queueable: boolean }): void {
  if (unsent?.clientOrderId !== sent.clientOrderId) return;
  const status = Number((error as { httpStatus?: unknown } | null)?.httpStatus);
  const refused = status >= 400 && status < 500 && status !== 408;
  const maybeSaved = unsent.maybeSaved || (online && !refused);
  const closed = closedOrder(null, error);
  let notice = unsent.notice;
  if (closed) notice = closed;
  else if (maybeSaved && refused && sent.liveOnly) notice = { state: 'change_saved' };
  else if (maybeSaved && !refused) {
    notice = { state: sent.liveOnly && queueable && (!online || isLinkDown(error)) ? 'not_kept_offline' : 'resend' };
  }
  keep({ ...unsent, maybeSaved, notice });
}

/** The server answered: with the saved, still open bill, or with one that was closed in the meantime. */
export function noteAnswer(sent: Readonly<UnsentOrder>, answer: unknown): void {
  const saved = (answer as { message?: { name?: string; docstatus?: number } } | null)?.message;
  if (saved?.name && !saved.docstatus) forgetUnsentOrder();
  else if (unsent?.clientOrderId === sent.clientOrderId) keep({ ...unsent, notice: closedOrder(answer) ?? unsent.notice });
}

/** The bill this key belongs to was paid or cancelled before the order came again. */
export function closedOrder(answer: unknown, error?: unknown): ClosedOrder | null {
  if (error) return parseFrappeError(error, '').includes('URY_ORDER_NOT_OPEN') ? { state: 'closed' } : null;
  const saved = (answer as { message?: { name?: string; docstatus?: number } } | null)?.message;
  if (!saved?.name || !saved.docstatus) return null;
  return { state: saved.docstatus === 1 ? 'paid' : 'cancelled', bill: saved.name };
}
