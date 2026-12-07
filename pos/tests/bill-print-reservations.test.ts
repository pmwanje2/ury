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
  document.cookie = 'user_id=; Max-Age=0; Path=/';
  vi.restoreAllMocks();
});

it('restores the original dispatch when the same cashier returns to an outlet', async () => {
  document.cookie = `user_id=${encodeURIComponent(cashier.name)}; Path=/`;
  useRootStore.getState().setUser(cashier);
  const post = vi.spyOn(call, 'post');
  const get = vi.spyOn(call, 'get');
  const refresh = vi.fn().mockResolvedValue(undefined);
  usePOSStore.setState({fetchAvailableOutlets: refresh, fetchCategories: refresh,
    fetchMenuItems: refresh, fetchCurrencySymbol: refresh, fetchPaymentModes: refresh});
  const select = async (name: string) => {
    post.mockResolvedValueOnce({message: {active_outlet: name, pos_profile: name}});
    get.mockResolvedValueOnce({message: {name}});
    await initial.switchOutlet(name);
    expect(usePOSStore.getState().posProfile?.name).toBe(name);
  };
  await select('A');
  const key = (outlet: string) => billJobKey('INV', outlet, cashier.name);
  const jobs = ['job-a'];
  replaceJobs(key('A'), undefined, jobs);
  await select('B');
  expect(pendingJobs(key('B'))).toBeUndefined();
  await select('A');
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
