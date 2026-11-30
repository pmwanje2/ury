import { getUserSessionStorageKey } from '@ury/core';
import type { POSOpeningEntryRef } from './pos-opening-api';

export const POS_SHIFT_CLOSED = 'ury:pos-shift-closed';
export const REVOKED_OPENING_PREFIX = 'ury_revoked_opening:';
export const REVOCATIONS = 'ury:pos-confirmed-opening';
type Confirmation = POSOpeningEntryRef & { daily_pos_close?: boolean; revocation_seq?: number; epoch?: string };
interface Revocations {
  epoch: string;
  seq: number;
  prunedThroughSeq: number;
  entries: { id: string; seq: number }[];
}

function readStore(): Revocations | null {
  const raw = localStorage.getItem(REVOCATIONS);
  if (raw === null) return null;
  const store = JSON.parse(raw);
  // Older compact records dropped every ID, including the latest close.
  if (Array.isArray(store)) {
    const [epoch, seq, id, watermark] = store;
    return { epoch, seq, prunedThroughSeq: watermark ?? seq, entries: id ? [{ id, seq }] : [] };
  }
  return store;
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

export function readConfirmedOpening(key: string | null) {
  const entry = cachedOpening(key);
  if (!entry || typeof entry.epoch !== 'string' || !entry.epoch) return null;
  try {
    const store = readStore();
    if (revoked(entry.name, store) || entry.epoch !== store?.epoch) return null;
    const watermark = store?.prunedThroughSeq ?? 0;
    if (watermark > 0 && (typeof entry.revocation_seq !== 'number' || entry.revocation_seq <= watermark)) return null;
    return entry;
  } catch {
    return null;
  }
}

export async function writeConfirmedOpening(key: string, entry: Confirmation, isCurrent: () => boolean) {
  await withStoreLock(() => {
    if (!isCurrent()) return;
    let store = readStore();
    if (!store) {
      store = emptyStore();
      localStorage.setItem(REVOCATIONS, JSON.stringify(store));
    } else if (store.seq > 0 && store.seq === store.prunedThroughSeq) {
      // A fresh online confirmation must be strictly newer than a compacted watermark.
      store.seq++;
      localStorage.setItem(REVOCATIONS, JSON.stringify(store));
    }
    if (typeof store.epoch === 'string' && store.epoch && !revoked(entry.name, store)) {
      sessionStorage.setItem(key, JSON.stringify({ ...entry, revocation_seq: store.seq, epoch: store.epoch }));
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
    const watermark = store.entries.at(-2)?.seq ?? store.prunedThroughSeq;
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
