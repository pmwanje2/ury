import { useLayoutEffect, useRef, useState, useSyncExternalStore } from 'react';
import { billDelay, trackedBillStatus, withBillStatusDeadline } from './bill-print';
import { billJobKey, pendingJobs, replaceJobs, subscribeJobs } from './pending-bill-jobs';

export function useTrackedBill(invoice: string, profile: string, cashier: string, refreshPolicy: () => Promise<void>) {
  const key = billJobKey(invoice, profile, cashier);
  const jobs = useSyncExternalStore(subscribeJobs, () => pendingJobs(key));
  const [terminal, setTerminal] = useState<'failed' | 'superseded' | 'missing'>();
  const session = useRef<AbortController | null>(null);
  useLayoutEffect(() => {
    const controller = new AbortController();
    session.current = controller;
    return () => controller.abort();
  }, [key]);

  async function check(ids: string[], poll: boolean) {
    const parent = session.current?.signal;
    if (!parent || parent.aborted) return false;
    const status = await withBillStatusDeadline(async signal => {
      const current = () => !signal.aborted && pendingJobs(key) === ids;
      while (current()) {
        const status = await trackedBillStatus(invoice, profile, ids, current, signal);
        if (!poll || status !== 'pending') return status;
        await billDelay(750, signal);
      }
      return 'pending';
    }, parent);
    if (parent.aborted || status === 'pending' || !replaceJobs(key, ids)) return false;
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
