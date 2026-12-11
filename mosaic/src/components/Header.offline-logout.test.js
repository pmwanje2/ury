import { afterEach, expect, it, vi } from 'vitest';
import Header from './Header.vue';

function stubLocation(pathname = '/mosaic') {
  const replace = vi.fn();
  const assign = vi.fn();
  const location = { pathname, href: pathname, replace, assign };
  const browserWindow = window;
  vi.stubGlobal(
    'window',
    new Proxy(browserWindow, {
      get(target, key) {
        if (key === 'location') return location;
        return Reflect.get(target, key, target);
      },
    }),
  );
  return location;
}

afterEach(() => vi.unstubAllGlobals());
it('ends cached POS reads before navigating to /login RP-logout seam on kitchen logout', async () => {
  const location = stubLocation('/mosaic');
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('{}')));
  const remove = vi.fn().mockResolvedValue(true);
  vi.stubGlobal('caches', { keys: async () => ['ury-pos-reads', 'other'], delete: remove });
  await Header.methods.logout.call({ showUserMenu: true });
  expect(remove.mock.calls).toEqual([['ury-pos-reads']]);
  expect(location.replace).toHaveBeenCalledExactlyOnceWith('/login');
  expect(location.href).toBe('/mosaic');
  expect(remove.mock.invocationCallOrder[0]).toBeLessThan(location.replace.mock.invocationCallOrder[0]);
});

it('posts the current CSRF token and preserves shared till state without navigating on refusal', async () => {
  const location = stubLocation('/mosaic');
  const request = vi.fn().mockResolvedValue(new Response('{}', { status: 403 }));
  vi.stubGlobal('fetch', request);
  vi.stubGlobal('csrf_token', 'fixture-token');
  sessionStorage.setItem('posProfile:fixture', '{}');
  const menu = { showUserMenu: true };
  await Header.methods.logout.call(menu);
  expect(new Headers(request.mock.calls[0][1].headers).get('X-Frappe-CSRF-Token')).toBe('fixture-token');
  expect(menu.logoutError).toBeTruthy();
  expect(menu.loggingOut).toBe(false);
  expect(sessionStorage.getItem('posProfile:fixture')).toBe('{}');
  expect(location.replace).not.toHaveBeenCalled();
  expect(location.href).toBe('/mosaic');
});
