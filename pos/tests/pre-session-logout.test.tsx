import { testLocks } from './offline-locks';
import { MemoryRouter } from 'react-router-dom';
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import * as logoutStore from '../src/lib/logout-store';
import { hasFloorLogoutFailureMarker } from '../src/lib/floor-session';
import { showToast } from '@ury/ui';
import { initI18n } from '../src/i18n';
import { checkPOSOpening, validatePOSClose } from '../src/lib/pos-opening-api';
import { getChecklist } from '../src/lib/checklist-api';
import POSOpeningProvider from '../src/components/POSOpeningProvider';

const state = vi.hoisted(() => ({
  user: { name: 'cashier@example.com', roles: ['URY Cashier'] },
  profile: { name: 'POS-1', company: 'Test Co', custom_daily_pos_close: 1 },
  paymentModes: [],
}));
vi.mock('../src/store/root-store', () => ({ useRootStore: () => ({ user: state.user }) }));
vi.mock('../src/store/pos-store', () => ({ usePOSStore: () => ({
  posProfile: state.profile, showVoluntaryClosing: false, paymentModes: state.paymentModes,
}) }));
vi.mock('../src/lib/pos-opening-api', async (importOriginal) => ({
  ...await importOriginal<typeof import('../src/lib/pos-opening-api')>(),
  checkPOSOpening: vi.fn(), validatePOSClose: vi.fn(),
}));
vi.mock('../src/lib/checklist-api', () => ({ getChecklist: vi.fn() }));
vi.mock('../src/lib/pos-closing-api', async (importOriginal) => ({
  ...await importOriginal<typeof import('../src/lib/pos-closing-api')>(),
  getOpenPosOpeningEntries: async () => [],
}));

const opening = {
  name: 'OPEN-1', company: 'Test Co', pos_profile: 'POS-1',
  period_start_date: '2026-10-11 08:00:00',
};
const checklist = {
  items: [{ item_label: 'Count float', is_mandatory: true }], blockedBy: null,
  logName: 'LOG-1', logStatus: 'Pending',
};
let container: HTMLDivElement;
let root: Root;
let location: { href: string; origin: string; replace: ReturnType<typeof vi.fn> };
let request: ReturnType<typeof vi.fn>;

