import { getSessionUser } from '../../../packages/core/src/storage';

// An empty array reserves the slot while the printer request is in flight.
const pending = new Map<string, string[]>();
const listeners = new Set<() => void>();

export function billJobKey(invoice: string, profile: string, cashier?: string | null) {
  return JSON.stringify([getSessionUser() || cashier || '', profile, invoice]);
}

export function pendingJobs(key: string) { return pending.get(key); }

export function subscribeJobs(listener: () => void) {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

// A late acknowledgement must not restore a job cleared at sign-out or replace a newer dispatch.
export function replaceJobs(key: string, expected: string[] | undefined, jobs?: string[]) {
  if (pending.get(key) !== expected) return false;
  if (jobs) pending.set(key, jobs);
  else pending.delete(key);
  listeners.forEach(listener => listener());
  return true;
}

export function clearPendingBillJobs() {
  pending.clear();
  listeners.forEach(listener => listener());
}
