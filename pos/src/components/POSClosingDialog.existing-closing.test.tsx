import 'fake-indexeddb/auto';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { call, db } from '@ury/core';
import { initI18n } from '../i18n';
import { usePOSStore } from '../store/pos-store';
import { useRootStore } from '../store/root-store';
import { readOpeningFloat } from '../lib/next-opening-defaults';
import * as checklistApi from '../lib/checklist-api';
import * as closingApi from '../lib/pos-closing-api';
import POSClosingDialog from './POSClosingDialog';

const originalPOS = usePOSStore.getState();
const originalRoot = useRootStore.getState();
const opening = { name: 'OPEN-1', pos_profile: 'Till', user: 'cashier', is_own: true,
  period_start_date: '2026-11-24 08:00:00' };
const failed = { name: 'CLOSE-1', status: 'Failed', owner: 'cashier', owner_name: 'Grace',
  creation: '2026-11-24 18:02:45', modified: '2026-11-24 18:03:00', invoices_count: 12,
  error_message: 'POS-POST-FAILED', grand_total: 98765 as number | null,
  counted: [{mode_of_payment: 'Cash', closing_amount: 54321}] as {mode_of_payment: string; closing_amount: number}[] | null,
  can_retry: true, can_reopen: true };
const queued = {...failed, status: 'Queued', can_retry: false, can_reopen: false};
const submitted = {...queued, status: 'Submitted'};
const closed = {pos_opening_entry: opening.name, opening_status: 'Closed', existing_closing: submitted,
  next_opening_defaults: [{mode_of_payment: 'Cash', opening_amount: 54321}]};
beforeEach(async () => { await initI18n('en'); });
afterEach(() => {
  cleanup(); vi.restoreAllMocks(); sessionStorage.clear(); localStorage.clear();
  usePOSStore.setState(originalPOS, true); useRootStore.setState(originalRoot, true);
});

function setup(initial: typeof failed | null, retryResult: typeof closed | Error = closed, ordinary = false, otherTills: typeof opening[] = []) {
  let existing = initial;
  let selected = opening;
  let discarded = false;
  let cancellation: typeof failed | null = null;
  useRootStore.setState({user: {name: 'cashier', full_name: 'Grace', roles: ['URY Cashier']}});
  usePOSStore.setState({paymentModes: ['Cash'], posProfile: {name: 'Till', company: 'Hotel', currency: 'UGX',
    owner: 'cashier', multiple_cashier: 0, over_short_tolerance: ordinary ? undefined : 5000} as typeof originalPOS.posProfile});
  vi.spyOn(db, 'getDoc').mockResolvedValue({balance_details: [{mode_of_payment: 'Cash', opening_amount: 100}]} as never);
  const get = vi.spyOn(call, 'get').mockImplementation(async (method: string) => {
    switch (method.split('.').pop()) {
      case 'list_open_tills': case 'get_open_pos_opening_entries': return {message: [selected, ...otherTills]};
      case 'get_server_time': return {message: '2026-11-24T18:04:00'};
      case 'get_till_invoices': return {message: []};
      case 'get_shift_cash_movement_totals': return {message: {by_mode: {}, pending_count: 0}};
      case 'get_till_close_preview': return {message: {pos_opening_entry: selected.name, existing_closing: existing,
        open_checks: [], pending_movements: [], over_short_tolerance: ordinary ? undefined : 5000}};
      case 'get_till_close_status': return {message: discarded ? {pos_opening_entry: opening.name, opening_status: cancellation ? 'Closed' : 'Open', existing_closing: cancellation} : initial ? closed : {...closed, opening_status: 'Open', existing_closing: ordinary ? queued : failed}};
      case 'get_checklist': return {message: {log_status: 'Complete', items: []}};
      case 'list_approvers': return {message: [{user: 'manager', full_name: 'Manager'}]};
      case 'list_reasons': return {message: []};
      default: return {message: {}};
    }
  });
  const post = vi.spyOn(call, 'post').mockImplementation(async (method: string) => {
    switch (method.split('.').pop()) {
      case 'retry_till_close':
        if (retryResult instanceof Error) throw retryResult;
        return {message: retryResult};
      case 'close_till_with_controls': throw Error('[POS-CLOSE-ALREADY-CLOSED] Already closed');
      case 'authorise': return {message: {token: 'approved', approver: 'manager'}};
      case 'reopen_till': discarded = true; existing = null; return {message: {status: 'Cancelled'}};
      default: return {message: {}};
    }
  });
  const finished = vi.fn();
  const view = render(<POSClosingDialog open onOpenChange={vi.fn()} onClosingSubmitted={finished} />);
  return {get, post, finished, view, setCancellation: (value: typeof failed | null) => { cancellation = value; }, switchOpening: (name: string) => { selected = {...opening, name}; }};
}
const panel = () => screen.findByTestId('pos-closing-existing-closing');
const button = (name: RegExp) => screen.findByRole('button', {name});

