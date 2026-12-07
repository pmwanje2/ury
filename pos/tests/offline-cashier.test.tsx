import { setFloorSessionMarker } from '../src/lib/floor-session';
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter } from 'react-router-dom';
import { IDBFactory } from 'fake-indexeddb';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { call, db } from '@ury/core';
import { closeTillWithControls } from '../src/lib/till-controls-api';
import { writeConfirmedOpening } from '../src/lib/confirmed-opening';
import { testLocks } from './offline-locks';
import { showToast } from '@ury/ui';
import { initI18n } from '../src/i18n';
import { useRootStore } from '../src/store/root-store';
import { usePOSStore, type OrderItem } from '../src/store/pos-store';
import OrderPanel from '../src/components/OrderPanel';
import { OfflineOutbox } from '../src/offline/outbox';
import Header from '../src/components/Header';
import { PrinterWatchProvider } from '../src/components/PrinterWatch';
import PaymentDialog from '../src/components/PaymentDialog';
import { createPosClosingEntry, submitPosClosingEntry, createSubPosClosing, submitSubPosClosing } from '../src/lib/pos-closing-api';

let container: HTMLDivElement;
let root: Root;

const readyBill = {message: {printed: true, is_reprint: true, next_print_number: 2, requires_reason: false,
  reasons: [], approval: 'none', settle_requires_print: false}};

beforeEach(async () => {
  HTMLElement.prototype.scrollIntoView = vi.fn();
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.spyOn(call, 'get').mockImplementation(async method => method.endsWith('.bill_print_state') ? readyBill : method === 'ury.ury_pos.api.get_shift_state'
    ? { message: {business_date_state: 'current', shift_clock: '2026-12-01 08:00:00'} } : { message: [] });
  vi.stubGlobal('indexedDB', new IDBFactory());
  Object.defineProperty(navigator, 'onLine', { configurable: true, value: false });
  Object.defineProperty(navigator, 'locks', { configurable: true, value: testLocks() });
  await initI18n('en');
  document.cookie = 'user_id=cashier%40example.com';
  setFloorSessionMarker('cashier@example.com', false);
  useRootStore.setState({ user: { name: 'cashier@example.com', full_name: 'Cashier', roles: ['Cashier'] } });
  usePOSStore.setState({ posProfile: { name: 'Till A', ury_offline_capture: 1, default_payment_mode: 'Cash',
    role_allowed_for_billing: [{ role: 'Cashier' }], cashier: 'cashier@example.com', owner: 'cashier@example.com',
    offline_payment_modes: [
      { mode_of_payment: 'Cash', type: 'Cash', allow_offline: true, requires_reference: false },
      { mode_of_payment: 'Mobile Money', type: 'Bank', allow_offline: true, requires_reference: true },
    ] } as any });
  container = document.createElement('div'); document.body.appendChild(container); root = createRoot(container);
});
afterEach(async () => { await act(async () => root.unmount()); container.remove(); vi.restoreAllMocks(); vi.unstubAllGlobals();
  Object.defineProperty(navigator, 'onLine', { configurable: true, value: true }); });

const button = (text: RegExp) => Array.from(document.querySelectorAll('button')).find((b) => text.test(b.textContent || ''))!;

async function queued() {
  const queue = new OfflineOutbox({ profile: usePOSStore.getState().posProfile!, user: useRootStore.getState().user!, print: () => true });
  await queue.capture({ pos_profile: 'Till A', customer: 'Walk In', items: [{ item: 'Tea', item_name: 'Tea', rate: 100, qty: 1 }],
    no_of_pax: 1, invoice: null, last_invoice: null, order_type: 'Take Away' }, 100);
  return queue;
}

