import { createElement, type ReactNode } from 'react';
import { MemoryRouter } from 'react-router-dom';
import POS from '../src/pages/POS';
import { IDBFactory } from 'fake-indexeddb';
import AuthGuard from '../src/components/AuthGuard';
import { setFloorSessionMarker } from '../src/lib/floor-tab';
import { act, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { CustomerPicker } from '../src/components/CustomerPicker';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';

const session = vi.hoisted(() => ({
  get user(): string | null {
    const cookie = document.cookie.split(';').map((part) => part.trim())
      .find((part) => part.startsWith('user_id='));
    return cookie ? decodeURIComponent(cookie.slice('user_id='.length)) : null;
  },
  set user(user: string | null) {
    document.cookie = user === null
      ? 'user_id=; Max-Age=0; Path=/'
      : `user_id=${encodeURIComponent(user)}; Path=/`;
  },
}));
const client = vi.hoisted(() => ({
  auth: { getLoggedInUser: vi.fn(), logout: vi.fn() },
  call: { get: vi.fn(), post: vi.fn() },
  db: { getDoc: vi.fn(), getDocList: vi.fn() },
}));

// Keep storage, auth, profile assembly, and both stores real; replace only HTTP.
vi.mock('../../packages/core/src/frappe/client', () => client);

import { logout } from '../../packages/core/src/frappe/auth';
import { getUserSessionStorageKey } from '../../packages/core/src/storage';
import { usePOSStore } from '../src/store/pos-store';
import { useRootStore } from '../src/store/root-store';
import OutletSwitcher, { OutletPickerDialog } from '../src/components/OutletSwitcher';
import { MemoryCacheStorage, deferred } from './helpers/sw-env';
import { matchOfflineRequest, READ_CACHE } from '../src/pwa/runtime-caching';
import { getMergeBillCandidates } from '../src/lib/invoice-api';

const cashier = 'cashier@example.invalid';
const trainee = 'trainee@example.invalid';

function profile(name: string, branch = 'Primary', paidLimit = 10) {
  return {
    name, branch, paid_limit: paidLimit,
    owner: 'Administrator', creation: '', modified: '', modified_by: 'Administrator',
    docstatus: 0, idx: 0, company: 'Primary', customer: null, country: 'Uganda',
    disabled: 0, warehouse: 'Stores', campaign: null, company_address: null,
    restaurant: 'Primary Restaurant', currency: 'UGX', role_allowed_for_billing: [],
    waiter: '', cashier: '', enable_payment_without_printing: 0, custom_invoice_warning_time: 0, order_type_customer_map: {}, print_format: null, qz_print: 0, qz_host: null,
    printer: null, print_type: '', tableAttention: 0, disable_rounded_total: 0,
    enable_discount: 0, multiple_cashier: 0,
  };
}

function selection(name: string) {
  return { ...profile(name), pos_profile: name, active_outlet: name };
}

const profiles = {
  [cashier]: profile('Primary POS', 'Primary', 10),
  [trainee]: profile('Primary Training Till', 'Primary Training', 3),
};

afterEach(() => vi.unstubAllGlobals());

beforeEach(() => {
  vi.resetAllMocks();
  usePOSStore.setState(usePOSStore.getInitialState());
  session.user = cashier;
  localStorage.clear();
  sessionStorage.clear();
  localStorage.setItem('currencySymbol', 'USh');
  usePOSStore.setState({
    posProfile: null, profileLoading: false, error: null, paymentModes: [],
    customerGroups: [], territories: [], categories: [], isInitializing: true,
  });
  useRootStore.setState({
    user: { name: cashier, roles: ['URY Cashier'] }, posProfile: null,
    isLoading: false, error: null, orders: [], selectedStatus: 'Recently Paid',
    orderSearchQuery: '',
  });
  client.auth.getLoggedInUser.mockImplementation(async () => session.user);
  client.auth.logout.mockResolvedValue(undefined);
  client.call.get.mockImplementation(async (method: string, params?: any) => {
    const current = profiles[session.user as keyof typeof profiles] ?? profiles[cashier];
    if (method === 'ury.ury_pos.api.getPosProfileFull') return { message: profiles[session.user as keyof typeof profiles] ?? profiles[cashier] };
    if (method === 'ury.ury_pos.api.getPosProfile') {
      return { message: { ...current, pos_profile: current.name } };
    }
    if (method === 'ury.ury_pos.api.getModeOfPayment') {
      return { message: [{
        mode_of_payment: session.user === trainee ? 'Training Cash' : 'Cash',
        opening_amount: 0,
      }] };
    }
    if (method === 'ury.ury_pos.api.getMenuCourses') {
      return { message: [{ name: 'Drinks', label: 'Drinks' }] };
    }
    if (method === 'ury.ury_pos.api.getPosInvoice') {
      return { message: { data: [{ name: `paid-limit-${params.limit}` }], next: false } };
    }
    throw new Error(`Unexpected method: ${method}`);
  });
  client.db.getDoc.mockImplementation(async (doctype: string, name: string) => {
    if (doctype === 'POS Profile') {
      return Object.values(profiles).find((entry) => entry.name === name);
    }
    throw new Error(`Unexpected document: ${doctype} ${name}`);
  });
  client.db.getDocList.mockImplementation(async (doctype: string, options: any) => {
    if (doctype === 'Customer Group' || doctype === 'Territory') {
      return [{ name: `${session.user === trainee ? 'Training' : 'Primary'} ${doctype}` }];
    }
    if (doctype === 'POS Invoice') {
      const branch = options.filters?.find(([field]: string[]) => field === 'branch')?.[2];
      return [{ name: `invoice-${branch}` }];
    }
    throw new Error(`Unexpected list: ${doctype}`);
  });
});

test('a same-tab session change loads the new cashier profile without app logout', async () => {
  await usePOSStore.getState().fetchPosProfile();
  expect(usePOSStore.getState().posProfile?.name).toBe('Primary POS');

  session.user = trainee;
  await usePOSStore.getState().fetchPosProfile();

  expect(usePOSStore.getState().posProfile?.name).toBe('Primary Training Till');
  expect(JSON.parse(sessionStorage.getItem(`posProfile:${trainee}`)!)).toMatchObject({
    name: 'Primary Training Till',
  });
});

test('the live cookie wins over a stale identity response and boot user', async () => {
  session.user = trainee;
  client.auth.getLoggedInUser.mockResolvedValue(cashier);
  sessionStorage.setItem(`posProfile:${cashier}`, JSON.stringify(profiles[cashier]));
  sessionStorage.setItem(`posProfile:${trainee}`, JSON.stringify(profiles[trainee]));

  await usePOSStore.getState().fetchPosProfile();

  expect(usePOSStore.getState().posProfile?.name).toBe('Primary Training Till');
  expect(client.auth.getLoggedInUser).not.toHaveBeenCalled();
});

test('legacy unowned profile cache is discarded rather than used for the training till', async () => {
  session.user = trainee;
  sessionStorage.setItem('posProfile', JSON.stringify(profiles[cashier]));
  sessionStorage.setItem(`posProfile:${cashier}`, JSON.stringify(profiles[cashier]));

  await usePOSStore.getState().fetchPosProfile();

  expect(usePOSStore.getState().posProfile?.name).toBe('Primary Training Till');
  expect(sessionStorage.getItem('posProfile')).toBeNull();
});

test('only a fresh profile can enable floor PIN pairing during cache revalidation', async () => {
  const cached = { ...profiles[cashier], floor_pin_login: true };
  sessionStorage.setItem(`posProfile:${cashier}`, JSON.stringify(cached));
  let finish!: (value: { message: typeof cached }) => void;
  client.call.get.mockResolvedValueOnce({ message: { ...cached, pos_profile: cached.name } })
    .mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));

  const pending = usePOSStore.getState().fetchPosProfile();
  await vi.waitFor(() => expect(finish).toBeTypeOf('function'));
  const hydrated = usePOSStore.getState().posProfile;
  finish({ message: cached });
  await pending;

  expect(hydrated?.name).toBe(cached.name);
  expect(hydrated?.floor_pin_login).toBeFalsy();
  expect(usePOSStore.getState().posProfile?.floor_pin_login).toBe(true);
});

test('a successful outlet switch immediately drops the old pairing target even if refresh fails', async () => {
  const old = { ...profiles[cashier], floor_pin_login: true };
  usePOSStore.setState({ posProfile: old as NonNullable<ReturnType<typeof usePOSStore.getState>['posProfile']> });
  client.call.post.mockResolvedValue({ message: selection('Till B') });
  let fail!: (error: Error) => void;
  client.call.get.mockImplementationOnce(() => new Promise((_resolve, reject) => { fail = reject; }));

  const pending = usePOSStore.getState().switchOutlet('Till B');
  await vi.waitFor(() => expect(fail).toBeTypeOf('function'));
  const refreshing = usePOSStore.getState().posProfile;
  fail(new Error('Profile refresh failed'));
  await expect(pending).rejects.toThrow();
  expect(refreshing?.floor_pin_login).toBeFalsy();
  expect(usePOSStore.getState().posProfile?.name).not.toBe(old.name);
});

test('a late profile from a previous switch cannot overwrite the current outlet or its cache', async () => {
  const a = { ...profile('Till A'), floor_pin_login: true };
  const b = { ...profile('Till B'), floor_pin_login: false };
  client.call.post.mockImplementation(async (_method, { pos_profile }) => ({ message: selection(pos_profile) }));
  let finish!: (value: { message: typeof a }) => void;
  let active = a.name;
  client.call.get.mockImplementation(async (method, params) => {
    if (method.endsWith('.getPosProfile')) return { message: selection(active) };
    if (method.endsWith('.getPosProfileFull') && params.pos_profile === a.name) {
      return new Promise(resolve => { finish = resolve; });
    }
    if (method.endsWith('.getPosProfileFull')) return { message: b };
    return { message: [] };
  });
  const first = usePOSStore.getState().switchOutlet(a.name);
  await vi.waitFor(() => expect(finish).toBeTypeOf('function'));
  active = b.name;
  await usePOSStore.getState().switchOutlet(b.name);
  finish({ message: a });
  await first;
  expect(usePOSStore.getState().posProfile).toMatchObject({ name: b.name, floor_pin_login: false });
  expect(JSON.parse(sessionStorage.getItem(`posProfile:${cashier}`)!)).toMatchObject({ name: b.name, floor_pin_login: false });
});

test('serializes outlet writes and publishes only the latest requested switch', async () => {
  let active = 'Initial';
  let release!: () => void;
  client.call.post.mockImplementation(async (_method, { pos_profile }) => {
    if (pos_profile === 'Till A') await new Promise<void>(resolve => { release = resolve; });
    active = pos_profile;
    return { message: selection(active) };
  });
  client.call.get.mockImplementation(async (method, params) => {
    if (method.endsWith('.getPosProfile')) return { message: selection(active) };
    if (method.endsWith('.getPosProfileFull')) {
      return { message: { ...profile(params.pos_profile), floor_pin_login: params.pos_profile === 'Till A' } };
    }
    return { message: [] };
  });
  const published: string[] = [];
  const onSwitch = (event: Event) => published.push((event as CustomEvent).detail.posProfile);
  window.addEventListener('pos:outlet-switched', onSwitch);
  try {
    const first = usePOSStore.getState().switchOutlet('Till A');
    await vi.waitFor(() => expect(release).toBeTypeOf('function'));
    const second = usePOSStore.getState().switchOutlet('Till B');
    await new Promise(resolve => setTimeout(resolve, 0));
    const writesBeforeRelease = client.call.post.mock.calls.length;
    release();
    await Promise.all([first, second]);

    expect(writesBeforeRelease).toBe(1);
    expect(active).toBe('Till B');
    expect(published).toEqual(['Till B']);
    expect(usePOSStore.getState().posProfile).toMatchObject({ name: 'Till B', floor_pin_login: false });
  } finally {
    window.removeEventListener('pos:outlet-switched', onSwitch);
  }
});

