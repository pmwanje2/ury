import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, expect, it, vi } from 'vitest';
import TillLogout from '../src/components/TillLogout';
import { clearCashierStorage } from '../src/offline/cashier';

vi.mock('../src/store/root-store', () => ({ useRootStore: () => ({ user: { name: 'cashier' } }) }));
vi.mock('../src/offline/cashier', () => ({ clearCashierStorage: vi.fn() }));

afterEach(() => {
  localStorage.clear();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

it.each([
  ['social_unverified', 'maximus'], ['social_unverified', 'google'],
  ['pin', undefined], [undefined, undefined],
  ['cookie', 'maximus'],
])('signs the till out for method %s and provider %s', async (method, provider) => {
  const endpoint = 'https://id.test/logout?client_id=pos';
  const location = { href: '/starting', replace: vi.fn() };
  const cookie = vi.spyOn(document, 'cookie', 'set');
  if (method === 'cookie') vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw Error('quota'); });
  const floorPad = { auth_method: method === 'cookie' ? 'social_unverified' : method,
    social_provider: provider, idp_logout_url: endpoint };
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('window', new Proxy(window, { get(target, key) {
    if (key === 'location') return location;
    if (key === 'floor_pad') return floorPad;
    return Reflect.get(target, key, target);
  } }));
  const container = document.createElement('div');
  const root = createRoot(container);
  try {
    await act(async () => root.render(<TillLogout />));
    const started = Date.now();
    await act(async () => container.querySelector('button')!.click());
    expect(clearCashierStorage).toHaveBeenCalledWith(true, 'cashier');
    const raw = localStorage.getItem('ury_floor_idp_logout_state');
    if (provider === 'maximus') {
      const url = new URL(location.replace.mock.calls[0][0]);
      const state = url.searchParams.get('state');
      expect(state).toMatch(/^[a-f0-9-]{36}$/i);
      expect(url.href).toBe(endpoint + '&state=' + state);
      if (method === 'cookie') {
        expect(cookie).toHaveBeenCalledWith(expect.stringMatching(/Max-Age=28800;/i));
      } else {
        const marker = JSON.parse(raw!);
        expect(marker.state).toBe(state);
        expect(marker.createdAt).toBeGreaterThanOrEqual(started);
        expect(marker.createdAt).toBeLessThanOrEqual(Date.now());
      }
    } else {
      expect(location.href).toBe('/pos');
      expect(location.replace).not.toHaveBeenCalled();
      expect(raw).toBeNull();
      expect(cookie).not.toHaveBeenCalled();
    }
  } finally {
    await act(async () => root.unmount());
  }
});
