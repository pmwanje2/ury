import { renderHook, act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { call } from '@ury/core';
import * as bills from '../lib/bill-print';
import { useSettlementPrintState } from '../lib/use-bill-print';
import * as printer from '../lib/print';
import PaymentDialog from './PaymentDialog';
import { usePOSStore } from '../store/pos-store';

vi.mock('../lib/business-date-refresh', () => import('../test/current-shift'));
const profile = { name: 'Till', default_payment_mode: 'Cash', enable_payment_without_printing: 1 };
const props = { invoice: 'B1', order: {invoice_printed: 1}, customer: 'Guest', posProfile: 'Till',
  cashier: 'C', owner: 'C', table: null, grandTotal: 20, roundedTotal: 20, onClose: vi.fn(),
  fetchOrders: vi.fn(), clearSelectedOrder: vi.fn() };
const method = 'ury.ury_pos.floor_actions.bill_print_state';
const make = 'ury.ury.doctype.ury_order.ury_order.make_invoice';
function response(required: boolean) {
  return {message: {printed: !required, approval: 'none', reasons: [], is_reprint: !required,
    next_print_number: required ? 1 : 2, requires_reason: false, settle_requires_print: required}};
}
const guided = () => screen.findByRole('button', {name: 'Print bill & settle'});
function pending<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>(done => { resolve = done; });
  return {promise, resolve};
}
const original = usePOSStore.getState();
beforeEach(() => {
  vi.clearAllMocks();
  usePOSStore.setState({paymentModes: ['Cash'], posProfile: profile as typeof original.posProfile, fetchPaymentModes: vi.fn()});
  vi.spyOn(call, 'get').mockResolvedValue(response(true));
  vi.spyOn(call, 'post').mockResolvedValue({message: {}});
  vi.spyOn(bills, 'printBillGuarded').mockResolvedValue(true);
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); usePOSStore.setState(original, true); });

it('waits for one delivered bill before settling the entered tender', async () => {
  const receipt = pending<boolean>();
  vi.mocked(bills.printBillGuarded).mockReturnValue(receipt.promise);
  render(<PaymentDialog {...props} />);
  const button = await guided();
  fireEvent.click(screen.getByRole('checkbox'));
  fireEvent.click(button);
  fireEvent.click(button);
  await waitFor(() => expect(bills.printBillGuarded).toHaveBeenCalledOnce());
  expect(call.get).toHaveBeenCalledWith(method, {invoice: 'B1', pos_profile: 'Till'});
  expect(call.post).not.toHaveBeenCalledWith(make, expect.anything());
  await act(async () => receipt.resolve(true));
  await waitFor(() => expect(call.post).toHaveBeenCalledWith(make, expect.objectContaining({payments: [{mode_of_payment: 'Cash', amount: 20}]})));
});
it('prints alone and leaves payment open', async () => {
  render(<PaymentDialog {...props} />);
  fireEvent.click(await screen.findByRole('button', {name: 'Print bill'}));
  await waitFor(() => expect(screen.getByTestId('payment-submit-btn')).toHaveTextContent(/Pay/));
  expect(props.onClose).not.toHaveBeenCalled();
  expect(call.post).not.toHaveBeenCalledWith(make, expect.anything());
});
it.each(['cancel', 'failure'])('keeps settlement retryable after print %s', async outcome => {
  if (outcome === 'cancel') vi.mocked(bills.printBillGuarded).mockResolvedValue(false);
  else vi.mocked(bills.printBillGuarded).mockRejectedValue(new Error('Printer offline'));
  render(<PaymentDialog {...props} />);
  fireEvent.click(await guided());
  await waitFor(() => expect(bills.printBillGuarded).toHaveBeenCalledOnce());
  await waitFor(() => expect(screen.getByRole('button', {name: 'Print bill & settle'})).toBeEnabled());
  expect(call.post).not.toHaveBeenCalledWith(make, expect.anything());
  expect(props.onClose).not.toHaveBeenCalled();
});
const printTrace = 'Traceback (most recent call last):\nfrappe.exceptions.ValidationError: [URY-PRINT-REQUIRED] Print first';
it.each([
  { source: 'server message', error: { _server_messages: JSON.stringify([JSON.stringify({ message: 'Error while settling order: [URY-PRINT-REQUIRED]' })]) } },
  { source: 'server traceback', error: { _server_messages: JSON.stringify([JSON.stringify({ message: printTrace })]) } },
  { source: 'SDK exception and traceback', error: { exception: 'ValidationError', exc: printTrace } },
])('recovers a print-required refusal with fresh guided actions from $source', async ({ error }) => {
  let required = false;
  vi.mocked(call.get).mockImplementation(async () => response(required));
  vi.mocked(call.post).mockImplementation(async () => { required = true; throw { httpStatus: 417, ...error }; });
  render(<PaymentDialog {...props} />);
  const button = screen.getByTestId('payment-submit-btn');
  await waitFor(() => expect(button).toBeEnabled());
  fireEvent.click(button);
  await guided();
  expect(screen.getByRole('button', {name: 'Print bill'})).toBeEnabled();
  expect(vi.mocked(call.get).mock.calls.filter(([name]) => name === method)).toHaveLength(2);
  expect(document.body).not.toHaveTextContent(/URY-PRINT-REQUIRED|Error while settling/);
});
it('ignores a late response for the previous invoice', async () => {
  const late = pending<ReturnType<typeof response>>();
  vi.mocked(call.get).mockImplementation(async (name, args) =>
    name === method && args.invoice === 'B1' ? late.promise : response(true));
  const view = render(<PaymentDialog {...props} />);
  view.rerender(<PaymentDialog {...props} invoice="B2" />);
  await guided();
  await act(async () => late.resolve(response(false)));
  expect(await guided()).toBeEnabled();
});
it('allows retry after malformed preflight without settling', async () => {
  vi.mocked(call.get).mockResolvedValue({message: {...response(true).message, settle_requires_print: 'no'}});
  render(<PaymentDialog {...props} />);
  const retry = await screen.findByRole('button', {name: 'Retry'});
  expect(screen.getByTestId('payment-submit-btn')).toBeDisabled();
  vi.mocked(call.get).mockResolvedValue(response(true));
  fireEvent.click(retry);
  expect(await guided()).toBeEnabled();
});