test.each([false, true])('uses the confirmed outlet when the unqualified profile is stale (wrong full response %s)', async wrongFull => {
  client.call.post.mockResolvedValue({ message: selection('Till B') });
  client.call.get.mockImplementation(async (method, params) => {
    if (method.endsWith('.getPosProfile')) return { message: selection(params?.pos_profile ?? 'Till A') };
    if (method.endsWith('.getPosProfileFull')) {
      const name = wrongFull ? 'Till A' : params.pos_profile;
      return { message: { ...profile(name), floor_pin_login: name === 'Till A' } };
    }
    return { message: [] };
  });
  const switched = usePOSStore.getState().switchOutlet('Till B');
  if (wrongFull) await expect(switched).rejects.toThrow();
  else await switched;

  expect(client.call.get).toHaveBeenCalledWith('ury.ury_pos.api.getPosProfileFull', { pos_profile: 'Till B' });
  const cached = JSON.parse(sessionStorage.getItem(`posProfile:${cashier}`) ?? 'null');
  if (wrongFull) {
    expect(usePOSStore.getState().posProfile).toBeNull();
    expect(cached).toBeNull();
  } else {
    expect(usePOSStore.getState().posProfile).toMatchObject({ name: 'Till B', floor_pin_login: false });
    expect(cached).toMatchObject({ name: 'Till B', floor_pin_login: false });
  }
});

function mockOutletReads(initialOutlet = 'Till A') {
  let active = initialOutlet;
  const setServerOutlet = (name: string) => { active = name; };
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({
    message: [{ pos_profile: active, is_active: true }],
  })));
  client.call.post.mockImplementation(async (method, params) => {
    if (method.endsWith('.set_active_outlet')) setServerOutlet(params.pos_profile);
    return { message: selection(params.pos_profile) };
  });
  client.call.get.mockImplementation(async (method, params) => {
    if (method.endsWith('.getPosProfile')) return { message: selection(params?.pos_profile ?? active) };
    if (method.endsWith('.getPosProfileFull')) {
      const name = params.pos_profile;
      return { message: { ...profile(name), default_customer: { customer: name + ' Walk-in' }, floor_pin_login: name === 'Till A' } };
    }
    if (method.endsWith('.getModeOfPayment')) {
      const modes = [{ mode_of_payment: active === 'Till A' ? 'Till A Cash' : 'Till B Card' }];
      return { message: params?.include_profile ? { pos_profile: active, modes } : modes };
    }
    return { message: [] };
  });
  return setServerOutlet;
}

test('a confirmed outlet invalidates the previous profile for access and customer creation before loading', async () => {
  mockOutletReads();
  const outlets = ['Till A', 'Till B'].map(name => ({
    ...selection(name), has_open_shift: false, open_entry: null,
  }));
  const sync = useRootStore.getState().syncOutletProfile;
  window.addEventListener('pos:outlet-switched', sync);
  window.addEventListener('pos:outlet-selection-required', sync);
  try {
    await usePOSStore.getState().switchOutlet('Till A');
    expect(useRootStore.getState()).toMatchObject({ posProfile: { name: 'Till A' }, hasAccess: true });
    useRootStore.setState({ availableOutlets: outlets });

    let failRead!: (error: Error) => void;
    client.call.get.mockImplementationOnce(() => new Promise((_resolve, reject) => { failRead = reject; }));
    const switchB = usePOSStore.getState().switchOutlet('Till B');
    await vi.waitFor(() => expect(failRead).toBeTypeOf('function'));
    expect(client.call.get).toHaveBeenLastCalledWith('ury.ury_pos.api.getPosProfileFull', { pos_profile: 'Till B' });
    const pending = useRootStore.getState();
    failRead(new Error('Till B profile unavailable'));
    await expect(switchB).rejects.toThrow('Till B profile unavailable');

    for (const state of [pending, useRootStore.getState()]) {
      expect.soft(state.posProfile?.name).toBeUndefined();
      expect.soft(state.hasAccess).toBe(false);
      expect.soft(state.allowedRoles).toEqual([]);
      expect.soft(state.requiresOutletSelection).toBe(true);
      expect(state.availableOutlets).toEqual(outlets);
    }
    expect(usePOSStore.getState().posProfile).toBeNull();

    const user = userEvent.setup();
    const picker = render(createElement(CustomerPicker, { value: null, onChange: vi.fn() }));
    await user.click(screen.getByPlaceholderText('Search customer...'));
    await user.click(screen.getByRole('button', { name: 'Add New Customer' }));
    const dialog = within(screen.getByRole('dialog'));
    await user.type(dialog.getByLabelText('Name'), 'Test Customer');
    const phone = dialog.getByLabelText('Phone');
    await user.clear(phone);
    await user.type(phone, '+256772123456');
    client.call.post.mockResolvedValueOnce({ message: { status: 'success', name: 'CUST-1' } });
    await user.click(dialog.getByRole('button', { name: 'Add Customer' }));
    expect(client.call.post).not.toHaveBeenCalledWith('ury.ury_pos.api.create_customer',
      expect.objectContaining({ pos_profile: 'Till A' }));
    picker.unmount();

    await usePOSStore.getState().switchOutlet('Till B');
    expect(useRootStore.getState()).toMatchObject({ posProfile: { name: 'Till B' }, hasAccess: true });
    expect(usePOSStore.getState().posProfile?.name).toBe('Till B');
  } finally {
    window.removeEventListener('pos:outlet-selection-required', sync);
    window.removeEventListener('pos:outlet-switched', sync);
  }
});

test('an offline reload recovers the switched outlet even if an old unscoped read returns to the cache', async () => {
  const storage = new MemoryCacheStorage();
  vi.stubGlobal('caches', storage);
  const cache = await storage.open(READ_CACHE);
  const method = 'ury.ury_pos.api.getPosProfile';
  const base = new URL('/api/method/' + method, window.location.origin).href;
  let offline = false;
  client.call.get.mockImplementation(async (rpc, params) => {
    if (rpc !== method && rpc !== method + 'Full') return { message: [] };
    const name = params?.pos_profile;
    const url = new URL('/api/method/' + rpc, window.location.origin);
    if (name) url.searchParams.set('pos_profile', name);
    if (offline) {
      const hit = await cache.match(url);
      if (!hit) throw new TypeError('Failed to fetch');
      return hit.json();
    }
    const message = rpc === method ? selection(name || 'Till A') : {
      ...profile(name), ury_offline_capture: 1, floor_pin_login: name === 'Till A',
    };
    await cache.put(url, Response.json({ message }));
    return { message };
  });
  client.call.post.mockImplementation(async (_rpc, params) => {
    if (offline) throw new TypeError('Failed to fetch');
    return { message: selection(params.pos_profile) };
  });
  await usePOSStore.getState().fetchPosProfile();
  const stale = await cache.match(base);
  expect((await stale!.clone().json()).message.pos_profile).toBe('Till A');
  await usePOSStore.getState().switchOutlet('Till B');
  expect.soft(await cache.match(base)).toBeUndefined();
  // A GET already in flight at switch time can finish after the deletion.
  await cache.put(base, stale!);
  offline = true;
  usePOSStore.setState(usePOSStore.getInitialState());
  await usePOSStore.getState().fetchPosProfile();
  expect(usePOSStore.getState().posProfile).toMatchObject({ name: 'Till B', floor_pin_login: false });
  expect(JSON.parse(sessionStorage.getItem(`posProfile:${cashier}`)!)).toMatchObject({ name: 'Till B' });
});

async function mountOutletPicker() {
  mockOutletReads();
  await usePOSStore.getState().switchOutlet('Till A');
  const outlets = ['Till A', 'Till B'].map(name => ({
    ...selection(name), has_open_shift: false, open_entry: null,
  }));
  usePOSStore.setState({ availableOutlets: outlets });
  const sync = useRootStore.getState().syncOutletProfile;
  sync();
  window.addEventListener('pos:outlet-selection-required', sync);
  window.addEventListener('pos:outlet-switched', sync);
  function PickerHost() {
    const mandatory = useRootStore(state => state.requiresOutletSelection);
    return mandatory
      ? createElement(OutletPickerDialog, { open: true, mandatory, outlets, onOpenChange: vi.fn() })
      : createElement(OutletSwitcher);
  }
  const view = render(createElement(PickerHost));
  return () => {
    view.unmount();
    window.removeEventListener('pos:outlet-selection-required', sync);
    window.removeEventListener('pos:outlet-switched', sync);
  };
}

test.each([
  ['Error', new Error('Till B profile unavailable')],
  ['Frappe SDK', { httpStatus: 403, message: 'Till B profile unavailable' }],
])('the mandatory picker retains the Header switch lock and reports a %s failure after remount', async (_kind, error) => {
  const unmount = await mountOutletPicker();
  try {
    const pending = deferred<never>();
    client.call.get.mockImplementationOnce(() => pending.promise);
    const user = userEvent.setup();
    await user.click(screen.getByTestId('outlet-switcher-button'));
    await user.click(screen.getByRole('button', { name: 'Till B (UGX)' }));
    expect(screen.queryByTestId('outlet-switcher-button')).toBeNull();
    expect.soft(screen.getByRole('button', { name: 'Till B (UGX)' })).toBeDisabled();
    expect.soft(screen.getByRole('button', { name: 'Till A (UGX)' })).toBeDisabled();
    await act(async () => pending.reject(error));
    expect(await screen.findByRole('alert')).toHaveTextContent('Till B profile unavailable');
    expect(screen.getByRole('button', { name: 'Till B (UGX)' })).toBeEnabled();
  } finally {
    unmount();
  }
});

test('the restored Header shows and dismisses a rejection while its menu refresh is pending', async () => {
  const unmount = await mountOutletPicker();
  const menu = deferred<void>();
  const fetchMenuItems = vi.fn(() => menu.promise);
  usePOSStore.setState({ fetchMenuItems });
  try {
    const liveSelection = deferred<Response>();
    vi.stubGlobal('fetch', vi.fn(() => liveSelection.promise));
    client.call.post.mockRejectedValueOnce(new Error('Till B switch rejected'));
    const user = userEvent.setup();
    await user.click(screen.getByTestId('outlet-switcher-button'));
    await user.click(screen.getByRole('button', { name: 'Till B (UGX)' }));
    expect(screen.queryByTestId('outlet-switcher-button')).toBeNull();
    expect(screen.getByRole('button', { name: 'Till B (UGX)' })).toBeDisabled();

    await act(async () => liveSelection.resolve(Response.json({
      message: [{ pos_profile: 'Till A', is_active: true }],
    })));
    expect(useRootStore.getState().posProfile?.name).toBe('Till A');
    expect(fetchMenuItems).toHaveBeenCalledOnce();
    const alert = await screen.findByRole('alert');
    expect(alert).toBeVisible();
    expect(alert).toHaveTextContent('Till B switch rejected');
    await user.click(screen.getByRole('button', { name: 'Dismiss' }));
    expect(screen.queryByRole('alert')).toBeNull();
    expect(usePOSStore.getState().switchError).toBeNull();
    await act(async () => menu.resolve());
    expect(usePOSStore.getState().switchingOutlet).toBeNull();
    expect(screen.queryByRole('alert')).toBeNull();
    expect(screen.getByTestId('outlet-switcher-button')).toHaveAccessibleName('Till A (UGX)');
  } finally {
    await act(async () => menu.resolve());
    unmount();
  }
});

