// After a lost answer the order in the cart may already be a bill. Its order key lives only as long as
// the cart, so whatever empties the cart must ask first: a table, a reservation, another bill, another
// order type. Real pages, frame, cart store and order key; only the server is replaced.
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { showToast } from '@ury/ui';
import AppLayout from '../src/components/AppLayout';
import OrderTypeSelect from '../src/components/OrderTypeSelect';
import Orders from '../src/pages/Orders';
import Reservations from '../src/pages/Reservations';
import TableView from '../src/pages/Table';
import { initI18n } from '../src/i18n';
import { cashierOutbox, submitOrderOfflineAware } from '../src/offline/cashier';
import { forgetUnsentOrder, noteFailedSend, unsentNotice, unsentOrder } from '../src/offline/unsent-order';
import type { OfflineOrder } from '../src/offline/outbox';
import { usePOSStore as store } from '../src/store/pos-store';

const server = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), getDocList: vi.fn() }));
vi.mock('@ury/core', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@ury/core')>();
  Object.assign(actual.call, { get: server.get, post: server.post });
  Object.assign(actual.db, { getDocList: server.getDocList, getCount: vi.fn(async () => 1) });
  return { ...actual, call: actual.call, db: actual.db };
});
const root = vi.hoisted(() => ({
  user: { name: 'captain@fixture.invalid', roles: ['URY Captain'] }, ordersOwner: 'captain@fixture.invalid',
  orders: [] as unknown[], ordersOffline: false, orderLoading: false, error: null, selectedStatus: 'Unbilled',
  pagination: { currentPage: 1, hasNextPage: false }, selectedOrder: null as unknown, selectedOrderItems: [],
  selectedOrderTaxes: [], selectedOrderLoading: false, selectedOrderError: null, orderSearchQuery: '',
  fetchOrders: vi.fn(), setSelectedStatus: vi.fn(), selectOrder: vi.fn(), clearSelectedOrder: vi.fn(),
}));
vi.mock('../src/store/root-store', () => ({
  useRootStore: Object.assign((select?: (state: typeof root) => unknown) => (select ? select(root) : root),
    { getState: () => root, setState: vi.fn(), subscribe: () => () => {} }),
}));
vi.mock('../src/components/Header', () => ({ default: () => null }));
vi.mock('../src/components/Footer', () => ({ default: () => null }));
vi.mock('../src/components/ServiceRequestAlert', () => ({ default: () => null, useOpenServiceRequestTables: () => new Map() }));
vi.mock('../src/components/OfflineBanner', () => ({ default: () => null }));
vi.mock('../src/components/TableSelectionDialog', () => ({ default: () => null }));
vi.mock('../src/components/ApprovalPinProvider', () => ({
  ApprovalPinProvider: ({ children }: { children: React.ReactNode }) => children,
}));

const RESERVATION = 'ury.ury.api.table_reservation.';
const now = new Date();
const today = [now.getFullYear(), now.getMonth() + 1, now.getDate()].map(n => String(n).padStart(2, '0')).join('-');
const booking = {
  name: 'TR-1', branch: 'Branch A', reserved_table: 'Table 1', customer: 'CUST-1', customer_name: 'Grace',
  customer_phone: '+256772123456', no_of_pax: 4, reserved_at: `${today} 19:00:00`, status: 'Confirmed',
  is_lock_window_active: true, buffer_minutes: 30, grace_minutes: 15, duration_minutes: 90,
};
const bill = {
  name: 'BILL-2', status: 'Draft', docstatus: 0, customer: 'Walk In', customer_name: 'Walk In', order_type: 'Take Away',
  restaurant_table: null, invoice_printed: 0, rounded_total: 500, grand_total: 500, modified: `${today} 12:00:00`,
  posting_date: today, posting_time: '12:00:00', custom_guest_label: '', ury_client_order_id: 'another-order',
  items: [{ name: 'row-1', item_code: 'PIE', item_name: 'Pie', qty: 1, rate: 500, amount: 500 }],
};
let reservations: unknown[] = [];

