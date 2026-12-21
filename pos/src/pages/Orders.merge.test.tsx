import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { call } from '@ury/core';
import { initI18n } from '../i18n';
import Orders from './Orders';
import { useRootStore } from '../store/root-store';

// The Orders board shows one line per dish even for a legacy or offline
// multi-round check (THI00285), while every detail action still targets the
// exact POS Invoice Item row.

const legacyRows = [
  { name: 'ROW-1', item_code: 'WJ', item_name: 'Watermelon juice', qty: 2, rate: 8000, amount: 16000, price_list_rate: 8000 },
  { name: 'ROW-2', item_code: 'RIBS', item_name: 'Ribs', qty: 1, rate: 30000, amount: 30000, price_list_rate: 30000 },
  { name: 'ROW-3', item_code: 'WJ', item_name: 'Watermelon juice', qty: 1, rate: 8000, amount: 8000, price_list_rate: 8000 },
  { name: 'ROW-4', item_code: 'WJ', item_name: 'Watermelon juice', qty: 1, rate: 8000, amount: 8000, price_list_rate: 8000 },
];

const state = vi.hoisted(() => ({
  order: {
    name: 'THI00285', status: 'Draft', invoice_printed: 0,
    grand_total: 62000, rounded_total: 62000, net_total: 62000,
    total_taxes_and_charges: 0, restaurant_table: 'Table 4',
    cashier: 'cashier@example.com', waiter: 'Waiter', customer: 'Walk-in',
    mobile_number: '', posting_date: '2026-12-21', posting_time: '10:00:00',
    order_type: 'Dine In', age_minutes: 12,
    items_preview: [] as Array<Record<string, unknown>>,
    custom_split_from: '', custom_merged_pos_invoice: '', custom_merged_total: 0,
  },
  items: [] as Array<Record<string, unknown>>,
  pos: {
    posProfile: { name: 'POS-1', print_format: 'Bill', view_all_status: 1, paid_limit: 10 },
    paymentModes: ['Cash'],
    currency: 'UGX',
    menuItems: [],
    fetchPaymentModes: vi.fn(),
    resetOrderState: vi.fn(),
    setSelectedOrderType: vi.fn(),
    setSelectedTable: vi.fn(),
    setOrderForUpdate: vi.fn(),
    setSelectedAggregator: vi.fn(),
    fetchAggregatorMenu: vi.fn(),
    setSelectedCustomer: vi.fn(),
    setGuestLabel: vi.fn(),
    setNoOfPax: vi.fn(),
    addToOrder: vi.fn(async () => undefined),
  },
}));

vi.mock('../store/root-store', () => ({
  useRootStore: () => ({
    ordersOwner: 'cashier@example.com', ordersBranch: 'Branch A',
    orders: [state.order], selectedOrder: state.order, selectedOrderItems: state.items,
    user: { name: 'cashier@example.com', roles: ['URY Cashier'] },
    selectedOrderTaxes: [], selectedStatus: state.order.status,
    orderLoading: false, selectedOrderLoading: false, error: null, selectedOrderError: null,
    pagination: { currentPage: 1, hasNextPage: false, hasPreviousPage: false },
    fetchOrders: vi.fn(), selectOrder: vi.fn().mockResolvedValue(true),
    setSelectedStatus: vi.fn(), goToNextPage: vi.fn(),
    goToPreviousPage: vi.fn(), clearSelectedOrder: vi.fn(), orderSearchQuery: '',
  }),
}));
Object.assign(useRootStore, { getState: () => ({ orders: [state.order] }), setState: vi.fn() });
vi.mock('../store/pos-store', () => ({ usePOSStore: () => state.pos }));
vi.mock('../lib/print', () => ({ printOrder: vi.fn().mockResolvedValue(undefined) }));
vi.mock('../lib/realtime', () => ({ getRealtimeSocket: async () => { throw new Error('Offline'); } }));

let container: HTMLDivElement;
let root: Root;

