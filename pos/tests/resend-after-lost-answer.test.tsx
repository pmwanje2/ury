/**
 * @vitest-environment jsdom
 * @vitest-environment-options {"url": "http://127.0.0.1:34571/pos"}
 */
// The real Send button, order client and offline helper against a real HTTP server that SAVES the
// order and then loses the answer. The cart stays, so staff press Send again. That must repeat the
// same order (same client_order_id): with no key, or a new one, sync_order saves a second bill and a
// second kitchen ticket. A table order is safe because the server finds the table's open bill.
import { createServer, type Server } from 'node:http';
import { act } from 'react';
import { within } from '@testing-library/react';
import { createRoot, type Root } from 'react-dom/client';
import { IDBFactory } from 'fake-indexeddb';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { showToast } from '@ury/ui';
import { initI18n } from '../src/i18n';
import { testLocks } from './offline-locks';
import OrderPanel from '../src/components/OrderPanel';
import { cashierOutbox } from '../src/offline/cashier';

const user = { name: 'cashier@example.com', full_name: 'Cashier', roles: ['Cashier'] };
const state = vi.hoisted(() => ({
  activeOrders: [{ id: 'TEA', uniqueId: 'LINE-1', name: 'Tea', price: 100, quantity: 1 }],
  posProfile: {} as any, selectedOrderType: 'Take Away', selectedTable: null as string | null, selectedRoom: 'Room',
  selectedCustomer: null, selectedAggregator: null, tableOrder: null, isUpdatingOrder: false, orderId: null,
  originalSentItems: [], pendingErrorCorrects: [], lastModifiedTime: null, orderComment: '', noOfPax: 1,
  paymentModes: ['Cash'], orderLoading: false, resetOrderState: vi.fn(), clearOrder: vi.fn(), setNoOfPax: vi.fn(),
  removeFromOrder: vi.fn(), updateQuantity: vi.fn(), setSelectedItem: vi.fn(), setOrderComment: vi.fn(),
  isOrderInteractionDisabled: () => false,
}));
vi.mock('../src/store/pos-store', () => ({
  usePOSStore: Object.assign(() => state, { getState: () => state, setState: () => undefined }),
}));
vi.mock('../src/store/root-store', () => ({ useRootStore: (select: any) => select({ user }) }));
vi.mock('../src/components/CustomerSelect', () => ({ CustomerSelect: () => null }));
vi.mock('../src/components/ProductDialog', () => ({ default: () => null }));
vi.mock('../src/components/OrderTypeSelect', () => ({ default: () => null }));
vi.mock('../src/components/CommentDialog', () => ({ default: () => null }));

type Answer = 'dropped' | 'saved' | number;
let answers: Answer[] = [];
let sent: Array<Record<string, any>> = [];
let server: Server;
beforeAll(async () => {
  server = createServer((req, res) => {
    let body = '';
    req.on('data', (part) => { body += part; });
    req.on('end', () => {
      if (!req.url?.endsWith('ury_order.sync_order')) {
        const preview = { subtotal: 100, net_total: 100, discount_amount: 0, grand_total: 100, rounded_total: 100, tax_rows: [], item_taxes: [], efris_warnings: [] };
        res.writeHead(200, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({ message: req.url?.includes('preview') ? preview : [] })); return;
      }
      sent.push(JSON.parse(body)); // the server has the order from here on
      const answer = answers.shift() ?? 'saved';
      if (answer === 'dropped') { req.socket.destroy(); return; }
      res.writeHead(answer === 'saved' ? 200 : answer, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify(answer === 'saved' ? { message: { name: 'BILL-1' } } : { exception: 'lost' }));
    });
  });
  await new Promise<void>((ready) => server.listen(34571, '127.0.0.1', ready));
});
afterAll(() => new Promise<void>((done) => { server.closeAllConnections(); server.close(() => done()); }));

let host: HTMLDivElement;
let root: Root;
beforeEach(async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('indexedDB', new IDBFactory());
  Object.defineProperty(navigator, 'locks', { value: testLocks(), configurable: true });
  Object.defineProperty(navigator, 'storage', { value: { persist: async () => true }, configurable: true });
  document.cookie = 'user_id=' + encodeURIComponent(user.name) + '; Path=/';
  await initI18n('en');
  vi.spyOn(showToast, 'error').mockImplementation(() => {});
  vi.spyOn(showToast, 'success').mockImplementation(() => {});
  vi.spyOn(console, 'error').mockImplementation(() => {});
  vi.spyOn(window, 'open').mockImplementation(() => null);
  sent = []; answers = []; state.resetOrderState.mockClear();
  host = document.createElement('div'); document.body.append(host); root = createRoot(host);
});
afterEach(async () => { await act(async () => root.unmount()); host.remove(); vi.restoreAllMocks(); });

const button = () => within(host).getByRole<HTMLButtonElement>('button', { name: 'Send' });
async function press(count: number) {
  await act(async () => button().click());
  await vi.waitFor(async () => {
    await act(async () => { await new Promise((next) => setTimeout(next, 20)); });
    expect(sent.length).toBe(count);
    expect(button().disabled).toBe(false);
  }, { timeout: 4000, interval: 20 });
}
function till(capture: 0 | 1, type: string) {
  state.posProfile = { name: 'Till A', default_customer: { customer: 'Walk In', customer_name: 'Walk In' }, cashier: user.name, owner: user.name, ury_offline_capture: capture,
    role_allowed_for_billing: [{ role: 'Cashier' }], offline_payment_modes: [] };
  state.selectedOrderType = type; state.selectedTable = type === 'Dine In' ? 'T1' : null;
  cashierOutbox(state.posProfile, user).reachable = true;
}

describe.each([[0, 'off'], [1, 'on']] as const)('offline capture %i (%s)', (capture) => {
  it.each(['dropped', 503] as const)('a Take Away sent again after a lost answer (%s) keeps its order key', async (lost) => {
    till(capture, 'Take Away'); answers = [lost];
    await act(async () => root.render(<OrderPanel />));
    await press(1);
    const queued = await cashierOutbox(state.posProfile, user).list();
    const kept = state.resetOrderState.mock.calls.length === 0;
    if (kept && !queued.length) await press(2);
    if (queued.length) {
      // The outbox repeats this one by itself, with the key the server already has.
      expect(queued.map((row) => row.client_order_id)).toEqual([sent[0].client_order_id]);
    } else {
      expect(sent).toHaveLength(2);
      expect(sent[0].client_order_id, 'the order must carry a key').toBeTruthy();
      expect(sent[1].client_order_id, 'the same order must carry the same key').toBe(sent[0].client_order_id);
      expect(sent[1].round_id).toBe(sent[0].round_id);
    }
  });
});

it('a quick second tap does not send the order twice', async () => {
  till(0, 'Take Away'); vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', false);
  root.render(<OrderPanel />);
  await vi.waitFor(() => expect(button().disabled).toBe(false));
  button().click();
  await new Promise((next) => setTimeout(next, 0));
  button().click();
  await new Promise((next) => setTimeout(next, 300));
  expect(sent).toHaveLength(1);
});
