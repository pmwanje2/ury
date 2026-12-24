/**
 * @vitest-environment jsdom
 * @vitest-environment-options {"url": "http://127.0.0.1:34571/pos"}
 */
// The real Send button, cart store, order client and offline helper against a real HTTP server that
// SAVES the order and then loses the answer. The cart stays, so staff press Send again. That must
// repeat the same order (same client_order_id): with no key, or a new one, sync_order saves a second
// bill and a second kitchen ticket. A table order is safe: the server finds the table's open bill.
import { createServer, type Server } from 'node:http';
import { act } from 'react';
import { within } from '@testing-library/react';
import { createRoot, type Root } from 'react-dom/client';
import { IDBFactory } from 'fake-indexeddb';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { showToast } from '@ury/ui';
import { initI18n } from '../src/i18n';
import { testLocks } from './offline-locks';
import OrderPanel from '../src/components/OrderPanel';
import { cashierOutbox } from '../src/offline/cashier';
import { usePOSStore } from '../src/store/pos-store';

const user = { name: 'cashier@example.com', full_name: 'Cashier', roles: ['Cashier'] };
vi.mock('../src/store/root-store', () => ({
  useRootStore: (select: (state: { user: typeof user }) => unknown) => select({ user }),
}));
vi.mock('../src/components/CustomerSelect', () => ({ CustomerSelect: () => null }));
vi.mock('../src/components/ProductDialog', () => ({ default: () => null }));
vi.mock('../src/components/OrderTypeSelect', () => ({ default: () => null }));
vi.mock('../src/components/CommentDialog', () => ({ default: () => null }));

type Sent = { client_order_id?: string; round_id?: string; items: Array<Record<string, unknown>> };
type Answer = 'dropped' | number | { status?: number; body: object };
const PREVIEW = { subtotal: 1, net_total: 1, discount_amount: 0, grand_total: 1, rounded_total: 1, tax_rows: [], item_taxes: [], efris_warnings: [] };
let answers: Answer[] = [];
let sent: Sent[] = [];
let server: Server;
beforeAll(async () => {
  server = createServer((req, res) => {
    let body = '';
    req.on('data', (part) => { body += part; });
    req.on('end', () => {
      const reply = (status: number, value: object) => {
        res.writeHead(status, { 'Content-Type': 'application/json' }); res.end(JSON.stringify(value));
      };
      if (!req.url?.endsWith('ury_order.sync_order')) { reply(200, { message: req.url?.includes('preview') ? PREVIEW : [] }); return; }
      sent.push(JSON.parse(body)); // the server has the order from here on
      const answer = answers.shift() ?? { body: { message: { name: 'BILL-1', docstatus: 0 } } };
      if (answer === 'dropped') req.socket.destroy();
      else if (typeof answer === 'number') reply(answer, { exception: 'lost' });
      else reply(answer.status ?? 200, answer.body);
    });
  });
  await new Promise<void>((ready) => server.listen(34571, '127.0.0.1', ready));
});
afterAll(() => new Promise<void>((done) => { server.closeAllConnections(); server.close(() => done()); }));

const store = usePOSStore;
const line = (id: string) => ({ id, item: id, item_name: id, name: id, price: 100, rate: 100, quantity: 1 });
const add = (id: string) => act(async () => { await store.getState().addToOrder(line(id) as never); });
const clear = () => act(async () => {
  for (const row of store.getState().activeOrders) await store.getState().removeFromOrder(row.uniqueId!);
});
let host: HTMLDivElement;
let root: Root;
async function open() {
  host = document.createElement('div'); document.body.append(host); root = createRoot(host);
  await act(async () => root.render(<OrderPanel />));
}
async function close() { await act(async () => root.unmount()); host.remove(); }
async function till(capture: 0 | 1, table: string | null = null) {
  const posProfile = { name: 'Till A', cashier: user.name, owner: user.name, currency: 'USD', ury_offline_capture: capture,
    role_allowed_for_billing: [{ role: 'Cashier' }], offline_payment_modes: [], default_customer: { customer: 'Walk In' } };
  store.setState({ ...store.getInitialState(), posProfile: posProfile as never, paymentModes: ['Cash'],
    selectedOrderType: table ? 'Dine In' : 'Take Away', selectedTable: table });
  cashierOutbox(posProfile as never, user).reachable = true;
  await add('TEA'); await open();
}
const outbox = () => cashierOutbox(store.getState().posProfile as never, user);

