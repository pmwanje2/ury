import { existsSync } from 'node:fs';
import { resolve } from 'node:path';
import { createElement, act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, afterEach, describe, it, expect, vi } from 'vitest';
import { initI18n } from '../src/i18n';
import { floorFetch } from '@ury/core/floor-request';
import { showToast } from '@ury/ui';
import type { ComponentProps } from 'react';
import POS from '../src/pages/POS';
import Footer from '../src/components/Footer';
import App from '../src/App';

const state = vi.hoisted(() => ({ user: null as null | { name: string; roles: string[] } }));
const checkState = vi.hoisted(() => ({orderId:'CHECK',posProfile:{name:'POS',branch:'East'},selectOrder:vi.fn()}));
vi.mock('@ury/core/floor-request', async original => ({
  ...await original<typeof import('@ury/core/floor-request')>(), floorFetch:vi.fn(),
}));
vi.mock('../src/store/root-store', () => ({ useRootStore: Object.assign((selector?: Function) => {
  const store = { user: state.user, orderSearchQuery: '', setOrderSearchQuery: vi.fn() };
  return selector ? selector(store) : store;
}, {getState:() => checkState}) }));
vi.mock('../src/store/pos-store', () => ({ usePOSStore: Object.assign(
  () => ({ initializeApp:vi.fn(),posProfile:checkState.posProfile }), {getState:() => checkState}) }));
// Only outer providers/pages are replaced; routes and both navigation components are real.
vi.mock('../src/components/ScreenSizeProvider', () => ({ default: ({ children }: any) => children }));
vi.mock('../src/components/POSOpeningProvider', () => ({ default: ({ children }: any) => children }));
vi.mock('../src/components/AuthGuard', () => ({ default: ({ children }: any) => children }));
vi.mock('../src/components/AppLayout', async () => ({ default: (await import('react-router-dom')).Outlet }));
vi.mock('../src/components/KotAlertListener', () => ({ default: () => null }));
vi.mock('../src/pages/Orders', () => ({ default: () => createElement('div', {}, 'Settlement page') }));
vi.mock('../src/pages/Dashboard', () => ({ default: () => createElement('div', {}, 'Analytics page') }));
vi.mock('../src/pages/POS', () => ({ default: vi.fn(() => null) }));
vi.mock('../src/pages/Table', () => ({ default: () => null }));
vi.mock('../src/pages/Settings', () => ({ default: () => null }));
vi.mock('../src/captain/components/CaptainRouteGuard', () => ({ default: ({ children }: any) => children }));
vi.mock('../src/captain/pages/CaptainTables', () => ({ default: () => null }));
vi.mock('../src/captain/pages/CaptainOrder', () => ({ default: () => null }));

let root: Root;
let container: HTMLDivElement;
beforeEach(async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  await initI18n('en');
  container = document.createElement('div'); document.body.appendChild(container);
  root = createRoot(container);
});
afterEach(async () => {
  await act(async () => root.unmount()); container.remove(); vi.unstubAllGlobals();
  window.history.replaceState({}, '', '/');
});

describe.each([
  [{ name: 'cashier', roles: ['URY Cashier'] }, '/orders'],
  [{ name: 'multi', roles: ['System Manager', 'URY Cashier'] }, '/orders'],
  [{ name: 'manager', roles: ['URY Manager'] }, '/orders'],
  [{ name: 'Administrator', roles: ['System Manager'] }, '/orders'],
  [{ name: 'Administrator', roles: ['System Manager', 'URY Cashier'] }, '/orders'],
  [null, '/orders'],
])('Home for %j', (user, path) => {
  beforeEach(() => { state.user = user as typeof state.user; });
  it('resolves the role-aware home helper', async () => {
    // Assert missing behavior explicitly instead of treating a missing-module error as RED.
    const file = resolve('src/lib/home-route.ts');
    expect(existsSync(file), 'The role-aware Home helper must exist').toBe(true);
    const modulePath = '../src/lib/home-route';
    const { homePath } = await import(/* @vite-ignore */ modulePath);
    expect(homePath(user)).toBe(path);
  });
  it('routes Orders to Home and preserves an explicit analytics destination', async () => {
    await act(async () => root.render(createElement(MemoryRouter, {}, createElement(Footer))));
    const links = Array.from(container.querySelectorAll('a'));
    expect(links[0].textContent).toBe('Orders');
    expect(links[0].getAttribute('href')).toBe(path);
    expect(links[3].textContent).toBe('Dashboard');
    expect(links[3].getAttribute('href')).toBe('/dashboard');
  });
  it('redirects /pos/ to the same Home', async () => {
    window.history.replaceState({}, '', '/pos/');
    await act(async () => root.render(createElement(App)));
    expect(window.location.pathname).toBe(`/pos${path}`);
    expect(container.textContent).toContain(path === '/orders' ? 'Settlement page' : 'Analytics page');
  });
});