it('E1 shows the failed count and error in place of the count form', async () => {
  setup(failed);
  expect(await panel()).toHaveTextContent('Grace');
  expect(screen.getByRole('alert')).toHaveTextContent('POS-POST-FAILED');
  expect(await panel()).toHaveTextContent(/54,?321/);
  expect(screen.queryByRole('spinbutton')).toBeNull();
  expect(screen.queryByRole('button', {name: /force close/i})).toBeNull();
});
it('E2 respects server masking for both counted payments and total', async () => {
  setup({...failed, counted: null, grand_total: null});
  expect(await panel()).not.toHaveTextContent(/54,?321|98,?765|counted|grand total/i);
});
it('E3 completes a synchronous retry and saves the next float', async () => {
  const {post, finished} = setup(failed);
  fireEvent.click(await button(/retry consolidation/i));
  await waitFor(() => expect(finished).toHaveBeenCalledOnce());
  expect(post).toHaveBeenCalledWith('ury.ury_pos.till_controls.retry_till_close', {pos_opening_entry: opening.name, pos_closing_entry: failed.name});
  expect(readOpeningFloat('Till')).toEqual(closed.next_opening_defaults);
});
it('E4 keeps a queued retry open until refresh observes a closed opening', async () => {
  const {finished} = setup(failed, {...closed, opening_status: 'Open', existing_closing: queued});
  fireEvent.click(await button(/retry consolidation/i));
  await waitFor(async () => expect(await panel()).toHaveAttribute('data-status', 'Queued'));
  expect(finished).not.toHaveBeenCalled();
  fireEvent.click(await button(/refresh status/i));
  await waitFor(() => expect(finished).toHaveBeenCalledOnce());
});
it('E5 shows retry errors and keeps the count available for recovery', async () => {
  setup(failed, Error('Posting unavailable'));
  fireEvent.click(await button(/retry consolidation/i));
  expect(await screen.findByText(/posting unavailable/i)).toHaveAttribute('role', 'alert');
  expect(await panel()).toHaveAttribute('data-status', 'Failed');
});
it('E6 withholds retry when the server denies authority', async () => {
  setup({...failed, can_retry: false});
  expect(await button(/refresh status/i)).toBeEnabled();
  expect(screen.queryByRole('button', {name: /retry consolidation/i})).toBeNull();
});
it('E7 requests a reason and approval before discarding and reloading the count', async () => {
  const {post} = setup(failed);
  fireEvent.click(await button(/discard closing and recount/i));
  fireEvent.change(await screen.findByLabelText(/^Reason/i), {target: {value: 'Count again'}});
  for (const digit of '2468') fireEvent.click(await button(new RegExp('^' + digit + '$')));
  fireEvent.click(await button(/^Approve$/i));
  expect(await screen.findByRole('spinbutton')).toBeInTheDocument();
  expect(post).toHaveBeenCalledWith('ury.ury_pos.till_controls.reopen_till',
    {pos_closing_entry: failed.name, approval_token: 'approved', reason: 'Count again'});
});
it('E8 finishes an already submitted closing', async () => {
  const {finished} = setup(submitted);
  fireEvent.click(await button(/^Done$/i));
  await waitFor(() => expect(finished).toHaveBeenCalledOnce());
});
it('E9 refreshes into recovery after a duplicate refusal on submit', async () => {
  const {get} = setup(null);
  fireEvent.change(await screen.findByRole('spinbutton'), {target: {value: '100'}});
  fireEvent.click(await button(/^Close POS$/i));
  fireEvent.click(await button(/Yes, Close POS/i));
  expect(await panel()).toHaveAttribute('data-status', 'Failed');
  expect(get).toHaveBeenCalledWith('ury.ury_pos.till_controls.get_till_close_status', {pos_opening_entry: opening.name});
});

