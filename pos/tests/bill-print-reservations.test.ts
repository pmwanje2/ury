import { afterEach, expect, it, vi } from 'vitest';
import { call } from '@ury/core';
import { billJobKey, clearPendingBillJobs, pendingJobs, replaceJobs } from '../src/lib/pending-bill-jobs';
import { usePOSStore } from '../src/store/pos-store';
import { useRootStore } from '../src/store/root-store';

const initial = usePOSStore.getState();
const cashier = {name: 'Cashier A', roles: []};

afterEach(() => {
  usePOSStore.setState(initial, true);
  useRootStore.getState().clearAuth();
  clearPendingBillJobs();
  vi.restoreAllMocks();
});

it('restores the original dispatch when the same cashier returns to an outlet', async () => {
  vi.spyOn(call, 'post').mockResolvedValue({message: {}});
  const refresh = vi.fn().mockResolvedValue(undefined);
  usePOSStore.setState({fetchPosProfile: refresh, fetchAvailableOutlets: refresh, fetchCategories: refresh,
    fetchMenuItems: refresh, fetchCurrencySymbol: refresh, fetchPaymentModes: refresh});
  const key = (outlet: string) => billJobKey('INV', outlet, cashier.name);
  const jobs = ['job-a'];
  replaceJobs(key('A'), undefined, jobs);
  await initial.switchOutlet('B');
  expect(pendingJobs(key('B'))).toBeUndefined();
  await initial.switchOutlet('A');
  expect(pendingJobs(key('A'))).toBe(jobs);
});

it.each(['logout', 'switch'])('discards outstanding dispatches on user %s', action => {
  const auth = useRootStore.getState();
  auth.setUser(cashier);
  const key = billJobKey('INV', 'A', cashier.name);
  replaceJobs(key, undefined, ['job-a']);
  if (action === 'logout') auth.clearAuth();
  else auth.setUser({name: 'Cashier B', roles: []});
  expect(pendingJobs(key)).toBeUndefined();
});