it.each([
  { roles: ['URY Captain', 'URY Cashier'], path: '/pos/orders' },
  { roles: ['URY Captain'], path: '/pos/order' },
])('routes $roles from /pos to $path', async ({ roles, path }) => {
  state.user = { name: 'waiter', roles };
  window.history.replaceState({}, '', '/pos');
  await act(async () => root.render(createElement(App)));
  expect(window.location.pathname).toBe(path);
});

describe('register check action admission', () => {
  it('rechecks the cart after loading details and leaves a replacement cart alone', async () => {
    const toast = vi.spyOn(showToast, 'error').mockImplementation(() => {});
    document.cookie = 'user_id=cashier';
    checkState.orderId = 'CHECK';
    window.history.replaceState({}, '', '/pos/register');
    try {
      await act(async () => root.render(createElement(App)));
      const props = vi.mocked(POS).mock.lastCall![0] as ComponentProps<typeof POS>;
      vi.mocked(floorFetch).mockResolvedValueOnce(Response.json({
        message: {name: 'CHECK', branch: 'East', status: 'Draft'},
      }));
      checkState.selectOrder.mockImplementationOnce(async () => {
        checkState.orderId = 'REPLACEMENT';
        return true;
      });
      await act(async () => props.onCheckAction!('pay', 'CHECK'));
      expect(toast).toHaveBeenCalledExactlyOnceWith('The selected check changed. Reopen the check and try again.');
      expect(vi.mocked(POS).mock.lastCall![0].checkDetail).toBeNull();
    } finally {toast.mockRestore(); document.cookie = 'user_id=; Max-Age=0';}
  });

  it.each([
    ['owner', 'Your session changed. Sign in again and reopen the check.'],
    ['handoff', 'Your session changed. Sign in again and reopen the check.'],
    ['status', 'This check is no longer open. Choose an open check in Orders.'],
    ['branch', 'This check belongs to another branch. Reopen a check for this till.'],
    ['cart', 'The selected check changed. Reopen the check and try again.'],
    ['invoice', 'The selected check changed. Reopen the check and try again.'],
  ])('stops the action and explains a changed %s', async (change,notice) => {
    const toast = vi.spyOn(showToast,'error').mockImplementation(() => {});
    document.cookie = 'user_id=cashier';
    checkState.orderId = 'CHECK';
    checkState.selectOrder.mockClear();
    window.history.replaceState({},'', '/pos/register');
    try {
      await act(async () => root.render(createElement(App)));
      const props = vi.mocked(POS).mock.lastCall?.[0] as ComponentProps<typeof POS>;
      expect(props.onCheckAction).toBeTypeOf('function');
      vi.mocked(floorFetch).mockImplementationOnce(async () => {
        if (change === 'handoff') {
          document.cookie = 'user_id=replacement';
          throw new Error('URY_FLOOR_SESSION_MISMATCH');
        }
        if (change === 'owner') document.cookie = 'user_id=replacement';
        if (change === 'cart') checkState.orderId = 'OTHER';
        return Response.json({message:{name:change === 'invoice' ? 'OTHER' : 'CHECK',
          status:change === 'status' ? 'Paid' : 'Draft', branch:change === 'branch' ? 'West' : 'East'}});
      });
      await act(async () => props.onCheckAction!('pay','CHECK'));
      expect(toast).toHaveBeenCalledExactlyOnceWith(notice);
      expect(checkState.selectOrder).not.toHaveBeenCalled();
      expect(window.location.pathname).toBe('/pos/register');
    } finally {toast.mockRestore(); document.cookie = 'user_id=; Max-Age=0';}
  });
});
