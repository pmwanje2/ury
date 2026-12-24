import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { call } from '@ury/core';
import { showToast } from '@ury/ui';
import { initI18n } from '../src/i18n';
import Orders from '../src/pages/Orders';
import { usePOSStore } from '../src/store/pos-store';
import { useRootStore } from '../src/store/root-store';
import { settledPage } from '../src/test/settled-page';

vi.mock('../src/components/ReopenAdjustCheckDialog', () => ({
  default: ({ onCompleted }: { onCompleted: (result: unknown) => void }) => (
    <>
      <button onClick={() => onCompleted({ action: 'reopen_closed_check', reopened_invoice: 'COPY-1', reversal_return: 'RETURN-1' })}>
        finish reopen
      </button>
      <button onClick={() => onCompleted({ action: 'adjust_closed_check', replacement_invoice: 'REPLACEMENT-1', reversal_return: 'RETURN-1' })}>
        finish adjust
      </button>
    </>
  ),
}));

const copy = {
  name: 'COPY-1', branch: 'A', status: 'Draft', docstatus: 0, restaurant_table: 'Room 7', order_type: 'Dine In',
  grand_total: 40, rounded_total: 40, net_total: 40, total_taxes_and_charges: 0, invoice_printed: 0,
  posting_date: '2026-11-20', posting_time: '10:00:00', customer: '',
};
const other = { ...copy, name: 'OTHER-1' };
const paid = { ...copy, name: 'PAID-1', branch: 'A', status: 'Paid', docstatus: 1, invoice_printed: 1 };
const paidOther = { ...paid, name: 'PAID-2' };

let lookup: () => Promise<{ message: unknown[] }>;
let settledBills: typeof paid[];

beforeEach(async () => {
  await initI18n('en');
  lookup = async () => ({ message: [copy] });
  settledBills = [paid];
  document.cookie = 'user_id=cashier; Path=/';
  useRootStore.setState(useRootStore.getInitialState());
  usePOSStore.setState({ posProfile: { name: 'Main Till', branch: 'A', currency: 'UGX' } as never });
  vi.spyOn(call, 'post').mockResolvedValue({ message: {} } as never);
  vi.spyOn(call, 'get').mockImplementation(async (method: string, args?: any) => {
    if (method === 'ury.ury_pos.api.getBranch') return { message: 'A' };
    if (method === 'ury.ury_pos.api.list_settled_bills') {
      return settledPage(settledBills.map((bill) => ({ ...bill, currency: 'UGX', items: [], taxes: [], payments: [{ mode_of_payment: 'Cash', amount: 40 }] })));
    }
    if (method === 'frappe.client.get_list' && args?.doctype === 'POS Invoice' && args.filters?.name === 'COPY-1') return lookup();
    if (method === 'ury.ury_pos.api.get_split_group') return { message: { group: null, invoices: [] } };
    if (method === 'ury.ury_pos.api.getPosInvoiceItems') return { message: [[], []] };
    if (method === 'frappe.client.has_permission') return { message: { has_permission: false } };
    if (method === 'frappe.client.get_count') return { message: 0 };
    return { message: [] };
  });
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  useRootStore.setState(useRootStore.getInitialState());
  usePOSStore.setState(usePOSStore.getInitialState());
});

function show(path: string, state?: unknown) {
  const router = createMemoryRouter([
    { path: '/orders', element: <Orders /> },
    { path: '/orders/settled', element: <Orders /> },
    { path: '/tables', element: <p>Tables page</p> },
  ], { initialEntries: [{ pathname: path, state }] });
  render(<RouterProvider router={router} />);
  return router;
}

it('shows a bill handed over by the closing screen without starting a payment', async () => {
  const router = show('/orders', { openCheck: copy });

  await waitFor(() => expect(useRootStore.getState().selectedOrder?.name).toBe('COPY-1'));
  await waitFor(() => expect(useRootStore.getState().selectedOrderLoading).toBe(false));
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(router.state.location.state).toBeNull();
});

it('ignores an open-bill handover that has no branch', async () => {
  const router = show('/orders', { openCheck: { ...copy, branch: '' } });

  await waitFor(() => expect(router.state.location.state).toBeNull());
  expect(useRootStore.getState().selectedOrder).toBeNull();
});

async function finishFromSettledBills(finish: string) {
  const router = show('/orders/settled');
  fireEvent.click(await screen.findByRole('button', { name: 'Search' }));
  fireEvent.click(await screen.findByRole('button', { name: /PAID-1/ }));
  fireEvent.click(await screen.findByRole('button', { name: /reopen/i }));
  fireEvent.click(screen.getByRole('button', { name: finish }));
  return router;
}