beforeEach(async () => {
  vi.clearAllMocks();
  sessionStorage.clear();
  document.cookie = `user_id=${encodeURIComponent(root.user.name)}; Path=/`;
  await initI18n('en');
  Element.prototype.scrollTo = vi.fn() as never;
  vi.spyOn(showToast, 'error').mockImplementation(() => 'toast');
  root.selectedOrder = null; root.orders = []; reservations = [];
  server.getDocList.mockImplementation(async (doctype: string) => {
    if (doctype === 'URY Room') return [{ name: 'Dining', branch: 'Branch A' }];
    if (doctype === 'URY Table') return [{ name: 'Table 1', occupied: 0, latest_invoice_time: null, is_take_away: 0,
      restaurant_room: 'Dining', table_shape: 'Square', no_of_seats: 4 }];
    return [];
  });
  server.get.mockImplementation(async (endpoint: string) => {
    if (endpoint === `${RESERVATION}get_branch_reservation_settings`) {
      return { message: { enable_reservation: reservations.length ? 1 : 0, buffer_time: 30, grace_period: 15 } };
    }
    if (endpoint === `${RESERVATION}get_active_reservations`) return { message: reservations };
    if (endpoint === `${RESERVATION}check_table_reservation`) return { message: reservations[0] ?? null };
    return { message: null };
  });
  server.post.mockResolvedValue({ message: true });
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({ message: bill }) })));
});
afterEach(() => { forgetUnsentOrder(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

const row = { id: 'TEA', item: 'TEA', item_name: 'TEA', name: 'TEA', uniqueId: 'L1', price: 100, quantity: 1 };
/** One Take Away order in the cart; `lost` is what the till got back when it was sent. */
function cart(lost?: { httpStatus?: number }) {
  store.setState({ ...store.getInitialState(), selectedOrderType: 'Take Away', activeOrders: [row] as never,
    posProfile: { name: 'Till A', branch: 'Branch A', role_allowed_for_billing: [], transfer_role_permissions: [] } as never });
  const sent = unsentOrder({ items: [{ item: 'TEA', qty: 1 }] } as unknown as OfflineOrder);
  if (lost) noteFailedSend(sent, lost, { online: true, queueable: false });
  return sent.clientOrderId;
}
const LOST = { httpStatus: 503 };
/** The same order, sent for real over a slow line: the answer comes when the test gives it. */
function slowSend() {
  const key = cart();
  const profile = store.getState().posProfile as never;
  cashierOutbox(profile, root.user as never).reachable = true;
  let answer!: (value: unknown) => void;
  let fail!: (error: unknown) => void;
  const done = submitOrderOfflineAware({ profile, user: root.user as never, order: { items: [{ item: 'TEA', qty: 1 }] } as never,
    total: 100, onlineSubmit: () => new Promise((resolve, reject) => { answer = resolve; fail = reject; }) }).catch(() => {});
  return { key, answer: (value: unknown) => act(async () => { answer(value); await done; }),
    fail: (error: unknown) => act(async () => { fail(error); await done; }) };
}
async function show(path: string) {
  render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route element={<AppLayout />}>
          <Route path="/tables" element={<TableView />} />
          <Route path="/reservations" element={<Reservations />} />
          <Route path="/orders" element={<Orders />} />
          <Route path="/register" element={<><div>REGISTER</div><OrderTypeSelect /></>} />
        </Route>
      </Routes>
    </MemoryRouter>,
  );
}
const press = (within_: HTMLElement, name: RegExp | string) =>
  act(async () => { fireEvent.click(within(within_).getByRole('button', { name })); });
const QUESTION = 'The order in the cart may already be saved. Check Orders first. Discard it anyway?';
const question = () => screen.queryAllByRole('dialog').find(dialog => dialog.textContent?.includes(QUESTION)) ?? null;
const inCart = () => store.getState().activeOrders.map(line => line.name);
const key = () => unsentOrder({ items: [{ item: 'TEA', qty: 1 }] } as unknown as OfflineOrder).clientOrderId;
/** Nothing has left the cart, and the order in it is still the one that was sent. */
function expectKept(sent: string) {
  expect(inCart()).toEqual(['TEA']);
  expect(unsentNotice()).toEqual({ state: 'resend' });
  expect(key()).toBe(sent);
}

async function tapTable() {
  await show('/tables');
  const card = await waitFor(() => {
    const found = [...document.querySelectorAll<HTMLElement>('[role="button"]')].find(el => el.textContent?.includes('Table 1'));
    expect(found).toBeDefined();
    return found!;
  });
  await act(async () => { fireEvent.click(card); });
}
async function openBill(message = bill) {
  root.orders = [message]; root.selectedOrder = message;
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({ message }) })));
  await show('/orders');
  await press(document.body, 'Edit order');
}