it('never settles a closed dialog when a print completes late', async () => {
  const receipt = pending<boolean>();
  vi.mocked(bills.printBillGuarded).mockReturnValue(receipt.promise);
  const view = render(<PaymentDialog {...props} />);
  fireEvent.click(await guided());
  await waitFor(() => expect(bills.printBillGuarded).toHaveBeenCalledOnce());
  view.unmount();
  await act(async () => receipt.resolve(true));
  expect(call.post).not.toHaveBeenCalledWith(make, expect.anything());
});

it.each(['delivered', 'timeout', 'failed', 'other terminal', 'superseded'])('tracks a queued network job through %s without printing twice', async outcome => {
  vi.mocked(bills.printBillGuarded).mockRestore();
  usePOSStore.setState({posProfile: {...profile, print_type: 'network', printer: 'Kitchen', cashier: 'C'} as typeof original.posProfile});
  const print = 'ury.ury.api.ury_print.network_printing';
  let delivered = false;
  let otherPrinted = false;
  vi.mocked(call.post).mockImplementation(async name => ({message: name === print
    ? {status: 'Success', print_job_id: 'JOB-1'} : {}}));
  vi.mocked(call.get).mockImplementation(async name => name.endsWith('get_print_job_status')
    ? {message: {status: 'Success', print_job: {status: outcome === 'failed' ? 'FAILED' : delivered || outcome === 'superseded' ? 'COMPLETED' : 'QUEUED',
      delivery_outcome: outcome === 'superseded' ? 'superseded' : delivered ? 'delivered' : 'pending'}}}
    : response(!(delivered || otherPrinted)));
  render(<PaymentDialog {...props} invoice={`B1-${outcome}`} />);
  const button = await guided();
  fireEvent.click(screen.getByRole('checkbox'));
  vi.useFakeTimers();
  try {
    await act(async () => fireEvent.click(button));
    expect(call.post).toHaveBeenCalledWith(print, expect.anything());
    expect(call.post).not.toHaveBeenCalledWith(make, expect.anything());
    if (outcome === 'delivered') delivered = true;
    if (outcome === 'other terminal') otherPrinted = true;
    await act(async () => vi.advanceTimersByTimeAsync(30000));
    if (outcome === 'other terminal') {
      expect(button).toBeDisabled();
      expect(screen.getByRole('button', {name: 'Check print status'})).toBeEnabled();
    } else if (outcome === 'superseded') {
      expect(document.body).toHaveTextContent(/print the updated bill/i);
      expect(screen.queryByRole('button', {name: 'Check print status'})).toBeNull();
      expect(screen.getByRole('button', {name: 'Print bill & settle'})).toBeEnabled();
      expect(screen.getByRole('button', {name: 'Print bill'})).toBeEnabled();
    } else if (outcome === 'failed') {
      expect(document.body).toHaveTextContent(/print job failed/i);
    } else if (outcome === 'timeout') {
      expect(button).toBeDisabled();
      expect(screen.queryByRole('button', {name: 'Print bill'})).toBeNull();
      delivered = true;
      await act(async () => fireEvent.click(screen.getByRole('button', {name: 'Check print status'})));
      expect(button).toBeEnabled();
      expect(button).toHaveTextContent(/Pay/);
    } else {
      expect(call.post).toHaveBeenCalledWith(make, expect.anything());
    }
    if (outcome !== 'delivered') expect(call.post).not.toHaveBeenCalledWith(make, expect.anything());
    expect(vi.mocked(call.post).mock.calls.filter(([name]) => name === print)).toHaveLength(1);
  } finally { vi.useRealTimers(); }
});