beforeEach(async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('indexedDB', new IDBFactory());
  Object.defineProperty(navigator, 'locks', { value: testLocks(), configurable: true });
  Object.defineProperty(navigator, 'storage', { value: { persist: async () => true }, configurable: true });
  document.cookie = 'user_id=' + encodeURIComponent(user.name) + '; Path=/';
  await initI18n('en');
  vi.spyOn(showToast, 'error').mockImplementation(() => {});
  vi.spyOn(showToast, 'success').mockImplementation(() => {});
  vi.spyOn(console, 'error').mockImplementation(() => {});
  vi.spyOn(window, 'open').mockImplementation(() => null);
  sent = []; answers = [];
});
afterEach(async () => { await close(); vi.restoreAllMocks(); });

const button = () => within(host).getByRole<HTMLButtonElement>('button', { name: 'Send' });
async function press(count: number) {
  await act(async () => button().click());
  await vi.waitFor(async () => {
    await act(async () => { await new Promise((next) => setTimeout(next, 20)); });
    expect(sent.length).toBe(count);
    expect(host.querySelector('.animate-spin')).toBeNull();
  }, { timeout: 4000, interval: 20 });
}
const ids = (order: Sent) => [order.client_order_id, order.round_id];

describe.each([[0, 'off'], [1, 'on']] as const)('Take Away, offline capture %i (%s)', (capture) => {
  it.each(['dropped', 503] as const)('sent again after a lost answer (%s) keeps its order key', async (lost) => {
    await till(capture); answers = [lost];
    await press(1);
    const queued = await outbox().list();
    expect(sent[0].client_order_id, 'the order must carry a key').toMatch(/^[0-9a-f-]{36}$/);
    if (capture && lost === 503) {
      // The outbox repeats this one by itself, with the key the server already has.
      expect(queued.map((row) => [row.client_order_id, row.rounds[0].round_id])).toEqual([ids(sent[0])]);
      expect(store.getState().activeOrders).toEqual([]);
      return;
    }
    expect(queued).toEqual([]);
    await press(2);
    expect(ids(sent[1]), 'the same order must carry the same key').toEqual(ids(sent[0]));
  });

  it('an item added after a lost answer goes out as a new round of the same order', async () => {
    await till(capture); answers = ['dropped'];
    await press(1);
    await add('PIE');
    await press(2);
    expect(sent[1].client_order_id).toBe(sent[0].client_order_id);
    expect(sent[1].round_id).not.toBe(sent[0].round_id);
    // The server tells sent from added items by this line key, so it may not change between rounds.
    expect(sent[1].items.map((row) => row.item)).toEqual(['TEA', 'PIE']);
    expect(sent[1].items[0].reservation_line_key).toBe(sent[0].items[0].reservation_line_key);
  });

  it('two confirmed orders with the same items are two orders', async () => {
    await till(capture);
    await press(1);
    expect(store.getState().activeOrders).toEqual([]);
    await act(async () => store.setState({ selectedOrderType: 'Take Away', paymentModes: ['Cash'] }));
    await add('TEA');
    await press(2);
    expect(sent[1].client_order_id).toBeTruthy();
    expect(sent[1].client_order_id).not.toBe(sent[0].client_order_id);
  });
});

it('a cart that was emptied after an error starts a new order', async () => {
  await till(0); answers = ['dropped'];
  await press(1);
  await clear(); await add('TEA');
  await press(2);
  expect(sent[0].client_order_id).toBeTruthy();
  expect(sent[1].client_order_id).toBeTruthy();
  expect(sent[1].client_order_id).not.toBe(sent[0].client_order_id);
});

