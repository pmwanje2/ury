import 'fake-indexeddb/auto';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createMemoryRouter, Outlet, RouterProvider } from 'react-router-dom';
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
  const { getSpy, postSpy } = setupClosingMocks({ carryApproval: true });
  const others = getSpy.getMockImplementation()!;
  getSpy.mockImplementation((async (method: string, args?: any) => {
    const reply = await others(method, args) as { message: Record<string, unknown> };
    if (method === 'ury.ury_pos.till_controls.get_till_close_preview') delete reply.message.open_checks;
    return reply;
  }) as never);
  const onClosingSubmitted = vi.fn();
  render(<POSClosingDialog open onOpenChange={vi.fn()} onClosingSubmitted={onClosingSubmitted} />);

  expect(await screen.findByText(/Carry over 1 open checks/)).toBeVisible();
  fireEvent.change(screen.getByRole('spinbutton'), { target: { value: '150000' } });
  fireEvent.click(screen.getByRole('button', { name: /close shift & carry over/i }));
  fireEvent.change(await screen.findByRole('textbox', { name: /^Reason$/i }), { target: { value: 'Carry lunch checks' } });
  for (const digit of ['2', '4', '6', '8']) fireEvent.click(await screen.findByRole('button', { name: digit }));
  fireEvent.click(screen.getByRole('button', { name: /^Approve$/i }));

  await waitFor(() => expect(postSpy).toHaveBeenCalledWith(
    'ury.ury_pos.till_controls.close_till_with_controls',
    expect.objectContaining({ carry_open_checks: 1, carry_approval_token: 'close-pin-tok-1' }),
  ));
  await waitFor(() => expect(onClosingSubmitted).toHaveBeenCalledTimes(1));
});

const draft = { name: 'POS-DRAFT-1', branch: 'Main', status: 'Draft', docstatus: 0, restaurant_table: 'T-4', grand_total: 25000 };
const ownOpening = { name: 'POS-OPE-1', company: 'Hotel Co', pos_profile: 'Main Till', period_start_date: '2026-11-24 08:00:00' };