describe('a tap on a table', () => {
  it('asks first, and Cancel keeps the order, its key and the floor', async () => {
    const sent = cart(LOST);
    await tapTable();
    expectKept(sent);
    expect(question()).not.toBeNull();
    expect(screen.queryByText('REGISTER')).toBeNull();
    await press(question()!, 'Cancel');
    expectKept(sent);
    expect(question()).toBeNull();
    expect(screen.queryByText('REGISTER')).toBeNull();
    expect(store.getState().selectedTable).toBeNull();
  });

  it('opens the table once the discard is confirmed', async () => {
    cart(LOST);
    await tapTable();
    await press(question()!, 'Discard unsent');
    await waitFor(() => expect(screen.getByText('REGISTER')).toBeInTheDocument());
    expect(question()).toBeNull();
    expect([inCart(), unsentNotice(), store.getState().selectedTable]).toEqual([[], null, 'Table 1']);
  });

  it.each([['before the first Send', undefined], ['after a plain refusal', { httpStatus: 417 }]])(
    'opens it at once %s, because nothing can be saved', async (_name, lost) => {
      cart(lost);
      await tapTable();
      expect(question()).toBeNull();
      expect(screen.getByText('REGISTER')).toBeInTheDocument();
      expect(store.getState().selectedTable).toBe('Table 1');
    });

  it('asks once for a reserved table, before the guest is marked as seated', async () => {
    reservations = [booking];
    const sent = cart(LOST);
    await tapTable();
    const held = await waitFor(() => screen.getByRole('dialog'));
    expect(question()).toBeNull();
    await press(held, /seat guest/i);
    expect(server.post).not.toHaveBeenCalled();
    await press(question()!, 'Cancel');
    expectKept(sent);
    await press(screen.getByRole('dialog'), /seat guest/i);
    await press(question()!, 'Discard unsent');
    await waitFor(() => expect(screen.getByText('REGISTER')).toBeInTheDocument());
    expect(server.post).toHaveBeenCalledTimes(1);
    expect([question(), store.getState().selectedTable]).toEqual([null, 'Table 1']);
  });
});