it('keeps an initially failed controlled submit in recovery', async () => {
  const {post, finished} = setup(null);
  post.mockResolvedValue({message: {name: failed.name, docstatus: 1, next_opening_defaults: closed.next_opening_defaults}});
  fireEvent.change(await screen.findByRole('spinbutton'), {target: {value: '100'}});
  fireEvent.click(await button(/^Close POS$/i));
  fireEvent.click(await button(/Yes, Close POS/i));
  expect(await panel()).toHaveAttribute('data-status', 'Failed');
  expect(finished).not.toHaveBeenCalled();
  expect(readOpeningFloat('Till')).toEqual([]);
});

it('ignores a refresh that resolves after the dialog is closed', async () => {
  const {get, view, finished} = setup(queued);
  const refresh = await button(/refresh status/i);
  let resolve!: (value: {message: typeof closed}) => void;
  get.mockImplementationOnce(() => new Promise(done => { resolve = done; }));
  fireEvent.click(refresh);
  view.rerender(<POSClosingDialog open={false} onOpenChange={vi.fn()} onClosingSubmitted={finished} />);
  await act(async () => resolve({message: closed}));
  expect(finished).not.toHaveBeenCalled();
  expect(readOpeningFloat('Till')).toEqual([]);
});

it('keeps an initially queued ordinary main submit in recovery', async () => {
  const {finished} = setup(null, closed, true);
  vi.spyOn(db, 'createDoc').mockResolvedValue({name: failed.name} as never);
  vi.spyOn(db, 'updateDoc').mockResolvedValue({name: failed.name} as never);
  fireEvent.change(await screen.findByRole('spinbutton'), {target: {value: '100'}});
  fireEvent.click(await button(/^Close POS$/i));
  fireEvent.click(await button(/Yes, Close POS/i));
  expect(await panel()).toHaveAttribute('data-status', 'Queued');
  expect(finished).not.toHaveBeenCalled();
});

it('discards an old reopen completion after closing and reopening the dialog', async () => {
  const {post, get, view, switchOpening} = setup(failed);
  fireEvent.click(await button(/discard closing and recount/i));
  fireEvent.change(await screen.findByLabelText(/^Reason/i), {target: {value: 'Count again'}});
  for (const digit of '2468') fireEvent.click(await button(new RegExp('^' + digit + '$')));
  let finish!: () => void;
  post.mockResolvedValueOnce({message: {token: 'approved', approver: 'manager'}})
    .mockImplementationOnce(() => new Promise(resolve => { finish = () => resolve({message: {status: 'Cancelled'}}); }));
  fireEvent.click(await button(/^Approve$/i));
  await waitFor(() => expect(finish).toBeTypeOf('function'));
  view.rerender(<POSClosingDialog open={false} onOpenChange={vi.fn()} />);
  switchOpening('OPEN-2');
  view.rerender(<POSClosingDialog open onOpenChange={vi.fn()} />);
  await panel();
  get.mockClear();
  await act(async () => finish());
  expect(get).not.toHaveBeenCalledWith('ury.ury_pos.till_controls.get_till_close_preview', expect.anything());
});

it('waits for queued cancellation to finish before offering a recount', async () => {
  const {setCancellation, finished} = setup(failed);
  setCancellation(queued);
  fireEvent.click(await button(/discard closing and recount/i));
  fireEvent.change(await screen.findByLabelText(/^Reason/i), {target: {value: 'Count again'}});
  for (const digit of '2468') fireEvent.click(await button(new RegExp('^' + digit + '$')));
  fireEvent.click(await button(/^Approve$/i));
  await waitFor(() => expect(screen.getByTestId('pos-closing-existing-closing')).toHaveAttribute('data-status', 'Queued'));
  expect(screen.queryByRole('spinbutton')).toBeNull();
  expect(finished).not.toHaveBeenCalled();
  setCancellation(null);
  fireEvent.click(await button(/refresh status/i));
  expect(await screen.findByRole('spinbutton')).toBeInTheDocument();
});