test('the real cashier submit persists offline before clearing its cart without a live sync_order', async () => {
  usePOSStore.setState({ isInitializing: false, isUpdatingOrder: false, orderId: null, orderLoading: false,
    selectedOrderType: 'Take Away', selectedCustomer: { id: 'CUST-A', name: 'Walk In' } as any, selectedTable: null, selectedRoom: null,
    paymentModes: ['Cash'], orderComment: '', activeOrders: [{ id: 'Tea', uniqueId: 'T1', name: 'Tea', price: 100, quantity: 1 } as any] });
  vi.spyOn(call, 'post').mockRejectedValue(new TypeError('Network Error'));
  vi.spyOn(window, 'open').mockImplementation(() => ({ document: { write() {}, close() {} }, focus() {}, print() {} }) as any);
  await act(async () => root.render(<OrderPanel />));
  await act(async () => { button(/^Send$/).click(); await vi.waitFor(() => expect(usePOSStore.getState().activeOrders).toEqual([])); });
  expect(call.post).not.toHaveBeenCalled();
  expect(await new OfflineOutbox({ profile: usePOSStore.getState().posProfile!, user: useRootStore.getState().user! }).list()).toHaveLength(1);
});

test.each([false, true])('a held round stays in the cart without an offline ticket (browser online: %s)', async (online) => {
  Object.defineProperty(navigator, 'onLine', { configurable: true, value: online });
  const profile = { ...usePOSStore.getState().posProfile!, ury_enable_hold_fire: 1 };
  const held = { id: 'Tea', uniqueId: 'T1', name: 'Tea', price: 100, quantity: 1, ury_held: 1 };
  usePOSStore.setState({ posProfile: profile, isUpdatingOrder: false, orderId: null, orderLoading: false,
    selectedOrderType: 'Take Away', selectedCustomer: { id: 'CUST-A', name: 'Walk In', phone: '' },
    selectedTable: null, selectedRoom: null, paymentModes: ['Cash'], activeOrders: [held as any] });
  const post = vi.spyOn(call, 'post').mockRejectedValue({ httpStatus: 503 });
  const popup = vi.spyOn(window, 'open').mockReturnValue(null);
  const refused = vi.spyOn(showToast, 'error');
  const saved = vi.spyOn(showToast, 'success');
  await act(async () => root.render(<OrderPanel />));
  await act(async () => { button(/^Send$/).click(); await vi.waitFor(() => expect(refused.mock.calls.length + saved.mock.calls.length).toBeGreaterThan(0)); });
  expect(post).toHaveBeenCalledTimes(online ? 1 : 0);
  expect(refused).toHaveBeenCalledWith(expect.stringMatching(/hold.*(online|offline)/i));
  expect(usePOSStore.getState().activeOrders).toEqual([held]);
  expect(await new OfflineOutbox({ profile, user: useRootStore.getState().user! }).list()).toEqual([]);
  expect(popup).not.toHaveBeenCalled();
});

test('pending outbox disables till close even when the browser is online', async () => {
  await queued(); Object.defineProperty(navigator, 'onLine', { configurable: true, value: true });
  vi.stubGlobal('fetch', vi.fn(async () => { throw new TypeError('Network Error'); }));
  await act(async () => root.render(<MemoryRouter><PrinterWatchProvider><Header /></PrinterWatchProvider></MemoryRouter>));
  await act(async () => button(/^Cashier/).click());
  await vi.waitFor(() => expect(button(/Close Shift/i).disabled).toBe(true));
});

test('logout with a pending outbox warns and preserves queue and caches without sending logout', async () => {
  const q = await queued(); localStorage.setItem('pos_profile', 'cached');
  const request = vi.fn(async () => new Response('{}', { status: 200 })); vi.stubGlobal('fetch', request);
  const warning = vi.spyOn(showToast, 'error');
  await act(async () => root.render(<MemoryRouter><PrinterWatchProvider><Header /></PrinterWatchProvider></MemoryRouter>));
  await act(async () => button(/^Cashier/).click());
  await act(async () => { button(/^Logout$/).click(); await vi.waitFor(() => expect(warning).toHaveBeenCalledWith(expect.stringMatching(/outbox|pending|review/i))); });
  expect(request).not.toHaveBeenCalled(); expect(await q.list()).toHaveLength(1);
  expect(localStorage.getItem('pos_profile')).toBe('cached');
});

