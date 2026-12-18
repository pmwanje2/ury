import { getUserSessionStorageKey } from '@ury/core';
import type { POSOpeningEntryRef } from './pos-opening-api';

export const POS_SHIFT_CLOSED = 'ury:pos-shift-closed';
export const REVOKED_OPENING_PREFIX = 'ury_revoked_opening:';
export const REVOCATIONS = 'ury:pos-confirmed-opening';
type Confirmation = POSOpeningEntryRef & {
  daily_pos_close?: boolean;
  business_day_end_ms?: number;
  night_audit_controlled?: boolean;
  revocation_seq?: number;
  epoch?: string;
};
interface Revocations {
  epoch: string;
  seq: number;
  prunedThroughSeq: number;
  reopenedThroughSeq?: number; // Global watermark from older writers.
  retired?: { id: string; seq: number }[];
  entries: { id: string; seq: number }[];
}

function parseStore(raw: string | null): Revocations | null {
  if (raw === null) return null;
  const store = JSON.parse(raw);
  // Older compact records dropped every ID, including the latest close.
  if (Array.isArray(store)) {
    const [epoch, seq, id, watermark] = store;
    return { epoch, seq, prunedThroughSeq: watermark ?? seq,
      reopenedThroughSeq: id === 0 ? seq : undefined, entries: id ? [{ id, seq }] : [] };
  }
  return store;
}

function readStore() {
  return parseStore(localStorage.getItem(REVOCATIONS));
}

// null means no close, undefined means an unidentified close.
export function storageClose(oldValue: string | null, newValue: string): string | null | undefined {
  const store = parseStore(newValue)!;
  const previous = parseStore(oldValue);
  if (previous && previous.epoch !== store.epoch) return undefined;
  if (previous && store.seq !== undefined && previous.seq === store.seq) return null;
  const latest = store.entries.at(-1);
  if (latest && latest.seq === store.seq) return latest.id;
  if (store.seq > 0 && (store.retired?.some(entry => entry.seq === store.seq) ||
      store.reopenedThroughSeq === store.seq)) return null;
  return store.seq > 0 || store.prunedThroughSeq > 0 ? undefined : null;
}

function emptyStore(): Revocations {
  const epoch = Array.from(crypto.getRandomValues(new Uint32Array(3)), word => word.toString(36)).join('-');
  return { epoch, seq: 0, prunedThroughSeq: 0, entries: [] };
}

function withStoreLock<T>(operation: () => T): Promise<T> {
  if (navigator.locks) return navigator.locks.request(REVOCATIONS, operation);
  // An exclusive IndexedDB transaction also serializes tabs on older browsers.
  return new Promise((resolve, reject) => {
    const open = indexedDB.open(REVOCATIONS, 1);
    open.onupgradeneeded = () => open.result.createObjectStore('lock');
    open.onerror = () => reject(open.error);
    open.onsuccess = () => {
      const db = open.result;
      const tx = db.transaction('lock', 'readwrite');
      let value: T;
      tx.oncomplete = () => { db.close(); resolve(value); };
      tx.onabort = () => { db.close(); reject(tx.error); };
      // Request callbacks run only after this transaction acquires the store.
      tx.objectStore('lock').get(0).onsuccess = () => {
        try { value = operation(); } catch (error) { tx.abort(); reject(error); }
      };
    };
  });
}

const maxRevocations = 50;

function retire(store: Revocations, name: string, seq: number) {
  store.retired = (store.retired ?? []).filter(entry => entry.id !== name);
  store.retired.push({ id: name, seq });
  if (store.retired.length > maxRevocations) {
    store.prunedThroughSeq = Math.max(store.prunedThroughSeq, store.retired.shift()!.seq);
  }
}

function cachedOpening(key: string | null): Confirmation | null {
  if (!key) return null;
  try {
    const entry = JSON.parse(sessionStorage.getItem(key) || 'null');
    return typeof entry?.name === 'string' ? entry : null;
  } catch {
    return null;
  }
}

function revoked(name: string, store: Revocations | null) {
  // Honor tombstones written by older clients during a rolling upgrade.
  return localStorage.getItem(REVOKED_OPENING_PREFIX + name) !== null ||
    !!store?.entries.some(entry => entry.id === name);
}

export function isOpeningRevoked(name: string) {
  try {
    return revoked(name, readStore());
  } catch {
    return false; // Online admission still requires a live server response.
  }
}

