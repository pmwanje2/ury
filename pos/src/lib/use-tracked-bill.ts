import { useLayoutEffect, useRef, useState, useSyncExternalStore } from 'react';
import { trackedBillStatus, withBillStatusDeadline } from './bill-print';
import { billJobKey, pendingJobs, replaceJobs, subscribeJobs } from './pending-bill-jobs';

export function useTrackedBill(invoice: string, profile: string, cashier: string, refreshPolicy: () => Promise<void>) {
  const key = billJobKey(invoice, profile, cashier);
  const jobs = useSyncExternalStore(subscribeJobs, () => pendingJobs(key));
  const [terminal, setTerminal] = useState<'failed' | 'superseded' | 'missing'>();
  const mounted = useRef(false);
  useLayoutEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  async function check(ids: string[], poll: boolean) {
    const status = await withBillStatusDeadline(async current => {
      while (current()) {
        const status = await trackedBillStatus(invoice, profile, ids, current).catch(() => 'pending' as const);
        if (!poll || status !== 'pending') return status;
        await new Promise(resolve => setTimeout(resolve, 750));
      }
      return 'pending';
    }, () => mounted.current && pendingJobs(key) === ids);
    if (!mounted.current || status === 'pending' || !replaceJobs(key, ids)) return false;
    setTerminal(status === 'delivered' ? undefined : status);
    if (status === 'missing') await refreshPolicy();
    return status === 'delivered';
  }

  function clear() { setTerminal(undefined); }
  async function confirmQueued(ids: string[]) {
    clear();
    return check(ids, true);
  }
  return {jobs, terminal, clear, confirmQueued, recheck: () => jobs?.length ? check(jobs, false) : Promise.resolve(false)};
}
