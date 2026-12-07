import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';

vi.mock('../src/lib/business-date-refresh', () => import('../src/test/current-shift'));
const storageKey = 'ury.pending-bill-jobs.v1';
async function reload() {
  vi.resetModules();
  return import('../src/lib/pending-bill-jobs');
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.useRealTimers();
  sessionStorage.removeItem(storageKey);
});

it('reopens settlement with Check print status for a previously acknowledged dispatch', async () => {
  const prior = await reload();
  const key = prior.billJobKey('INV', 'Till', 'C');
  prior.replaceJobs(key, undefined, ['JOB']);
  const fresh = await reload();
  const { initI18n } = await import('../src/i18n');
  await initI18n('en');
  const { call } = await import('@ury/core');
  const { usePOSStore } = await import('../src/store/pos-store');
  const { default: PaymentDialog } = await import('../src/components/PaymentDialog');
  const { posProfile } = usePOSStore.getState();
  usePOSStore.setState({paymentModes: ['Cash'], fetchPaymentModes: vi.fn(),
    posProfile: {name: 'Till', default_payment_mode: 'Cash'} as typeof posProfile});
  vi.spyOn(call, 'get').mockImplementation(async name => name.endsWith('get_print_job_status')
    ? {message: {status: 'Success', print_job: {status: 'QUEUED'}}}
    : {message: {printed: false, next_print_number: 1, is_reprint: false, requires_reason: false,
      approval: 'none', reasons: [], settle_requires_print: true}});
  const post = vi.spyOn(call, 'post').mockResolvedValue({message: {}});
  render(<PaymentDialog invoice="INV" order={{invoice_printed: 0}} customer="Guest" posProfile="Till"
    cashier="C" owner="C" table={null} grandTotal={20} roundedTotal={20} onClose={vi.fn()}
    fetchOrders={vi.fn()} clearSelectedOrder={vi.fn()} />);
  fireEvent.click(await screen.findByRole('button', {name: 'Check print status'}));
  await waitFor(() => expect(call.get).toHaveBeenCalledWith(expect.stringContaining('get_print_job_status'),
    {invoice: 'INV', print_job_id: 'JOB'}));
  expect(screen.queryByRole('button', {name: 'Print bill & settle'})).toBeNull();
  expect(screen.getByTestId('payment-submit-btn')).toBeDisabled();
  expect(fresh.pendingJobs(key)).toEqual(['JOB']);
  expect(post).not.toHaveBeenCalled();
});

it('removes a completed invoice and clears all other outlets on signout', async () => {
  const store = await reload();
  const a = store.billJobKey('INV', 'A', 'cashier');
  const b = store.billJobKey('INV', 'B', 'cashier');
  const c = store.billJobKey('INV2', 'B', 'cashier');
  const first = ['first'];
  store.replaceJobs(a, undefined, first);
  store.replaceJobs(b, undefined, ['second']);
  store.replaceJobs(c, undefined, []); // Dispatch has no acknowledged job ID yet.
  store.replaceJobs(a, first);
  const resumed = await reload();
  expect(resumed.pendingJobs(a)).toBeUndefined();
  expect(resumed.pendingJobs(c)).toBeUndefined();
  expect(resumed.pendingJobs(b)).toEqual(['second']);
  expect(resumed.pendingJobs(resumed.billJobKey('INV', 'B', 'another cashier'))).toBeUndefined();
  resumed.clearPendingBillJobs();
  expect(sessionStorage.getItem(storageKey)).toBeNull();
  expect((await reload()).pendingJobs(b)).toBeUndefined();
});

it.each(['{', '{}', '[{"jobs":[12]}]'])('discards malformed stored reservations (%s)', async raw => {
  sessionStorage.setItem(storageKey, raw);
  const store = await reload();
  expect(store.pendingJobs(store.billJobKey('INV', 'Till', 'C'))).toBeUndefined();
  expect(sessionStorage.getItem(storageKey)).toBeNull();
});

it('prunes two-hour-old acknowledgements without extending them across reloads', async () => {
  const store = await reload();
  const key = store.billJobKey('INV', 'Till', 'C');
  vi.useFakeTimers();
  const start = Date.now();
  store.replaceJobs(key, undefined, ['old']);
  vi.setSystemTime(start + 7_199_999);
  expect((await reload()).pendingJobs(key)).toEqual(['old']);
  vi.setSystemTime(start + 7_200_000);
  expect((await reload()).pendingJobs(key)).toBeUndefined();
  expect(sessionStorage.getItem(storageKey)).toBeNull();
});

it('continues tracking in memory when session storage reads and writes fail', async () => {
  vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw new Error('unavailable'); });
  vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('quota'); });
  const store = await reload();
  const key = store.billJobKey('INV', 'Till', 'C');
  const jobs = ['job'];
  expect(store.replaceJobs(key, undefined, jobs)).toBe(true);
  expect(store.pendingJobs(key)).toBe(jobs);
  expect(store.replaceJobs(key, jobs)).toBe(true);
  expect(store.pendingJobs(key)).toBeUndefined();
});

it.each(['reload', 'live tab'])('retains the job after a 60-second clock rollback (%s)', async mode => {
  const store = await reload();
  const key = store.billJobKey('INV', 'Till', 'C');
  vi.useFakeTimers();
  const start = Date.now();
  store.replaceJobs(key, undefined, ['queued']);
  const corrected = start - 60_000;
  vi.setSystemTime(corrected);
  const resumed = mode === 'reload' ? await reload() : store;
  expect(resumed.pendingJobs(key)).toEqual(['queued']);

  const expiry = corrected + 2 * 60 * 60 * 1000;
  vi.setSystemTime(expiry - 1);
  const reopened = await reload();
  expect(reopened.pendingJobs(key)).toEqual(['queued']);
  vi.setSystemTime(expiry);
  expect(reopened.pendingJobs(key)).toBeUndefined();
  expect(sessionStorage.getItem(storageKey)).toBeNull();
});