test('till close is disabled offline in the real header', async () => {
  await act(async () => root.render(<MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}><PrinterWatchProvider><Header /></PrinterWatchProvider></MemoryRouter>));
  await act(async () => button(/^Cashier/).click());
  expect(button(/Close Shift/i).disabled).toBe(true);
});

test('clear cache preserves pending orders and read caches', async () => {
  await queued(); localStorage.setItem('pos_profile', 'cached');
  const warning = vi.spyOn(showToast, 'error');
  await act(async () => root.render(<MemoryRouter><PrinterWatchProvider><Header /></PrinterWatchProvider></MemoryRouter>));
  await act(async () => button(/^Cashier/).click());
  await act(async () => { button(/^Clear Cache$/).click(); });
  await vi.waitFor(() => expect(warning).toHaveBeenCalledWith(expect.stringMatching(/outbox|pending|review/i)));
  expect(localStorage.getItem('pos_profile')).toBe('cached');
});

test('the cashier can submit a positive extra round to a queued order with a cumulative total', async () => {
  const q = await queued(); const row = (await q.list())[0];
  usePOSStore.setState({ isInitializing: false, isUpdatingOrder: false, orderId: null, orderLoading: false,
    selectedOrderType: 'Take Away', selectedCustomer: { id: 'CUST-A', name: 'Walk In' } as any, selectedTable: null, selectedRoom: null,
    paymentModes: ['Cash'], activeOrders: [{ id: 'Tea', uniqueId: 'T2', name: 'Tea', price: 100, quantity: 1 } as any] });
  vi.spyOn(window, 'open').mockImplementation(() => ({ document: { write() {}, close() {} }, focus() {}, print() {} }) as any);
  await act(async () => root.render(<OrderPanel />));
  let select: HTMLSelectElement | null = null;
  await vi.waitFor(async () => { await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); }); select = container.querySelector('[data-testid="offline-round-target"]'); expect(select?.options.length).toBe(2); });
  await act(async () => { select!.value = row.client_order_id; select!.dispatchEvent(new Event('change', { bubbles: true })); });
  await act(async () => { button(/^Send$/).click(); await vi.waitFor(async () => expect((await q.list())[0].rounds).toHaveLength(2)); });
  const stored = (await q.list())[0];
  expect(stored.client_order_id).toBe(row.client_order_id);
  expect(stored.rounds[1].expected_total).toBe(200);
});

test('an extra round uses the captured customer even after the new-order cart has been reset', async () => {
  const q = await queued(); const row = (await q.list())[0];
  usePOSStore.setState({ isInitializing: false, isUpdatingOrder: false, orderId: null, orderLoading: false,
    selectedOrderType: 'Take Away', selectedCustomer: null, selectedTable: null, selectedRoom: null,
    paymentModes: ['Cash'], activeOrders: [{ id: 'Tea', uniqueId: 'T3', name: 'Tea', price: 100, quantity: 1 } as any] });
  vi.spyOn(window, 'open').mockImplementation(() => ({ document: { write() {}, close() {} }, focus() {}, print() {} }) as any);
  await act(async () => root.render(<OrderPanel />));
  let select: HTMLSelectElement | null = null;
  await vi.waitFor(async () => { await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); }); select = container.querySelector('[data-testid="offline-round-target"]'); expect(select?.options.length).toBe(2); });
  await act(async () => { select!.value = row.client_order_id; select!.dispatchEvent(new Event('change', { bubbles: true })); });
  await act(async () => { button(/^Send$/).click(); await vi.waitFor(async () => expect((await q.list())[0].rounds).toHaveLength(2)); });
  expect((await q.list())[0].order.customer).toBe('Walk In');
});

