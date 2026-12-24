import 'fake-indexeddb/auto';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { call } from '@ury/core';
import { showToast } from '@ury/ui';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import POSClosingDialog from '../src/components/POSClosingDialog';
import POSCloseFlow from '../src/components/POSCloseFlow';
import POSOpeningProvider from '../src/components/POSOpeningProvider';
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
  render(<POSClosingDialog open onOpenChange={vi.fn()} onOpenCheck={vi.fn()} />);

  await screen.findByText(/POS-DRAFT-1/);

  expect(screen.getByText(/open it in Orders and take payment or cancel it/i)).toBeVisible();
});

it('offers no way out of the closing screen where the till cannot leave it', async () => {
  setupClosingMocks({ carryApproval: true });
  render(<POSClosingDialog open onOpenChange={vi.fn()} />);

  await screen.findByText(/POS-DRAFT-1/);

  expect(screen.queryByRole('button', { name: /open bill/i })).toBeNull();
  expect(screen.queryByText(/open it in Orders/i)).toBeNull();
});

it('shows no bill amounts to a role that may not see them', async () => {
  setupClosingMocks({ carryApproval: true });
  usePOSStore.setState((state) => ({
    posProfile: { ...state.posProfile!, role_masked_for_amounts: [{ role: 'URY Cashier' }] as never },
  }));
  render(<POSClosingDialog open onOpenChange={vi.fn()} onOpenCheck={vi.fn()} />);

  const list = (await screen.findByText(/POS-DRAFT-1/)).closest('section') as HTMLElement;

  expect(within(list).getByText('T-4')).toBeVisible();
  expect(list.textContent).not.toMatch(/25,?000/);

  fireEvent.change(screen.getByRole('spinbutton'), { target: { value: '50000' } });
  fireEvent.click(screen.getByRole('button', { name: /close shift & carry over/i }));
  await screen.findByRole('textbox', { name: /^Reason$/i });
  expect(document.body.textContent).toMatch(/1 open check\(s\)/);
  expect(document.body.textContent).not.toMatch(/25,?000/);
});

it('still closes on a server that sends the number of open bills without the bills', async () => {
  const { getSpy } = setupClosingMocks({ carryApproval: true });
  const others = getSpy.getMockImplementation()!;
  getSpy.mockImplementation((async (method: string, args?: any) => {
    const reply = await others(method, args) as { message: Record<string, unknown> };
    if (method === 'ury.ury_pos.till_controls.get_till_close_preview') delete reply.message.open_checks;
    return reply;
  }) as never);
  render(<POSClosingDialog open onOpenChange={vi.fn()} />);

  expect(await screen.findByText(/Carry over 1 open checks/)).toBeVisible();
});

const draft = { name: 'POS-DRAFT-1', branch: 'Main', status: 'Draft', docstatus: 0, restaurant_table: 'T-4', grand_total: 25000 };

/** The closing screen with one open bill; `lookup` answers the exact read of that bill. */
function mockLookup(lookup: () => Promise<{ message: unknown[] }>) {
  const { getSpy } = setupClosingMocks({ carryApproval: true });
  usePOSStore.setState((state) => ({ posProfile: { ...state.posProfile!, branch: 'Main' } }));
  const others = getSpy.getMockImplementation()!;
  const reads: unknown[] = [];
  vi.mocked(call.get).mockImplementation((method: string, args?: any) => {
    if (method !== 'frappe.client.get_list' || args?.doctype !== 'POS Invoice') return others(method, args);
    reads.push(args.filters);
    return lookup() as never;
  });
  return reads;
}

async function openFromSettings() {
  const router = createMemoryRouter([
    { path: '/settings', element: <POSCloseFlow /> },
    { path: '/orders', element: <p>Orders page</p> },
  ], { initialEntries: ['/settings'] });
  render(<RouterProvider router={router} />);
  fireEvent.click(screen.getByRole('button', { name: /close pos/i }));
  const confirm = within(await screen.findByRole('dialog')).getAllByRole('button');
  fireEvent.click(confirm[confirm.length - 1]);
  return router;
}

const billButton = () => screen.findByRole('button', { name: /open bill.*T-4/i });

it('opens exactly that bill in Orders straight from the closing screen', async () => {
  const reads = mockLookup(async () => ({ message: [draft] }));
  const router = await openFromSettings();
  fireEvent.click(await billButton());

  expect(await screen.findByText('Orders page')).toBeVisible();
  expect(router.state.location.state).toEqual({ openCheck: draft });
  expect(reads).toEqual([{ name: 'POS-DRAFT-1', docstatus: 0 }]);
});

it('looks a bill up once when staff tap twice', async () => {
  let answer!: (reply: { message: unknown[] }) => void;
  const reads = mockLookup(() => new Promise((resolve) => { answer = resolve; }));
  await openFromSettings();
  const button = await billButton();
  fireEvent.click(button);
  fireEvent.click(button);

  expect(button).toBeDisabled();
  expect(reads).toHaveLength(1);
  await act(async () => answer({ message: [draft] }));
  expect(await screen.findByText('Orders page')).toBeVisible();
});

it('stays where staff are when they left the closing screen before the bill was found', async () => {
  let answer!: (reply: { message: unknown[] }) => void;
  mockLookup(() => new Promise((resolve) => { answer = resolve; }));
  const router = await openFromSettings();
  fireEvent.click(await billButton());
  fireEvent.click(screen.getByRole('button', { name: /cancel/i }));
  await waitFor(() => expect(screen.queryByText(/POS-DRAFT-1/)).toBeNull());
  await act(async () => answer({ message: [draft] }));

  expect(router.state.location.pathname).toBe('/settings');
});

it.each([
  ['is no longer open', [], /POS-DRAFT-1 is not open any more/i],
  ['belongs to another branch', [{ ...draft, branch: 'Annex' }], /belongs to another branch/i],
])('says why a bill cannot be opened when it %s', async (_case, message, reason) => {
  const error = vi.spyOn(showToast, 'error').mockImplementation(() => {});
  mockLookup(async () => ({ message }));
  const router = await openFromSettings();
  const button = await billButton();
  fireEvent.click(button);

  await waitFor(() => expect(error).toHaveBeenCalledWith(expect.stringMatching(reason)));
  expect(router.state.location.pathname).toBe('/settings');
  expect(button).toBeEnabled();
});

it('opens the bill from Close Shift in the menu too', async () => {
  mockLookup(async () => ({ message: [draft] }));
  usePOSStore.setState({ showVoluntaryClosing: true, requiresOutletSelection: false });
  const router = createMemoryRouter([
    { path: '*', element: <POSOpeningProvider><p>Workspace</p></POSOpeningProvider> },
  ], { initialEntries: ['/dashboard'] });
  render(<RouterProvider router={router} />);
  fireEvent.click(await billButton());

  await waitFor(() => expect(router.state.location.pathname).toBe('/orders'));
  expect(router.state.location.state).toEqual({ openCheck: draft });
  expect(usePOSStore.getState().showVoluntaryClosing).toBe(false);
});