test('recovering Till A keeps the visible rejection for a switch to Till B', async () => {
  const unmount = await mountOutletPicker();
  try {
    client.call.post.mockRejectedValueOnce(new Error('Till B switch rejected'));
    const user = userEvent.setup();
    await user.click(screen.getByTestId('outlet-switcher-button'));
    await user.click(screen.getByRole('button', { name: 'Till B (UGX)' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Till B switch rejected');

    await act(withdrawTillA);
    client.call.get.mockRejectedValueOnce(Object.assign(new Error('Service Unavailable'), { httpStatus: 503 }));
    await act(async () => {
      await expect(usePOSStore.getState().fetchPosProfile(true)).rejects.toThrow('Service Unavailable');
    });
    await act(() => usePOSStore.getState().initializeApp('retry'));

    expect(usePOSStore.getState().posProfile?.name).toBe('Till A');
    expect(screen.getByRole('alert')).toHaveTextContent('Till B switch rejected');
  } finally {
    unmount();
  }
});

test('a concurrent POS refresh shares the confirmed outlet while the switch profile is loading', async () => {
  mockOutletReads();
  let release!: () => void;
  client.call.get.mockImplementationOnce(async () => {
    await new Promise<void>(resolve => { release = resolve; });
    return { message: { ...profile('Till B'), floor_pin_login: false } };
  });
  const switchB = usePOSStore.getState().switchOutlet('Till B');
  await vi.waitFor(() => expect(release).toBeTypeOf('function'));
  const refresh = usePOSStore.getState().fetchPosProfile();
  release();
  await Promise.all([switchB, refresh]);
  await usePOSStore.getState().fetchPosProfile();
  expect(client.call.get).not.toHaveBeenCalledWith('ury.ury_pos.api.getPosProfile');
  expect(usePOSStore.getState().posProfile).toMatchObject({ name: 'Till B', floor_pin_login: false });
  expect(JSON.parse(sessionStorage.getItem(`posProfile:${cashier}`)!)).toMatchObject({ name: 'Till B' });
});

test('a late root read and subsequent root refresh cannot replace a verified outlet', async () => {
  mockOutletReads();
  let release!: () => void;
  client.call.get.mockImplementationOnce(async () => {
    await new Promise<void>(resolve => { release = resolve; });
    return { message: selection('Till A') };
  });
  const stale = useRootStore.getState().fetchPosProfile(true);
  await vi.waitFor(() => expect(release).toBeTypeOf('function'));
  await usePOSStore.getState().switchOutlet('Till B');
  await useRootStore.getState().fetchPosProfile(true);
  release();
  await stale;
  expect(useRootStore.getState().posProfile).toMatchObject({ name: 'Till B', floor_pin_login: false });
  expect(usePOSStore.getState().posProfile?.name).toBe('Till B');
  expect(JSON.parse(sessionStorage.getItem(`posProfile:${cashier}`)!)).toMatchObject({ name: 'Till B' });
});

test('a rejected queued POST restores the last server-confirmed outlet before rejecting', async () => {
  mockOutletReads();
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({
    message: [{ pos_profile: 'Till A', is_active: true }],
  })));
  let release!: () => void;
  client.call.post.mockImplementationOnce(async () => {
    await new Promise<void>(resolve => { release = resolve; });
    return { message: selection('Till A') };
  }).mockRejectedValueOnce(new Error('Till B unavailable'));
  const first = usePOSStore.getState().switchOutlet('Till A');
  await vi.waitFor(() => expect(release).toBeTypeOf('function'));
  const last = usePOSStore.getState().switchOutlet('Till B');
  release();
  await Promise.all([first, expect(last).rejects.toThrow('Till B unavailable')]);
  expect(usePOSStore.getState().posProfile).toMatchObject({ name: 'Till A', floor_pin_login: true });
  expect(JSON.parse(sessionStorage.getItem(`posProfile:${cashier}`)!)).toMatchObject({ name: 'Till A' });
});

test.each([true, false])('reconciles an ambiguous switch from the live session (reachable %s)', async reachable => {
  mockOutletReads();
  await usePOSStore.getState().switchOutlet('Till A');
  const published: string[] = [];
  const onSwitch = (event: Event) => published.push((event as CustomEvent).detail.posProfile);
  window.addEventListener('pos:outlet-switched', onSwitch);
  let liveOutlet = 'Till A';
  client.call.post.mockImplementationOnce(async () => {
    liveOutlet = 'Till B'; // The server changed the session before the response was lost.
    throw new Error('Connection lost');
  });
  const network = vi.fn(async (path: string, init?: RequestInit) => {
    const url = new URL(path, window.location.origin);
    expect(url.pathname).toBe('/api/method/ury.ury_pos.outlet_context.get_available_outlets');
    expect(init?.cache).toBe('no-store');
    expect(matchOfflineRequest(url, 'GET', url.origin)).toBeUndefined();
    if (!reachable) throw new Error('Offline');
    return Response.json({ message: [{ pos_profile: liveOutlet, is_active: true }] });
  });
  vi.stubGlobal('fetch', network);
  try {
    const switched = usePOSStore.getState().switchOutlet('Till B');
    if (reachable) {
      await switched;
      expect(usePOSStore.getState().posProfile?.name).toBe('Till B');
      expect(JSON.parse(sessionStorage.getItem(`posProfile:${cashier}`)!)).toMatchObject({ name: 'Till B', floor_pin_login: false });
      expect(published).toEqual(['Till B']);
    } else {
      await expect(switched).rejects.toThrow();
      await usePOSStore.getState().fetchPosProfile();
      await useRootStore.getState().fetchPosProfile(true);
      expect(usePOSStore.getState().posProfile).toBeNull();
      expect(usePOSStore.getState().requiresOutletSelection).toBe(true);
      expect(useRootStore.getState().requiresOutletSelection).toBe(true);
      expect(sessionStorage.getItem(`posProfile:${cashier}`)).toBeNull();
      expect(published).toEqual([]);
    }
    expect(network).toHaveBeenCalled();
  } finally {
    window.removeEventListener('pos:outlet-switched', onSwitch);
  }
});

test('the mandatory picker retains its outlets when the switch and live reconciliation fail', async () => {
  const outlets = ['Till A', 'Till B'].map(name => ({
    ...selection(name), has_open_shift: false, open_entry: null,
  }));
  client.call.get.mockResolvedValueOnce({ message: { requires_outlet_selection: true, available_outlets: outlets } });
  await useRootStore.getState().fetchPosProfile();
  expect(useRootStore.getState().availableOutlets).toEqual(outlets);
  expect(usePOSStore.getState().availableOutlets).toEqual([]);

  client.call.post.mockRejectedValueOnce(new Error('Switch response lost'));
  vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('Offline')));
  const sync = useRootStore.getState().syncOutletProfile;
  window.addEventListener('pos:outlet-selection-required', sync);
  try {
    await expect(usePOSStore.getState().switchOutlet('Till B')).rejects.toThrow('Switch response lost');
    expect(useRootStore.getState()).toMatchObject({
      availableOutlets: outlets, requiresOutletSelection: true, posProfile: null,
    });
    expect(usePOSStore.getState().posProfile).toBeNull();
    expect(sessionStorage.getItem(`posProfile:${cashier}`)).toBeNull();
  } finally {
    window.removeEventListener('pos:outlet-selection-required', sync);
  }
});

test("a forced refresh follows another tab's live outlet without issuing a switch", async () => {
  const changeOnServer = mockOutletReads();
  const sync = useRootStore.getState().syncOutletProfile;
  window.addEventListener('pos:outlet-selection-required', sync);
  window.addEventListener('pos:outlet-switched', sync);
  try {
    await usePOSStore.getState().switchOutlet('Till A');
    expect(useRootStore.getState().posProfile).toMatchObject({ name: 'Till A', floor_pin_login: true });
    expect(usePOSStore.getState().paymentModes).toEqual(['Till A Cash']);
    sessionStorage.setItem('menuCategories', '["Old course"]');
    changeOnServer('Till B');
    client.call.post.mockClear();
    await usePOSStore.getState().fetchPosProfile(true);

    const saved = JSON.parse(sessionStorage.getItem(`posProfile:${cashier}`)!);
    for (const profile of [saved, usePOSStore.getState().posProfile, useRootStore.getState().posProfile]) {
      expect(profile).toMatchObject({ name: 'Till B', floor_pin_login: false });
    }
    expect(client.call.post).not.toHaveBeenCalledWith(
      'ury.ury_pos.outlet_context.set_active_outlet', expect.anything(),
    );
    expect(sessionStorage.getItem('menuCategories')).not.toContain('Old course');
    expect(usePOSStore.getState().paymentModes).toEqual(['Till B Card']);
  } finally {
    window.removeEventListener('pos:outlet-selection-required', sync);
    window.removeEventListener('pos:outlet-switched', sync);
  }
});

test('a forced root refresh moves both stores from an automatically resolved outlet to the live outlet', async () => {
  const changeOnServer = mockOutletReads();
  await usePOSStore.getState().fetchPosProfile();
  await useRootStore.getState().fetchPosProfile();
  expect(useRootStore.getState().posProfile?.name).toBe('Till A');
  expect(usePOSStore.getState().outletTarget).toBeNull();

  changeOnServer('Till B');
  await useRootStore.getState().fetchPosProfile(true);
  for (const result of [useRootStore.getState().posProfile, usePOSStore.getState().posProfile,
    JSON.parse(sessionStorage.getItem(`posProfile:${cashier}`)!),
  ]) {
    expect(result).toMatchObject({ name: 'Till B', floor_pin_login: false });
  }
});

test('a cold reload replaces the cached tenders when the server session moved to a different outlet', async () => {
  const changeOnServer = mockOutletReads();
  await usePOSStore.getState().switchOutlet('Till A');
  expect(usePOSStore.getState().paymentModes).toEqual(['Till A Cash']);
  changeOnServer('Till B');
  usePOSStore.setState(usePOSStore.getInitialState());

  await usePOSStore.getState().initializeApp();
  expect(usePOSStore.getState().posProfile?.name).toBe('Till B');
  expect(usePOSStore.getState().paymentModes).toEqual(['Till B Card']);
  expect(Object.keys(usePOSStore.getState().paymentModeDetails)).toEqual(['Till B Card']);
  expect(JSON.parse(sessionStorage.getItem(`payment_modes:${cashier}`)!)).toEqual(['Till B Card']);
  expect(JSON.parse(sessionStorage.getItem(`payment_mode_details:${cashier}`)!))
    .toEqual([{ mode_of_payment: 'Till B Card' }]);
});

test('a cross-tab change replaces a manually selected customer with the new outlet default', async () => {
  const changeOnServer = mockOutletReads();
  await usePOSStore.getState().switchOutlet('Till A');
  usePOSStore.getState().setSelectedCustomer({ id: 'Alice', name: 'Alice', phone: '' });

  changeOnServer('Till B');
  await usePOSStore.getState().fetchPosProfile(true);
  expect(usePOSStore.getState()).toMatchObject({
    posProfile: { name: 'Till B' }, customerSource: 'auto', selectedCustomer: { id: 'Till B Walk-in' },
  });
});