it('offers the updated bill when a superseded dispatch has no active sibling', async () => {
  vi.mocked(bills.printBillGuarded).mockResolvedValue({pendingJobs: ['old', 'failed']});
  vi.mocked(call.get).mockImplementation(async (name, args) => name === method ? response(true) : {
    message: {status: 'Success', print_job: args.print_job_id === 'old'
      ? {status: 'COMPLETED', delivery_outcome: 'superseded'} : {status: 'FAILED'}},
  });
  render(<PaymentDialog {...props} invoice="SIBLINGS" />);
  fireEvent.click(await guided());
  expect(await screen.findByText(/print the updated bill/i)).toBeVisible();
  expect(await guided()).toBeEnabled();
  expect(screen.getByRole('button', {name: 'Print bill'})).toBeEnabled();
  expect(bills.printBillGuarded).toHaveBeenCalledOnce();
  expect(call.post).not.toHaveBeenCalledWith(make, expect.anything());
});

it.each([
  {required: true, sibling: 'none'}, {required: false, sibling: 'none'},
  {required: true, sibling: 'QUEUED'}, {required: false, sibling: 'PROCESSING'},
  {required: false, sibling: 'unreachable'},
])('refreshes policy after expiry once siblings finish ($required, $sibling)', async ({required, sibling}) => {
  const invoice = `PRUNED-${required}-${sibling}`;
  let expired = false;
  let siblingFinished = false;
  vi.mocked(bills.printBillGuarded).mockResolvedValue({pendingJobs: sibling === 'none' ? ['JOB'] : ['JOB', 'SIBLING']});
  vi.mocked(call.get).mockImplementation(async (name, args) => {
    if (name === method) return response(expired ? required : true);
    if (args.print_job_id === 'SIBLING') {
      if (!siblingFinished && sibling === 'unreachable') throw new Error('Status unavailable');
      return {message: {status: 'Success', print_job: {status: siblingFinished ? 'FAILED' : sibling}}};
    }
    if (!expired) throw Object.assign(new Error('Unavailable'), {httpStatus: 503});
    return {message: {status: 'Failure', code: 'JOB_NOT_FOUND'}};
  });
  render(<PaymentDialog {...props} invoice={invoice} />);
  const submit = await guided();
  vi.useFakeTimers();
  try {
    await act(async () => fireEvent.click(submit));
    await act(async () => vi.advanceTimersByTimeAsync(6000));
    const check = screen.getByRole('button', {name: 'Check print status'});
    await act(async () => fireEvent.click(check));
    expect(check).toBeEnabled();
    expect(submit).toBeDisabled();
    expired = true;
    await act(async () => fireEvent.click(check));
    if (sibling !== 'none') {
      expect(screen.getByRole('button', {name: 'Check print status'})).toBeEnabled();
      expect(submit).toBeDisabled();
      expect(vi.mocked(call.get).mock.calls.filter(([name]) => name === method)).toHaveLength(1);
      siblingFinished = true;
      await act(async () => fireEvent.click(check));
    }
    expect(vi.mocked(call.get).mock.calls.filter(([name]) => name === method)).toHaveLength(2);
    expect(screen.queryByRole('button', {name: 'Check print status'})).toBeNull();
    expect(submit).toBeEnabled();
    expect(submit).toHaveTextContent(required ? 'Print bill & settle' : 'Pay');
    expect(bills.printBillGuarded).toHaveBeenCalledOnce();
    expect(call.post).not.toHaveBeenCalledWith(make, expect.anything());
  } finally { vi.useRealTimers(); }
});