it('ignores an ordinary close checklist completed after reopening the dialog', async () => {
  const {view} = setup(null, closed, true);
  const create = vi.spyOn(closingApi, 'createPosClosingEntry').mockResolvedValue({name: failed.name});
  fireEvent.change(await screen.findByRole('spinbutton'), {target: {value: '100'}});
  fireEvent.click(await button(/^Close POS$/i));
  let finish!: () => void;
  vi.spyOn(checklistApi, 'getChecklist').mockImplementationOnce(() => new Promise(resolve => {
    finish = () => resolve({logStatus: 'Complete', logName: null, blockedBy: null, items: []});
  }));
  fireEvent.click(await button(/Yes, Close POS/i));
  await waitFor(() => expect(finish).toBeTypeOf('function'));
  view.rerender(<POSClosingDialog open={false} onOpenChange={vi.fn()} />);
  view.rerender(<POSClosingDialog open onOpenChange={vi.fn()} />);
  await screen.findByRole('spinbutton');
  await act(async () => finish());
  expect(create).not.toHaveBeenCalled();
});

it('refreshes a stale named retry without posting the replacement closing', async () => {
  const {post, get} = setup(failed, Error('[POS-CLOSE-ALREADY-CLOSED] This closing cannot be retried.'));
  const retry = await button(/retry consolidation/i);
  get.mockResolvedValueOnce({message: {...closed, opening_status: 'Open',
    existing_closing: {...queued, name: 'CLOSE-B'}}});
  fireEvent.click(retry);
  await waitFor(() => expect(screen.getByTestId('pos-closing-existing-closing')).toHaveTextContent('CLOSE-B'));
  expect(post).toHaveBeenCalledTimes(1);
  expect(post).toHaveBeenCalledWith('ury.ury_pos.till_controls.retry_till_close',
    {pos_opening_entry: opening.name, pos_closing_entry: failed.name});
  expect(await button(/refresh status/i)).toBeEnabled();
});

it('reloads the recount form after a named cancellation retry completes', async () => {
  const {get} = setup({...failed, can_reopen: false}, {...closed, opening_status: 'Open',
    existing_closing: {...failed, status: 'Cancelled'}});
  const retry = await button(/retry consolidation/i);
  const original = get.getMockImplementation()!;
  get.mockImplementation(async (method, args) => {
    if (method.endsWith('get_till_close_status') || method.endsWith('get_till_close_preview')) {
      return {message: {pos_opening_entry: opening.name, opening_status: 'Open', existing_closing: null}};
    }
    return original(method, args);
  });
  fireEvent.click(retry);
  expect(await screen.findByRole('spinbutton')).toBeInTheDocument();
});

it('switches from a failed closing to the count form for another open till', async () => {
  const second = {...opening, name: 'OPEN-2', user: 'second-cashier', is_own: false};
  const {get} = setup(failed, closed, false, [second]);
  const recovery = await panel();
  const selector = screen.getByRole('combobox', {name: 'Shift to Close'});
  expect(selector).toBeVisible();
  expect(selector.compareDocumentPosition(recovery) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(screen.queryByRole('spinbutton')).toBeNull();
  expect(screen.queryByTestId('pos-closing-force-close-toggle')).toBeNull();
  expect(screen.queryByLabelText('Reason for closing this shift')).toBeNull();

  const original = get.getMockImplementation()!;
  get.mockImplementation((method, args) => method.endsWith('get_till_close_preview') &&
    args?.pos_opening_entry === second.name
    ? Promise.resolve({message: {pos_opening_entry: second.name, existing_closing: null, open_checks: []}})
    : original(method, args));
  fireEvent.change(selector, {target: {value: second.name}});
  expect(await screen.findByRole('spinbutton')).toBeVisible();
  expect(screen.getByRole('combobox', {name: 'Shift to Close'})).toHaveValue(second.name);
  expect(screen.queryByTestId('pos-closing-existing-closing')).toBeNull();
  expect(screen.getByRole('button', {name: 'Close POS'})).toBeEnabled();
});
