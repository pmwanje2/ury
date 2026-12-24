import { parseFrappeError } from '@ury/core';
import { v4 as uuid } from 'uuid';
import type { OfflineOrder } from './outbox';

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
}
let unsent: UnsentOrder | null = null;

export function forgetUnsentOrder(): void { unsent = null; }

export function isTablelessNewOrder(order: Pick<OfflineOrder, 'table' | 'invoice' | 'last_invoice'>): boolean {
  return !order.table && !order.invoice && !order.last_invoice;
}

/** The same key for the whole cart, and a new round each time its content changed. */
export function unsentOrder(order: OfflineOrder): Readonly<UnsentOrder> {
  const content = JSON.stringify(order);
  if (!unsent) {
    unsent = { clientOrderId: uuid(), roundId: uuid(), content, maybeSaved: false, liveOnly: false };
  } else if (unsent.content !== content) {
    unsent = { ...unsent, roundId: uuid(), content, liveOnly: unsent.maybeSaved };
  }
  return unsent;
}

/** A 4xx is the server's own refusal and saved nothing. After any other failure the order may be saved. */
export function noteFailedSend(sent: Readonly<UnsentOrder>, error: unknown): void {
  const status = Number((error as { httpStatus?: unknown } | null)?.httpStatus);
  const refused = status >= 400 && status < 500 && status !== 408;
  if (!refused && unsent?.clientOrderId === sent.clientOrderId) unsent = { ...unsent, maybeSaved: true };
}

/** The server answered with the saved, still open bill. */
export function isConfirmed(answer: unknown): boolean {
  const saved = (answer as { message?: { name?: string; docstatus?: number } } | null)?.message;
  return !!saved?.name && !saved.docstatus;
}

export type ClosedOrder = { state: 'paid' | 'cancelled'; bill: string } | { state: 'closed' };

/** The bill this key belongs to was paid or cancelled before the order came again. */
export function closedOrder(answer: { message?: unknown } | null, error?: unknown): ClosedOrder | null {
  if (error) return parseFrappeError(error, '').includes('URY_ORDER_NOT_OPEN') ? { state: 'closed' } : null;
  const saved = answer?.message as { name?: string; docstatus?: number } | undefined;
  if (!saved?.name || !saved.docstatus) return null;
  return { state: saved.docstatus === 1 ? 'paid' : 'cancelled', bill: saved.name };
}