test('recovering on the same outlet after a 503 from the live lookup preserves the open draft', async () => {
  mockOutletReads();
  await usePOSStore.getState().switchOutlet('Till A');
  const line = { item: 'Tea', item_name: 'Tea', id: 'Tea', name: 'Tea', course: 'Drinks',
    image: null, price: 100, quantity: 1, uniqueId: 'draft-tea' };
  usePOSStore.setState({ activeOrders: [line] });
  vi.mocked(fetch).mockResolvedValueOnce(new Response(null, { status: 503 }));
  // A refresh may report the transport error to the caller. Retry after the service recovers.
  await Promise.allSettled([usePOSStore.getState().fetchPosProfile(true)]);
  await usePOSStore.getState().fetchPosProfile(true);
  expect(usePOSStore.getState().posProfile?.name).toBe('Till A');
  expect(usePOSStore.getState().activeOrders).toEqual([line]);
});

const draftTea = { item: 'Tea', item_name: 'Tea', id: 'Tea', name: 'Tea', course: 'Drinks',
  image: null, price: 100, quantity: 1, uniqueId: 'draft-tea' };

test.each(['POS', 'root'])('a failed same-till full-profile refresh from %s revokes pairing until a fresh response', async caller => {
  mockOutletReads();
  await usePOSStore.getState().switchOutlet('Till A');
  useRootStore.getState().syncOutletProfile();
  usePOSStore.setState({ activeOrders: [draftTea] });
  const key = `posProfile:${cashier}`;
  function expectPairing(enabled: boolean) {
    for (const profile of [usePOSStore.getState().posProfile, useRootStore.getState().posProfile,
      JSON.parse(sessionStorage.getItem(key)!)]) {
      expect.soft(profile).toMatchObject({ name: 'Till A', floor_pin_login: enabled });
    }
  }
  expectPairing(true);

  const full = deferred<never>();
  client.call.get.mockImplementationOnce(() => full.promise);
  const refresh = () => caller === 'POS'
    ? usePOSStore.getState().fetchPosProfile(true)
    : useRootStore.getState().fetchPosProfile(true);
  client.call.get.mockClear();
  const pending = refresh();
  await vi.waitFor(() => expect(client.call.get).toHaveBeenCalledWith(
    'ury.ury_pos.api.getPosProfileFull', { pos_profile: 'Till A' },
  ));
  const failure = Object.assign(new Error('Service Unavailable'), { httpStatus: 503 });
  full.reject(failure);
  if (caller === 'POS') await expect(pending).rejects.toBe(failure);
  else await pending;
  expectPairing(false);
  expect(usePOSStore.getState().activeOrders).toEqual([draftTea]);
  expect(usePOSStore.getState().paymentModes).toEqual(['Till A Cash']);

  await refresh();
  expectPairing(true);
  expect(usePOSStore.getState().activeOrders).toEqual([draftTea]);
});

test.each(['forced refresh', 'app initialization'])('%s keeps the draft usable after a same-till 503', async caller => {
  mockOutletReads();
  await usePOSStore.getState().switchOutlet('Till A');
  usePOSStore.setState({ activeOrders: [draftTea] });
  const retained = { activeOrders: [draftTea], paymentModes: ['Till A Cash'] };
  const full = 'ury.ury_pos.api.getPosProfileFull';
  const unavailable = Object.assign(new Error('Service Unavailable'), { httpStatus: 503 });
  const read = client.call.get.getMockImplementation()!;
  vi.mocked(fetch).mockClear();
  client.call.get.mockClear();

  await client.call.get.withImplementation(async (method, params) => {
    if (method === full) throw unavailable;
    return read(method, params);
  }, async () => {
    if (caller === 'forced refresh') {
      await expect(usePOSStore.getState().fetchPosProfile(true)).rejects.toBe(unavailable);
    } else {
      await usePOSStore.getState().initializeApp();
    }
  });
  expect(fetch).toHaveBeenCalled();
  expect(client.call.get).toHaveBeenCalledWith(full, { pos_profile: 'Till A' });
  expect.soft(usePOSStore.getState()).toMatchObject({
    ...retained, posProfile: { name: 'Till A', floor_pin_login: false }, error: null,
  });

  usePOSStore.setState({ error: 'Previous profile error' });
  await usePOSStore.getState().fetchPosProfile(true);
  expect(usePOSStore.getState()).toMatchObject({
    ...retained, posProfile: { name: 'Till A', floor_pin_login: true }, error: null,
  });
});

test('a root-only retained profile loses pairing when its first scoped POS refresh fails', async () => {
  mockOutletReads();
  await useRootStore.getState().fetchPosProfile();
  expect(useRootStore.getState().posProfile?.floor_pin_login).toBe(true);
  expect(usePOSStore.getState().posProfile).toBeNull();
  client.call.get.mockRejectedValueOnce(Object.assign(new Error('Service Unavailable'), { httpStatus: 503 }));
  await useRootStore.getState().fetchPosProfile(true);
  expect.soft(useRootStore.getState().posProfile).toMatchObject({ name: 'Till A', floor_pin_login: false });
  expect(JSON.parse(sessionStorage.getItem(`posProfile:${cashier}`)!)).toMatchObject({ name: 'Till A', floor_pin_login: false });
});

async function withdrawTillA() {
  vi.mocked(fetch).mockResolvedValueOnce(new Response(null, { status: 503 }));
  await expect(usePOSStore.getState().fetchPosProfile(true)).rejects.toThrow();
  expect(usePOSStore.getState().posProfile).toBeNull();
}

test('initialization reports a failed profile read after the live lookup withdrew the till', async () => {
  mockOutletReads();
  await usePOSStore.getState().switchOutlet('Till A');
  await withdrawTillA();
  expect(usePOSStore.getState().requiresOutletSelection).toBe(true);

  const full = 'ury.ury_pos.api.getPosProfileFull';
  const read = client.call.get.getMockImplementation()!;
  client.call.get.mockClear();
  vi.mocked(fetch).mockClear();
  await client.call.get.withImplementation(async (method, params) => {
    if (method === full) throw Object.assign(new Error('Service Unavailable'), { httpStatus: 503 });
    return read(method, params);
  }, () => usePOSStore.getState().initializeApp());

  expect(fetch).toHaveBeenCalledWith('/api/method/ury.ury_pos.outlet_context.get_available_outlets', expect.anything());
  expect(client.call.get).toHaveBeenCalledWith(full, { pos_profile: 'Till A' });
  const { posProfile, error, isInitializing } = usePOSStore.getState();
  expect(isInitializing).toBe(false);
  expect(posProfile).toBeNull();
  expect(error).toBeTruthy();
});

function mountCashierGuard(workspace: ReactNode = createElement('div', null, 'Cashier workspace', createElement(OutletSwitcher))) {
  vi.stubGlobal('floor_pad', { paired: false, till_open: false, central_login: false });
  vi.stubGlobal('indexedDB', new IDBFactory());
  vi.stubGlobal('frappe', { boot: { user: { full_name: 'Cashier', roles: ['URY Cashier'] } } });
  setFloorSessionMarker(cashier, false);
  return render(createElement(AuthGuard, {
    children: workspace,
  }));
}

test.each(['Retry', 'profile refresh', 'outlet selection'])('a stale initialization cannot replace the workspace restored by %s', async recovery => {
  mockOutletReads();
  await usePOSStore.getState().switchOutlet('Till A');
  await withdrawTillA();
  mountCashierGuard(createElement(MemoryRouter, null, createElement(POS, {})));

  const list = deferred<{ message: ReturnType<typeof selection>[] }>();
  const read = client.call.get.getMockImplementation()!;
  let original!: Promise<void>;
  await client.call.get.withImplementation(async (method, params) => {
    if (method.endsWith('.get_available_outlets')) return list.promise;
    if (method.endsWith('.getPosProfileFull')) throw Object.assign(new Error('Service Unavailable'), { httpStatus: 503 });
    return read(method, params);
  }, async () => {
    await act(async () => { original = usePOSStore.getState().initializeApp(); });
    const retry = await screen.findByRole('button', { name: 'Retry' });
    expect(retry).toBeEnabled();
    expect(screen.getByRole('alert')).toHaveTextContent('Service Unavailable');
  });

  if (recovery === 'Retry') {
    await userEvent.setup().click(screen.getByRole('button', { name: 'Retry' }));
  } else if (recovery === 'profile refresh') {
    await act(() => usePOSStore.getState().fetchPosProfile(true));
  } else {
    await act(() => usePOSStore.getState().switchOutlet('Till A'));
  }
  await vi.waitFor(() => expect(usePOSStore.getState()).toMatchObject({
    posProfile: { name: 'Till A' }, isRetrying: false,
  }));
  expect.soft(screen.queryByTestId('register-toolbar')).toBeVisible();

  await act(async () => {
    list.resolve({ message: [selection('Obsolete till')] });
    await original;
  });
  expect.soft(usePOSStore.getState()).toMatchObject({
    posProfile: { name: 'Till A' }, error: null, profileLoadError: null, isInitializing: false, isRetrying: false,
  });
  expect.soft(usePOSStore.getState().availableOutlets.map(outlet => outlet.pos_profile)).not.toContain('Obsolete till');
  expect.soft(screen.queryByRole('button', { name: 'Retry' })).toBeNull();
  expect(screen.queryByTestId('register-toolbar')).toBeVisible();
});

test('a same-till refresh keeps the outlet switcher visible when startup’s outlet list arrives late', async () => {
  mockOutletReads();
  render(createElement(OutletSwitcher));
  const outlets = ['Till A', 'Till B'].map(name => ({
    ...selection(name), has_open_shift: false, open_entry: null, is_active: name === 'Till A',
  }));
  vi.mocked(fetch).mockImplementation(async () => Response.json({ message: outlets }));
  const startupList = deferred<{ message: ReturnType<typeof selection>[] }>();
  const read = client.call.get.getMockImplementation()!;
  let listRequests = 0;
  client.call.get.mockImplementation(async (method, params) => {
    if (method.endsWith('.get_available_outlets')) {
      return ++listRequests === 1 ? startupList.promise : { message: outlets };
    }
    return read(method, params);
  });

  let startup!: Promise<void>;
  await act(async () => { startup = usePOSStore.getState().initializeApp(); });
  await vi.waitFor(() => expect(usePOSStore.getState().posProfile?.name).toBe('Till A'));
  expect(listRequests).toBe(1);
  expect(usePOSStore.getState().availableOutlets).toEqual([]);

  await act(() => usePOSStore.getState().fetchPosProfile(true));
  expect.soft(screen.queryByTestId('outlet-switcher-button')).toBeVisible();
  await act(async () => {
    startupList.resolve({ message: [selection('Obsolete till')] });
    await startup;
  });

  expect(usePOSStore.getState().posProfile?.name).toBe('Till A');
  expect.soft(usePOSStore.getState().availableOutlets.map(outlet => outlet.pos_profile)).toEqual(['Till A', 'Till B']);
  const switcher = screen.getByRole('button', { name: 'Till A (UGX)' });
  await userEvent.setup().click(switcher);
  expect(screen.getByRole('button', { name: 'Till B (UGX)' })).toBeVisible();
});

