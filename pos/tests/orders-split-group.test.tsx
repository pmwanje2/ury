import { act, type ComponentProps } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { call, db } from '@ury/core';
import { initI18n } from '../src/i18n';
import { showToast } from '@ury/ui';
import * as invoices from '../src/lib/invoice-api';
import { within } from '@testing-library/react';
import Orders from '../src/pages/Orders';
import { useRootStore } from '../src/store/root-store';


type Order = Record<string, unknown> & { name: string; waiter: string; customer: string };

const state = vi.hoisted(() => ({
  order: {} as Order,
  select: vi.fn(),
  members: [] as Record<string, unknown>[],
  items: [] as Record<string, unknown>[],
  split: vi.fn(), merge: vi.fn(),
  orders: null as Order[] | null,
  profile: { name: 'POS-1', print_format: 'Bill', view_all_status: 1, paid_limit: 10 },
  selectedStatus: 'Outstanding',
  /** User.full_name as the server holds it */
  users: {} as Record<string, string>,
  usersRefused: false,
  counts: null as { outstanding: number; unbilled: number } | null,
  /** The session whose queue the store holds */
  ordersOwner: 'cashier@example.com',
}));

function freshOrder(): Order {
  return {
    name: 'POS-INV-0001', status: 'Draft', invoice_printed: 0,
    grand_total: 125000, rounded_total: 125000, net_total: 125000,
    total_taxes_and_charges: 0, restaurant_table: 'T-14',
    cashier: 'cashier@example.com', waiter: 'samuel.otieno@domain.example',
    customer: 'Dr. Elena Rostova', customer_name: 'Dr. Elena Rostova',
    custom_guest_label: 'Dr. Elena Rostova (Rm 408)',
    mobile_number: '', posting_date: '2026-10-02', creation: '2026-10-02 13:01:00', posting_time: '22:34:00', age_minutes: 608,
    order_type: 'Dine In', custom_split_from: '', custom_merged_pos_invoice: '', custom_merged_total: 0,
  };
}

vi.mock('../src/store/root-store', () => ({
  useRootStore: () => ({
    ordersOwner: state.ordersOwner, ordersBranch: 'Branch A',
    orders: state.orders ?? [state.order], selectedOrder: state.order, selectedOrderItems: state.items,
    user: { name: 'cashier@example.com', roles: ['URY Cashier'] },
    selectedOrderTaxes: [], selectedStatus: state.selectedStatus,
    orderLoading: false, selectedOrderLoading: false, error: null, selectedOrderError: null,
    pagination: { currentPage: 1, hasNextPage: false, hasPreviousPage: false },
    fetchOrders: vi.fn(), selectOrder: state.select,
    setSelectedStatus: vi.fn(), goToNextPage: vi.fn(),
    goToPreviousPage: vi.fn(), clearSelectedOrder: vi.fn(), orderSearchQuery: '',
  }),
}));
Object.assign(useRootStore, { getState: () => ({ orders: state.orders ?? [state.order] }), setState: vi.fn() });
vi.mock('../src/store/pos-store', () => ({ usePOSStore: () => ({
  posProfile: state.profile, paymentModes: ['Cash'], fetchPaymentModes: vi.fn(),
}) }));
vi.mock('../src/components/BillMergeDialog', async importOriginal => {
  const {default: Dialog} = await importOriginal<typeof import('../src/components/BillMergeDialog')>();
  return {default: (props: ComponentProps<typeof Dialog>) => {
    state.merge(props);
    return props.open ? <Dialog {...props}/> : null;
  }};
});
vi.mock('../src/components/BillSplitDialog', () => ({default: (props: unknown) => { state.split(props); return null; }}));
vi.mock('../src/components/MergedBillPanel', () => ({default: () => <div data-testid="merged-panel"/>}));
vi.mock('../src/lib/print', () => ({ printOrder: vi.fn().mockResolvedValue(undefined) }));
vi.mock('../src/lib/realtime', () => ({ getRealtimeSocket: async () => { throw new Error('Offline'); } }));

let container: HTMLDivElement;
let root: Root;

