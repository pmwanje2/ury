import { setFloorSessionMarker } from '../src/lib/floor-session';
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { IDBFactory } from 'fake-indexeddb';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { MemoryRouter } from 'react-router-dom';
import AppLayout from '../src/components/AppLayout';
import { PrinterWatchProvider } from '../src/components/PrinterWatch';
import { call } from '@ury/core';

const layout = <MemoryRouter><PrinterWatchProvider><AppLayout /></PrinterWatchProvider></MemoryRouter>;
import { testLocks } from './offline-locks';
import { initI18n } from '../src/i18n';
import { usePOSStore } from '../src/store/pos-store';
import { useRootStore } from '../src/store/root-store';

let root: Root; let container: HTMLDivElement;
const profile = {
  name: 'Till A',
  ury_offline_capture: 1,
  role_allowed_for_billing: [{ role: 'Cashier' }],
  offline_payment_modes: [
    { mode_of_payment: 'Cash', type: 'Cash', allow_offline: true, requires_reference: false },
    { mode_of_payment: 'Mobile Money', type: 'Bank', allow_offline: true, requires_reference: true },
  ],
};
const user = { name: 'cashier@example.com', roles: ['Cashier'] };
const waitForUI = (assertion: () => void) => vi.waitFor(async () => {
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); }); assertion();
});