async function mountWithFailingOutletList() {
  mockOutletReads();
  const outlets = ['Till A', 'Till B'].map(name => ({
    ...selection(name), has_open_shift: false, open_entry: null, is_active: name === 'Till A',
  }));
  const firstList = deferred<{ message: ReturnType<typeof selection>[] }>();
  const read = client.call.get.getMockImplementation()!;
  let listRequests = 0;
  client.call.get.mockImplementation(async (method, params) => {
    if (method.endsWith('.get_available_outlets')) {
      if (++listRequests === 1) return firstList.promise;
      throw new Error('Outlet list unavailable');
    }
    return read(method, params);
  });
  let startup!: Promise<void>;
  await act(async () => { startup = usePOSStore.getState().initializeApp(); });
  await vi.waitFor(() => expect(usePOSStore.getState().posProfile?.name).toBe('Till A'));
  mountCashierGuard();
  expect(await screen.findByText('Cashier workspace')).toBeVisible();
  expect(listRequests).toBe(1);
  return {
    outlets,
    settleStartup: () => act(async () => {
      firstList.resolve({ message: [selection('Obsolete till')] });
      await startup;
    }),
  };
}

test.each(['Retry', 'fallback choices'])('a pending fallback list shows the lookup error immediately and recovers via %s', async recovery => {
  mockOutletReads();
  await usePOSStore.getState().switchOutlet('Till A');
  mountCashierGuard();
  expect(await screen.findByText('Cashier workspace')).toBeVisible();
  expect(usePOSStore.getState().availableOutlets).toEqual([]);

  const choices = ['Till A', 'Till B'].map(name => ({
    ...selection(name), has_open_shift: false, open_entry: null, is_active: name === 'Till A',
  }));
  const fallback = deferred<{ message: typeof choices }>();
  vi.mocked(fetch).mockResolvedValueOnce(new Response(null, { status: 503 }));
  client.call.get.mockImplementationOnce(() => fallback.promise);
  let refresh!: Promise<void>;
  await act(async () => {
    refresh = usePOSStore.getState().fetchPosProfile(true).catch(() => {});
  });
  expect(client.call.get).toHaveBeenLastCalledWith('ury.ury_pos.outlet_context.get_available_outlets');
  const retry = await screen.findByRole('button', { name: 'Retry' });
  expect(retry).toBeEnabled();
  expect(screen.getByRole('alert')).toHaveTextContent('HTTP 503');
  expect(screen.queryByRole('dialog')).toBeNull();

  if (recovery === 'Retry') {
    vi.mocked(fetch).mockResolvedValueOnce(Response.json({ message: choices }));
    await userEvent.setup().click(retry);
    expect(await screen.findByText('Cashier workspace')).toBeVisible();
    await act(async () => {
      fallback.reject(new Error('Late fallback failure'));
      await refresh;
    });
    expect(usePOSStore.getState().posProfile?.name).toBe('Till A');
    expect(screen.getByText('Cashier workspace')).toBeVisible();
  } else {
    await act(async () => {
      fallback.resolve({ message: choices });
      await refresh;
    });
    const picker = within(await screen.findByRole('dialog'));
    for (const outlet of choices) {
      expect(picker.getByRole('button', { name: outlet.name + ' (UGX)' })).toBeEnabled();
    }
  }
  expect(usePOSStore.getState()).toMatchObject({
    availableOutlets: choices, error: null, profileLoadError: null, isRetrying: false,
  });
  expect(screen.queryByRole('alert')).toBeNull();
});

test('a failed outlet list and live lookup offer an in-place Retry with no choices', async () => {
  const { outlets, settleStartup } = await mountWithFailingOutletList();
  vi.mocked(fetch).mockResolvedValueOnce(new Response(null, { status: 503 }));
  await act(async () => {
    await expect(usePOSStore.getState().fetchPosProfile(true)).rejects.toThrow('HTTP 503');
  });
  await settleStartup();
  expect(usePOSStore.getState()).toMatchObject({ posProfile: null, availableOutlets: [], requiresOutletSelection: true });
  const retry = await screen.findByRole('button', { name: 'Retry' });
  expect(retry).toBeEnabled();
  expect(screen.getByRole('alert')).toHaveTextContent('HTTP 503');
  expect(screen.queryByRole('dialog')).toBeNull();

  const recovery = deferred<Response>();
  vi.mocked(fetch).mockReturnValueOnce(recovery.promise);
  await userEvent.setup().click(retry);
  expect(usePOSStore.getState().isRetrying).toBe(true);
  const pendingRetry = screen.queryByRole('button', { name: 'Retry' });
  if (pendingRetry) expect(pendingRetry).toBeDisabled();
  expect(screen.queryByRole('dialog')).toBeNull();
  await act(async () => recovery.resolve(Response.json({ message: outlets })));
  expect(await screen.findByText('Cashier workspace')).toBeVisible();
  expect(usePOSStore.getState()).toMatchObject({ posProfile: { name: 'Till A' }, error: null, isRetrying: false });
  expect(await screen.findByRole('button', { name: 'Till A (UGX)' })).toBeVisible();
});

test('a failed outlet list leaves the live active till and both choices in the switcher', async () => {
  const { outlets, settleStartup } = await mountWithFailingOutletList();
  vi.mocked(fetch).mockResolvedValueOnce(Response.json({ message: outlets }));
  await act(() => usePOSStore.getState().fetchPosProfile(true));
  expect.soft(usePOSStore.getState().availableOutlets).toEqual(outlets);
  await settleStartup();

  expect(usePOSStore.getState().posProfile?.name).toBe('Till A');
  expect.soft(usePOSStore.getState().availableOutlets).toEqual(outlets);
  const switcher = screen.getByRole('button', { name: 'Till A (UGX)' });
  await userEvent.setup().click(switcher);
  expect(screen.getByRole('button', { name: 'Till B (UGX)' })).toBeEnabled();
});

test('a refresh superseding startup publishes both live choices to the mandatory picker', async () => {
  mockOutletReads();
  const choices = ['Till A', 'Till B'].map(name => ({
    ...selection(name), has_open_shift: false, open_entry: null, is_active: false,
  }));
  const firstList = deferred<{ message: ReturnType<typeof selection>[] }>();
  const read = client.call.get.getMockImplementation()!;
  let lists = 0;
  client.call.get.mockImplementation(async (method, params) => {
    if (method.endsWith('.get_available_outlets')) {
      return ++lists === 1 ? firstList.promise : { message: choices };
    }
    return read(method, params);
  });
  let startup!: Promise<void>;
  await act(async () => { startup = usePOSStore.getState().initializeApp(); });
  await vi.waitFor(() => expect(usePOSStore.getState().posProfile?.name).toBe('Till A'));
  mountCashierGuard();
  expect(await screen.findByText('Cashier workspace')).toBeVisible();
  expect(lists).toBe(1);

  vi.mocked(fetch).mockImplementation(async () => Response.json({ message: choices }));
  await act(() => usePOSStore.getState().fetchPosProfile(true));
  expect(usePOSStore.getState().requiresOutletSelection).toBe(true);
  expect.soft(usePOSStore.getState().availableOutlets).toEqual(choices);
  await act(async () => {
    firstList.resolve({ message: [selection('Obsolete till')] });
    await startup;
  });

  const dialog = within(await screen.findByRole('dialog'));
  expect(usePOSStore.getState().availableOutlets).toEqual(choices);
  for (const outlet of choices) {
    expect(dialog.getByRole('button', { name: outlet.name + ' (UGX)' })).toBeEnabled();
  }
});

test('a refresh superseding startup supplies tenders, menu items and categories for the confirmed till', async () => {
  mockOutletReads();
  await usePOSStore.getState().fetchPosProfile();
  mountCashierGuard();
  expect(await screen.findByText('Cashier workspace')).toBeVisible();

  const release = deferred<void>();
  const pending = new Set<string>();
  const read = client.call.get.getMockImplementation()!;
  const resources = ['getModeOfPayment', 'getRestaurantMenu', 'getMenuCourses'];
  client.call.get.mockImplementation(async (method, params) => {
    const resource = method.split('.').pop()!;
    const original = resources.includes(resource) && !pending.has(resource);
    if (original) {
      pending.add(resource);
      await release.promise;
    }
    if (resource === 'getRestaurantMenu') {
      const item = original ? 'Old menu' : 'Tea';
      return { message: { items: [{ item, item_name: item, course: 'Drinks' }] } };
    }
    if (resource === 'getMenuCourses') {
      const name = original ? 'Old course' : 'Drinks';
      return { message: [{ name, label: name }] };
    }
    return read(method, params);
  });

  let startup!: Promise<void>;
  await act(async () => { startup = usePOSStore.getState().initializeApp(); });
  await vi.waitFor(() => expect([...pending].sort()).toEqual([...resources].sort()));
  await act(() => usePOSStore.getState().fetchPosProfile(true));
  expect.soft(usePOSStore.getState().paymentModes).toEqual(['Till A Cash']);
  await act(async () => {
    release.resolve();
    await startup;
  });

  const state = usePOSStore.getState();
  expect.soft(state.paymentModes).toEqual(['Till A Cash']);
  expect.soft(state.menuItems.map(item => item.name)).toEqual(['Tea']);
  expect.soft(state.categories.map(course => course.name)).toEqual(['Drinks']);
  expect(state).toMatchObject({ posProfile: { name: 'Till A' }, isInitializing: false, isRetrying: false, menuLoading: false, error: null });
  expect(screen.getByText('Cashier workspace')).toBeVisible();
});

test.each(['forced refresh', 'rejected outlet selection'])('a failing %s supersedes initialization before the old outlet list settles', async action => {
  mockOutletReads();
  await usePOSStore.getState().switchOutlet('Till A');
  await withdrawTillA();
  mountCashierGuard();

  const outlets = ['Till A', 'Till B'].map(name => ({
    ...selection(name), has_open_shift: false, open_entry: null,
  }));
  usePOSStore.setState({ availableOutlets: outlets });
  const list = deferred<{ message: ReturnType<typeof selection>[] }>();
  const secondRead = deferred<never>();
  const read = client.call.get.getMockImplementation()!;
  let profileReads = 0;
  client.call.get.mockImplementation(async (method, params) => {
    if (method.endsWith('.get_available_outlets')) return list.promise;
    if (method.endsWith('.getPosProfileFull')) {
      if (++profileReads === 1) throw Object.assign(new Error('First 503'), { httpStatus: 503 });
      return secondRead.promise;
    }
    return read(method, params);
  });

  let original!: Promise<void>;
  await act(async () => { original = usePOSStore.getState().initializeApp(); });
  expect(await screen.findByRole('alert')).toHaveTextContent('First 503');
  expect(usePOSStore.getState().isInitializing).toBe(true);

  await act(async () => {
    if (action === 'rejected outlet selection') {
      client.call.post.mockRejectedValueOnce(new Error('Selection response lost'));
    }
    const store = usePOSStore.getState();
    const newer = action === 'forced refresh' ? store.fetchPosProfile(true) : store.switchOutlet('Till A');
    expect.soft(usePOSStore.getState().isInitializing).toBe(false);
    await vi.waitFor(() => expect(profileReads).toBe(2));
    secondRead.reject(Object.assign(new Error('Second 502'), { httpStatus: 502 }));
    await expect(newer).rejects.toThrow('Second 502');
  });
  expect(screen.getByRole('alert')).toHaveTextContent('Second 502');

  await act(async () => {
    list.resolve({ message: [selection('Obsolete till')] });
    await original;
  });
  expect.soft(usePOSStore.getState().availableOutlets).toEqual(outlets);
  expect.soft(usePOSStore.getState().error).toBe('Second 502');
  expect(screen.getByRole('alert')).toHaveTextContent('Second 502');
});

