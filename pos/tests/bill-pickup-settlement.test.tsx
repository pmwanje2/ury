import { act } from 'react';
import { fireEvent, screen, within } from '@testing-library/react';
import { usePOSStore } from '../src/store/pos-store';
import * as bills from '../src/lib/bill-print';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter, Routes, Route } from 'react-router-dom';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { call, formatCurrency } from '@ury/core';
import { initI18n } from '../src/i18n';
import TablePage from '../src/pages/Table';
import * as floor from '../src/lib/table-api';
import Orders from '../src/pages/Orders';
import { useRootStore } from '../src/store/root-store';

const invoice = {
  name: 'PRIMARY', branch: 'A', restaurant_table: 'Table A', status: 'Draft', docstatus: 0,
  rounded_total: 40, grand_total: 40, net_total: 40, total_taxes_and_charges: 0, invoice_printed: 1,
  custom_merged_pos_invoice: 'LINKED', custom_merged_total: 25, custom_split_group: null,
  order_type: 'Dine In', posting_date: '2026-11-20', posting_time: '10:00:00', customer: '',
};
let root: Root, host: HTMLDivElement;
let branch: string, linkedInvoice: string | null;
let splitRead: ReturnType<typeof vi.fn>;

beforeEach(async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  await initI18n('en');
  document.cookie = 'user_id=cashier; Path=/';
  useRootStore.setState(useRootStore.getInitialState());
  branch = 'A'; linkedInvoice = invoice.name;
  splitRead = vi.fn(async () => ({ message: { group: null, current: invoice.name, invoices: [] } }));
  vi.spyOn(call, 'post').mockImplementation(async method => {
    if (method === 'ury.ury_pos.api.preview_order_totals') return {message: {
      net_total: 65, discount_amount: 0, grand_total: 65, rounded_total: 65,
      tax_rows: [], item_taxes: [], efris_warnings: [],
    }};
    throw Error(`Unexpected write: ${method}`);
  });
  vi.spyOn(call, 'get').mockImplementation(async (method, args: any) => {
    if (method === 'ury.ury_pos.api.getBranch') return { message: branch };
    if (method === 'ury.ury_pos.api.getModeOfPayment') return { message: [{ mode_of_payment: 'Cash' }] };
    if (method === 'ury.ury_pos.api.get_split_group') return splitRead();
    if (method === 'ury.ury_pos.api.getPosInvoiceItems') return { message: [[], []] };
    if (method === 'frappe.client.has_permission') return { message: { has_permission: false } };
    if (method.endsWith('.get_server_time')) return { message: '2026-11-20 10:05:00' };
    if (args?.doctype === 'URY Table') return { message: [{ name: `Table ${args.filters.branch}` }] };
    if (args?.doctype === 'URY Service Request') {
      const [table] = args.filters.find(([field]: string[]) => field === 'table')[2];
      return { message: [{ name: `REQ-${table}`, table, invoice: linkedInvoice, status: 'Pending', requested_at: '10:00' }] };
    }
    if (args?.doctype === 'POS Invoice Item') return { message: [] };
    if (args?.doctype === 'POS Invoice') {
      const row = args.filters.branch === 'A' ? invoice : { ...invoice, name: 'QUEUE-B', branch: 'B', restaurant_table: 'Table B' };
      return { message: Object.entries(args.filters).every(([k, v]) => row[k as keyof typeof row] === v)
        ? [Object.fromEntries(args.fields.map((k: keyof typeof row) => [k, row[k]]))] : [] };
    }
    throw Error(`Unexpected read: ${method}`);
  });
  host = document.createElement('div'); document.body.appendChild(host); root = createRoot(host);
});
afterEach(async () => {
  await act(async () => root.unmount()); host.remove();
  const writes = vi.mocked(call.post).mock.calls.filter(([name]) => name !== 'ury.ury_pos.api.preview_order_totals');
  expect(writes).toEqual([]);
  vi.restoreAllMocks(); vi.unstubAllGlobals();
});
async function render() { await act(async () => root.render(<MemoryRouter><Orders /></MemoryRouter>)); }
async function click(el: HTMLElement | null | undefined) {
  expect(el).toBeTruthy(); await act(async () => el!.click());
}
const strip = () => host.querySelector<HTMLElement>('[aria-label="Bill requests"]')!;
async function payment() {
  await click([...host.querySelectorAll('button')].find(b => b.textContent === 'Settle bill'));
  const dialog = document.querySelector<HTMLElement>('[role="dialog"]')!;
  const total = [...dialog.querySelectorAll('span')].find(s => s.textContent === 'Total')?.nextElementSibling?.textContent;
  const pay = [...dialog.querySelectorAll('button')].find(b => b.textContent?.startsWith('Pay '))?.textContent;
  await click(dialog.querySelector<HTMLButtonElement>('button:has(svg.lucide-x)'));
  return { total, pay };
}