test('online invoice settlement and discount show an offline refusal instead of posting', async () => {
  usePOSStore.setState({ paymentModes: ['Cash'], fetchPaymentModes: vi.fn(), posProfile: { ...usePOSStore.getState().posProfile!, enable_discount: 1 } });
  const post = vi.spyOn(call, 'post').mockResolvedValue({ message: { docstatus: 1 } });
  await act(async () => root.render(<PaymentDialog order={{ invoice_printed: 1 }} onClose={vi.fn()} grandTotal={100} roundedTotal={100} invoice="ONLINE-1" customer="Walk In" posProfile="Till A" table={null} cashier="cashier@example.com" owner="cashier@example.com" fetchOrders={vi.fn()} clearSelectedOrder={vi.fn()} />));
  await act(async () => button(/^Pay /).click());
  expect(container.textContent).toMatch(/refused offline|not available offline/i);
  expect(post).not.toHaveBeenCalled();
});

test.each([
  ['main draft', () => createPosClosingEntry({} as any)], ['main submit', () => submitPosClosingEntry('C1')],
  ['sub draft', () => createSubPosClosing({} as any)], ['sub submit', () => submitSubPosClosing('C1')],
])('%s cannot bypass offline close through its API wrapper', async (_name, close) => {
  vi.spyOn(db, 'createDoc').mockResolvedValue({ name: 'C1' });
  vi.spyOn(db, 'updateDoc').mockResolvedValue({ name: 'C1' });
  await expect(close()).rejects.toThrow(/offline|outbox/i);
  expect(db.createDoc).not.toHaveBeenCalled(); expect(db.updateDoc).not.toHaveBeenCalled();
});

async function renderCashPayment() {
  usePOSStore.setState({paymentModes: ['Cash'], fetchPaymentModes: vi.fn()});
  await act(async () => root.render(<PaymentDialog order={{invoice_printed: 1}} onClose={vi.fn()}
    grandTotal={100} roundedTotal={100} invoice="INV-A" customer="Guest A" posProfile="Till A"
    table={null} cashier="cashier@example.com" owner="cashier@example.com" fetchOrders={vi.fn()} clearSelectedOrder={vi.fn()} />));
}

test('controlled close refuses a pending outbox before posting the counted drawer', async () => {
  await queued();
  Object.defineProperty(navigator, 'onLine', {configurable: true, value: true});
  const post = vi.spyOn(call, 'post').mockResolvedValue({message: {name: 'CLOSE-1'}});
  await expect(closeTillWithControls({pos_profile: 'Till A', pos_opening_entry: 'OPE-1',
    counted_payments: [], ...{carry_open_checks: 1}})).rejects.toThrow(/outbox|pending/i);
  expect(post).not.toHaveBeenCalled();
});

test('payment recovery disables close and explains the pending outbox', async () => {
  await queued();
  Object.defineProperty(navigator, 'onLine', {configurable: true, value: true});
  vi.mocked(call.get).mockResolvedValue({message: {business_date_state: 'closed'}});
  await renderCashPayment();
  await vi.waitFor(async () => {
    await act(async () => {});
    expect(button(/Close shift & carry over/i)).toBeDisabled();
    expect(container.ownerDocument.querySelector('[role="alert"]')).toHaveTextContent(/outbox/i);
  });
});

test('payment explains the disabled Pay while checking shift status', async () => {
  vi.mocked(call.get).mockReturnValue(new Promise(() => {}));
  await renderCashPayment();
  expect(document.body).toHaveTextContent('Checking shift status…');
  expect(button(/^Pay /)).toBeDisabled();
});