test.each(['startup', 'picker confirmation', 'picker reconciliation'])('the mounted guard offers in-place Retry after a confirmed till fails to reload via %s', async path => {
  mockOutletReads();
  await usePOSStore.getState().switchOutlet('Till A');
  await usePOSStore.getState().initializeApp();
  const outlets = ['Till A', 'Till B'].map(name => ({
    ...selection(name), has_open_shift: false, open_entry: null,
  }));
  usePOSStore.setState({ availableOutlets: outlets, activeOrders: [draftTea] });
  mountCashierGuard();
  await screen.findByText('Cashier workspace');
  await act(withdrawTillA);
  expect(await screen.findByRole('button', { name: 'Till B (UGX)' })).toBeVisible();
  expect(screen.queryByRole('button', { name: 'Retry' })).toBeNull();

  const full = 'ury.ury_pos.api.getPosProfileFull';
  const read = client.call.get.getMockImplementation()!;
  client.call.get.mockClear();
  client.call.post.mockClear();
  if (path === 'picker reconciliation') client.call.post.mockRejectedValueOnce(new Error('Response lost'));
  await client.call.get.withImplementation(async (method, params) => {
    if (method === full) throw Object.assign(new Error('Service Unavailable'), { httpStatus: 503 });
    return read(method, params);
  }, async () => {
    if (path === 'startup') {
      await act(() => usePOSStore.getState().initializeApp());
    } else {
      await userEvent.setup().click(screen.getByRole('button', { name: 'Till A (UGX)' }));
      expect(client.call.post).toHaveBeenCalledWith('ury.ury_pos.outlet_context.set_active_outlet', { pos_profile: 'Till A' });
      await vi.waitFor(() => expect(usePOSStore.getState().switchingOutlet).toBeNull());
    }
  });
  expect(client.call.get).toHaveBeenCalledWith(full, { pos_profile: 'Till A' });
  expect(usePOSStore.getState().error).toBeTruthy();
  const retry = await screen.findByRole('button', { name: 'Retry' });
  expect(retry).toBeEnabled();
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(screen.queryByText('Cashier workspace')).toBeNull();

  client.call.get.mockClear();
  await userEvent.setup().click(retry);
  expect(await screen.findByText('Cashier workspace')).toBeVisible();
  expect(client.call.get).toHaveBeenCalledWith(full, { pos_profile: 'Till A' });
  expect(useRootStore.getState().posProfile?.name).toBe('Till A');
  expect(usePOSStore.getState()).toMatchObject({ error: null, activeOrders: [draftTea] });
  expect.soft(usePOSStore.getState().switchError).toBeNull();
  expect(screen.queryByRole('alert')).toBeNull();
});

test('Retry restores Till A with Till B’s rejection when the first reconciliation profile read fails', async () => {
  mockOutletReads();
  await usePOSStore.getState().switchOutlet('Till A');
  const outlets = ['Till A', 'Till B'].map(name => ({
    ...selection(name), has_open_shift: false, open_entry: null,
  }));
  usePOSStore.setState({ availableOutlets: outlets });
  mountCashierGuard();
  await screen.findByText('Cashier workspace');

  const user = userEvent.setup();
  await user.click(screen.getByTestId('outlet-switcher-button'));
  const rejection = 'Till B is closed';
  client.call.post.mockRejectedValueOnce(new Error(rejection));
  const pending = deferred<never>();
  client.call.get.mockClear();
  client.call.get.mockImplementationOnce(() => pending.promise);
  await user.click(screen.getByRole('button', { name: 'Till B (UGX)' }));
  await vi.waitFor(() => expect(client.call.get).toHaveBeenCalledWith(
    'ury.ury_pos.api.getPosProfileFull', { pos_profile: 'Till A' },
  ));
  expect.soft(usePOSStore.getState().switchError).toBe(rejection);
  await act(async () => pending.reject(Object.assign(new Error('Service Unavailable'), { httpStatus: 503 })));

  const retry = await screen.findByRole('button', { name: 'Retry' });
  expect.soft(usePOSStore.getState().error).toBe('Service Unavailable');
  expect(screen.getByRole('alert')).toHaveTextContent('Service Unavailable');
  expect(usePOSStore.getState().profileRetryTarget?.name).toBe('Till A');
  expect.soft(usePOSStore.getState().switchError).toBe(rejection);
  await user.click(retry);
  expect(await screen.findByText('Cashier workspace')).toBeVisible();
  expect(usePOSStore.getState()).toMatchObject({
    posProfile: { name: 'Till A' }, error: null, profileRetryTarget: null,
  });
  const alert = screen.getByRole('alert');
  expect(alert).toHaveTextContent(rejection);
  expect(alert).not.toHaveTextContent('Service Unavailable');
});

test('the mounted guard keeps the mandatory picker when the cashier has no selected outlet', async () => {
  const outlets = ['Till A', 'Till B'].map(name => ({
    ...selection(name), has_open_shift: false, open_entry: null,
  }));
  client.call.get.mockResolvedValue({ message: { requires_outlet_selection: true, available_outlets: outlets } });
  mountCashierGuard();
  const picker = within(await screen.findByRole('dialog'));
  for (const outlet of outlets) {
    expect(picker.getByRole('button', { name: outlet.name + ' (UGX)' })).toBeVisible();
  }
  expect(screen.queryByRole('button', { name: 'Retry' })).toBeNull();
  expect(screen.queryByText('Cashier workspace')).toBeNull();
});

test.each([
  ['Service Unavailable', 'Service Unavailable'],
  ['', 'Failed to fetch POS profile'],
])('a fresh-tab cashier sees "%s" or its fallback after a second 503 and can retry again', async (message, expectedAlert) => {
  const outlets = ['Till A', 'Till B'].map(name => ({
    ...selection(name), has_open_shift: false, open_entry: null,
  }));
  client.call.get.mockResolvedValue({ message: { requires_outlet_selection: true, available_outlets: outlets } });
  mountCashierGuard();
  const till = await screen.findByRole('button', { name: 'Till A (UGX)' });
  expect(usePOSStore.getState().isInitializing).toBe(true);

  mockOutletReads();
  const full = 'ury.ury_pos.api.getPosProfileFull';
  const unavailable = Object.assign(new Error(message), { httpStatus: 503 });
  const user = userEvent.setup();
  client.call.get.mockRejectedValueOnce(unavailable);
  await user.click(till);
  expect(client.call.post).toHaveBeenCalledWith('ury.ury_pos.outlet_context.set_active_outlet', { pos_profile: 'Till A' });
  expect(client.call.get).toHaveBeenCalledWith(full, { pos_profile: 'Till A' });
  const retry = await screen.findByRole('button', { name: 'Retry' });
  expect(retry).toBeEnabled();
  expect(screen.getByRole('alert')).toHaveTextContent(expectedAlert);
  expect(usePOSStore.getState().isInitializing).toBe(false);

  const outletList = deferred<{ message: [] }>();
  const read = client.call.get.getMockImplementation()!;
  await client.call.get.withImplementation(async (method, params) => {
    if (method === full) throw unavailable;
    if (method.endsWith('.get_available_outlets')) return outletList.promise;
    return read(method, params);
  }, async () => {
    await user.click(retry);
    // The profile error is visible again while the rest of the same retry is pending.
    expect(await screen.findByRole('button', { name: 'Retry' })).toBeDisabled();
    await act(async () => outletList.resolve({ message: [] }));
  });
  const nextRetry = screen.getByRole('button', { name: 'Retry' });
  await vi.waitFor(() => expect(nextRetry).toBeEnabled());
  expect(screen.getByRole('alert')).toHaveTextContent(expectedAlert);

  client.call.get.mockClear();
  await user.click(nextRetry);
  expect(await screen.findByText('Cashier workspace')).toBeVisible();
  expect(client.call.get).toHaveBeenCalledWith(full, { pos_profile: 'Till A' });
  expect(useRootStore.getState().posProfile?.name).toBe('Till A');
  await vi.waitFor(() => expect(usePOSStore.getState()).toMatchObject({ isInitializing: false, error: null }));
  expect.soft(usePOSStore.getState().switchError).toBeNull();
  expect(screen.queryByRole('alert')).toBeNull();
});

test.each(['before', 'after'])('a category failure %s initialization settles preserves the profile Retry message', async timing => {
  const outlets = ['Till A', 'Till B'].map(name => ({
    ...selection(name), has_open_shift: false, open_entry: null,
  }));
  client.call.get.mockResolvedValue({ message: { requires_outlet_selection: true, available_outlets: outlets } });
  mountCashierGuard();
  const till = await screen.findByRole('button', { name: 'Till A (UGX)' });
  mockOutletReads();
  const unavailable = Object.assign(new Error('Service Unavailable'), { httpStatus: 503 });
  client.call.get.mockRejectedValueOnce(unavailable);
  const user = userEvent.setup();
  await user.click(till);
  const retry = await screen.findByRole('button', { name: 'Retry' });

  const categories = deferred<never>();
  const outletList = deferred<{ message: [] }>();
  let holdCategoryRead = true;
  const read = client.call.get.getMockImplementation()!;
  client.call.get.mockImplementation(async (method, params) => {
    if (method.endsWith('.getPosProfileFull')) throw unavailable;
    if (method.endsWith('.get_available_outlets')) return outletList.promise;
    if (holdCategoryRead && method.endsWith('.getMenuCourses')) return categories.promise;
    return read(method, params);
  });
  // An independent read can outlive Retry. Let the startup category read succeed in that case.
  let independentRead: Promise<unknown> | undefined;
  if (timing === 'after') {
    independentRead = usePOSStore.getState().fetchCategories().catch(error => error);
    holdCategoryRead = false;
  }
  await user.click(retry);
  expect(await screen.findByRole('button', { name: 'Retry' })).toBeDisabled();
  expect(screen.getByRole('alert')).toHaveTextContent('Service Unavailable');
  const categoryError = new Error('Categories unavailable');
  if (timing === 'before') {
    await act(async () => categories.reject(categoryError));
    expect.soft(screen.getByRole('alert')).toHaveTextContent('Service Unavailable');
  }
  await act(async () => outletList.resolve({ message: [] }));
  await vi.waitFor(() => expect(screen.getByRole('button', { name: 'Retry' })).toBeEnabled());
  if (independentRead) {
    await act(async () => {
      categories.reject(categoryError);
      expect(await independentRead).toBe(categoryError);
    });
  }
  expect(screen.getByRole('alert')).toHaveTextContent('Service Unavailable');
});

test('an offline-disabled till keeps its matching startup Cash tender when a scoped retry would return 503', async () => {
  const openingKey = `ury_offline_opening:${cashier}`;
  sessionStorage.setItem(openingKey, 'previous offline opening');
  const method = 'ury.ury_pos.api.getModeOfPayment';
  client.call.get.mockImplementation(async (rpc, params) => {
    if (rpc.endsWith('.getPosProfile')) return { message: selection('Till A') };
    if (rpc.endsWith('.getPosProfileFull')) return { message: { ...profile('Till A'), ury_offline_capture: 0 } };
    if (rpc === method) {
      if (params?.include_profile) return { message: { pos_profile: 'Till A', modes: [{ mode_of_payment: 'Cash' }] } };
      throw Object.assign(new Error('Service Unavailable'), { httpStatus: 503 });
    }
    return { message: [] };
  });

  await usePOSStore.getState().initializeApp();
  expect(sessionStorage.getItem(openingKey)).toBeNull();
  expect(usePOSStore.getState().posProfile?.name).toBe('Till A');
  expect(usePOSStore.getState().paymentModes).toEqual(['Cash']);
  expect(JSON.parse(sessionStorage.getItem(`payment_modes:${cashier}`)!)).toEqual(['Cash']);
  expect(client.call.get).toHaveBeenCalledWith(method, { include_profile: 1 });
  expect(client.call.get).not.toHaveBeenCalledWith(method, { pos_profile: 'Till A' });
});

