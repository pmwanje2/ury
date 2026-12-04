import { beforeEach, expect, it, vi } from 'vitest';

// M03: the order's guest label lives in the till store next to its comment:
// set from the order when a table is opened, cleared with the cart.

vi.mock('@ury/core', async (importOriginal) => ({
  ...await importOriginal<typeof import('@ury/core')>(),
  call: { get: vi.fn(), post: vi.fn() },
  storage: { setItem: vi.fn(), getItem: vi.fn() },
  siteCurrencyCode: () => null,
  currencyDisplaySymbol: () => '',
}));
vi.mock('../lib/menu-api', () => ({
  getRestaurantMenu: vi.fn(async () => []),
  getAggregatorMenu: vi.fn(async () => []),
}));
vi.mock('../lib/pos-profile-api', () => ({ getCombinedPosProfile: vi.fn(), getCurrencyInfo: vi.fn() }));
vi.mock('../lib/menu-course-api', () => ({ getMenuCourses: vi.fn(async () => []) }));
vi.mock('../lib/customer-api', () => ({
  getCustomerGroups: vi.fn(async () => []),
  getCustomerTerritories: vi.fn(async () => []),
}));
vi.mock('../lib/payment-api', () => ({ getPaymentModes: vi.fn(async () => []) }));
const getTableOrderMock = vi.fn();
vi.mock('../lib/order-api', () => ({ getTableOrder: (...a: unknown[]) => getTableOrderMock(...a) }));

import { usePOSStore } from './pos-store';

type GuestLabelState = { guestLabel?: string; setGuestLabel?: (label: string) => void };
const guest = () => (usePOSStore.getState() as unknown as GuestLabelState);

const orderWithItems = (label: string | null) => ({
  message: {
    name: 'INV-1', customer: 'CUST', customer_name: 'Customer', mobile_number: '',
    custom_guest_label: label, items: [{ item_code: 'TEA', item_name: 'Tea', qty: 1, rate: 10, name: 'row-1' }],
  },
});

beforeEach(() => {
  getTableOrderMock.mockReset();
  usePOSStore.setState({ posProfile: { name: 'P' } as never, activeOrders: [], orderId: null });
  usePOSStore.setState({ guestLabel: 'stale' } as never);
});

it('setGuestLabel stores the label', () => {
  expect(typeof guest().setGuestLabel).toBe('function');
  guest().setGuestLabel!('Susan');
  expect(guest().guestLabel).toBe('Susan');
});

it('opening a table with an order loads that order\'s label', async () => {
  getTableOrderMock.mockResolvedValue(orderWithItems('Susan'));
  await usePOSStore.getState().loadTableOrder('T1');
  expect(guest().guestLabel).toBe('Susan');
});

it('opening an order without a label, or an empty table, clears it', async () => {
  getTableOrderMock.mockResolvedValue(orderWithItems(null));
  await usePOSStore.getState().loadTableOrder('T1');
  expect(guest().guestLabel).toBe('');
  usePOSStore.setState({ guestLabel: 'stale' } as never);
  getTableOrderMock.mockResolvedValue({ message: null });
  await usePOSStore.getState().loadTableOrder('T2');
  expect(guest().guestLabel).toBe('');
});

it('resetOrderState and clearTableOrder clear the label', () => {
  usePOSStore.getState().resetOrderState();
  expect(guest().guestLabel).toBe('');
  usePOSStore.setState({ guestLabel: 'stale' } as never);
  usePOSStore.getState().clearTableOrder();
  expect(guest().guestLabel).toBe('');
});


it('restores seat names when opening a table and clears them on the next table', async () => {
  const order = orderWithItems('Susan');
  getTableOrderMock.mockResolvedValue({ message: { ...order.message, custom_seat_names: '{"2":"Grace"}' } });
  await usePOSStore.getState().loadTableOrder('T1');
  expect(usePOSStore.getState().seatNames).toEqual({ 2: 'Grace' });
  getTableOrderMock.mockResolvedValue({ message: null });
  await usePOSStore.getState().loadTableOrder('T2');
  expect(usePOSStore.getState().seatNames).toEqual({});
});

it('keeps only operator edits and explicit clears in the round seat patch', async () => {
  const order = orderWithItems('Susan');
  getTableOrderMock.mockResolvedValue({ message: { ...order.message, custom_seat_names: '{"2":"Grace","3":"Jo"}' } });
  await usePOSStore.getState().loadTableOrder('T1');
  usePOSStore.getState().setSeatName(1, 'Ada');
  usePOSStore.getState().setSeatName(3, '');
  expect(usePOSStore.getState().dirtySeatNames).toEqual({ 1: 'Ada', 3: '' });
  await usePOSStore.getState().loadTableOrder('T1');
  expect(usePOSStore.getState().dirtySeatNames).toEqual({});
});

function namedCheck(id: string, seat: string) {
  return { message: { ...orderWithItems(null).message, name: id, custom_seat_names: JSON.stringify({ 1: seat }) } };
}