test.each(['POS-SHIFT-002', 'Outdated POS Opening Entry', 'POS-SHIFT-BUSY'])(
  'payment handles a server %s refusal before another capture', async code => {
    Object.defineProperty(navigator, 'onLine', {configurable: true, value: true});
    vi.mocked(call.get).mockImplementation(async name => name.endsWith('.bill_print_state') ? readyBill : {message: {business_date_state: 'current', shift_clock: '2026-12-01 09:00:00'}});
    vi.spyOn(call, 'post').mockRejectedValue(new Error(code));
    await renderCashPayment();
    await act(async () => button(/^Pay /).click());
    if (code === 'POS-SHIFT-BUSY') {
      expect(document.body).toHaveTextContent(/shift is busy.*retry payment/i);
    } else {
      expect(button(/Close shift & carry over/i)).toBeVisible();
      expect(button(/^Pay /)).toBeDisabled();
      expect(document.querySelector('[role="alert"]')).not.toHaveTextContent(/night audit/i);
      expect(vi.mocked(call.get).mock.calls.filter(([method]) => method.endsWith('.get_shift_state'))).toHaveLength(2);
    }
  });

test('payment blocks locally expired shifts during a preflight outage', async () => {
  vi.mocked(call.get).mockRejectedValue({httpStatus: 502});
  const snapshot = {business_date_state: 'current', shift_clock: '2026-12-01 10:00:00',
    shift_clock_received_at: Date.now() - 2000, shift_post_until: '2026-12-01 10:00:01',
    shift_end_reason: 'business_day_end'} as const;
  usePOSStore.setState({posProfile: {...usePOSStore.getState().posProfile!, ...snapshot}});
  await renderCashPayment();
  expect(button(/^Pay /)).toBeDisabled();
  expect(button(/Close shift & carry over/i)).toBeVisible();
});

test('a gateway loss after a full cash settlement queues the same invoice and id without refreshing live orders', async () => {
  Object.defineProperty(navigator, 'onLine', { configurable: true, value: true });
  usePOSStore.setState({ paymentModes: ['Cash'], fetchPaymentModes: vi.fn() });
  vi.mocked(call.get).mockRejectedValue({httpStatus: 502});
  const key = 'ury_offline_opening:cashier@example.com';
  await writeConfirmedOpening(key, {name: 'OPE-1', company: 'Hotel', pos_profile: 'Till A',
    daily_pos_close: true, business_day_end_ms: Date.now() + 3600000}, () => true);
  usePOSStore.setState({posProfile: {...usePOSStore.getState().posProfile!, company: 'Hotel', ...{active_opening_entry: 'OPE-1'}}});
  const clientId = '22222222-2222-4222-8222-222222222222';
  const post = vi.spyOn(call, 'post').mockRejectedValue({ httpStatus: 502 });
  const refresh = vi.fn();
  await act(async () => root.render(<PaymentDialog order={{ invoice_printed: 1, ury_client_order_id: clientId }} onClose={vi.fn()} grandTotal={100} roundedTotal={100} invoice="INV-A" customer="Guest A" posProfile="Till A" table={null} cashier="cashier@example.com" owner="cashier@example.com" fetchOrders={refresh} clearSelectedOrder={vi.fn()} />));
  await act(async () => button(/^Pay /).click());
  const q = new OfflineOutbox({ profile: usePOSStore.getState().posProfile!, user: useRootStore.getState().user! });
  await vi.waitFor(async () => expect(await q.list()).toEqual([expect.objectContaining({ client_order_id: clientId, server_invoice: 'INV-A' })]));
  expect(post).not.toHaveBeenCalled();
  expect(call.get).toHaveBeenCalledWith('ury.ury_pos.api.get_shift_state', {pos_profile: 'Till A'});
  sessionStorage.removeItem(key);
  expect(refresh).not.toHaveBeenCalled();
});

