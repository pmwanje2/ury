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
  ['social_unverified', 'maximus', '/login?redirect-to=/pos&signed-out=1'],
  ['floor_sso', 'maximus', '/login?redirect-to=/pos&signed-out=1'],
  ['social_unverified', 'google', '/login?redirect-to=/pos&signed-out=1'],
  [undefined, undefined, '/login?redirect-to=/pos&signed-out=1'],
  ['pin', undefined, '/pos'],
] as const)(
  'routes till logout for auth_method=%s provider=%s to %s without direct IdP URL or logout markers',
  async (method, provider, expectedDestination) => {
    const location = { href: '/starting', replace: vi.fn() };
    const cookie = vi.spyOn(document, 'cookie', 'set');
    const floorPad = {
      paired: method === 'pin' || method === 'floor_sso',
      till_open: true,
      ...(method ? { auth_method: method } : {}),
      ...(provider ? { social_provider: provider } : {}),
    };
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
    vi.stubGlobal('window', new Proxy(window, {
      get(target, key) {
        if (key === 'location') return location;
        if (key === 'floor_pad') return floorPad;
        return Reflect.get(target, key, target);
      },
    }));
    const container = document.createElement('div');
    const root = createRoot(container);
    try {
      await act(async () => root.render(<TillLogout />));
      await act(async () => container.querySelector('button')!.click());
      expect(clearCashierStorage).toHaveBeenCalledWith(true, 'cashier');
      expect(location.replace).toHaveBeenCalledExactlyOnceWith(expectedDestination);
      expect(location.href).toBe('/starting');
      expect(localStorage.getItem('ury_floor_idp_logout_state')).toBeNull();
      expect(cookie).not.toHaveBeenCalled();
    } finally {
      await act(async () => root.unmount());
    }
  },
);
