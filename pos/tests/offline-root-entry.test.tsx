// Drill 3 at ace37466: a signed-in opted-in till opens the cached PWA root
// /pos during an outage and is sent to /pos/orders, which shows
// Access Denied / Failed to fetch POS invoices and hides the till.
/**
 * @vitest-environment jsdom
 * @vitest-environment-options {"url":"http://127.0.0.1:18765/pos/"}
 */
import http from 'node:http';
import type { AxiosInstance } from 'axios';
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { IDBFactory } from 'fake-indexeddb';
import { afterAll, afterEach, beforeAll, beforeEach, expect, test, vi } from 'vitest';
import { auth } from '../../packages/core/src/frappe/client';
import { initI18n } from '../src/i18n';
import { testLocks } from './offline-locks';
import { writeConfirmedOpening } from '../src/lib/confirmed-opening';
import { usePOSStore } from '../src/store/pos-store';
import { useRootStore } from '../src/store/root-store';
import App from '../src/App';
import { setFloorSessionMarker } from '../src/lib/floor-session';

const axios = (auth as unknown as { axios: AxiosInstance }).axios;
const cashier = 'alice@example.test';
const profile = {
  name: 'Till A',
  company: 'Company A',
  currency: 'USD', country: 'US', custom_invoice_warning_time: 0, enable_payment_without_printing: 1, order_type_customer_map: {},
  ury_offline_capture: 1,
  branch: '',
  paid_limit: 20,
  role_allowed_for_billing: [{ role: 'URY Cashier' }],
  offline_payment_modes: [
    { mode_of_payment: 'Cash', type: 'Cash', allow_offline: true, requires_reference: false },
  ],
};
const gatewayStatuses = [502, 504] as const;

let origin: string;
let server: http.Server;
let mode: 'network' | 'gateway' | 'denied' = 'gateway';
let gatewayStatus: number = 502;
let deniedStatus = 401;
let hits: string[] = [];
let root: Root;
let container: HTMLDivElement;
let savedAdapter: AxiosInstance['defaults']['adapter'];
let savedBaseURL: string | undefined;

function json(response: http.ServerResponse, status: number, body: unknown) {
  response.statusCode = status;
  response.setHeader('content-type', 'application/json');
  response.end(JSON.stringify(body));
}

beforeAll(async () => {
  server = http.createServer((request, response) => {
    hits.push(mode + ' ' + (request.url || ''));
    if (mode === 'network') {
      request.socket.destroy();
      return;
    }
    if (mode === 'gateway') {
      response.statusCode = gatewayStatus;
      response.setHeader('content-type', 'text/html');
      response.end('<html><h1>' + gatewayStatus + ' Bad Gateway</h1></html>');
      return;
    }
    const url = request.url || '';
    if (url.includes('get_logged_user')) {
      json(response, 200, { message: cashier });
      return;
    }
    if (url.includes('getPosProfileFull')) { json(response, 200, { message: profile }); return; }
    if (url.includes('getPosProfile')) { json(response, 200, { message: { pos_profile: profile.name, company: profile.company } }); return; }
    if (url.includes('check_opening_entry')) {
      json(response, 200, { message: [{ name: 'OPEN-1', company: 'Company A', pos_profile: profile.name }] });
      return;
    }
    if (url.includes('get_checklist')) {
      json(response, 200, { message: { items: [], log_name: 'LOG-1', log_status: 'Complete' } });
      return;
    }
    if (url.includes('getBranch')) { json(response, 200, { message: 'Branch A' }); return; }
    if (url.includes('getPosInvoice') || (url.includes('frappe.client.get_list') && new URL(url, 'http://localhost').searchParams.get('doctype') === 'POS Invoice')) {
      json(response, deniedStatus, {
        exc_type: deniedStatus === 401 ? 'AuthenticationError' : 'PermissionError',
        message: 'Not permitted',
      });
      return;
    }
    json(response, 200, { message: [] });
  });
  await new Promise<void>((done) => server.listen(0, '127.0.0.1', done));
  origin = 'http://127.0.0.1:' + (server.address() as import('node:net').AddressInfo).port;
  savedAdapter = axios.defaults.adapter;
  savedBaseURL = axios.defaults.baseURL;
  axios.defaults.adapter = 'fetch';
  axios.defaults.baseURL = origin;
});

afterAll(async () => {
  axios.defaults.adapter = savedAdapter;
  axios.defaults.baseURL = savedBaseURL;
  await new Promise<void>((done) => server.close(() => done()));
});