test('a verified unsynced check settles its outbox round without posting the local id', async () => {
  const queue = await queued();
  const [entry] = await queue.list();
  usePOSStore.setState({paymentModes: ['Cash'], fetchPaymentModes: vi.fn(),
    posProfile: {...usePOSStore.getState().posProfile!, company: 'Hotel', active_opening_entry: 'OPE-1'}});
  await writeConfirmedOpening('ury_offline_opening:cashier@example.com', {name: 'OPE-1', company: 'Hotel',
    pos_profile: 'Till A', daily_pos_close: true, business_day_end_ms: Date.now() + 3600000}, () => true);
  Object.defineProperty(navigator, 'onLine', {configurable: true, value: true});
  vi.mocked(call.get).mockImplementation(async name => {
    if (name.endsWith('.bill_print_state')) throw {httpStatus: 404};
    return {message: {business_date_state: 'current', shift_clock: '2026-12-01 08:00:00'}};
  });
  const post = vi.spyOn(call, 'post');
  await act(async () => root.render(<PaymentDialog order={{ury_client_order_id: entry.client_order_id}}
    invoice={entry.client_order_id} customer="Walk In" grandTotal={100} roundedTotal={100} table={null}
    posProfile="Till A" cashier="cashier@example.com" owner="cashier@example.com" fetchOrders={vi.fn()} onClose={vi.fn()} clearSelectedOrder={vi.fn()} />));
  await vi.waitFor(async () => { await act(async () => {}); expect(button(/^Pay /)).toBeEnabled(); });
  await act(async () => button(/^Pay /).click());
  await vi.waitFor(async () => expect((await queue.list())[0].settlement?.amount).toBe(100));
  expect(post).not.toHaveBeenCalled();
  sessionStorage.removeItem('ury_offline_opening:cashier@example.com');
});

test('opening screen logout keeps a pending queue and does not end the server session', async () => {
  const queue = await queued();
  vi.mocked(call.get).mockResolvedValue({ message: { company: 'Company A', allowed_profiles: [], payment_modes: [], permissions: {}, multi_cashier: {} } });
  const { auth } = await import('@ury/core');
  const signOut = vi.spyOn(auth, 'logout').mockResolvedValue(undefined);
  const warning = vi.spyOn(showToast, 'error');
  const { default: Opening } = await import('../src/components/POSOpeningScreen');
  await act(async () => root.render(<Opening />));
  await act(async () => button(/^Logout$/).click());
  await vi.waitFor(() => expect(warning).toHaveBeenCalledWith(expect.stringMatching(/outbox|pending|review/i)));
  expect(signOut).not.toHaveBeenCalled();
  expect(await queue.list()).toHaveLength(1);
});

test('applying a discount is refused offline before the total changes', async () => {
  const { applyCheckDiscount } = await import('../src/lib/discount-api');
  const post = vi.spyOn(call, 'post');
  await expect(
    applyCheckDiscount({
      invoice: 'INV-A',
      pos_profile: 'Till A',
      discount_percent: 10,
      discount_reason: 'Complaint',
    }),
  ).rejects.toThrow(/refused offline/i);
  expect(post).not.toHaveBeenCalled();
});

test('a server logout failure keeps the opening screen and confirmed opening for a retry', async () => {
  const key = 'ury_offline_opening:cashier@example.com';
  sessionStorage.setItem(key, 'confirmed');
  const { auth } = await import('@ury/core');
  vi.spyOn(auth, 'logout').mockRejectedValue(new Error('lost connection'));
  const { clearCashierStorage } = await import('../src/offline/cashier');
  await expect(clearCashierStorage(true)).rejects.toThrow();
  expect(sessionStorage.getItem(key)).toBe('confirmed');
});