async function reopenInOrders() {
  const router = show('/orders');
  await waitFor(() => expect(useRootStore.getState().orderLoading).toBe(false));
  await act(async () => { await useRootStore.getState().selectOrder(paid as never); });
  fireEvent.click(await screen.findByRole('button', { name: /reopen/i }));
  fireEvent.click(screen.getByRole('button', { name: 'finish reopen' }));
  return router;
}

it('opens the new copy after a bill is reopened from the settled bills', async () => {
  const success = vi.spyOn(showToast, 'success').mockImplementation(() => {});
  const router = await finishFromSettledBills('finish reopen');

  await waitFor(() => expect(useRootStore.getState().selectedOrder?.name).toBe('COPY-1'));
  expect(router.state.location.pathname).toBe('/orders');
  expect(success).toHaveBeenCalledTimes(1);
});

it('opens the new copy after a paid bill is reopened in Orders', async () => {
  await reopenInOrders();

  await waitFor(() => expect(useRootStore.getState().selectedOrder?.name).toBe('COPY-1'));
});

it('keeps the bill staff chose while the new copy was being looked up', async () => {
  let answer!: (reply: { message: unknown[] }) => void;
  lookup = () => new Promise((resolve) => { answer = resolve; });
  await reopenInOrders();
  await waitFor(() => expect(answer).toBeDefined());
  await act(async () => { await useRootStore.getState().selectOrder(other as never); });
  await act(async () => answer({ message: [copy] }));

  expect(useRootStore.getState().selectedOrder?.name).toBe('OTHER-1');
});

it('does not reopen the new copy after staff close the order details during lookup', async () => {
  let answer!: (reply: { message: unknown[] }) => void;
  lookup = () => new Promise((resolve) => { answer = resolve; });
  await reopenInOrders();
  await waitFor(() => expect(answer).toBeDefined());
  act(() => { useRootStore.getState().clearSelectedOrder(); });
  await act(async () => answer({ message: [copy] }));

  expect(useRootStore.getState().selectedOrder).toBeNull();
});

it('does not pull staff back to Orders after they left the settled bills', async () => {
  let answer!: (reply: { message: unknown[] }) => void;
  lookup = () => new Promise((resolve) => { answer = resolve; });
  const router = await finishFromSettledBills('finish reopen');
  await waitFor(() => expect(answer).toBeDefined());
  await act(async () => { await router.navigate('/tables'); });
  await act(async () => answer({ message: [copy] }));

  expect(router.state.location.pathname).toBe('/tables');
});

it('does not pull staff away when they pick another settled bill during lookup', async () => {
  let answer!: (reply: { message: unknown[] }) => void;
  settledBills = [paid, paidOther];
  lookup = () => new Promise((resolve) => { answer = resolve; });
  const router = await finishFromSettledBills('finish reopen');
  await waitFor(() => expect(answer).toBeDefined());
  fireEvent.click(await screen.findByRole('button', { name: /PAID-2/ }));
  await act(async () => answer({ message: [copy] }));

  expect(router.state.location.pathname).toBe('/orders/settled');
});

it.each([
  ['the settled bills', () => finishFromSettledBills('finish reopen')],
  ['Orders', reopenInOrders],
])('says that the new copy is still open when it cannot be shown from %s', async (_page, reopen) => {
  const error = vi.spyOn(showToast, 'error').mockImplementation(() => {});
  lookup = async () => { throw new Error('No connection'); };
  await reopen();

  await waitFor(() => expect(error).toHaveBeenCalledWith(expect.stringMatching(/COPY-1 is still open/i)));
});

it('does not show a stale error after staff leave before a failed reopen lookup finishes', async () => {
  let fail!: (error: Error) => void;
  const error = vi.spyOn(showToast, 'error').mockImplementation(() => {});
  lookup = () => new Promise((_resolve, reject) => { fail = reject; });
  const router = await finishFromSettledBills('finish reopen');
  await waitFor(() => expect(fail).toBeDefined());
  await act(async () => { await router.navigate('/tables'); });
  await act(async () => fail(new Error('No connection')));

  expect(error).not.toHaveBeenCalled();
});

it('confirms a changed payment and stays on the settled bills', async () => {
  const success = vi.spyOn(showToast, 'success').mockImplementation(() => {});
  const router = await finishFromSettledBills('finish adjust');

  await waitFor(() => expect(success).toHaveBeenCalledWith(expect.stringMatching(/REPLACEMENT-1/)));
  expect(router.state.location.pathname).toBe('/orders/settled');
  expect(useRootStore.getState().selectedOrder).toBeNull();
});