beforeEach(async () => {
  sessionStorage.clear();
  setFloorSessionMarker(user.name, false);
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.spyOn(call, 'get').mockResolvedValue({ message: [] });
  vi.stubGlobal('indexedDB', new IDBFactory());
  vi.stubGlobal('navigator', { onLine: false, storage: { persist: vi.fn(async () => true) }, locks: testLocks() });
  vi.spyOn(window, 'open').mockImplementation(() => ({ document: { write() {}, close() {} }, focus() {}, print() {} }) as any);
  usePOSStore.setState({ posProfile: profile as any, paymentModes: ['Cash', 'Mobile Money'] }); useRootStore.setState({ user: user as any });
  await initI18n('en'); container = document.createElement('div'); document.body.appendChild(container); root = createRoot(container);
});
afterEach(async () => { await act(async () => root.unmount()); container.remove(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

test('the cashier banner exposes pending count and a Needs review reason without hiding the queue', async () => {
  const { OfflineOutbox } = await import('../src/offline/outbox');
  const queue = new OfflineOutbox({ profile, user, print: async () => true });
  await queue.capture({ pos_profile: 'Till A', customer: 'Walk In', items: [{ item: 'Tea', item_name: 'Tea', qty: 1, rate: 100 }], no_of_pax: 1, invoice: null, last_invoice: null, order_type: 'Take Away' }, 100);
  await act(async () => root.render(layout));
  await waitForUI(() => expect(container.textContent).toContain('1 pending'));
  expect(container.textContent).toContain('Offline capture');
  expect(container.querySelector('[data-testid="offline-banner"]')).not.toBeNull();
});

test('the cashier queue exposes a one-tap cash settlement for a provisional order', async () => {
  const { OfflineOutbox } = await import('../src/offline/outbox');
  const queue = new OfflineOutbox({ profile, user, print: async () => true });
  await queue.capture({ pos_profile: 'Till A', customer: 'Walk In', items: [{ item: 'Tea', item_name: 'Tea', qty: 1, rate: 100 }], no_of_pax: 1, invoice: null, last_invoice: null, order_type: 'Take Away' }, 100);
  await act(async () => root.render(layout));
  let settle: HTMLButtonElement | null = null;
  await waitForUI(() => { settle = container.querySelector('[data-testid="settle-cash"]'); expect(settle).not.toBeNull(); });
  await act(async () => { settle?.click(); await vi.waitFor(async () => expect((await queue.list())[0].settlement?.kind).toBe('cash')); });
});

test('a parked server refusal is shown as Needs review with its reason', async () => {
  const { OfflineOutbox } = await import('../src/offline/outbox');
  const q = new OfflineOutbox({ profile, user, print: () => true, request: async (url) => new Response(JSON.stringify(
    String(url).includes('get_logged_user') ? { message: user.name } : { exc_type: 'ValidationError', exception: 'URY_OFFLINE_OUTSIDE_SHIFT' }),
    { status: String(url).includes('get_logged_user') ? 200 : 417, headers: { 'Content-Type': 'application/json' } }) });
  await q.capture({ pos_profile: profile.name, items: [{ item: 'Tea', item_name: 'Tea', qty: 1, rate: 100 }], no_of_pax: 1, invoice: null, last_invoice: null, order_type: 'Take Away' }, 100);
  await q.replay();
  await act(async () => root.render(layout));
  await waitForUI(() => expect(container.textContent).toContain('1 Needs review'));
  expect(container.textContent).toContain('URY_OFFLINE_OUTSIDE_SHIFT');
});

test('an order whose bill was cancelled shows the bill and its items until the cashier has seen it', async () => {
  const { cashierOutbox } = await import('../src/offline/cashier');
  const own = { ...profile }; // the queue is kept per profile object, so other tests get their own
  usePOSStore.setState({ posProfile: own as any });
  const q = cashierOutbox(own, user);
  await q.capture({ pos_profile: profile.name, items: [{ item: 'Tea', item_name: 'Green tea', qty: 2, rate: 50 }], no_of_pax: 1, invoice: null, last_invoice: null, order_type: 'Take Away' }, 100);
  vi.stubGlobal('navigator', { ...navigator, onLine: true });
  vi.stubGlobal('fetch', vi.fn(async (url: string) => new Response(JSON.stringify({ message: String(url).includes('get_logged_user') ? user.name
    : String(url).includes('sync_order') ? { name: 'BILL-7', docstatus: 2 } : [] }), { status: 200, headers: { 'Content-Type': 'application/json' } })));
  await q.replay();
  await act(async () => root.render(layout));
  await waitForUI(() => expect(container.textContent).toContain('1 Needs review'));
  expect(container.textContent).toMatch(/Bill BILL-7.*cancelled.*No new bill/);
  expect(container.textContent).toContain('2 × Green tea');
  const named = (name: string) => [...container.querySelectorAll('button')].find((row) => row.textContent === name);
  expect(named('Retry reviewed order'), 'trying again cannot help').toBeUndefined();
  await act(async () => { named('Seen, remove from the list')!.click(); });
  await waitForUI(() => expect(container.querySelector('[data-testid="offline-banner"]')).toBeNull());
  expect(await q.list()).toEqual([]);
});

test('denied persistent storage is visible to the cashier with a retained pending order', async () => {
  (navigator.storage.persist as any).mockResolvedValue(false);
  const { cashierOutbox } = await import('../src/offline/cashier');
  await cashierOutbox(profile, user).capture({ pos_profile: profile.name, items: [{ item: 'Tea', item_name: 'Tea', qty: 1, rate: 100 }], no_of_pax: 1, invoice: null, last_invoice: null, order_type: 'Take Away' }, 100);
  await act(async () => root.render(layout));
  await waitForUI(() => expect(container.textContent).toContain('1 pending'));
  expect(container.querySelector('[role="alert"]')?.textContent).toMatch(/persistent storage|keep this browser/i);
});

test('a denied poll retains the queue and disables settlement even if the connection then drops', async () => {
  const { cashierOutbox } = await import('../src/offline/cashier');
  const q = cashierOutbox(profile, user);
  await q.capture({ pos_profile: profile.name, items: [{ item: 'Tea', item_name: 'Tea', qty: 1, rate: 100 }], no_of_pax: 1, invoice: null, last_invoice: null, order_type: 'Take Away' }, 100);
  vi.stubGlobal('fetch', vi.fn(async () => new Response(null, { status: 403 })));
  await q.replay();
  await act(async () => root.render(layout));
  await waitForUI(() => expect(container.textContent).toContain('1 pending'));
  expect(container.textContent).not.toContain('Offline capture');
  expect((container.querySelector('[data-testid="settle-cash"]') as HTMLButtonElement).disabled).toBe(true);
});