it.each(['current', 'stale', 'unavailable'])('handles a %s bill with a slow second printer', async outcome => {
  let printed = false;
  vi.mocked(bills.printBillGuarded).mockImplementation(async () => {
    printed = true;
    return {pendingJobs: ['fast', 'slow']};
  });
  vi.mocked(call.get).mockImplementation(async (name, args) => {
    if (name === method) {
      if (printed && outcome === 'unavailable') throw new Error('Policy unavailable');
      return response(!printed || outcome !== 'current');
    }
    if (args.print_job_id === 'slow') return new Promise<never>(() => {});
    return {message: {status: 'Success', print_job: {status: 'COMPLETED', delivery_outcome: 'delivered'}}};
  });
  render(<PaymentDialog {...props} invoice={`SLOW-${outcome}`} />);
  const submit = await guided();
  vi.useFakeTimers();
  try {
    await act(async () => fireEvent.click(submit));
    if (outcome === 'current') {
      expect(call.post).toHaveBeenCalledWith(make, expect.anything());
    } else {
      expect(vi.mocked(call.get).mock.calls.filter(([name]) => name === method)).toHaveLength(2);
      await act(async () => vi.advanceTimersByTimeAsync(5001));
      expect(screen.getByRole('button', {name: 'Check print status'})).toBeEnabled();
      expect(screen.queryByRole('button', {name: 'Print bill'})).toBeNull();
      expect(submit).toBeDisabled();
      expect(call.post).not.toHaveBeenCalledWith(make, expect.anything());
    }
  } finally { vi.useRealTimers(); }
});

it('unlocks Close and retries policy when an expired print job triggers a stalled refresh', async () => {
  const stalled = pending<ReturnType<typeof response>>();
  vi.mocked(bills.printBillGuarded).mockResolvedValue({pendingJobs: ['expired-job']});
  render(<PaymentDialog {...props} invoice="EXPIRED-REFRESH" />);
  const submit = await guided();
  const close = screen.getByRole('heading', {level: 2}).parentElement!.querySelector('button')!;
  const refresh = vi.fn().mockReturnValueOnce(stalled.promise).mockResolvedValue(response(false));
  vi.mocked(call.get).mockImplementation(async name => name === method ? refresh() :
    {message: {status: 'Failure', code: 'JOB_NOT_FOUND'}});

  vi.useFakeTimers();
  try {
    await act(async () => fireEvent.click(submit));
    expect(refresh).toHaveBeenCalledOnce();
    expect(close).toBeDisabled();
    await act(async () => vi.advanceTimersByTimeAsync(5000));
    expect(close).toBeEnabled();
    expect(submit).toBeDisabled();
    expect(call.post).not.toHaveBeenCalledWith(make, expect.anything());

    await act(async () => fireEvent.click(screen.getByRole('button', {name: 'Retry'})));
    expect(refresh).toHaveBeenCalledTimes(2);
    expect(submit).toBeEnabled();
    expect(submit).toHaveTextContent(/Pay/);
    await act(async () => stalled.resolve(response(true)));
    expect(submit).toBeEnabled();
    expect(submit).toHaveTextContent(/Pay/);
    fireEvent.click(close);
    expect(props.onClose).toHaveBeenCalledOnce();
  } finally { vi.useRealTimers(); }
});

it('releases a stalled pre-dispatch reservation for a safe print and settle retry', async () => {
  vi.mocked(bills.printBillGuarded).mockRestore();
  const print = vi.spyOn(printer, 'printOrder').mockResolvedValue('network');
  const stalled = pending<ReturnType<typeof response>>();
  render(<PaymentDialog {...props} invoice="STALLED-PREFLIGHT" />);
  const submit = await guided();
  const close = screen.getByRole('heading', {level: 2}).parentElement!.querySelector('button')!;
  fireEvent.click(screen.getByRole('checkbox'));
  vi.mocked(call.get).mockReturnValueOnce(stalled.promise);
  vi.useFakeTimers();
  try {
    await act(async () => fireEvent.click(submit));
    expect(close).toBeDisabled();
    await act(async () => vi.advanceTimersByTimeAsync(5000));
    expect(close).toBeEnabled();
    expect(submit).toBeEnabled();
    expect(document.body).toHaveTextContent(/try again/i);
    expect(print).not.toHaveBeenCalled();
    await act(async () => fireEvent.click(submit));
    await act(async () => stalled.resolve(response(true)));
    expect(print).toHaveBeenCalledOnce();
    expect(call.post).toHaveBeenCalledWith(make, expect.anything());
  } finally { vi.useRealTimers(); }
});

it('cancels the opening policy timer on unmount', () => {
  vi.useFakeTimers();
  try {
    vi.mocked(call.get).mockReturnValue(new Promise<never>(() => {}));
    const view = renderHook(() => useSettlementPrintState('OPENING', 'Till'));
    expect(vi.getTimerCount()).toBe(1);
    view.unmount();
    expect(vi.getTimerCount()).toBe(0);
  } finally { vi.useRealTimers(); }
});
