import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { call } from '@ury/core';
import { initI18n } from '../src/i18n';
import Orders from '../src/pages/Orders';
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
  name: 'COPY-1', status: 'Draft', docstatus: 0, restaurant_table: 'Room 7', order_type: 'Dine In',
  grand_total: 40, rounded_total: 40, net_total: 40, total_taxes_and_charges: 0, invoice_printed: 0,
  posting_date: '2026-11-20', posting_time: '10:00:00', customer: '',
};
const paid = { ...copy, name: 'PAID-1', branch: 'A', status: 'Paid', docstatus: 1, invoice_printed: 1 };

beforeEach(async () => {
  await initI18n('en');
  document.cookie = 'user_id=cashier; Path=/';
  useRootStore.setState(useRootStore.getInitialState());
  vi.spyOn(call, 'post').mockResolvedValue({ message: {} } as never);
  vi.spyOn(call, 'get').mockImplementation(async (method: string, args?: any) => {
    if (method === 'ury.ury_pos.api.getBranch') return { message: 'A' };
    if (method === 'ury.ury_pos.api.list_settled_bills') {
      return settledPage([{ ...paid, currency: 'UGX', items: [], taxes: [], payments: [{ mode_of_payment: 'Cash', amount: 40 }] }]);
    }
    if (method === 'ury.ury_pos.api.searchPosInvoice') {
      return { message: { data: args?.query === 'COPY-1' && args?.status === 'Draft' ? [copy] : [], next: false } };
    }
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
});

function show(path: string, state?: unknown) {
  const router = createMemoryRouter([
    { path: '/orders', element: <Orders /> },
    { path: '/orders/settled', element: <Orders /> },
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

it('opens the new copy after a bill is reopened from the settled bills', async () => {
  const router = show('/orders/settled');
  fireEvent.click(await screen.findByRole('button', { name: 'Search' }));
  fireEvent.click(await screen.findByRole('button', { name: /PAID-1/ }));
  fireEvent.click(await screen.findByRole('button', { name: /reopen/i }));
  fireEvent.click(screen.getByRole('button', { name: 'finish reopen' }));

  await waitFor(() => expect(useRootStore.getState().selectedOrder?.name).toBe('COPY-1'));
  expect(router.state.location.pathname).toBe('/orders');
});

it('opens the new copy after a paid bill is reopened in Orders', async () => {
  show('/orders');
  await waitFor(() => expect(useRootStore.getState().orderLoading).toBe(false));
  await act(async () => { await useRootStore.getState().selectOrder(paid as never); });
  fireEvent.click(await screen.findByRole('button', { name: /reopen/i }));
  fireEvent.click(screen.getByRole('button', { name: 'finish reopen' }));

  await waitFor(() => expect(useRootStore.getState().selectedOrder?.name).toBe('COPY-1'));
});

it('stays on the settled bills when only the payment was adjusted', async () => {
  const router = show('/orders/settled');
  fireEvent.click(await screen.findByRole('button', { name: 'Search' }));
  fireEvent.click(await screen.findByRole('button', { name: /PAID-1/ }));
  fireEvent.click(await screen.findByRole('button', { name: /reopen/i }));
  fireEvent.click(screen.getByRole('button', { name: 'finish adjust' }));

  await act(async () => { await Promise.resolve(); });
  expect(router.state.location.pathname).toBe('/orders/settled');
  expect(useRootStore.getState().selectedOrder).toBeNull();
});
