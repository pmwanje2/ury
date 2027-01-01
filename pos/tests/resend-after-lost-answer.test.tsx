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
import { fireEvent, within } from '@testing-library/react';
import { createRoot, type Root } from 'react-dom/client';
import { IDBFactory } from 'fake-indexeddb';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { showToast } from '@ury/ui';
import { initI18n } from '../src/i18n';
import { testLocks } from './offline-locks';
import DiscardUnsentQuestion from '../src/components/DiscardUnsentQuestion';
import OrderPanel from '../src/components/OrderPanel';
import { cashierOutbox } from '../src/offline/cashier';
import { usePOSStore } from '../src/store/pos-store';

const user = { name: 'cashier@example.com', full_name: 'Cashier', roles: ['Cashier'] };
vi.mock('../src/store/root-store', () => ({
  useRootStore: (select: (state: { user: typeof user }) => unknown) => select({ user }),
}));
vi.mock('../src/components/CustomerSelect', () => ({ CustomerSelect: () => null }));
vi.mock('../src/components/OrderTypeSelect', () => ({ default: () => null }));
vi.mock('../src/components/CommentDialog', () => ({ default: () => null }));

type Sent = { client_order_id?: string; round_id?: string; items: Array<Record<string, unknown>> };
type Answer = 'dropped' | 'late' | number | { status?: number; body: object };
const PREVIEW = { subtotal: 1, net_total: 1, discount_amount: 0, grand_total: 1, rounded_total: 1, tax_rows: [], item_taxes: [], efris_warnings: [] };
let answers: Answer[] = [];
let sent: Sent[] = [];
let late: Array<(lost?: 'dropped' | 503) => void> = []; // answers the test gives later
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
      else if (answer === 'late') late.push((lost) => (lost === 'dropped' ? req.socket.destroy()
        : lost ? reply(lost, { exception: 'lost' }) : reply(200, { message: { name: 'BILL-LATE', docstatus: 0 } })));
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
  await act(async () => root.render(<><OrderPanel /><DiscardUnsentQuestion /></>));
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
  sent = []; answers = []; late = [];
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
const alert = () => within(host).queryByRole('alert')?.textContent ?? null;
const RESEND = 'This order may already be saved. Press Send again. Don\'t reload the page and don\'t enter it again.';
const CHANGE_IT_THERE = 'This order may already be saved. Open it in Orders and change it there. Don\'t discard it and enter it again.';
const discard = () => act(async () => within(host).getByRole('button', { name: 'Discard unsent' }).click());
const dialog = () => within(host).queryByRole('dialog');
const question = () => dialog()?.querySelector('p')?.textContent ?? null;
const answer = (name: string) => act(async () => within(dialog()!).getByRole('button', { name }).click());
const bin = () => host.querySelector('.lucide-trash-2')!.closest('button')!;
const minus = () => within(host).getAllByRole('button', { name: '-' })[0];
const refused = (message: string) => ({ status: 417, body: { exc_type: 'ValidationError',
  _server_messages: JSON.stringify([JSON.stringify({ message })]) } });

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
    expect(alert(), 'say why it was not kept offline, and what to do').toMatch(
      /not kept offline.*first items may already be saved.*twice.*don't discard it.*back.*press Send again/i);
    expect(showToast.error).toHaveBeenCalledTimes(1); // only for the first, lost answer
    outbox().reachable = false;
    await press(3);
    expect(alert()).toBeNull();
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

it('a changed order is not sent or kept without a connection, and the till says why', async () => {
  await till(1); answers = ['dropped'];
  await press(1);
  await add('PIE');
  const online = vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(false);
  await press(1);
  expect(await outbox().list()).toEqual([]);
  expect(alert()).toMatch(/not kept offline/i);
  online.mockReturnValue(true);
  await press(2);
  expect(sent[1].client_order_id).toBe(sent[0].client_order_id);
  expect(alert()).toBeNull();
});

describe('what the till says after a lost answer', () => {
  it.each(['dropped', 500, 503] as const)('%s: send it again, for as long as the cart is there', async (lost) => {
    await till(0); answers = [lost];
    expect(alert()).toBeNull();
    await press(1);
    expect(alert()).toBe(RESEND);
    await add('PIE'); // also when the next guest's items go into the failed cart
    expect(alert()).toBe(RESEND);
    await close(); await open();
    expect(alert(), 'also after a look at another page').toBe(RESEND);
    await press(2);
    expect(alert()).toBeNull();
  });

  it('nothing after a plain refusal, which saves nothing', async () => {
    await till(0); answers = [refused('TEA is sold out')];
    await press(1);
    expect(alert()).toBeNull();
    expect(showToast.error).toHaveBeenCalledWith('TEA is sold out');
  });

  it('nothing when the order never left the till', async () => {
    await till(0);
    vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(false);
    await press(0);
    expect(showToast.error).toHaveBeenCalled();
    expect(alert()).toBeNull();
  });

  it.each(['Choose a reason before continuing.', 'URY_ORDER_CHANGED: This order was changed after it was saved.'])(
    'an item was swapped and the server refuses (%s): change it in Orders', async (message) => {
      await till(0); answers = ['dropped', refused(message), refused(message)];
      await press(1);
      const tea = store.getState().activeOrders[0].uniqueId!;
      await add('COFFEE');
      await act(async () => { await store.getState().removeFromOrder(tea); });
      await press(2);
      expect(sent[1].client_order_id).toBe(sent[0].client_order_id);
      expect(sent[1].items.map((row) => row.item)).toEqual(['COFFEE']);
      expect(alert()).toBe(CHANGE_IT_THERE);
      expect(showToast.error).toHaveBeenLastCalledWith(message);
      expect(showToast.success).not.toHaveBeenCalled();
      expect(store.getState().activeOrders).toHaveLength(1);
      await press(3);
      expect(alert()).toBe(CHANGE_IT_THERE);
      // The saved bill was opened from Orders: the notice was about the cart it replaced.
      await act(async () => store.setState({ isUpdatingOrder: true, orderId: 'BILL-1' }));
      expect(alert()).toBeNull();
    });

  it('Discard unsent asks first, because one tap and a new entry make a second bill', async () => {
    await till(0); answers = ['dropped'];
    await press(1);
    await discard();
    expect(question()).toBe('The order in the cart may already be saved. Check Orders first. Discard it anyway?');
    expect(store.getState().activeOrders).toHaveLength(1);
    await answer('Cancel');
    expect(question()).toBeNull();
    expect(alert()).toBe(RESEND);
    await press(2);
    expect(ids(sent[1]), 'still the same order').toEqual(ids(sent[0]));
  });

  it('a confirmed Discard unsent empties the cart, takes the notice away and starts a new order', async () => {
    await till(0); answers = ['dropped'];
    await press(1);
    await add('PIE');
    await discard(); await answer('Discard unsent');
    expect(store.getState().activeOrders).toEqual([]);
    expect(question()).toBeNull();
    expect(alert()).toBeNull();
    await add('TEA');
    await press(2);
    expect(sent[1].client_order_id).not.toBe(sent[0].client_order_id);
  });

  it.each([
    ['the server refuses the changed order', 0, refused('URY_ORDER_CHANGED'), CHANGE_IT_THERE],
    ['the changed order was not kept offline', 1, 503, 'not kept offline'],
  ] as const)('Discard unsent also asks when %s', async (_state, capture, second, text) => {
    await till(capture); answers = ['dropped', second];
    await press(1);
    await add('PIE');
    await press(2);
    expect(alert()).toContain(text);
    await discard();
    expect(question()).toMatch(/may already be saved/);
    expect(store.getState().activeOrders).toHaveLength(2);
  });

  it.each([['before the first Send', []], ['after a plain refusal', [refused('TEA is sold out')]]])(
    'Discard unsent does not ask %s, when nothing can be saved', async (_when, first) => {
      await till(0); answers = [...first];
      if (first.length) await press(1);
      await discard();
      expect(question()).toBeNull();
      expect(store.getState().activeOrders).toEqual([]);
    });
});

describe('changing the only item after a lost answer', () => {
  it('a note on it keeps the order key', async () => {
    await till(0); answers = ['dropped'];
    await press(1);
    await act(async () => within(host).getByTitle('Edit item').click());
    await vi.waitFor(() => expect(dialog()).not.toBeNull());
    await act(async () => fireEvent.change(within(dialog()!).getByRole('textbox'), { target: { value: 'no sugar' } }));
    await answer('Update Order');
    expect(store.getState().activeOrders.map((row) => [row.item, row.comment])).toEqual([['TEA', 'no sugar']]);
    expect(alert()).toBe(RESEND);
    await press(2);
    expect(sent[1].client_order_id).toBe(sent[0].client_order_id);
  });

  it.each([['bin', bin], ['minus', minus]])('the %s asks first, because it empties the cart too', async (_name, tap) => {
    await till(0); answers = ['dropped'];
    await press(1);
    await act(async () => tap().click());
    expect(question()).toMatch(/may already be saved/);
    expect(store.getState().activeOrders).toHaveLength(1);
    await answer('Discard unsent');
    expect(store.getState().activeOrders).toEqual([]);
    expect(alert()).toBeNull();
  });

  it.each([['bin', bin], ['minus', minus]])('the %s does not ask while another item stays', async (_name, tap) => {
    await till(0); answers = ['dropped'];
    await press(1);
    await add('PIE');
    await act(async () => tap().click());
    expect(question()).toBeNull();
    expect(store.getState().activeOrders.map((row) => row.item)).toEqual(['PIE']);
    expect(alert()).toBe(RESEND);
  });

  it.each([['bin', bin], ['minus', minus]])('the %s does not ask when nothing can be saved', async (_name, tap) => {
    await till(0);
    await act(async () => tap().click());
    expect(question()).toBeNull();
    expect(store.getState().activeOrders).toEqual([]);
  });
});

describe('the register is opened again while Send still waits for its answer', () => {
  /** Send, look at another page, come back: the buttons work again, the answer is still under way. */
  async function sendAndComeBack(capture: 0 | 1 = 0) {
    await till(capture); answers = ['late'];
    await act(async () => button().click());
    await vi.waitFor(() => expect(late).toHaveLength(1));
    await close(); await open();
  }
  const settle = (lost?: 'dropped' | 503) => act(async () => { late.shift()!(lost); await new Promise((next) => setTimeout(next, 150)); });

  it.each([['bin', bin], ['minus', minus]])('the %s on the only item asks, and Cancel keeps the order key', async (_name, tap) => {
    await sendAndComeBack();
    await act(async () => tap().click());
    expect(question()).not.toBeNull();
    await answer('Cancel');
    await settle('dropped');
    await press(2);
    expect(ids(sent[1])).toEqual(ids(sent[0]));
  });

  it('a saved order leaves the cart, also while the question is open', async () => {
    await sendAndComeBack();
    await act(async () => bin().click());
    expect(question()).not.toBeNull();
    await settle();
    expect([dialog(), alert(), store.getState().activeOrders]).toEqual([null, null, []]);
  });

  it('the answer to the first Send does not end an order that was changed and sent again', async () => {
    await sendAndComeBack();
    await add('PIE'); answers = ['dropped'];
    await press(2);
    await settle();
    expect(store.getState().activeOrders.map((row) => row.name)).toEqual(['TEA', 'PIE']);
    expect(alert()).toBe(RESEND);
    await press(3);
    expect(ids(sent[2])).toEqual(ids(sent[1]));
    expect(sent[1].client_order_id).toBe(sent[0].client_order_id);
    expect(store.getState().activeOrders).toEqual([]);
  });

  it('an order changed meanwhile is not captured, because the outbox would add the first items again', async () => {
    await sendAndComeBack(1);
    await add('PIE'); answers = [503];
    await press(2);
    expect(await outbox().list()).toEqual([]);
    expect(store.getState().activeOrders.map((row) => row.name)).toEqual(['TEA', 'PIE']);
  });

  it('the first version is not captured once the changed order was sent, because its items would be added twice', async () => {
    await sendAndComeBack(1);
    await add('PIE');
    await press(2);
    expect(store.getState().activeOrders).toEqual([]);
    await settle(503);
    expect(await outbox().list()).toEqual([]);
  });

  it('a discarded order is not captured, because it would become a bill later', async () => {
    await sendAndComeBack(1);
    await clear();
    await settle(503);
    expect(await outbox().list()).toEqual([]);
  });

  it('the late answer to a table order leaves a waiting Take Away in the cart, so it can still be captured', async () => {
    await till(1, 'T1'); answers = ['late', 'late'];
    await act(async () => button().click());
    await vi.waitFor(() => expect(late).toHaveLength(1));
    await close(); await open();
    await act(async () => store.getState().setSelectedOrderType('Take Away'));
    await add('PIE');
    await act(async () => button().click());
    await vi.waitFor(() => expect(late).toHaveLength(2));
    await settle(); // the table order is saved
    const inCart = store.getState().activeOrders.map((row) => row.name);
    await settle(503); // the Take Away is not
    const queued = (await outbox().list()).map((row) => row.client_order_id);
    expect([inCart, queued]).toEqual([['PIE'], [sent[1].client_order_id]]);
    expect(store.getState().activeOrders).toEqual([]);
  });

  it('the late answer to a discarded order leaves the next order and its key alone', async () => {
    await sendAndComeBack();
    await clear();
    await add('PIE'); answers = ['dropped'];
    await press(2);
    await settle();
    expect(store.getState().activeOrders.map((row) => row.name)).toEqual(['PIE']);
    expect(alert()).toBe(RESEND);
    await press(3);
    expect(sent[1].client_order_id).not.toBe(sent[0].client_order_id);
    expect(ids(sent[2])).toEqual(ids(sent[1]));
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
    await close(); await open();
    expect(within(host).getByRole('alert').textContent, 'also after a look at another page').toMatch(text);
    await press(3);
    expect(sent[2].client_order_id).toBe(sent[0].client_order_id);
    // Discarding is the way to a new order, as the notice says: no question, and the notice goes.
    await discard(); await add('TEA');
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