/** The closing screen with one open bill; `lookup` answers the exact read of that bill. */
function mockLookup(
  lookup: () => Promise<{ message: unknown }>,
  opts?: Parameters<typeof setupClosingMocks>[0],
) {
  const { getSpy } = setupClosingMocks({ carryApproval: true, ...opts });
  usePOSStore.setState((state) => ({ posProfile: { ...state.posProfile!, branch: 'Main' } }));
  const others = getSpy.getMockImplementation()!;
  const reads: unknown[] = [];
  vi.mocked(call.get).mockImplementation((method: string, args?: any) => {
    if (method === 'erpnext.selling.page.point_of_sale.point_of_sale.check_opening_entry') {
      return Promise.resolve({ message: [ownOpening] }) as never;
    }
    if (method === 'ury.ury_pos.api.validate_pos_close') {
      return Promise.resolve({ message: 'Success' }) as never;
    }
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

it('looks a bill up once even on two taps in the same frame', async () => {
  let answer!: (reply: { message: unknown[] }) => void;
  const reads = mockLookup(() => new Promise((resolve) => { answer = resolve; }));
  await openFromSettings();
  const button = await billButton();
  act(() => {
    button.click();
    button.click();
  });

  expect(button).toBeDisabled();
  expect(reads).toHaveLength(1);
  await act(async () => answer({ message: [draft] }));
  expect(await screen.findByText('Orders page')).toBeVisible();
});

it.each(['resolve', 'reject'] as const)(
  'ignores a late bill %s after the closing dialog closes while mounted',
  async (outcome) => {
    let settle!: () => void;
    const error = vi.spyOn(showToast, 'error').mockImplementation(() => {});
    const onOpenCheck = vi.fn();
    mockLookup(() => new Promise((resolve, reject) => {
      settle = () => (outcome === 'resolve' ? resolve({ message: [draft] }) : reject(new Error('No connection')));
    }));
    const { rerender } = render(<POSClosingDialog open onOpenChange={vi.fn()} onOpenCheck={onOpenCheck} />);
    fireEvent.click(await billButton());
    rerender(<POSClosingDialog open={false} onOpenChange={vi.fn()} onOpenCheck={onOpenCheck} />);
    await act(async () => settle());

    expect(onOpenCheck).not.toHaveBeenCalled();
    expect(error).not.toHaveBeenCalled();
  },
);

it('locks the till selector while an open bill is being looked up', async () => {
  let answer!: (reply: { message: unknown[] }) => void;
  mockLookup(() => new Promise((resolve) => { answer = resolve; }), {
    openEntries: [
      { name: 'POS-OPE-1', user: 'cashier@example.com', user_name: 'Cashier One', period_start_date: '2026-11-24 08:00:00', pos_profile: 'Main Till', is_own: true },
      { name: 'POS-OPE-2', user: 'other@example.com', user_name: 'Cashier Two', period_start_date: '2026-11-24 08:00:00', pos_profile: 'Main Till', is_own: false },
    ],
  });
  render(<POSClosingDialog open onOpenChange={vi.fn()} onOpenCheck={vi.fn()} />);
  fireEvent.click(await billButton());

  expect(screen.getByRole('combobox')).toBeDisabled();
  await act(async () => answer({ message: [draft] }));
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
  ['returns an empty reply', undefined, /POS-DRAFT-1 is not open any more/i],
  ['belongs to another branch', [{ ...draft, branch: 'Annex' }], /belongs to another branch/i],
  ['has no branch on the bill', [{ ...draft, branch: '' }], /belongs to another branch/i],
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

function renderVoluntaryProvider(startPath: '/dashboard' | '/register') {
  const router = createMemoryRouter([
    {
      element: <POSOpeningProvider><Outlet /></POSOpeningProvider>,
      children: [
        { path: '/dashboard', element: <p>Dashboard workspace</p> },
        { path: '/register', element: <p>Register workspace</p> },
        { path: '/orders', element: <p>Orders workspace</p> },
      ],
    },
  ], { initialEntries: [startPath] });
  render(<RouterProvider router={router} />);
  return router;
}

it.each(['/dashboard', '/register'] as const)(
  'opens the bill from Close Shift in the menu too (%s)',
  async (startPath) => {
    mockLookup(async () => ({ message: [draft] }));
    usePOSStore.setState({ showVoluntaryClosing: true, requiresOutletSelection: false });
    const router = renderVoluntaryProvider(startPath);
    fireEvent.click(await billButton());

    expect(await screen.findByText('Orders workspace')).toBeVisible();
    expect(router.state.location.pathname).toBe('/orders');
    expect(router.state.location.state).toEqual({ openCheck: draft });
    expect(usePOSStore.getState().showVoluntaryClosing).toBe(false);
  },
);

it.each([
  ['header snapshot is expired', () => {
    const profile = usePOSStore.getState().posProfile!;
    usePOSStore.setState({ latestShift: { profile, data: { business_date_state: 'expired' } } });
  }],
  ['profile shift is closed', () => {
    usePOSStore.setState((state) => ({ posProfile: { ...state.posProfile!, business_date_state: 'closed' } }));
  }],
  ['opening passed its max hours', () => {
    usePOSStore.setState((state) => ({
      posProfile: {
        ...state.posProfile!,
        shift_started_at: '2026-11-22 08:00:00',
        shift_clock: '2026-11-24 10:00:00',
        shift_clock_received_at: Date.now(),
        shift_max_hours: 24,
      },
    }));
  }],
  ['close preview reports an expired shift', () => {}],
] as const)('hides Open bill and the Orders hint when %s', async (label, configure) => {
  mockLookup(async () => ({ message: [draft] }), {
    carryApproval: label === 'close preview reports an expired shift' ? false : true,
  });
  configure();
  usePOSStore.setState({ showVoluntaryClosing: true, requiresOutletSelection: false });
  renderVoluntaryProvider('/dashboard');

  await screen.findByText(/POS-DRAFT-1/);
  expect(screen.queryByRole('button', { name: /open bill/i })).toBeNull();
  expect(screen.queryByText(/open it in Orders/i)).toBeNull();
  expect(call.get).not.toHaveBeenCalledWith('erpnext.selling.page.point_of_sale.point_of_sale.check_opening_entry', expect.anything());
  expect(call.get).not.toHaveBeenCalledWith('ury.ury_pos.api.validate_pos_close', expect.anything());
});

it('hides Open bill and the Orders hint when staff have no own open shift', async () => {
  mockLookup(async () => ({ message: [draft] }), {
    openEntries: [{
      name: 'POS-OPE-OTHER',
      user: 'other@example.com',
      user_name: 'Other Cashier',
      period_start_date: '2026-11-24 08:00:00',
      pos_profile: 'Main Till',
      is_own: false,
    }],
  });
  usePOSStore.setState({ showVoluntaryClosing: true, requiresOutletSelection: false });
  renderVoluntaryProvider('/dashboard');

  await screen.findByText(/POS-DRAFT-1/);
  expect(screen.queryByRole('button', { name: /open bill/i })).toBeNull();
  expect(screen.queryByText(/open it in Orders/i)).toBeNull();
  expect(call.get).not.toHaveBeenCalledWith('erpnext.selling.page.point_of_sale.point_of_sale.check_opening_entry', expect.anything());
  expect(call.get).not.toHaveBeenCalledWith('ury.ury_pos.api.validate_pos_close', expect.anything());
});
