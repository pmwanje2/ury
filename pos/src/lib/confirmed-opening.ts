import { getUserSessionStorageKey } from '@ury/core';
import type { POSOpeningEntryRef } from './pos-opening-api';

export const POS_SHIFT_CLOSED = 'ury:pos-shift-closed';
export const REVOKED_OPENING_PREFIX = 'ury_revoked_opening:';
const maxRevocations = 50;

function cachedOpening(key: string | null): (POSOpeningEntryRef & { daily_pos_close?: boolean }) | null {
  if (!key) return null;
  try {
    const entry = JSON.parse(sessionStorage.getItem(key) || 'null');
    return typeof entry?.name === 'string' ? entry : null;
  } catch {
    return null;
  }
}

export function readConfirmedOpening(key: string | null) {
  const entry = cachedOpening(key);
  try {
    return entry && localStorage.getItem(REVOKED_OPENING_PREFIX + entry.name) === null ? entry : null;
  } catch {
    return null;
  }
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

export function revokeConfirmedOpening(user: string | undefined, openingEntryName?: string) {
  if (openingEntryName) {
    try {
      // Separate keys prevent simultaneous closes in different tabs overwriting each other.
      const key = REVOKED_OPENING_PREFIX + openingEntryName;
      localStorage.setItem(key, String(Date.now()));
      const older: string[] = [];
      for (let i = 0; i < localStorage.length; i++) {
        const candidate = localStorage.key(i);
        if (candidate?.startsWith(REVOKED_OPENING_PREFIX) && candidate !== key) older.push(candidate);
      }
      if (older.length >= maxRevocations) {
        older.sort((a, b) => Number(localStorage.getItem(b)) - Number(localStorage.getItem(a)));
        older.slice(maxRevocations - 1).forEach(old => localStorage.removeItem(old));
      }
    } catch {
      // Restricted storage must not interrupt a completed server-side close.
    }
  }
  window.dispatchEvent(new CustomEvent(POS_SHIFT_CLOSED, { detail: { user, openingEntryName } }));
  clearConfirmedOpening(user, openingEntryName);
}
