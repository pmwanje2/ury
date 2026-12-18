import 'fake-indexeddb/auto';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { REVOCATIONS, openingRevocationSnapshot, reconcileOnlineOpening, isOpeningRevoked, readConfirmedOpening, readConfirmedProfileOpening, revokeConfirmedOpening, writeConfirmedOpening } from './confirmed-opening';

const key = 'ury_offline_opening:operator';
const opening = { name: 'A', company: 'Company', pos_profile: 'Profile', period_start_date: '2026-11-30' };

beforeEach(() => {
  sessionStorage.clear();
  localStorage.clear();
});
afterEach(() => vi.restoreAllMocks());

it('serializes concurrent closes and retains exactly the most recent 50 IDs', async () => {
  await writeConfirmedOpening(key, opening, () => true);
  await Promise.all(Array.from({ length: 60 }, (_, i) => revokeConfirmedOpening('cashier', String(i))));
  const store = JSON.parse(localStorage.getItem(REVOCATIONS)!);
  expect(store.seq).toBe(60);
  expect(store.prunedThroughSeq).toBe(10);
  expect(store.entries.map((entry: { seq: number }) => entry.seq)).toEqual(
    Array.from({ length: 50 }, (_, i) => i + 11),
  );
  expect(isOpeningRevoked(store.entries[0].id)).toBe(true);
  expect(readConfirmedOpening(key)).toBeNull();
  await writeConfirmedOpening(key, opening, () => true);
  expect(readConfirmedOpening(key)?.name).toBe('A');
});

it('persists a compact watermark under quota and accepts a later live confirmation', async () => {
  await writeConfirmedOpening(key, opening, () => true);
  const original = Storage.prototype.setItem;
  const set = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, k, value) {
    if (this === localStorage && value.length > 60) throw new DOMException('Full', 'QuotaExceededError');
    original.call(this, k, value);
  });
  await revokeConfirmedOpening('other-cashier', opening.name);
  expect(localStorage.getItem(REVOCATIONS)).toBeTruthy();
  expect(readConfirmedOpening(key)).toBeNull();
  set.mockRestore();
  await writeConfirmedOpening(key, { ...opening, name: 'B' }, () => true);
  expect(readConfirmedOpening(key)?.name).toBe('B');
});

it('rejects an epochless legacy confirmation after a close exhausts both storage writes', async () => {
  sessionStorage.setItem(key, JSON.stringify({ ...opening, daily_pos_close: false }));
  const set = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
    throw new DOMException('Full', 'QuotaExceededError');
  });
  await revokeConfirmedOpening('other-cashier', opening.name);
  expect(set).toHaveBeenCalledTimes(2);
  expect(localStorage.getItem(REVOCATIONS)).toBeNull();
  expect(readConfirmedOpening(key)).toBeNull();
});

it('refuses a confirmation write overtaken by a retired close', async () => {
  const before = openingRevocationSnapshot();
  await revokeConfirmedOpening('closer', opening.name);
  await reconcileOnlineOpening(opening.name, openingRevocationSnapshot(), () => true);
  expect(await writeConfirmedOpening(key, opening, () => true, before)).toBe(false);
  expect(sessionStorage.getItem(key)).toBeNull();
});

it.each(['normal', 'compact', 'full'].flatMap(mode => [false, true].map(modern => ({ mode, modern }))))(
  'retires a legacy close durably with $mode storage (modern=$modern)', async ({ mode, modern }) => {
  await writeConfirmedOpening(key, opening, () => true);
  expect(readConfirmedOpening(key)?.revocation_seq).toBe(0);
  if (modern) await revokeConfirmedOpening('closer', 'A');
  const retiredSeq = modern ? 2 : 1;
  const stale = openingRevocationSnapshot();
  expect(stale?.seq).toBe(retiredSeq - 1);
  const marker = 'ury_revoked_opening:A';
  localStorage.setItem(marker, 'closed');
  expect(readConfirmedOpening(key)).toBeNull();
  const live = openingRevocationSnapshot();
  const original = Storage.prototype.setItem;
  vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, k, value) {
    if (k === REVOCATIONS && (mode === 'full' || (mode === 'compact' && value.startsWith('{')))) {
      throw new DOMException('Full', 'QuotaExceededError');
    }
    original.call(this, k, value);
  });
  const reconcile = reconcileOnlineOpening('A', live, () => true);
  if (mode === 'full') {
    expect(await reconcile.catch(() => false)).toBe(false);
    expect(localStorage.getItem(marker)).toBe('closed');
    return;
  }
  expect(await reconcile).toBe(true);
  expect(localStorage.getItem(marker)).toBeNull();
  expect(await reconcileOnlineOpening('A', stale, () => true)).toBe(false);
  if (mode === 'compact') {
    expect(JSON.parse(localStorage.getItem(REVOCATIONS)!)).toEqual([live?.epoch, retiredSeq]);
  }
  expect(readConfirmedOpening(key)).toBeNull();
  expect(await writeConfirmedOpening('stale', opening, () => true, stale)).toBe(false);
  await writeConfirmedOpening('fresh', opening, () => true, live);
  expect(readConfirmedOpening('fresh')?.revocation_seq).toBe(retiredSeq + 1);
});

it('admits a Night-Audit-controlled untimed hotel opening offline when custom_daily_pos_close is 1', async () => {
  await writeConfirmedOpening(
    key,
    { ...opening, daily_pos_close: true, night_audit_controlled: true } as any,
    () => true,
  );
  expect(
    readConfirmedProfileOpening(key, { name: 'Profile', company: 'Company', custom_daily_pos_close: 1 })?.name,
  ).toBe('A');

  // If a finite business_day_end_ms IS present and has expired, still reject offline even when night_audit_controlled is true
  await writeConfirmedOpening(
    key,
    { ...opening, daily_pos_close: true, night_audit_controlled: true, business_day_end_ms: Date.now() - 1000 } as any,
    () => true,
  );
  expect(
    readConfirmedProfileOpening(key, { name: 'Profile', company: 'Company', custom_daily_pos_close: 1 }),
  ).toBeNull();
});