beforeEach(async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.clearAllMocks();
  await initI18n('en');
  document.cookie = 'user_id=cashier%40example.com';
  state.order.items_preview = legacyRows.map(({ item_code, item_name, qty, rate }) => ({ item_code, item_name, qty, rate }));
  state.items = legacyRows.map((row) => ({ ...row }));
  vi.stubGlobal('fetch', vi.fn(async (url: string) => ({
    ok: true,
    json: async () => ({ message: String(url).includes('frappe.client.get?doctype=POS+Invoice') ? {
      name: 'THI00285', customer: 'Walk-in', customer_name: 'Walk-in', order_type: 'Dine In', modified: '2026-12-21 10:00:00',
      restaurant_table: 'Table 4', custom_restaurant_room: 'Main', no_of_pax: 2,
      items: [
        { name: 'ROW-1', item_code: 'WJ', item_name: 'Watermelon juice', qty: 2, rate: 8000, uom: 'Glass', stock_uom: 'Glass',
          reservation_line_key: 'K1', discount_percentage: 0, discount_amount: 0, custom_price_overridden: 0,
          custom_is_complimentary: 0, custom_is_open_item: 0, is_free_item: 0 },
        { name: 'ROW-2', item_code: 'RIBS', item_name: 'Ribs', qty: 1, rate: 30000, uom: 'Plate', stock_uom: 'Nos',
          reservation_line_key: 'K2', discount_percentage: 10, discount_amount: 3000, custom_price_overridden: 1,
          custom_is_complimentary: 1, custom_is_open_item: 1, is_free_item: 1, custom_kitchen_anchor: 'ROW-A' },
      ],
    } : [] }),
  })));
  vi.spyOn(call, 'get').mockImplementation(async (method: string) => {
    if (method === 'ury.ury_pos.floor_actions.bill_print_state') {
      return { message: { printed: false, next_print_number: 1, is_reprint: false, requires_reason: false, approval: 'none', reasons: [], settle_requires_print: false } };
    }
    if (method === 'ury.ury_pos.api.getBranch') return { message: 'Branch A' };
    if (method === 'frappe.client.get_list') return { message: [] };
    if (method === 'ury.ury_pos.api.getPosInvoiceItems') return { message: [[], []] };
    if (method === 'frappe.client.has_permission') return { message: { has_permission: false } };
    if (method === 'ury.ury_pos.api.get_split_group') return { message: { invoices: [], current: 'THI00285', group: null } };
    return { message: null };
  });
  vi.spyOn(call, 'post').mockResolvedValue({ message: null });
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

async function renderOrders(onRegister?: () => void) {
  await act(async () => root.render(
    <MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}><Orders onRegister={onRegister} /></MemoryRouter>,
  ));
}

// Card preview lines render as `<bdi>{qty}×</bdi> {item_name}`.
function cardLines() {
  return Array.from(container.querySelectorAll('bdi'))
    .filter((node) => /×$/.test(node.textContent || ''))
    .map((node) => node.parentElement?.textContent?.replace(/\s+/g, ' ').trim());
}

describe('Orders board consolidation', () => {
  it('shows a legacy multi-round check as one card line per dish', async () => {
    await renderOrders();
    expect(cardLines()).toEqual(['4× Watermelon juice', '1× Ribs']);
  });

  it('keeps every POS Invoice Item row in the detail list so void/reduce target the exact row', async () => {
    await renderOrders();
    const detailNames = Array.from(container.querySelectorAll('p'))
      .filter((node) => node.textContent === 'Watermelon juice');
    expect(detailNames).toHaveLength(3);
  });

  it('carries every merge lock flag onto the cart when a check is edited', async () => {
    await renderOrders(vi.fn());
    const edit = container.querySelector('button[aria-label="Edit order"]') as HTMLButtonElement;
    expect(edit).not.toBeNull();
    await act(async () => edit.click());

    expect(state.pos.addToOrder).toHaveBeenCalledTimes(2);
    expect(state.pos.addToOrder).toHaveBeenNthCalledWith(1, expect.objectContaining({
      invoiceItemName: 'ROW-1', uom: 'Glass', stock_uom: 'Glass', discount_percentage: 0, discount_amount: 0,
      custom_price_overridden: 0, custom_is_complimentary: 0, custom_is_open_item: 0, is_free_item: 0,
    }));
    expect(state.pos.addToOrder).toHaveBeenNthCalledWith(2, expect.objectContaining({
      invoiceItemName: 'ROW-2', reservationLineKey: 'K2', uom: 'Plate', stock_uom: 'Nos',
      discount_percentage: 10, discount_amount: 3000, custom_price_overridden: 1, custom_is_complimentary: 1,
      custom_is_open_item: 1, is_free_item: 1, custom_kitchen_anchor: 'ROW-A',
    }));
  });
});