beforeEach(async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('floor_pad', { paired: false, till_open: false, central_login: false });
  window.Element.prototype.scrollIntoView = () => {};
  vi.stubGlobal('indexedDB', new IDBFactory());
  hits = [];
  Object.defineProperty(navigator, 'serviceWorker', {
    configurable: true,
    value: {
      controller: {
        scriptURL: window.location.origin + '/ury-pos-sw.js',
        postMessage(_message: unknown, transfer?: Transferable[]) {
          const port = transfer?.[0] as MessagePort | undefined;
          queueMicrotask(() => port?.postMessage({ ok: true }));
        },
      },
    },
  });
  Object.defineProperty(navigator, 'locks', { configurable: true, value: testLocks() });
  Object.defineProperty(navigator, 'onLine', { configurable: true, value: true });
  Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1280 });
  (window as unknown as { frappe: unknown }).frappe = {
    boot: { user: { roles: ['URY Cashier'], full_name: 'Alice' } },
  };
  document.cookie = 'user_id=' + encodeURIComponent(cashier) + '; Path=/';
  sessionStorage.clear();
  localStorage.clear();
  setFloorSessionMarker(cashier, false);
  sessionStorage.setItem('posProfile:' + cashier, JSON.stringify(profile));
  sessionStorage.setItem('menuCategories', JSON.stringify([]));
  sessionStorage.setItem('payment_modes:' + cashier, JSON.stringify(['Cash']));
  await writeConfirmedOpening('ury_offline_opening:' + cashier, {
    name: 'OPEN-1', company: 'Company A', pos_profile: profile.name,
  }, () => true);
  localStorage.setItem('currencySymbol', '$');
  useRootStore.setState({
    user: null, isLoading: false, error: null, posProfile: null, hasAccess: false,
    // Printed checks use the branch-scoped POS Invoice list.
    selectedStatus: 'Draft', allowedRoles: [], orders: [], orderLoading: false, ordersOffline: false,
  });
  usePOSStore.setState({ posProfile: null, isInitializing: true, error: null, paymentModes: [], loading: false } as never);
  const { OfflineOutbox } = await import('../src/offline/outbox');
  const queue = new OfflineOutbox({
    profile, user: { name: cashier, roles: ['URY Cashier'] }, print: async () => true,
  });
  await queue.capture({
    pos_profile: profile.name, customer: 'Walk In',
    items: [{ item: 'Tea', item_name: 'Tea', qty: 1, rate: 1000 }],
    no_of_pax: 1, invoice: null, last_invoice: null, order_type: 'Take Away',
  }, 1000);
  await initI18n('en');
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
  document.cookie = 'user_id=; Max-Age=0; Path=/';
  sessionStorage.clear();
  localStorage.clear();
  window.history.replaceState({}, '', '/');
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

async function openRoot(path: string, settled: (text: string) => boolean) {
  window.history.replaceState({}, '', path);
  await act(async () => { root.render(<App />); });
  await vi.waitFor(() => {
    const text = container.textContent || '';
    expect(settled(text), text.slice(0, 400) + ' @ ' + window.location.pathname).toBe(true);
  }, { timeout: 4000 });
}

test('a new tab with the same cashier cookie requires the outbox owner before opening the till', async () => {
  // Same-origin opener tabs copy sessionStorage but have a distinct browsing context.
  window.name = '';
  mode = 'gateway';
  gatewayStatus = 502;
  await openRoot('/pos/', (text) => text.includes('Sign in with the account that owns the queued orders'));
  expect(container.querySelector('input[type="password"]')).not.toBeNull();
  expect(container.querySelector('[data-testid="offline-banner"]')).toBeNull();
  expect(container.querySelector('[data-testid="settle-cash"]')).toBeNull();
  expect(container.querySelector('[data-testid="order-panel"]')).toBeNull();
});