it('the key survives a look at another page', async () => {
  await till(0); answers = ['dropped'];
  await press(1);
  await close(); await open();
  await press(2);
  expect(sent[0].client_order_id).toBeTruthy();
  expect(ids(sent[1])).toEqual(ids(sent[0]));
});

it('a modifier stays with its dish when the till also captures offline', async () => {
  await till(1);
  await act(async () => { await store.getState().addConfiguredItems(line('STEAK') as never,
    [{ ...line('SAUCE'), isModifier: true, lineRole: 'Modifier' }] as never); });
  await press(1);
  const [dish, extra] = sent[0].items.slice(-2);
  expect([dish.item, extra.item]).toEqual(['STEAK', 'SAUCE']);
  expect(extra.custom_parent_line_key).toBe(dish.reservation_line_key);
});

describe('the outbox and an order whose first try may be saved', () => {
  it('an unchanged order is captured under the key of the first try', async () => {
    await till(1); answers = ['dropped'];
    await press(1);
    outbox().reachable = false;
    await press(1);
    expect((await outbox().list()).map((row) => [row.client_order_id, row.rounds[0].round_id])).toEqual([ids(sent[0])]);
  });

  it('a changed order is not captured, because the outbox would add every item again', async () => {
    await till(1); answers = ['dropped', 503];
    await press(1);
    await add('PIE');
    await press(2);
    expect(await outbox().list()).toEqual([]);
    expect(store.getState().activeOrders).toHaveLength(2);
    outbox().reachable = false;
    await press(3);
    expect(sent[2].client_order_id).toBe(sent[0].client_order_id);
    expect(store.getState().activeOrders).toEqual([]);
  });

  it('an order the server refused may still be changed and captured', async () => {
    await till(1); answers = [{ status: 417, body: { exc_type: 'ValidationError' } }, 503];
    await press(1);
    await add('PIE');
    await press(2);
    expect((await outbox().list()).map((row) => row.rounds[0].items.length)).toEqual([2]);
  });
});

describe('the bill was closed before the order came again', () => {
  const refusal = { status: 417, body: { exc_type: 'ValidationError',
    exception: 'frappe.exceptions.ValidationError: URY_ORDER_NOT_OPEN: This order is no longer open.' } };
  it.each([
    ['paid', { body: { message: { name: 'BILL-7', docstatus: 1 } } }, /BILL-7.*has been paid.*no second bill/i],
    ['cancelled', { body: { message: { name: 'BILL-7', docstatus: 2 } } }, /BILL-7.*cancelled.*kitchen will not make it/i],
    ['paid or cancelled, and the cart changed', refusal, /paid or cancelled.*nothing was added/i],
  ])('%s: says so, keeps the cart and makes no new order', async (_state, answer, text) => {
    await till(0); answers = ['dropped', answer, answer];
    await press(1);
    await press(2);
    expect(within(host).getByRole('alert').textContent).toMatch(text);
    expect(within(host).getByRole('alert').textContent).toContain('Discard unsent');
    expect(showToast.success).not.toHaveBeenCalled();
    expect(store.getState().activeOrders).toHaveLength(1);
    await press(3);
    expect(sent[2].client_order_id).toBe(sent[0].client_order_id);
    // Discarding is the way to a new order, and takes the notice away.
    await clear(); await add('TEA');
    expect(within(host).queryByRole('alert')).toBeNull();
    await press(4);
    expect(sent[3].client_order_id).not.toBe(sent[0].client_order_id);
  });
});

it('a table order without offline capture is sent as before, without a key', async () => {
  await till(0, 'T1'); answers = ['dropped'];
  await press(1);
  await press(2);
  expect(sent.map((order) => order.client_order_id)).toEqual([undefined, undefined]);
});

it('a quick second tap does not send the order twice', async () => {
  await till(0);
  await act(async () => { button().click(); await Promise.resolve(); });
  await act(async () => { button().click(); await new Promise((next) => setTimeout(next, 300)); });
  expect(sent).toHaveLength(1);
});
