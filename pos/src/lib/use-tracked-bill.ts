import { useLayoutEffect, useRef, useState } from 'react';
import { trackedBillStatus } from './bill-print';

// Keep a queued job available if the cashier closes and reopens this invoice.
const queuedBills = new Map<string, string[]>();

export function useTrackedBill(invoice: string, profile: string, cashier: string) {
  const key = JSON.stringify([cashier, profile, invoice]);
  const [jobs, setJobs] = useState(() => queuedBills.get(key));
  const [failed, setFailed] = useState(false);
  const mounted = useRef(false);
  useLayoutEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  async function check(ids: string[], poll: boolean) {
    let expired = false;
    let timer: ReturnType<typeof setTimeout>;
    const deadline = new Promise<'pending'>(resolve => {
      timer = setTimeout(() => { expired = true; resolve('pending'); }, 5000);
    });
    async function read() {
      while (mounted.current && !expired) {
        const status = await trackedBillStatus(invoice, profile, ids).catch(() => 'pending' as const);
        if (!poll || status !== 'pending') return status;
        await new Promise(resolve => setTimeout(resolve, 750));
      }
      return 'pending' as const;
    }
    try {
      const status = await Promise.race([read(), deadline]);
      if (!mounted.current || status === 'pending') return false;
      setFailed(status === 'failed');
      if (status === 'failed') return false;
      clear();
      return true;
    } finally { expired = true; clearTimeout(timer!); }
  }

  function clear() {
    queuedBills.delete(key);
    setJobs(undefined);
    setFailed(false);
  }

  async function confirmQueued(ids: string[]) {
    queuedBills.set(key, ids);
    setJobs(ids);
    setFailed(false);
    return check(ids, true);
  }
  return {jobs, failed, clear, confirmQueued, recheck: () => jobs ? check(jobs, false) : Promise.resolve(false)};
}