test.each(['network', ...gatewayStatuses] as const)(
  'opening /pos during %s lands on the till with navigation and pending controls',
  async (outage) => {
    mode = outage === 'network' ? 'network' : 'gateway';
    if (outage !== 'network') gatewayStatus = outage;
    // The banner can hydrate while the register route is still loading.
    await openRoot('/pos/', (text) => text.includes('Access Denied') || (
      window.location.pathname === '/pos/register'
      && text.includes('1 pending')
      && !!container.querySelector('[data-testid="order-panel"]')
      && !!container.querySelector('[data-testid="settle-cash"]')
    ));
    expect(hits, hits.join('\n')).toEqual(expect.arrayContaining([expect.stringContaining('get_logged_user')]));
    const text = container.textContent || '';
    expect(text, text).not.toContain('Access Denied');
    expect(text, text).not.toContain('Failed to fetch POS invoices');
    expect(window.location.pathname).toBe('/pos/register');
    expect(container.querySelector('a[href="/pos/register"]')?.textContent).toContain('POS');
    expect(container.querySelector('a[href="/pos/tables"]')?.textContent).toContain('Tables');
    expect(container.querySelector('[data-testid="offline-banner"]')).not.toBeNull();
    expect(container.querySelector('[data-testid="order-panel"]')).not.toBeNull();
    expect(text).toContain('1 pending');
    expect(container.querySelector('[data-testid="settle-cash"]')).not.toBeNull();
  },
);

test.each(['network', 502] as const)(
  'the orders page during %s shows an offline notice instead of Access Denied',
  async (outage) => {
    mode = outage === 'network' ? 'network' : 'gateway';
    if (outage !== 'network') gatewayStatus = outage;
    await openRoot('/pos/orders', (text) => text.includes('Access Denied') || text.includes('Orders are unavailable while the link is down.'));
    expect(hits, hits.join('\n')).toEqual(expect.arrayContaining([expect.stringContaining('ury.ury_pos.api.getBranch')]));
    const text = container.textContent || '';
    expect(window.location.pathname).toBe('/pos/orders');
    expect(text, text).not.toContain('Access Denied');
    expect(text).toContain('Orders are unavailable while the link is down.');
    expect(container.querySelector('a[href="/pos/register"]')).not.toBeNull();
    expect(container.querySelector('[data-testid="offline-banner"]')).not.toBeNull();
  },
);

test.each([401, 403])('HTTP %i on the invoice list is still Access Denied', async (status) => {
  mode = 'denied';
  deniedStatus = status;
  await openRoot('/pos/orders', (text) => text.includes('Access Denied') && text.includes('Failed to fetch POS invoices'));
  expect(hits, hits.join('\n')).toEqual(expect.arrayContaining([expect.stringContaining('denied')]));
  const text = container.textContent || '';
  expect(text, text.slice(0, 500) + ' PATH ' + window.location.pathname + '\n' + hits.join('\n')).toContain('Access Denied');
  expect(hits, hits.join('\n')).toEqual(expect.arrayContaining([expect.stringMatching(/frappe\.client\.get_list\?.*doctype=POS\+Invoice(?:&|$)/)]));
  expect(text).toContain('Failed to fetch POS invoices');
  expect(text).not.toContain('Orders are unavailable while the link is down.');
});

test('an outage starting on the orders screen after online sign-in is not an access denial', async () => {
  useRootStore.setState({user: {name: cashier, roles: ['URY Cashier']}, posProfile: profile as never, error: null, ordersOffline: false});
  mode = 'gateway'; gatewayStatus = 503;
  await useRootStore.getState().fetchOrders();
  expect(useRootStore.getState().ordersOffline).toBe(true);
  expect(useRootStore.getState().error).toBeNull();
});

test('v16 merge candidates read the active user’s branch rather than an unscoped previous profile', async () => {
  const { db } = await import('@ury/core');
  const { getMergeBillCandidates } = await import('../src/lib/invoice-api');
  setFloorSessionMarker(cashier, false);
  sessionStorage.setItem('posProfile:' + cashier, JSON.stringify({...profile, branch: 'Branch A'}));
  sessionStorage.setItem('posProfile', JSON.stringify({branch: 'Other'}));
  const read = vi.spyOn(db, 'getDocList').mockResolvedValue([]);
  await getMergeBillCandidates({primaryInvoice: 'INV-A', linkedSecondaries: []});
  expect(read).toHaveBeenCalledWith('POS Invoice', expect.objectContaining({filters: expect.arrayContaining([['branch', '=', 'Branch A']])}));
});

for (const response of [502, 401, 403]) {
  test(`default Outstanding home distinguishes HTTP ${response} from an empty till`, async () => {
    useRootStore.setState({ selectedStatus: 'Outstanding' });
    mode = response === 502 ? 'gateway' : 'denied';
    gatewayStatus = deniedStatus = response;
    const expected = response === 502 ? 'Orders are unavailable while the link is down.' : 'Access Denied';
    await openRoot('/pos/orders', (text) => text.includes(expected));
    expect(hits.some(hit => hit.includes(response === 502 ? 'getBranch' : 'doctype=POS+Invoice'))).toBe(true);
  });
}