it('keeps edits with the selected check when the previous table responds last', async () => {
  let finishA!: (response: ReturnType<typeof namedCheck>) => void;
  getTableOrderMock.mockReturnValueOnce(new Promise(resolve => { finishA = resolve; }));
  getTableOrderMock.mockResolvedValueOnce(namedCheck('CHECK-B', 'Pat'));
  const store = usePOSStore.getState;
  store().setSelectedTable('A', null);
  store().setSelectedTable('B', null);
  await vi.waitFor(() => expect(store().orderId).toBe('CHECK-B'));
  store().setSeatName(1, 'Ada');
  finishA(namedCheck('CHECK-A', 'Jo'));
  await Promise.resolve();
  expect(store()).toMatchObject({
    selectedTable: 'B', orderId: 'CHECK-B', seatNames: { 1: 'Ada' }, dirtySeatNames: { 1: 'Ada' },
  });
});

it('drops a reverted name from the dirty seat patch', async () => {
  getTableOrderMock.mockResolvedValue(namedCheck('CHECK-B', 'Pat'));
  await usePOSStore.getState().loadTableOrder('B');
  usePOSStore.getState().setSeatName(1, 'Ada');
  usePOSStore.getState().setSeatName(1, 'Pat');
  expect(usePOSStore.getState().dirtySeatNames).toEqual({});
});

it('keeps the newer load pending and ignores it after clearing the table', async () => {
  let finishA!: (response: ReturnType<typeof namedCheck>) => void;
  let finishB!: (response: ReturnType<typeof namedCheck>) => void;
  getTableOrderMock.mockReturnValueOnce(new Promise(resolve => { finishA = resolve; }));
  getTableOrderMock.mockReturnValueOnce(new Promise(resolve => { finishB = resolve; }));
  const store = usePOSStore.getState;
  const first = store().loadTableOrder('A');
  const second = store().loadTableOrder('B');
  finishA(namedCheck('CHECK-A', 'Jo'));
  await first;
  expect(store().orderLoading).toBe(true);
  store().clearTableOrder();
  finishB(namedCheck('CHECK-B', 'Pat'));
  await second;
  expect(store()).toMatchObject({ orderLoading: false, orderId: null, loadedSeatNames: {}, dirtySeatNames: {} });
});

it.each(['custom_split_group', 'custom_split_from'])('preserves zero covers when loading and editing a %s member', async field => {
  const order = {...orderWithItems(null).message, no_of_pax: 0, [field]: 'GROUP'};
  getTableOrderMock.mockResolvedValue({message:order});
  const store = usePOSStore.getState;
  await store().loadTableOrder('T1');
  expect(store().noOfPax).toBe(0);
  store().resetOrderState();
  store().setOrderForUpdate(order.name, order.customer, undefined, [], {message:order} as Parameters<ReturnType<typeof store>['setOrderForUpdate']>[4]);
  expect(store().noOfPax).toBe(0);
});

it('keeps zero covers on a saved split check with an empty item list', async () => {
  const order = { ...orderWithItems(null).message, custom_split_group: 'GROUP', no_of_pax: 0, items: [] };
  getTableOrderMock.mockResolvedValue({ message: order });
  await usePOSStore.getState().loadTableOrder('T1');
  expect(usePOSStore.getState()).toMatchObject({ orderId: 'INV-1', activeOrders: [], noOfPax: 0 });
});

it('captures only unsaved quantity reductions and removals', async () => {
  const tea = {uniqueId:'t', name:'TEA', item_name:'Tea', quantity:3, price:10};
  usePOSStore.setState({activeOrders:[tea, {...tea, uniqueId:'s', invoiceItemName:'ROW-2'}],
    pendingErrorCorrects:[]} as never);
  const store = usePOSStore.getState();
  await store.updateQuantity('t',2);
  await store.removeFromOrder('t');
  await store.removeFromOrder('s');
  expect(usePOSStore.getState().pendingErrorCorrects.map(row => row.qty)).toEqual([1,2]);
});

it('retains corrections on sync failure and drains the submitted corrections on success', async () => {
  const {syncOrder} = await vi.importActual<typeof import('../lib/order-api')>('../lib/order-api');
  const {call} = await import('@ury/core');
  const entry = {item_code:'TEA',qty:1,rate:10};
  usePOSStore.setState({pendingErrorCorrects:[entry]} as never);
  const payload = {items:[],no_of_pax:1,pos_profile:'P',invoice:null,last_invoice:null,order_type:'Dine In'};
  vi.mocked(call.post).mockResolvedValueOnce({message:{status:'Failure'}})
    .mockResolvedValueOnce({message:{name:'POS-1'}});
  await syncOrder(payload);
  expect(usePOSStore.getState().pendingErrorCorrects).toEqual([entry]);
  await syncOrder(payload);
  expect(call.post).toHaveBeenLastCalledWith(expect.stringMatching(/sync_order$/),
    expect.objectContaining({error_corrects:[entry]}));
  expect(usePOSStore.getState().pendingErrorCorrects).toEqual([]);
});