it.each(['exact invoice', 'table only'])('settles the same unsplit merged check from Outstanding and %s bill pickup', async entry => {
  if (entry === 'table only') linkedInvoice = null;
  await render();
  await click(host.querySelector('h3[title="PRIMARY"]'));
  const outstanding = await payment();
  expect(outstanding).toEqual({ total: formatCurrency(65), pay: `Pay ${formatCurrency(65)}` });
  await click(strip().querySelector('li button'));
  expect(await payment()).toEqual(outstanding);
  expect(useRootStore.getState().selectedOrder?.custom_merged_pos_invoice).toBe('LINKED');
});

it('discards previous bill rows and a pending split lookup when Outstanding first confirms a new branch', async () => {
  linkedInvoice = 'OLD-BILL';
  let release!: (value: unknown) => void;
  splitRead.mockImplementation(() => new Promise(resolve => { release = resolve; }));
  await render();
  await click(strip().querySelector('li button'));
  expect(splitRead).toHaveBeenCalledOnce();
  branch = 'B';
  await act(async () => useRootStore.getState().fetchOrders());
  expect(host.querySelector('h3[title="QUEUE-B"]')).toBeTruthy();
  expect.soft(strip().textContent).not.toContain('Table A');
  await act(async () => release({ message: { group: 'GROUP', invoices: [{ ...invoice, name: 'SPLIT-A' }] } }));
  expect(strip().textContent).not.toContain('SPLIT-A');
  expect(strip().textContent).toContain('Table B');
});