beforeEach(async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  await initI18n('en');
  state.order = freshOrder();
  state.select.mockReset().mockResolvedValue(true);
  state.members = [];
  state.items = [];
  state.split.mockClear();
  state.merge.mockClear();
  state.orders = null;
  state.selectedStatus = 'Outstanding';
  state.users = {};
  state.usersRefused = false;
  state.counts = null;
  state.ordersOwner = 'cashier@example.com';
  document.cookie = 'user_id=cashier%40example.com';
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => ({ message: [] }) }));
  vi.spyOn(call, 'get').mockImplementation(async (method) => {
    if (method === 'ury.ury_pos.api.getBranch') return { message: 'Branch A' };
    if (method === 'frappe.client.get_list') return { message: [] };
    if (method === 'frappe.client.has_permission') return { message: { has_permission: false } };
    if (method === 'ury.ury_pos.api.get_split_group') return { message: { invoices: state.members, current: 'POS-INV-0001', group: null } };
    if (method === 'frappe.client.get_count') return {message: 2};
    throw new Error(`Unexpected Frappe call: ${method}`);
  });
  vi.spyOn(call, 'post').mockResolvedValue({ message: null });
  vi.spyOn(db, 'getDocList').mockResolvedValue([]);
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

async function renderOrders() {
  await act(async () => root.render(
    <MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}><Orders /></MemoryRouter>,
  ));
  // Let lookups started on mount (staff names, status counts) settle.
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
}

it('groups split cards with the total and preserves both split positions', async () => {
  state.orders = ['A','B'].map((name,i) => ({...state.order, name, restaurant_table:'T-04', custom_split_group:'G', split_index:i+1, split_total:2, rounded_total:49000, currency:'UGX'}));
  await renderOrders();
  const section = Array.from(container.querySelectorAll('section')).find(el => el.textContent?.includes('Table T-04 · 2 checks'));
  expect(section?.textContent).toContain('98,000');
  expect(section?.textContent).toContain('Split 1 of 2');
  expect(section?.textContent).toContain('Split 2 of 2');
});

function splitTable() {
  const members = ['A','B'].map((name,i) => ({...freshOrder(), name, no_of_pax:4, custom_split_group:'G',
    split_total:2, split_index:i+1, docstatus:0, is_original:i===0}));
  state.members = members;
  state.orders = members;
  state.order = members[1];
  state.items = [{name:'wine', item_name:'Wine', qty:0.5, uom:'Glass', rate:10, price_list_rate:10, amount:5},
    {name:'fruit', item_name:'Fruit', qty:0.6, uom:'kg', custom_origin_invoice_item:'fruit-src', rate:10, price_list_rate:10, amount:6}];
  state.order.items_preview = state.items;
}

it('uses the live strip members for the menu action, including a primary opened from another queue', async () => {
  splitTable();
  await renderOrders();
  const header = container.querySelector('.order-detail-pane .sticky')!;
  const actions = within(header as HTMLElement).getByRole('button',{name:'Order actions'});
  await act(async () => actions.click());
  const menu = actions.parentElement!;
  const recombine = within(menu).getByRole('button',{name:'Recombine'});
  await act(async () => recombine.click());
  expect(state.merge.mock.lastCall?.[0]).toMatchObject({open:true,mode:'recombine',invoiceName:'A'});
});

it.each([true,false])('selects the merged primary (listed=%s)', async listed => {
  splitTable();
  const primary = state.orders![0];
  const getDoc = vi.spyOn(db,'getDoc').mockResolvedValue(primary);
  if (!listed) state.orders = [state.order];
  await renderOrders();
  await act(async () => state.merge.mock.lastCall?.[0].onConfirm('A'));
  expect(state.select).toHaveBeenLastCalledWith(primary);
  if (!listed) expect(getDoc).toHaveBeenCalledWith('POS Invoice','A');
});

it('reloads the strip after splitting while the source stays selected', async () => {
  splitTable();
  await renderOrders();
  const fresh = {...state.members[1], name:'C', split_index:3, split_total:3};
  state.members = [...state.members, fresh];
  vi.mocked(call.post).mockResolvedValue({message:{new_invoices:['C']}});
  await act(async () => state.split.mock.lastCall?.[0].onConfirmMulti({mode:'even',splitCount:3}));
  const header = container.querySelector('.order-detail-pane .sticky')!;
  expect(within(header as HTMLElement).getByRole('button',{name:/3\/3.*C/})).toBeInTheDocument();
});