test.each(['switch', 'logout'])('a pending payment read cannot repopulate tenders after %s', async action => {
  mockOutletReads();
  await usePOSStore.getState().switchOutlet('Till A');
  const detailsKey = `payment_mode_details:${cashier}`;
  sessionStorage.removeItem(detailsKey);
  const old = deferred<{ message: { mode_of_payment: string }[] }>();
  client.call.get.mockImplementationOnce(() => old.promise);
  const read = usePOSStore.getState().fetchPaymentModes();
  if (action === 'switch') await usePOSStore.getState().switchOutlet('Till B');
  else await logout();

  old.resolve({ message: [{ mode_of_payment: 'Stale tender' }] });
  await read;
  expect(usePOSStore.getState().paymentModes).not.toContain('Stale tender');
  expect(JSON.parse(sessionStorage.getItem(detailsKey) ?? 'null')).toEqual(
    action === 'switch' ? [{ mode_of_payment: 'Till B Card' }] : null,
  );
});

test('withdrawing the profile invalidates saved and pending tenders before a cross-tab reload', async () => {
  const changeOnServer = mockOutletReads();
  await usePOSStore.getState().switchOutlet('Till A');
  const namesKey = `payment_modes:${cashier}`;
  const detailsKey = `payment_mode_details:${cashier}`;
  sessionStorage.removeItem(detailsKey);
  const old = deferred<{ message: { mode_of_payment: string }[] }>();
  client.call.get.mockImplementationOnce(() => old.promise);
  const read = usePOSStore.getState().fetchPaymentModes();
  await withdrawTillA();
  expect(sessionStorage.getItem(`posProfile:${cashier}`)).toBeNull();
  expect.soft(sessionStorage.getItem(namesKey)).toBeNull();
  old.resolve({ message: [{ mode_of_payment: 'Till A Cash' }] });
  await read;
  expect.soft(sessionStorage.getItem(detailsKey)).toBeNull();
  expect.soft(usePOSStore.getState().paymentModes).toEqual([]);

  changeOnServer('Till B');
  usePOSStore.setState(usePOSStore.getInitialState());
  await usePOSStore.getState().initializeApp();
  expect(usePOSStore.getState().posProfile?.name).toBe('Till B');
  expect(usePOSStore.getState().paymentModes).toEqual(['Till B Card']);
  expect(JSON.parse(sessionStorage.getItem(detailsKey)!)).toEqual([{ mode_of_payment: 'Till B Card' }]);
});

test.each([null, 'Till A'])('ignores payment data with outlet owner %s on confirmed Till B', async tag => {
  mockOutletReads();
  await usePOSStore.getState().switchOutlet('Till B');
  const ownerKey = `payment_modes_outlet:${cashier}`;
  if (tag) sessionStorage.setItem(ownerKey, tag);
  else sessionStorage.removeItem(ownerKey);
  sessionStorage.setItem(`payment_modes:${cashier}`, '["Till A Cash"]');
  sessionStorage.setItem(`payment_mode_details:${cashier}`, '[{"mode_of_payment":"Till A Cash"}]');
  await usePOSStore.getState().fetchPaymentModes();
  expect(usePOSStore.getState().paymentModes).toEqual(['Till B Card']);
  expect(sessionStorage.getItem(ownerKey)).toBe('Till B');
});

test('repeated failed selections preserve the draft until its owning outlet is confirmed again', async () => {
  mockOutletReads();
  await usePOSStore.getState().switchOutlet('Till A');
  usePOSStore.setState({ activeOrders: [draftTea] });
  await withdrawTillA();
  for (let attempt = 0; attempt < 2; attempt++) {
    client.call.post.mockRejectedValueOnce(new Error('Switch failed'));
    vi.mocked(fetch).mockResolvedValueOnce(new Response(null, { status: 503 }));
    await expect(usePOSStore.getState().switchOutlet('Till A')).rejects.toThrow('Switch failed');
    expect(usePOSStore.getState().activeOrders).toEqual([draftTea]);
  }
  await usePOSStore.getState().switchOutlet('Till A');
  expect(usePOSStore.getState().activeOrders).toEqual([draftTea]);
});

test('the recovery picker confirms discarding only when the target differs from the draft owner', async () => {
  mockOutletReads();
  await usePOSStore.getState().switchOutlet('Till A');
  usePOSStore.setState({ activeOrders: [draftTea] });
  await withdrawTillA();
  const outlets = ['Till A', 'Till B'].map(name => ({
    ...selection(name), has_open_shift: false, open_entry: null,
  }));
  const user = userEvent.setup();
  const view = render(createElement(OutletPickerDialog, { open: true, mandatory: true, outlets, onOpenChange: vi.fn() }));
  try {
    client.call.post.mockClear();
    await user.click(screen.getByRole('button', { name: 'Till B (UGX)' }));
    expect(screen.getByRole('button', { name: 'Discard & Switch' })).toBeVisible();
    expect(client.call.post).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(usePOSStore.getState().activeOrders).toEqual([draftTea]);

    await user.click(screen.getByRole('button', { name: 'Till A (UGX)' }));
    await vi.waitFor(() => expect(usePOSStore.getState().posProfile?.name).toBe('Till A'));
    expect(usePOSStore.getState().activeOrders).toEqual([draftTea]);
    await act(withdrawTillA);
    await user.click(screen.getByRole('button', { name: 'Till B (UGX)' }));
    await user.click(screen.getByRole('button', { name: 'Discard & Switch' }));
    await vi.waitFor(() => expect(usePOSStore.getState().posProfile?.name).toBe('Till B'));
    expect(usePOSStore.getState().activeOrders).toEqual([]);
  } finally {
    view.unmount();
  }
});

test('a confirmed switch clears both payment caches and in-memory tenders before loading the new till', async () => {
  mockOutletReads();
  await usePOSStore.getState().switchOutlet('Till A');
  const namesKey = `payment_modes:${cashier}`;
  const detailsKey = `payment_mode_details:${cashier}`;
  expect(JSON.parse(sessionStorage.getItem(namesKey)!)).toEqual(['Till A Cash']);
  expect(JSON.parse(sessionStorage.getItem(detailsKey)!)).toEqual([{ mode_of_payment: 'Till A Cash' }]);

  const readB = deferred<{ message: ReturnType<typeof profile> }>();
  client.call.get.mockImplementationOnce(() => readB.promise);
  const switching = usePOSStore.getState().switchOutlet('Till B');
  try {
    await vi.waitFor(() => expect(client.call.get).toHaveBeenCalledWith(
      'ury.ury_pos.api.getPosProfileFull', { pos_profile: 'Till B' },
    ));
    expect.soft(sessionStorage.getItem(namesKey)).toBeNull();
    expect.soft(sessionStorage.getItem(detailsKey)).toBeNull();
    expect.soft(usePOSStore.getState().paymentModes).toEqual([]);
    expect.soft(usePOSStore.getState().paymentModeDetails).toEqual({});
  } finally {
    readB.resolve({ message: profile('Till B') });
    await switching;
  }
  expect(usePOSStore.getState().paymentModes).toEqual(['Till B Card']);
  expect(Object.keys(usePOSStore.getState().paymentModeDetails)).toEqual(['Till B Card']);
  expect(JSON.parse(sessionStorage.getItem(namesKey)!)).toEqual(['Till B Card']);
  expect(JSON.parse(sessionStorage.getItem(detailsKey)!)).toEqual([{ mode_of_payment: 'Till B Card' }]);
});

test('a forced scoped refresh supersedes a pending ordinary read of the same outlet', async () => {
  mockOutletReads();
  await usePOSStore.getState().switchOutlet('Till B');
  const scope = selection('Till B');
  let release!: () => void;
  client.call.get.mockImplementationOnce(async () => {
    await new Promise<void>(resolve => { release = resolve; });
    return { message: { ...scope, floor_idle_signout_seconds: 30 } };
  });
  const ordinary = usePOSStore.getState().fetchPosProfile(false);
  await vi.waitFor(() => expect(release).toBeTypeOf('function'));

  client.call.post.mockResolvedValueOnce({ message: { ...scope, floor_idle_signout_seconds: 90 } });
  const fetchProfile = vi.fn(usePOSStore.getState().fetchPosProfile);
  usePOSStore.setState({ fetchPosProfile: fetchProfile });
  const forced = useRootStore.getState().fetchPosProfile(true);
  try {
    await vi.waitFor(() => expect(fetchProfile).toHaveBeenCalledWith(true));
  } finally {
    release();
    await Promise.all([ordinary, forced]);
  }
  for (const result of [useRootStore.getState().posProfile, usePOSStore.getState().posProfile,
    JSON.parse(sessionStorage.getItem(`posProfile:${cashier}`)!),
  ]) {
    expect(result).toMatchObject({ name: 'Till B', floor_idle_signout_seconds: 90 });
  }
  expect(client.call.post).toHaveBeenCalledWith('ury.ury_pos.api.getPosProfile', { pos_profile: 'Till B' });
});

test('a forced refresh reads current limited fields for the confirmed outlet', async () => {
  mockOutletReads('Till B');
  client.call.post.mockResolvedValueOnce({ message: { ...selection('Till B'), floor_idle_signout_seconds: 30 } });
  await usePOSStore.getState().switchOutlet('Till B');
  expect(usePOSStore.getState().posProfile?.floor_idle_signout_seconds).toBe(30);
  const live = { ...selection('Till B'), floor_idle_signout_seconds: 90 };
  client.call.post.mockImplementation(async (method, params) => {
    expect(method).toBe('ury.ury_pos.api.getPosProfile');
    expect(params).toEqual({ pos_profile: 'Till B' });
    return { message: live };
  });
  await useRootStore.getState().fetchPosProfile(true);
  for (const result of [useRootStore.getState().posProfile, usePOSStore.getState().posProfile,
    JSON.parse(sessionStorage.getItem(`posProfile:${cashier}`)!),
  ]) {
    expect(result).toMatchObject({ name: 'Till B', floor_idle_signout_seconds: 90 });
  }
});

test('v16 revalidates the current user cache without an identity request', async () => {
  session.user = trainee;
  sessionStorage.setItem(`posProfile:${trainee}`, JSON.stringify(profiles[trainee]));
  await usePOSStore.getState().fetchPosProfile();
  expect(usePOSStore.getState().posProfile?.name).toBe('Primary Training Till');
  expect(client.call.get).toHaveBeenCalledWith('ury.ury_pos.api.getPosProfileFull', { pos_profile: 'Primary Training Till' });
  expect(client.auth.getLoggedInUser).not.toHaveBeenCalled();
});

test.each([null, 'Guest'])('an unidentified session (%s) does not cache a POS profile', async (user) => {
  session.user = user;
  await usePOSStore.getState().fetchPosProfile();

  expect(sessionStorage.length).toBe(0);
});

test('access checks use the current session profile rather than the previous user cache', async () => {
  session.user = trainee;
  sessionStorage.setItem('posProfile', JSON.stringify(profiles[cashier]));
  sessionStorage.setItem(`posProfile:${cashier}`, JSON.stringify(profiles[cashier]));

  await useRootStore.getState().fetchPosProfile();

  expect(useRootStore.getState().posProfile?.name).toBe('Primary Training Till');
  expect(sessionStorage.getItem('posProfile')).toBeNull();
});

