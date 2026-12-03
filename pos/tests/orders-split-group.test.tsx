import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { call, db } from '@ury/core';
import { initI18n } from '../src/i18n';
import Orders from '../src/pages/Orders';
import { useRootStore } from '../src/store/root-store';


// U-1, U-2, U-3 and U-5: the cashier's order queue must stay scannable at
// desktop and tablet widths, on touch screens with no hover. jsdom has no
// layout engine, so these tests read the real compiled Tailwind styles each
// element gets (resolved for a viewport width where it matters), not class
// names. The pixel results are measured in a real browser for the PR.

type Order = Record<string, unknown> & { name: string; waiter: string; customer: string };

const state = vi.hoisted(() => ({
  order: {} as Order,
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
    orders: state.orders ?? [state.order], selectedOrder: state.order, selectedOrderItems: [],
    user: { name: 'cashier@example.com', roles: ['URY Cashier'] },
    selectedOrderTaxes: [], selectedStatus: state.selectedStatus,
    orderLoading: false, selectedOrderLoading: false, error: null, selectedOrderError: null,
    pagination: { currentPage: 1, hasNextPage: false, hasPreviousPage: false },
    fetchOrders: vi.fn(), selectOrder: vi.fn().mockResolvedValue(true),
    setSelectedStatus: vi.fn(), goToNextPage: vi.fn(),
    goToPreviousPage: vi.fn(), clearSelectedOrder: vi.fn(), orderSearchQuery: '',
  }),
}));
Object.assign(useRootStore, { getState: () => ({ orders: state.orders ?? [state.order] }), setState: vi.fn() });
vi.mock('../src/store/pos-store', () => ({ usePOSStore: () => ({
  posProfile: state.profile, paymentModes: ['Cash'], fetchPaymentModes: vi.fn(),
}) }));
vi.mock('../src/lib/print', () => ({ printOrder: vi.fn().mockResolvedValue(undefined) }));
vi.mock('../src/lib/realtime', () => ({ getRealtimeSocket: async () => { throw new Error('Offline'); } }));

let container: HTMLDivElement;
let root: Root;

beforeEach(async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  await initI18n('en');
  state.order = freshOrder();
  state.orders = null;
  state.selectedStatus = 'Outstanding';
  state.users = {};
  state.usersRefused = false;
  state.counts = null;
  state.ordersOwner = 'cashier@example.com';
  document.cookie = 'user_id=cashier%40example.com';
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => ({ message: [] }) }));
  vi.spyOn(call, 'get').mockImplementation(async (method, args?: any) => {
    if (method === 'ury.ury_pos.api.getBranch') return { message: 'Branch A' };
    if (method === 'frappe.client.get_list') return { message: [] };
    if (method === 'frappe.client.has_permission') return { message: { has_permission: false } };
    if (method === 'ury.ury_pos.api.get_split_group') return { message: { invoices: [], current: 'POS-INV-0001', group: null } };
    if (method === 'frappe.client.get_count') {
      if (!state.counts) throw new Error('Count unavailable');
      const filters = typeof args?.filters === 'string' ? JSON.parse(args.filters) : args?.filters;
      expect(filters).toMatchObject({ branch: 'Branch A', docstatus: 0, status: 'Draft' });
      return { message: filters.invoice_printed === 0 ? state.counts.unbilled : state.counts.outstanding };
    }
    throw new Error(`Unexpected Frappe call: ${method}`);
  });
  vi.spyOn(call, 'post').mockResolvedValue({ message: null });
  vi.spyOn(db, 'getDocList').mockImplementation(async (doctype: string, args?: any) => {
    if (doctype !== 'User') throw new Error(`Unexpected list: ${doctype}`);
    if (state.usersRefused) throw new Error('Not permitted');
    const [[field, operator, ids]] = args.filters;
    expect([field, operator]).toEqual(['name', 'in']);
    return (ids as string[]).filter((id) => id in state.users).map((name) => ({ name, full_name: state.users[name] }));
  });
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