beforeEach(async () => {
  vi.stubGlobal('navigator', { onLine: true, locks: testLocks() });
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.clearAllMocks();
  await initI18n('en');
  location = { href: '/pos/orders', origin: window.location.origin, replace: vi.fn() };
  const browserWindow = window;
  vi.stubGlobal('window', new Proxy(browserWindow, {
    get(target, key) {
      if (key === 'location') return location;
      if (key === 'csrf_token') return 'fixture-csrf';
      return Reflect.get(target, key, target);
    },
  }));
  document.cookie = 'user_id=' + encodeURIComponent(state.user.name) + '; Path=/';
  request = vi.fn().mockResolvedValue(new Response());
  vi.stubGlobal('fetch', request);
  vi.spyOn((await import('../../packages/core/src/frappe/client')).auth, 'logout').mockImplementation(async () => { const response = await request(); if (!response.ok) throw Error('Logout refused'); });
  localStorage.clear();
  sessionStorage.clear();
  localStorage.setItem('posOrderTabsData', 'cart');
  localStorage.setItem('posOrderTabsData:cashier@example.com', 'cashier cart');
  localStorage.setItem('ury_active_branch_id', 'Branch A');
  localStorage.setItem('deskPreference', 'keep');
  localStorage.setItem('ury_language', 'en');
  localStorage.setItem('ury_device_credential', 'keep');
  sessionStorage.setItem('posProfile', 'POS-1');
  sessionStorage.setItem('ury.setup.configureState', 'setup');
  sessionStorage.setItem('deskSession', 'keep');
  vi.mocked(checkPOSOpening).mockResolvedValue({ message: [opening] });
  vi.mocked(validatePOSClose).mockResolvedValue({ message: 'Success' });
  vi.mocked(getChecklist).mockResolvedValue(checklist);
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
  document.cookie = 'user_id=; Max-Age=0; path=/';
  localStorage.clear();
  sessionStorage.clear();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

async function render() {
  await act(async () => root.render(<MemoryRouter initialEntries={['/orders']}><POSOpeningProvider><main>POS workspace</main></POSOpeningProvider></MemoryRouter>));
}

function button(label: string): HTMLButtonElement {
  const found = Array.from(container.querySelectorAll('button')).find((node) => node.textContent === label);
  expect(found, `${label} must be available on this pre-session gate`).toBeDefined();
  return found!;
}

async function logout() {
  await act(async () => button('Logout').click());
  expect(request).toHaveBeenCalledTimes(1);
  expect(location.replace).toHaveBeenCalledWith('/login?redirect-to=/pos&signed-out=1');
}

describe('pre-session logout', () => {
  it('renders Logout on the opening checklist and uses shared CSRF logout and named storage cleanup', async () => {
    location.href = '/pos/orders?invoice=PRIVATE-BILL';
    await render();
    expect(container.textContent).toContain('Opening Checklist');
    expect(container.textContent).toContain('Start Checklist');
    expect(container.textContent).not.toContain('POS workspace');
    await logout();
    const [url, init] = request.mock.calls[0];
    expect(url).toBe('/api/method/logout');
    const headers = new Headers(init.headers);
    expect(headers.get('X-URY-Floor-User')).toBe(state.user.name);
    expect(headers.get('X-Frappe-CSRF-Token')).toBe('fixture-csrf');
    for (const key of ['posOrderTabsData', 'posOrderTabsData:cashier@example.com', 'ury_active_branch_id']) {
      expect(localStorage.getItem(key)).toBeNull();
    }
    for (const key of ['posProfile', 'ury.setup.configureState']) {
      expect(sessionStorage.getItem(key)).toBeNull();
    }
    expect(localStorage.getItem('deskPreference')).toBe('keep');
    expect(localStorage.getItem('ury_language')).toBe('en');
    expect(localStorage.getItem('ury_device_credential')).toBe('keep');
    expect(sessionStorage.getItem('deskSession')).toBe('keep');
    expect(button('Logout').disabled).toBe(true);
    await act(async () => button('Logout').click());
    expect(request).toHaveBeenCalledTimes(1);
  });

  it.each(['desk@example.com', 'Guest', null])('locks locally when the live cashier becomes %s', async live => {
    await render();
    document.cookie = live ? 'user_id=' + encodeURIComponent(live) + '; Path=/' : 'user_id=; Max-Age=0; Path=/';
    await act(async () => button('Logout').click());
    expect(request).not.toHaveBeenCalled();
    expect(location.replace).toHaveBeenCalledWith('/pos');
    expect(hasFloorLogoutFailureMarker()).toBe(false);
  });

  it.each(['HTTP', 'network'])('keeps storage and allows retry after %s logout failure', async (failure) => {
    // The durable read succeeds; this fixture persists generations in local storage.
    vi.spyOn(logoutStore, 'readGeneration').mockResolvedValue(undefined);
    const toast = vi.spyOn(showToast, 'error');
    await render();
    if (failure === 'HTTP') request.mockResolvedValueOnce(new Response(null, { status: 403 }));
    else request.mockRejectedValueOnce(new Error('Offline'));
    document.cookie = 'user_id=cashier%40example.com; path=/';
    const localBefore = { ...localStorage };
    const sessionBefore = { ...sessionStorage };
    await act(async () => button('Logout').click());
    expect(location.href).toBe('/pos/orders');
    expect({ ...localStorage }).toEqual({
      ...localBefore, ury_floor_logout_failed: state.user.name, ury_floor_generation: expect.any(String),
    });
    expect({ ...sessionStorage }).toEqual({
      ...sessionBefore,
      ury_floor_observed_generation: JSON.stringify({ tabId: window.name, generation: localStorage.getItem('ury_floor_generation') }),
    });
    const failedTab = Object.entries(sessionStorage);
    sessionStorage.clear(); // A new tab has no copy of the failed tab's session storage.
    expect(hasFloorLogoutFailureMarker()).toBe(true);
    // Retry from the original control with the failed tab's own state.
    for (const [key, value] of failedTab) sessionStorage.setItem(key, value);
    expect(toast).toHaveBeenCalledWith('Failed to logout. Please try again.');
    expect(button('Logout').disabled).toBe(false);
    await act(async () => button('Logout').click());
    expect(request).toHaveBeenCalledTimes(2);
    expect(hasFloorLogoutFailureMarker()).toBe(false);
    expect(location.replace).toHaveBeenCalledWith('/login?redirect-to=/pos&signed-out=1');
  });

  it('ignores double clicks and keeps storage until logout is confirmed', async () => {
    let complete!: (value: Response) => void;
    request.mockReturnValue(new Promise((resolve) => { complete = resolve; }));
    await render();
    await act(async () => {
      button('Logout').click();
      button('Logout').click();
    });
    expect(request).toHaveBeenCalledTimes(1);
    expect(button('Logout').disabled).toBe(true);
    expect(localStorage.getItem('posOrderTabsData')).toBe('cart');
    expect(location.href).toBe('/pos/orders');
    expect(hasFloorLogoutFailureMarker()).toBe(true);
    await act(async () => complete(new Response()));
    expect(hasFloorLogoutFailureMarker()).toBe(false);
    expect(location.replace).toHaveBeenCalledWith('/login?redirect-to=/pos&signed-out=1');
  });

  it('preserves checked items and remarks when logout fails', async () => {
    await render();
    await act(async () => button('Start Checklist').click());
    await act(async () => container.querySelector<HTMLInputElement>('input[type="radio"]')!.click());
    const remarks = container.querySelector<HTMLInputElement>('input[type="text"]')!;
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(remarks, 'Float counted');
      remarks.dispatchEvent(new Event('input', { bubbles: true }));
    });
    request.mockRejectedValueOnce(new Error('Offline'));
    await act(async () => button('Logout').click());
    expect(container.querySelector<HTMLInputElement>('input[type="radio"]')!.checked).toBe(true);
    expect(container.querySelector<HTMLInputElement>('input[type="text"]')!.value).toBe('Float counted');
  });

  it('allows logout while the opening checklist cannot load', async () => {
    vi.mocked(getChecklist).mockRejectedValue(new Error('Checklist unavailable'));
    await render();
    expect(container.textContent).toContain('Opening Checklist');
    expect(container.textContent).toContain('Checklist unavailable');
    await logout();
  });

  it('allows logout while opening status is still loading', async () => {
    vi.mocked(checkPOSOpening).mockReturnValue(new Promise(() => {}));
    await render();
    expect(container.textContent).toContain('Checking POS status');
    await logout();
  });

  it.each([
    ['permission denied', "You don't have permission to open a session. Contact your manager."],
    ['main cashier not open', 'Main cashier POS must be open'],
    ['generic error', 'Service unavailable'],
    ['cross-company open', 'Open Session Elsewhere'],
    ['daily close pending', "Yesterday's session was never closed"],
  ])('allows logout from the %s gate', async (gate, title) => {
    if (gate === 'cross-company open') {
      vi.mocked(checkPOSOpening).mockResolvedValue({ message: [{ ...opening, company: 'Other Co' }] });
    } else if (gate === 'daily close pending') {
      vi.mocked(getChecklist).mockResolvedValue({ ...checklist, logStatus: 'Complete' });
      vi.mocked(validatePOSClose).mockResolvedValue({ message: 'Failed' });
    } else {
      vi.mocked(checkPOSOpening).mockRejectedValue(new Error(title));
    }
    await render();
    expect(container.textContent).toContain(title);
    expect(container.textContent).not.toContain('POS workspace');
    await logout();
  });

  it('keeps Logout reachable inside the forced daily-close dialog', async () => {
    vi.mocked(getChecklist).mockResolvedValue({ ...checklist, logStatus: 'Complete' });
    vi.mocked(validatePOSClose).mockResolvedValue({ message: 'Failed', overdue_opening: opening.name });
    await render();
    await act(async () => button('Close Previous Session').click());
    expect(container.querySelector('[role="dialog"]')).not.toBeNull();
    expect(container.querySelector('[role="dialog"]')!.contains(button('Logout'))).toBe(true);
    await logout();
  });
});

it('clears named shared-till caches without erasing other apps on explicit cache clear', async () => {
  await (await import('../src/offline/cashier')).clearCashierStorage();
  expect(localStorage.getItem('posOrderTabsData')).toBeNull();
  expect(localStorage.getItem('deskPreference')).toBe('keep');
  expect(sessionStorage.getItem('deskSession')).toBe('keep');
  expect(request).not.toHaveBeenCalled();
});