test('access checks reuse the current user cache', async () => {
  session.user = trainee;
  sessionStorage.setItem('posProfile', 'stale legacy entry');
  sessionStorage.setItem(`posProfile:${trainee}`, JSON.stringify(profiles[trainee]));
  client.call.get.mockRejectedValue(new Error('Profile request should not be needed'));

  await useRootStore.getState().fetchPosProfile();

  expect(useRootStore.getState().posProfile?.name).toBe('Primary Training Till');
  expect(useRootStore.getState().error).toBeNull();
  expect(sessionStorage.getItem('posProfile')).toBeNull();
  expect(client.auth.getLoggedInUser).not.toHaveBeenCalled();
});

test('a forced access recheck updates only the current user profile cache', async () => {
  session.user = trainee;
  sessionStorage.setItem(`posProfile:${cashier}`, JSON.stringify(profiles[cashier]));
  sessionStorage.setItem(`posProfile:${trainee}`, JSON.stringify(profile('Old Training Till')));

  await useRootStore.getState().fetchPosProfile(true);

  expect(JSON.parse(sessionStorage.getItem(`posProfile:${trainee}`)!)).toMatchObject({
    name: 'Primary Training Till',
  });
  expect(JSON.parse(sessionStorage.getItem(`posProfile:${cashier}`)!)).toMatchObject({
    name: 'Primary POS',
  });
});

test('profile-specific payment modes switch with the session', async () => {
  await usePOSStore.getState().fetchPaymentModes();
  expect(usePOSStore.getState().paymentModes).toEqual(['Cash']);
  session.user = trainee;

  await usePOSStore.getState().fetchPaymentModes();

  expect(usePOSStore.getState().paymentModes).toEqual(['Training Cash']);
  expect(sessionStorage.getItem('payment_modes')).toBeNull();
  expect(JSON.parse(sessionStorage.getItem(`payment_modes:${trainee}`)!)).toEqual(['Training Cash']);
});

test('legacy payment modes are ignored', async () => {
  session.user = trainee;
  sessionStorage.setItem('payment_modes', '["Cash"]');
  await usePOSStore.getState().fetchPaymentModes();

  expect(usePOSStore.getState().paymentModes).toEqual(['Training Cash']);
  expect(sessionStorage.getItem('payment_modes')).toBeNull();
});

test('matching user and outlet payment modes are reused', async () => {
  await usePOSStore.getState().fetchPosProfile();
  sessionStorage.setItem(`payment_modes_outlet:${cashier}`, 'Primary POS');
  sessionStorage.setItem('payment_modes', '["stale legacy entry"]');
  sessionStorage.setItem(`payment_modes:${cashier}`, '["Cash"]');
  client.call.get.mockRejectedValue(new Error('Payment modes request should not be needed'));

  await usePOSStore.getState().fetchPaymentModes();

  expect(usePOSStore.getState().paymentModes).toEqual(['Cash']);
  expect(sessionStorage.getItem('payment_modes')).toBeNull();
  expect(client.auth.getLoggedInUser).not.toHaveBeenCalled();
});

test.each([
  ['fetchCustomerGroups', 'customerGroups', 'Primary Customer Group'],
  ['fetchTerritories', 'territories', 'Primary Territory'],
] as const)('%s reuses its cookie-owned cache without an identity request', async (fetch, field, value) => {
  sessionStorage.setItem(`${field}:${cashier}`, JSON.stringify([value]));
  sessionStorage.setItem(field, '["stale legacy entry"]');
  client.db.getDocList.mockRejectedValue(new Error('Cached list must not need HTTP'));

  await usePOSStore.getState()[fetch]();

  expect(usePOSStore.getState()[field]).toEqual([value]);
  expect(sessionStorage.getItem(field)).toBeNull();
  expect(client.auth.getLoggedInUser).not.toHaveBeenCalled();
});

test.each([cashier, 'Guest', null, ''])(
  'building a user cache key for %s never mutates storage', (user) => {
    sessionStorage.setItem('posProfile', 'legacy');
    sessionStorage.setItem(`posProfile:${cashier}`, 'owned');
    sessionStorage.setItem('other-app', 'keep');

    expect(getUserSessionStorageKey('posProfile', user)).toBe(
      user && user !== 'Guest' ? `posProfile:${user}` : null,
    );
    expect(Object.fromEntries(Object.entries(sessionStorage))).toEqual({
      posProfile: 'legacy', [`posProfile:${cashier}`]: 'owned', 'other-app': 'keep',
    });
  },
);

test.each([
  ['fetchCustomerGroups', 'customerGroups', 'Customer Group'],
  ['fetchTerritories', 'territories', 'Territory'],
] as const)('%s does not reuse another user permission-filtered list', async (fetch, field, doctype) => {
  await usePOSStore.getState()[fetch]();
  session.user = trainee;
  await usePOSStore.getState()[fetch]();

  expect(usePOSStore.getState()[field]).toEqual([`Training ${doctype}`]);
  expect(sessionStorage.getItem(field)).toBeNull();
  expect(JSON.parse(sessionStorage.getItem(`${field}:${trainee}`)!)).toEqual([`Training ${doctype}`]);
});

test('site-wide menu categories remain shared across users', async () => {
  await usePOSStore.getState().fetchCategories();
  session.user = trainee;
  client.call.get.mockRejectedValue(new Error('Shared categories should be cached'));
  await usePOSStore.getState().fetchCategories();

  expect(usePOSStore.getState().categories).toEqual([{ name: 'Drinks', label: 'Drinks' }]);
  expect(sessionStorage.getItem('menuCategories')).not.toBeNull();
});

test('paid order listing takes the limit from the current session cache', async () => {
  session.user = trainee;
  sessionStorage.setItem('posProfile', JSON.stringify(profiles[cashier]));
  sessionStorage.setItem(`posProfile:${trainee}`, JSON.stringify(profiles[trainee]));

  await useRootStore.getState().fetchOrders();

  expect(useRootStore.getState().orders[0]?.name).toBe('paid-limit-3');
  expect(sessionStorage.getItem('posProfile')).toBeNull();
  expect(client.auth.getLoggedInUser).not.toHaveBeenCalled();
});

test('bill merge candidates take their branch from the current session cache', async () => {
  session.user = trainee;
  sessionStorage.setItem('posProfile', JSON.stringify(profiles[cashier]));
  sessionStorage.setItem(`posProfile:${trainee}`, JSON.stringify(profiles[trainee]));

  const result = await getMergeBillCandidates({ primaryInvoice: 'INV-1', linkedSecondaries: [] });

  expect(result.data[0]?.name).toBe('invoice-Primary Training');
  expect(sessionStorage.getItem('posProfile')).toBeNull();
  expect(client.auth.getLoggedInUser).not.toHaveBeenCalled();
});

test('logout removes all user-scoped application caches but preserves unrelated storage', async () => {
  for (const user of [cashier, trainee]) {
    for (const key of ['posProfile', 'payment_modes', 'payment_mode_details', 'payment_modes_outlet', 'customerGroups', 'territories']) {
      sessionStorage.setItem(`${key}:${user}`, 'cached');
    }
  }
  sessionStorage.setItem('posProfile', 'legacy');
  sessionStorage.setItem('menuCategories', 'shared');
  sessionStorage.setItem('other-app', 'keep');
  localStorage.setItem('userAuth', 'cached');
  localStorage.setItem('other-app', 'keep');

  await logout();

  expect(Object.keys(sessionStorage)).toEqual(['other-app']);
  expect(Object.keys(localStorage)).toEqual(['other-app']);
});

test('failed logout leaves storage intact', async () => {
  sessionStorage.setItem(`posProfile:${cashier}`, 'cached');
  client.auth.logout.mockRejectedValue(new Error('Offline'));

  await logout().catch(() => undefined);

  expect(sessionStorage.getItem(`posProfile:${cashier}`)).toBe('cached');
});

test('profile-only readers cannot obtain an unowned legacy key when the cookie is missing or Guest', async () => {
  const { sessionStorageKey } = await import('../../packages/core/src/storage');
  for (const identity of [null, 'Guest']) {
    session.user = identity;
    sessionStorage.setItem('posProfile', JSON.stringify({ branch: 'Prior branch' }));
    expect(sessionStorageKey('posProfile')).toBeNull();
  }
});

test('discards in-flight Outstanding rows across a cookie handoff', async () => {
  let finish!: (v: unknown) => void;
  client.call.get.mockImplementation(async (method, args) => {
    if (method.endsWith('.getBranch')) return { message: 'Branch A' };
    if (args?.doctype === 'POS Invoice') return new Promise(resolve => { finish = resolve; });
    if (args?.doctype === 'POS Invoice Item') return { message: [] };
    return { message: '2026-10-01 12:00:00' };
  });
  useRootStore.setState({ selectedStatus: 'Outstanding' });
  const pending = useRootStore.getState().fetchOrders();
  await vi.waitFor(() => expect(finish).toBeTypeOf('function'));
  session.user = trainee;
  finish({ message: [{ name: 'OLD', creation: '2026-10-01 11:00:00' }] });
  await pending;
  expect(useRootStore.getState().orders).toEqual([]);
  expect(useRootStore.getState().orderLoading).toBe(false);
});

test('selection reports refused item reads and never retains previously loaded lines', async () => {
  useRootStore.setState({ selectedOrderItems: [{ name: 'previous' } as never] });
  client.call.get.mockRejectedValue({ httpStatus: 403 });
  expect(await useRootStore.getState().selectOrder({ name: 'DENIED' } as never)).toBe(false);
  expect(useRootStore.getState().selectedOrderError).toBeTruthy();
  expect(useRootStore.getState().selectedOrderItems).toEqual([]);
});

test('a failed branch-B primary list clears branch-A Outstanding rows for the same owner', async () => {
  let branch = 'A';
  client.call.get.mockImplementation(async (method, args) => {
    if (method.endsWith('.getBranch')) return { message: branch };
    if (branch === 'B') throw new Error('Denied');
    if (args?.doctype === 'POS Invoice') return { message: [{ name: 'A-1', creation: '2026-10-01 11:00:00' }] };
    if (args?.doctype === 'POS Invoice Item') return { message: [] };
    return { message: '2026-10-01 12:00:00' };
  });
  useRootStore.setState({ selectedStatus: 'Outstanding' });
  await useRootStore.getState().fetchOrders();
  expect(useRootStore.getState().orders[0]?.name).toBe('A-1');
  branch = 'B'; await useRootStore.getState().fetchOrders();
  expect(useRootStore.getState().orders).toEqual([]); expect(useRootStore.getState().error).toBeTruthy();
});

test('the first Outstanding page preserves an acknowledged Register selection in flight for its cashier', async () => {
  const invoice = { name: 'ACK', branch: 'Primary', creation: '2026-10-01 11:00:00' };
  useRootStore.setState({ ordersOwner: null, ordersBranch: null, selectedStatus: 'Outstanding' });
  let finish!: (v: unknown) => void;
  client.call.get.mockImplementation(async (method, args) => {
    if (method.endsWith('.getPosInvoiceItems')) return new Promise(resolve => { finish = resolve; });
    if (method.endsWith('.get_split_group')) return { message: { invoices: [] } };
    if (method.endsWith('.getBranch')) return { message: 'Primary' };
    if (args?.doctype === 'POS Invoice') return { message: [invoice] };
    return { message: [] };
  });
  const selection = useRootStore.getState().selectOrder(invoice as never);
  await useRootStore.getState().fetchOrders();
  finish({ message: [[{ name: 'ACK-LINE' }], []] });
  expect(await selection).toBe(true);
  expect(useRootStore.getState().selectedOrderItems[0]?.name).toBe('ACK-LINE');
});