test.each([false, true])('fresh carts replay the same dish as distinct lines after a lost ack (first send online: %s)', async (online) => {
  Object.defineProperty(navigator, 'onLine', { configurable: true, value: online });
  const user = useRootStore.getState().user!;
  const profile = usePOSStore.getState().posProfile!;
  const live = vi.spyOn(call, 'post').mockRejectedValue({ httpStatus: 503 });
  vi.spyOn(window, 'open').mockImplementation(() => ({ document: { write() {}, close() {} }, focus() {}, print() {} }) as any);
  const addTea = async () => {
    usePOSStore.setState({ isUpdatingOrder: false, orderId: null, orderLoading: false, activeOrders: [],
      selectedOrderType: 'Take Away', selectedCustomer: { id: 'CUST-A', name: 'Walk In', phone: '' },
      selectedTable: null, selectedRoom: null, paymentModes: ['Cash'] });
    await usePOSStore.getState().addToOrder({ id: 'Tea', name: 'Tea', price: 100, quantity: 1 } as any);
  };
  await act(async () => { await addTea(); root.render(<OrderPanel />); });
  await act(async () => { button(/^Send$/).click(); await vi.waitFor(() => expect(usePOSStore.getState().activeOrders).toEqual([])); });
  const requests: Array<{ round_id: string; items: { reservation_line_key?: string }[] }> = [];
  const queue = new OfflineOutbox({ profile, user, request: async (url, init) => {
    if (String(url).endsWith('get_logged_user')) return Response.json({ message: user.name });
    requests.push(JSON.parse(String(init?.body)));
    if (requests.length === 2) return new Response(null, { status: 503 });
    return Response.json({ message: { name: 'INV-1' } });
  } });
  const [first] = await queue.list();
  await act(async () => { await addTea(); });
  const select = container.querySelector<HTMLSelectElement>('[data-testid="offline-round-target"]')!;
  await act(async () => { select.value = first.client_order_id; select.dispatchEvent(new Event('change', { bubbles: true })); });
  await act(async () => { button(/^Send$/).click(); await vi.waitFor(async () => expect((await queue.list())[0].rounds).toHaveLength(2)); });
  await act(async () => { await queue.replay(); await queue.replay(); });
  expect(requests).toHaveLength(3);
  expect(requests[2]).toEqual(requests[1]);
  expect(requests[0].round_id).not.toBe(requests[1].round_id);
  const keys = requests.slice(0, 2).map(r => r.items[0].reservation_line_key);
  expect(keys.every(Boolean)).toBe(true);
  expect(keys[1]).not.toBe(keys[0]);
  if (online) expect(live).toHaveBeenCalledWith(expect.stringContaining('sync_order'), expect.objectContaining({
    round_id: requests[0].round_id, items: requests[0].items,
  }));
  expect(await queue.list()).toEqual([]);
});

test('full cash payment after split navigation uses the selected check identity', async () => {
  const { mapSplitGroupInvoiceToPOSInvoice } = await import('../src/lib/invoice-api');
  Object.defineProperty(navigator, 'onLine', { configurable: true, value: true });
  usePOSStore.setState({ paymentModes: ['Cash'], fetchPaymentModes: vi.fn() });
  const client = '11111111-1111-4111-8111-111111111111';
  const post = vi.spyOn(call, 'post').mockResolvedValue({ message: { status: 'Submitted' } });
  for (const [invoice, id] of [['INV-B', null], ['INV-A', client]] as const) {
    const order = mapSplitGroupInvoiceToPOSInvoice({ name: invoice, invoice_printed: 1, ury_client_order_id: id } as any);
    await act(async () => root.render(<PaymentDialog key={invoice} order={order} onClose={vi.fn()} grandTotal={100} roundedTotal={100} invoice={invoice} customer="Walk In" posProfile="Till A" table={null} cashier="Cashier" owner="Cashier" fetchOrders={vi.fn()} clearSelectedOrder={vi.fn()} />));
    await act(async () => { button(/^Pay /).click(); await vi.waitFor(() => expect(post).toHaveBeenCalledWith(expect.stringContaining('make_invoice'), expect.objectContaining({ invoice }))); });
    const payload = post.mock.lastCall![1] as { client_order_id: string };
    if (id) expect(payload.client_order_id).toBe(id);
    else { expect(payload.client_order_id).toMatch(/^[0-9a-f-]{36}$/); expect(payload.client_order_id).not.toBe(client); }
  }
});