function watermark(name: string, store: Revocations | null) {
  return Math.max(store?.prunedThroughSeq ?? 0, store?.reopenedThroughSeq ?? 0,
    store?.retired?.find(entry => entry.id === name)?.seq ?? 0);
}

type Snapshot = ReturnType<typeof openingRevocationSnapshot>;

function overtaken(name: string, snapshot: Snapshot, store: Revocations | null) {
  if (!snapshot) return false;
  const seq = snapshot.reconciled.get(name) ?? snapshot.seq;
  return (snapshot.epoch !== undefined && snapshot.epoch !== store?.epoch) ||
    seq < watermark(name, store) ||
    !!store?.entries.some(entry => entry.id === name && entry.seq > seq);
}

export function admissionOvertaken(name: string, snapshot: Snapshot) {
  try {
    return overtaken(name, snapshot, readStore());
  } catch {
    return false; // Live admission remains available if storage is unavailable.
  }
}

export function readConfirmedOpening(key: string | null) {
  const entry = cachedOpening(key);
  if (!entry || typeof entry.epoch !== 'string' || !entry.epoch) return null;
  try {
    if (entry.daily_pos_close) {
      if (typeof entry.business_day_end_ms === 'number') {
        if (!(Date.now() < entry.business_day_end_ms)) return null;
      } else if (entry.night_audit_controlled !== true) {
        return null;
      }
    }
    const store = readStore();
    if (revoked(entry.name, store) || entry.epoch !== store?.epoch) return null;
    const through = watermark(entry.name, store);
    if (through > 0 && (typeof entry.revocation_seq !== 'number' || entry.revocation_seq <= through)) return null;
    return entry;
  } catch {
    return null;
  }
}

export function readConfirmedProfileOpening(
  key: string | null, profile: {name: string; company: string; custom_daily_pos_close?: number},
) {
  const opening = readConfirmedOpening(key);
  if (!opening || opening.pos_profile !== profile.name || opening.company !== profile.company) return null;
  if (profile.custom_daily_pos_close === 1 && opening.daily_pos_close !== true) return null;
  return opening;
}

// Snapshot before starting the live lookup. A close can arrive and be pruned
// while the opening, checklist or daily-close requests are still in flight.
export function openingRevocationSnapshot() {
  try {
    const store = readStore();
    const legacy = new Map<string, string | null>();
    for (let i = 0; i < localStorage.length; i++) {
      const key = localStorage.key(i);
      if (key?.startsWith(REVOKED_OPENING_PREFIX)) legacy.set(key, localStorage.getItem(key));
    }
    return { epoch: store?.epoch, seq: store?.seq ?? 0, legacy, reconciled: new Map<string, number>() };
  } catch {
    return null;
  }
}

// Only a live lookup may retire an older close. Serialize the removal with
// recordClose so a concurrent second close always retains its own sequence.
export async function reconcileOnlineOpening(name: string, snapshot: ReturnType<typeof openingRevocationSnapshot>,
  isCurrent: () => boolean) {
  // An unavailable store cannot be modified or used for offline confirmation.
  if (!snapshot) return isCurrent() && !isOpeningRevoked(name);
  const { legacy: priorLegacy } = snapshot;
  const legacyKey = REVOKED_OPENING_PREFIX + name;
  function inspect(remove: boolean): boolean | undefined {
    if (!isCurrent()) return false;
    const store = readStore();
    const legacy = localStorage.getItem(legacyKey);
    const records = store?.entries.filter(entry => entry.id === name) ?? [];
    if (overtaken(name, snapshot, store) || legacy !== (priorLegacy.get(legacyKey) ?? null)) return false;
    if (legacy === null && !records.length) return true;
    if (!remove) return undefined;
    if (legacy !== null) {
      // A legacy marker has no sequence to retire. Allocate one before deleting
      // it, and advance only this lookup for this till past the new watermark.
      const next = store ?? emptyStore();
      next.entries = next.entries.filter(entry => entry.id !== name);
      const seq = ++next.seq;
      retire(next, name, seq);
      try {
        localStorage.setItem(REVOCATIONS, JSON.stringify(next));
      } catch (error) {
        if (next.entries.length) throw error; // Preserve other active tombstones.
        // Tag the sequence advance so observers can distinguish it from an
        // older anonymous close. Then shrink to the standard two-field record.
        localStorage.setItem(REVOCATIONS, JSON.stringify([next.epoch, seq, 0]));
        localStorage.setItem(REVOCATIONS, JSON.stringify([next.epoch, seq]));
      }
      snapshot!.epoch = next.epoch;
      snapshot!.reconciled.set(name, seq);
    } else if (store) {
      store.entries = store.entries.filter(entry => entry.id !== name);
      if (localStorage.getItem(REVOCATIONS)?.startsWith('[')) {
        // A compact store only retains this ID. Its two-field successor is
        // strictly smaller and invalidates confirmations through this close.
        localStorage.setItem(REVOCATIONS, JSON.stringify([store.epoch, store.seq]));
      } else {
        const retiredSeq = Math.max(...records.map(entry => entry.seq));
        retire(store, name, retiredSeq);
        try {
          localStorage.setItem(REVOCATIONS, JSON.stringify(store));
        } catch {
          // Keep outstanding closes when the per-till retirement history fills storage.
          store.prunedThroughSeq = Math.max(store.prunedThroughSeq, ...(store.retired ?? []).map(entry => entry.seq));
          delete store.retired;
          localStorage.setItem(REVOCATIONS, JSON.stringify(store));
        }
      }
    }
    if (legacy !== null) localStorage.removeItem(legacyKey);
    return true;
  }
  return inspect(false) ?? withStoreLock(() => inspect(true));
}