it.each(['Orders', 'floor'])('updates the unprinted %s check and list after print-only', async entry => {
  invoice.invoice_printed = 0;
  const previous = usePOSStore.getState();
  usePOSStore.setState({paymentModes: ['Cash'], fetchPaymentModes: vi.fn(), posProfile: {name: 'Till', branch: 'A'} as typeof previous.posProfile});
  const get = vi.mocked(call.get).getMockImplementation()!;
  let delivered = false;
  vi.mocked(call.get).mockImplementation(async (name, args) => {
    if (name.endsWith('.bill_print_state')) return {message: {printed: delivered, is_reprint: delivered,
      next_print_number: delivered ? 2 : 1, requires_reason: false, reasons: [], approval: 'none', settle_requires_print: !delivered}};
    return get(name, args);
  });
  vi.spyOn(bills, 'printBillGuarded').mockImplementation(async () => { delivered = true; return true; });
  try {
    if (entry === 'Orders') {
      await render();
      await click(host.querySelector('h3[title="PRIMARY"]'));
      await click([...host.querySelectorAll('button')].find(b => b.textContent === 'Settle bill'));
    } else await act(async () => root.render(<MemoryRouter initialEntries={[{pathname:'/orders',state:{floorPaymentCheck: invoice}}]}><Orders /></MemoryRouter>));
    const dialog = document.querySelector<HTMLElement>('[role="dialog"]');
    expect(dialog).toHaveTextContent('Print bill & settle');
    const tender = dialog!.querySelector<HTMLInputElement>('[data-testid="payment-amount-Cash"]')!;
    fireEvent.change(tender, {target: {value:'75'}});
    await click([...dialog!.querySelectorAll('button')].find(b => b.textContent === 'Print bill'));
    expect(useRootStore.getState().selectedOrder?.invoice_printed).toBe(1);
    expect(useRootStore.getState().orders.find(row => row.name === invoice.name)?.invoice_printed).toBe(1);
    expect(tender).toHaveValue(75);
    expect(dialog).toBeInTheDocument();
    await click(dialog!.querySelector('button:has(svg.lucide-x)'));
    expect(host).toHaveTextContent(/Reprint \(copy #2\)/i);
  } finally { invoice.invoice_printed = 1; usePOSStore.setState(previous, true); }
});


it('retains the job printed from Orders when the cashier opens settlement', async () => {
  const previous = usePOSStore.getState();
  usePOSStore.setState({paymentModes: ['Cash'], fetchPaymentModes: vi.fn(),
    posProfile: {name: 'Till', cashier: 'cashier', branch: 'A'} as typeof previous.posProfile});
  const get = vi.mocked(call.get).getMockImplementation()!;
  vi.mocked(call.get).mockImplementation(async (name, args) => {
    if (name.endsWith('.bill_print_state')) return {message: {printed: false, is_reprint: false,
      next_print_number: 1, requires_reason: false, reasons: [], approval: 'none', settle_requires_print: true}};
    if (name.endsWith('.get_print_job_status')) return {message: {status:'Success', print_job: {status:'QUEUED'}}};
    return get(name, args);
  });
  const print = vi.spyOn(bills, 'printBillGuarded').mockResolvedValue({pendingJobs:['ORDERS-JOB']});
  try {
    await render();
    await click(host.querySelector('h3[title="PRIMARY"]'));
    await click([...host.querySelectorAll('button')].find(b => b.textContent === 'Print bill'));
    await click([...host.querySelectorAll('button')].find(b => b.textContent === 'Settle bill'));
    const dialog = document.querySelector<HTMLElement>('[role="dialog"]')!;
    await click([...dialog.querySelectorAll('button')].find(b => b.textContent === 'Check print status'));
    expect(call.get).toHaveBeenCalledWith('ury.ury.api.ury_print.get_print_job_status',
      expect.objectContaining({print_job_id:'ORDERS-JOB', invoice:'PRIMARY'}));
    expect(dialog.querySelector('[data-testid="payment-submit-btn"]')).toBeDisabled();
    expect(print).toHaveBeenCalledOnce();
  } finally { usePOSStore.setState(previous, true); }
});


it.each([
  ['cards', 'reseated'], ['layout', 'reseated'], ['cards', 'split'], ['layout', 'split'],
])('opens the current check from %s for a %s table', async (view, seating) => {
  const split = seating === 'split';
  const older = {...invoice, name: 'OLDER', invoice_printed: split ? 0 : 1};
  const current = {...invoice, invoice_printed: split ? 1 : 0};
  const prior = usePOSStore.getState();
  const base = {restaurant_room: 'Main', table_shape: 'Rectangle', is_take_away: 0} as const;
  const occupied = {...base, name: 'Table A', occupied: 1, custom_table_state: split ? 'Check Printed' as const : 'Seated' as const, latest_invoice_time: '10:00:00'};
  const empty = {...base, name: 'Empty', occupied: 0, latest_invoice_time: null};
  vi.spyOn(floor, 'getRooms').mockResolvedValue([{name: 'Main', branch: 'A'}]);
  vi.spyOn(floor, 'getTableCount').mockResolvedValue(3);
  vi.spyOn(floor, 'getTables').mockResolvedValue([occupied, empty, {...occupied, name: 'Takeaway', is_take_away: 1}]);
  vi.spyOn(floor, 'getBranchReservationSettings').mockResolvedValue(null);
  useRootStore.getState().setUser({name: 'cashier', roles: ['URY Cashier']});
  usePOSStore.setState({paymentModes: ['Cash'], fetchPaymentModes: vi.fn(),
    posProfile: {name: 'Till', cashier: 'cashier', branch: 'A', role_allowed_for_billing: [{role: 'URY Cashier'}]} as typeof prior.posProfile});
  const get = vi.mocked(call.get).getMockImplementation()!;
  vi.mocked(call.get).mockImplementation(async (name, args) => {
    if (name.endsWith('.get_order_invoice')) return {message: args?.is_payment === 'Floor Pay' ? current : older};
    if (name.endsWith('.searchPosInvoice')) return {message: {data: [older, current].filter(row => row.name === args?.query), next: false}};
    if (name.endsWith('.bill_print_state')) return {message: {printed: !!current.invoice_printed, is_reprint: !!current.invoice_printed,
      next_print_number: 1, requires_reason: false, reasons: [], approval: 'none', settle_requires_print: !current.invoice_printed}};
    return get(name, args);
  });
  invoice.invoice_printed = 0;
  try {
    await act(async () => root.render(<MemoryRouter initialEntries={['/tables']}><Routes>
      <Route path="/tables" element={<TablePage />} /><Route path="/orders" element={<Orders />} />
    </Routes></MemoryRouter>));
    if (view === 'layout') {
      await click(screen.getByRole('button', {name: 'Layout View'}));
      expect(screen.getByRole('button', {name: /Empty · Available/i})).toBeVisible();
      expect(screen.getByRole('button', {name: /Table A ·/})).toBeVisible();
    } else {
      const emptyCard = screen.getByText('Empty').closest('[role="button"]')!;
      expect(within(emptyCard as HTMLElement).queryByRole('button', {name: 'Pay'})).toBeNull();
    }
    await act(async () => useRootStore.getState().setUser({name: 'server', roles: ['URY Captain']}));
    expect(screen.queryByRole('button', {name: 'Pay'})).toBeNull();
    await act(async () => useRootStore.getState().setUser({name: 'cashier', roles: ['URY Cashier']}));
    await click(view === 'layout' && split ? screen.getByRole('button', {name: /Table A ·/}) : screen.getByRole('button', {name: 'Pay'}));
    expect(useRootStore.getState().selectedOrder?.name).toBe(current.name);
    expect(within(screen.getByRole('dialog')).getByRole('button', {name: split ? /^Pay / : 'Print bill & settle'})).toBeVisible();
  } finally { invoice.invoice_printed = 1; usePOSStore.setState(prior, true); }
});