test.each(['Take Away', 'Dine In'])('new offline %s orders use the profile native walk-in customer after cart reset without searching the server', async (orderType) => {
  usePOSStore.setState({ posProfile: { ...usePOSStore.getState().posProfile!, default_customer: { customer: 'Native Walk In' } },
    isInitializing: false, isUpdatingOrder: false, orderId: null, orderLoading: false,
    selectedOrderType: orderType, selectedCustomer: null, selectedTable: orderType === 'Dine In' ? 'Table 1' : null, selectedRoom: null,
    paymentModes: ['Cash'], activeOrders: [{ id: 'Tea', uniqueId: 'T4', name: 'Tea', price: 100, quantity: 1 } as any] });
  vi.spyOn(window, 'open').mockImplementation(() => ({ document: { write() {}, close() {} }, focus() {}, print() {} }) as any);
  await act(async () => root.render(<OrderPanel />));
  const q = new OfflineOutbox({ profile: usePOSStore.getState().posProfile!, user: useRootStore.getState().user! });
  await act(async () => { button(/^Send$/).click(); await vi.waitFor(async () => expect(await q.list()).toHaveLength(1)); });
  const rows = await q.list();
  expect(rows[0].order.customer).toBe('Native Walk In');
  expect(usePOSStore.getState().activeOrders).toEqual([]);
});

test.each(['Take Away', 'Dine In'])('anonymous offline %s without a profile customer is refused and retains its cart', async (orderType) => {
  usePOSStore.setState({ isInitializing: false, isUpdatingOrder: false, orderId: null, orderLoading: false,
    selectedOrderType: orderType, selectedCustomer: null, selectedTable: orderType === 'Dine In' ? 'Table 1' : null, selectedRoom: null,
    paymentModes: ['Cash'], activeOrders: [{ id: 'Tea', uniqueId: 'T5', name: 'Tea', price: 100, quantity: 1 } as unknown as OrderItem] });
  const post = vi.spyOn(call, 'post');
  const warning = vi.spyOn(showToast, 'error');
  await act(async () => root.render(<OrderPanel />));
  await act(async () => button(/^Send$/).click());
  expect(warning).toHaveBeenCalledWith(expect.stringMatching(/select a customer/i));
  expect(post).not.toHaveBeenCalled();
  const q = new OfflineOutbox({ profile: usePOSStore.getState().posProfile!, user: useRootStore.getState().user! });
  expect(await q.list()).toEqual([]);
  expect(usePOSStore.getState().activeOrders).toEqual([
    expect.objectContaining({ id: 'Tea', quantity: 1 }),
  ]);
  expect(container.textContent).toContain('Tea');
  expect(button(/^Send$/).disabled).toBe(false);
});

test.each([true, false])('a confirmed till queues cash when the transport drops (browser online %s)', async online => {
  Object.defineProperty(navigator, 'onLine', {configurable: true, value: online});
  const outage = new TypeError('Failed to fetch');
  vi.mocked(call.get).mockRejectedValue(outage);
  vi.spyOn(call, 'post').mockRejectedValue(outage);
  const key = 'ury_offline_opening:cashier@example.com';
  await writeConfirmedOpening(key, {name: 'OPEN-A', pos_profile: 'Till A', company: 'Hotel',
    daily_pos_close: true, business_day_end_ms: Date.now() + 3600000}, () => true);
  const profile = {...usePOSStore.getState().posProfile!, company: 'Hotel', active_opening_entry: 'OPEN-A'};
  usePOSStore.setState({posProfile: profile});
  const queue = new OfflineOutbox({profile, user: useRootStore.getState().user!});
  try {
    await renderCashPayment();
    await act(async () => button(/^Pay /).click());
    await vi.waitFor(async () => expect(await queue.list()).toEqual([expect.objectContaining({
      server_invoice: 'INV-A', settlement: expect.objectContaining({kind: 'cash', amount: 100}),
    })]));
  } finally { sessionStorage.removeItem(key); }
});