export async function writeConfirmedOpening(key: string, entry: Confirmation, isCurrent: () => boolean,
  snapshot = openingRevocationSnapshot()) {
  return withStoreLock(() => {
    if (!isCurrent() || !snapshot) return;
    let store = readStore();
    if (overtaken(entry.name, snapshot, store) || revoked(entry.name, store)) {
      return false;
    }
    if (!store) {
      store = emptyStore();
      localStorage.setItem(REVOCATIONS, JSON.stringify(store));
    }
    if (typeof store.epoch === 'string' && store.epoch) {
      // An online verification follows all observed closes. The next close
      // may claim the same sequence, so cache invalidation is inclusive.
      const confirmedSeq = store.seq === 0 ? 0 : store.seq + 1;
      sessionStorage.setItem(key, JSON.stringify({ ...entry, revocation_seq: confirmedSeq, epoch: store.epoch }));
    }
  });
}

export function clearConfirmedOpening(user: string | undefined, openingEntryName?: string) {
  const key = getUserSessionStorageKey('ury_offline_opening', user);
  if (!key || (openingEntryName && cachedOpening(key)?.name !== openingEntryName)) return false;
  try {
    sessionStorage.removeItem(key);
  } catch {
    // The provider can still clear the admitted entry in memory.
  }
  return true;
}

function recordClose(id: string) {
  const store = readStore() ?? emptyStore();
  const seq = ++store.seq;
  store.entries.push({ id, seq });
  if (store.entries.length > maxRevocations) {
    const [dropped] = store.entries.splice(0, 1);
    store.prunedThroughSeq = Math.max(store.prunedThroughSeq, dropped.seq);
  }
  try {
    localStorage.setItem(REVOCATIONS, JSON.stringify(store));
    return false;
  } catch {
    const watermark = Math.max(store.entries.at(-2)?.seq ?? 0, store.prunedThroughSeq,
      store.reopenedThroughSeq ?? 0, ...(store.retired ?? []).map(entry => entry.seq));
    localStorage.setItem(REVOCATIONS, JSON.stringify([store.epoch, seq, id, watermark]));
    return true;
  }
}

export async function revokeConfirmedOpening(user: string | undefined, openingEntryName?: string) {
  let quotaFallback = false;
  if (openingEntryName) {
    try {
      quotaFallback = await withStoreLock(() => recordClose(openingEntryName));
    } catch {
      quotaFallback = true;
      // Failure to acquire the lock must also invalidate durable confirmations.
      try { localStorage.removeItem(REVOCATIONS); } catch { /* Channel still available. */ }
    }
  }
  const detail = { type: 'revoked', user, openingEntryName, quotaFallback };
  if (typeof BroadcastChannel === 'function') {
    try {
      const channel = new BroadcastChannel(REVOCATIONS);
      channel.postMessage(detail);
      channel.close();
    } catch {
      // Sandboxed browsers can expose the constructor but deny the channel.
    }
  }
  window.dispatchEvent(new CustomEvent(POS_SHIFT_CLOSED, { detail }));
  clearConfirmedOpening(user, openingEntryName);
}
