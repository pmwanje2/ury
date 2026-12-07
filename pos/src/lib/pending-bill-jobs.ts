import { getSessionUser } from '../../../packages/core/src/storage';

const storageKey = 'ury.pending-bill-jobs.v1';
const jobLifetime = 2 * 60 * 60 * 1000; // Matches the print job store's two-hour retention.
type Reservation = { jobs: string[]; expiresAt: number };

// Empty job arrays reserve the slot only while the live dispatch is in flight.
const pending = new Map<string, Reservation>();
const listeners = new Set<() => void>();

function persist(now = Date.now()) {
  const entries = [];
  for (const [key, reservation] of pending) {
    if (!reservation.jobs.length) continue;
    if (reservation.expiresAt <= now) pending.delete(key);
    else {
      reservation.expiresAt = Math.min(reservation.expiresAt, now + jobLifetime);
      entries.push({key, ...reservation});
    }
  }
  try {
    if (entries.length) sessionStorage.setItem(storageKey, JSON.stringify(entries));
    else sessionStorage.removeItem(storageKey);
  } catch { /* Keep tracking in memory when storage is unavailable or full. */ }
}

function validKey(key: unknown): key is string {
  if (typeof key !== 'string') return false;
  try {
    const parts = JSON.parse(key);
    return Array.isArray(parts) && parts.length === 3 && parts.every(part => typeof part === 'string');
  } catch { return false; }
}

function restore() {
  let raw: string | null;
  try { raw = sessionStorage.getItem(storageKey); } catch { return; }
  if (raw === null) return;
  const now = Date.now();
  try {
    const entries = JSON.parse(raw);
    if (Array.isArray(entries)) {
      let needsClamp = false;
      for (const entry of entries) {
        if (validKey(entry?.key) && Number.isFinite(entry.expiresAt) &&
            entry.expiresAt > now &&
            Array.isArray(entry.jobs) && entry.jobs.length &&
            entry.jobs.every((job: unknown) => typeof job === 'string' && job.trim().length > 0)) {
          needsClamp ||= entry.expiresAt > now + jobLifetime;
          pending.set(entry.key, {jobs: entry.jobs, expiresAt: entry.expiresAt});
        }
      }
      if (!needsClamp && pending.size === entries.length && entries.length) return;
    }
  } catch { /* An unreadable snapshot must not prevent the POS from opening. */ }
  persist(now);
}

restore();

export function billJobKey(invoice: string, profile: string, cashier?: string | null) {
  return JSON.stringify([getSessionUser() || cashier || '', profile, invoice]);
}

export function pendingJobs(key: string) {
  const reservation = pending.get(key);
  if (reservation?.jobs.length) {
    const now = Date.now();
    if (reservation.expiresAt <= now || reservation.expiresAt > now + jobLifetime) {
      persist(now);
      return pending.get(key)?.jobs;
    }
  }
  return reservation?.jobs;
}

export function subscribeJobs(listener: () => void) {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

// A late acknowledgement must not restore a job cleared at sign-out or replace a newer dispatch.
export function replaceJobs(key: string, expected: string[] | undefined, jobs?: string[]) {
  if (pendingJobs(key) !== expected) return false;
  if (jobs) pending.set(key, {jobs, expiresAt: jobs.length ? Date.now() + jobLifetime : Infinity});
  else pending.delete(key);
  if (jobs?.length || expected?.length) persist();
  listeners.forEach(listener => listener());
  return true;
}

export function clearPendingBillJobs() {
  pending.clear();
  persist();
  listeners.forEach(listener => listener());
}