it('keeps copied covers off split cards and displays the same shared portions in the queue and detail', async () => {
  splitTable();
  await renderOrders();
  const section = Array.from(container.querySelectorAll('section')).find(el => el.textContent?.includes('2 checks'))!;
  expect(section).not.toHaveTextContent('Covers: 4');
  const detail = container.querySelector('.order-detail-pane')!;
  for (const surface of [section,detail]) {
    expect(surface).toHaveTextContent('Shared ½');
    expect(surface).not.toHaveTextContent('Shared ⅗');
    expect(surface).toHaveTextContent('0.6');
  }
  const header = detail.querySelector('.sticky')!;
  expect(within(header as HTMLElement).getByRole('button',{name:/1\/2.*A/})).toBeInTheDocument();
  const items = within(detail as HTMLElement).getByText('Order Items');
  expect(items.compareDocumentPosition(within(detail as HTMLElement).getByTestId('merged-panel')) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
});

it('rechecks which siblings are open before showing the menu', async () => {
  splitTable();
  state.order.split_group_meta = state.members;
  await renderOrders();
  state.members = state.members.map(row => row.name === 'A' ? {...row,docstatus:1} : row);
  const actions = within(container).getByRole('button',{name:'Order actions'});
  await act(async () => actions.click());
  expect(within(actions.parentElement!).queryByRole('button',{name:'Recombine'})).toBeNull();
});

it.each(['Take Away','Delivery'])('labels a tableless %s split group with its order type', async orderType => {
  state.orders = ['A','B'].map((name,i) => ({...freshOrder(), name, order_type:orderType,
    restaurant_table:null, custom_split_group:'G', split_index:i+1, split_total:2, rounded_total:49000, currency:'UGX'}));
  await renderOrders();
  const heading = within(container).getByRole('heading', {name:/2 checks · UGX 98,000/});
  expect(heading).not.toHaveTextContent(/Table\s*·/);
  expect(heading).toHaveTextContent(orderType + ' · 2 checks · UGX 98,000');
});

it('opens Actions on a non-split check without reloading either panel', async () => {
  state.items = [{name:'row',qty:1,item_name:'Tea',amount:5,rate:5}];
  await renderOrders();
  const calls = () => vi.mocked(call.get).mock.calls.filter(([method]) => method.endsWith('get_split_group')).length;
  const before = calls();
  const mergedPanel = within(container).getByTestId('merged-panel');
  await act(async () => within(container).getByRole('button',{name:'Order actions'}).click());
  expect(calls()).toBe(before);
  expect(within(container).getByTestId('merged-panel')).toBe(mergedPanel);
});

it('keeps the active strip and Recombine action visible during background refresh', async () => {
  splitTable();
  await renderOrders();
  const header = container.querySelector<HTMLElement>('.order-detail-pane .sticky')!;
  const actions = within(header).getByRole('button',{name:'Order actions'});
  const chip = within(header).getByRole('button',{name:/2\/2.*B/});
  let finish!: (value: {message:{invoices:Record<string,unknown>[]}}) => void;
  vi.mocked(call.get).mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
  await act(async () => actions.click());
  expect(header).not.toHaveTextContent(/loading/i);
  expect(chip).toBeInTheDocument();
  expect(within(actions.parentElement!).getByRole('button',{name:'Recombine'})).toBeEnabled();
  await act(async () => finish({message:{invoices:state.members.map(row => ({...row,docstatus:1}))}}));
  expect(within(actions.parentElement!).queryByRole('button',{name:'Recombine'})).toBeNull();
});

it('prompts for reprint after merging a printed non-split primary from Orders', async () => {
  state.order.invoice_printed = 1;
  state.items = [{name:'row',qty:1,item_name:'Tea',amount:5,rate:5}];
  vi.spyOn(invoices,'getLinkedMergeSecondaries').mockResolvedValue([]);
  vi.spyOn(invoices,'getMergeBillCandidates').mockResolvedValue({hasMore:false, data:[
    {...freshOrder(),name:'SECOND'} as invoices.MergeBillCandidate,
  ]});
  const merge = vi.spyOn(invoices,'mergeBills').mockResolvedValue({status:'success',message:'',name:state.order.name});
  const info = vi.spyOn(showToast,'info');
  await renderOrders();
  await act(async () => within(container).getByRole('button',{name:'Order actions'}).click());
  await act(async () => within(container).getByRole('button',{name:'Merge bill'}).click());
  const dialog = within(document.body).getByRole('dialog');
  await act(async () => within(dialog).getByRole('checkbox',{name:/SECOND/}).click());
  await act(async () => within(dialog).getByRole('button',{name:'Merge bills'}).click());
  expect(merge).toHaveBeenCalledWith(state.order.name, 'SECOND', undefined);
  expect(info).toHaveBeenCalledWith('Print the updated check.');
});