describe('while Send still waits for its answer', () => {
  const kept = (key_: string) => { expect(inCart()).toEqual(['TEA']); expect(key()).toBe(key_); };

  it('a tap on a table asks, and Cancel keeps the order and its key', async () => {
    const { key } = slowSend();
    await tapTable();
    expect(question()).not.toBeNull();
    await press(question()!, 'Cancel');
    kept(key);
    expect(screen.queryByText('REGISTER')).toBeNull();
  });

  it('opening another bill asks', async () => {
    const { key } = slowSend();
    await openBill();
    expect(question()).not.toBeNull();
    kept(key);
  });

  it('the question goes away when the order turns out to be saved, and nobody is asked again', async () => {
    const { answer } = slowSend();
    await tapTable();
    expect(question()).not.toBeNull();
    await answer({ message: { name: 'BILL-1', docstatus: 0 } });
    expect([question(), screen.queryByText('REGISTER')]).toEqual([null, null]);
    await act(async () => { fireEvent.click([...document.querySelectorAll<HTMLElement>('[role="button"]')].find(el => el.textContent?.includes('Table 1'))!); });
    expect(question()).toBeNull();
    expect(screen.getByText('REGISTER')).toBeInTheDocument();
  });

  it('the question goes away after a plain refusal, which saves nothing, and the order stays', async () => {
    const { key, fail } = slowSend();
    await tapTable();
    expect(question()).not.toBeNull();
    await fail({ httpStatus: 417 });
    expect([question(), unsentNotice()]).toEqual([null, null]);
    kept(key);
  });

  it('the question stays when the answer is lost', async () => {
    const { key, fail } = slowSend();
    await tapTable();
    await fail(LOST);
    expect(question()).not.toBeNull();
    await press(question()!, 'Cancel');
    expectKept(key);
  });
});

it('seating a guest from Reservations asks first, before the guest is marked as seated', async () => {
  reservations = [booking];
  const sent = cart(LOST);
  await show('/reservations');
  await waitFor(() => expect(screen.getAllByText('Grace').length).toBeGreaterThan(0));
  await press(document.body, /seat guest/i);
  await press(screen.getByRole('dialog'), /seat guest/i);
  expect(server.post).not.toHaveBeenCalled();
  await press(question()!, 'Cancel');
  expectKept(sent);
  await press(screen.getByRole('dialog'), /seat guest/i);
  await press(question()!, 'Discard unsent');
  await waitFor(() => expect(screen.getByText('REGISTER')).toBeInTheDocument());
  expect([inCart(), unsentNotice(), store.getState().selectedTable]).toEqual([[], null, 'Table 1']);
});

describe('opening a bill in Orders', () => {
  it('asks first when it is another bill, and Cancel keeps the order and its key', async () => {
    const sent = cart(LOST);
    await openBill();
    expectKept(sent);
    await press(question()!, 'Cancel');
    expectKept(sent);
    expect(screen.queryByText('REGISTER')).toBeNull();
    expect(screen.getByRole('button', { name: 'Edit order' })).toBeEnabled();
  });

  it('opens the other bill once the discard is confirmed', async () => {
    cart(LOST);
    await openBill();
    await press(question()!, 'Discard unsent');
    await waitFor(() => expect(screen.getByText('REGISTER')).toBeInTheDocument());
    expect([store.getState().orderId, inCart(), unsentNotice()]).toEqual(['BILL-2', ['Pie'], null]);
  });

  it('does not ask when it is the bill of this very order', async () => {
    const sent = cart(LOST);
    await openBill({ ...bill, ury_client_order_id: sent });
    await waitFor(() => expect(screen.getByText('REGISTER')).toBeInTheDocument());
    expect([question(), store.getState().orderId, unsentNotice()]).toEqual([null, 'BILL-2', null]);
  });

  it('does not ask in normal service', async () => {
    cart();
    await openBill();
    await waitFor(() => expect(screen.getByText('REGISTER')).toBeInTheDocument());
    expect([question(), store.getState().orderId]).toEqual([null, 'BILL-2']);
  });
});

it('another order type asks the same question, in place of its own', async () => {
  const sent = cart(LOST);
  await show('/register');
  await press(document.body, 'Delivery');
  expect(screen.getAllByRole('dialog')).toEqual([question()]);
  await press(question()!, 'Cancel');
  expectKept(sent);
  await press(document.body, 'Delivery');
  await press(question()!, 'Discard unsent');
  expect([store.getState().selectedOrderType, inCart(), unsentNotice(), screen.queryByRole('dialog')]).toEqual(['Delivery', [], null, null]);
});
