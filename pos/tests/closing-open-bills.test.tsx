import 'fake-indexeddb/auto';
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { call } from '@ury/core';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import POSClosingDialog from '../src/components/POSClosingDialog';
import POSCloseFlow from '../src/components/POSCloseFlow';
import { setupClosingMocks } from '../src/components/pos-closing-test-fixture';
import { initI18n } from '../src/i18n';
import { usePOSStore } from '../src/store/pos-store';
import { useRootStore } from '../src/store/root-store';

const rootInit = useRootStore.getState();
const posInit = usePOSStore.getState();

beforeEach(async () => {
  await initI18n('en');
});

afterEach(() => {
  cleanup();
  localStorage.clear();
  sessionStorage.clear();
  vi.restoreAllMocks();
  useRootStore.setState(rootInit, true);
  usePOSStore.setState(posInit, true);
});

it('names the table and amount of each open bill that keeps the shift open', async () => {
  setupClosingMocks({ carryApproval: true });
  render(<POSClosingDialog open onOpenChange={vi.fn()} />);

  const row = (await screen.findByText(/POS-DRAFT-1/)).closest('li') as HTMLElement;

  expect(within(row).getByText(/T-4/)).toBeVisible();
  expect(row.textContent).toMatch(/25,000/);
});

it('tells staff how to clear an open bill that should not be carried over', async () => {
  setupClosingMocks({ carryApproval: true });
  render(<POSClosingDialog open onOpenChange={vi.fn()} />);

  await screen.findByText(/POS-DRAFT-1/);

  expect(screen.getByText(/open it in Orders and take payment or cancel it/i)).toBeVisible();
});

it('offers no way out of the closing screen where the till cannot leave it', async () => {
  setupClosingMocks({ carryApproval: true });
  render(<POSClosingDialog open onOpenChange={vi.fn()} />);

  await screen.findByText(/POS-DRAFT-1/);

  expect(screen.queryByRole('button', { name: /open bill/i })).toBeNull();
});

it('opens the bill in Orders straight from the closing screen', async () => {
  const { getSpy } = setupClosingMocks({ carryApproval: true });
  const others = getSpy.getMockImplementation()!;
  const check = { name: 'POS-DRAFT-1', status: 'Draft', restaurant_table: 'T-4', grand_total: 25000 };
  vi.mocked(call.get).mockImplementation((method: string, args?: any) =>
    method === 'ury.ury_pos.api.searchPosInvoice' && args?.query === 'POS-DRAFT-1' && args?.status === 'Draft'
      ? Promise.resolve({ message: { data: [{ ...check, name: 'POS-DRAFT-10' }, check], next: false } }) as never
      : others(method, args));
  const router = createMemoryRouter([
    { path: '/settings', element: <POSCloseFlow /> },
    { path: '/orders', element: <p>Orders page</p> },
  ], { initialEntries: ['/settings'] });
  render(<RouterProvider router={router} />);

  fireEvent.click(screen.getByRole('button', { name: /close pos/i }));
  const confirm = within(await screen.findByRole('dialog')).getAllByRole('button');
  fireEvent.click(confirm[confirm.length - 1]);
  fireEvent.click(await screen.findByRole('button', { name: /open bill.*T-4/i }));

  expect(await screen.findByText('Orders page')).toBeVisible();
  expect(router.state.location.state).toEqual({ openCheck: check });
});
