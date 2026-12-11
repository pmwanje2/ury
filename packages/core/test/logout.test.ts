// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

const authLogout = vi.hoisted(() => vi.fn());
vi.mock('../src/frappe/client', () => ({
  auth: { logout: authLogout, getLoggedInUser: vi.fn(), loginWithUsernamePassword: vi.fn() },
  call: { get: vi.fn(), post: vi.fn() },
  db: { getDoc: vi.fn() },
  NETWORK_FAILURE_MARK: 'ury_network_failure',
}));

function stubWindowLocation(pathname: string) {
  const replace = vi.fn();
  const assign = vi.fn();
  const browserWindow = window;
  vi.stubGlobal(
    'window',
    new Proxy(browserWindow, {
      get(target, key) {
        if (key === 'location') {
          return {
            pathname,
            origin: target.location.origin,
            href: `${target.location.origin}${pathname}`,
            replace,
            assign,
          };
        }
        return Reflect.get(target, key, target);
      },
    }),
  );
  return { replace, assign };
}

beforeEach(() => {
  vi.clearAllMocks();
  localStorage.clear();
  sessionStorage.clear();
  authLogout.mockResolvedValue(undefined);
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

it.each([
  ['/pos', '/login?redirect-to=/pos&signed-out=1'],
  ['/pos/', '/login?redirect-to=/pos&signed-out=1'],
  ['/pos/orders', '/login?redirect-to=/pos&signed-out=1'],
  ['/ury/serve', '/login'],
  ['/ury/serve/table/T1', '/login'],
  ['/mosaic', '/login'],
  ['/mosaic/Kitchen', '/login'],
  ['/urypos', '/login'],
  ['/ury/dashboard', '/login'],
  ['/', '/login'],
  ['', '/login'],
])('maps pathname %s to platform RP-logout seam %s', async (pathname, expected) => {
  const core = await import('../src/index');
  expect(typeof core.platformLogoutUrl).toBe('function');
  expect(core.platformLogoutUrl(pathname)).toBe(expected);
});

it.each([
  ['/ury/serve', '/login'],
  ['/mosaic', '/login'],
  ['/urypos', '/login'],
  ['/pos', '/login?redirect-to=/pos&signed-out=1'],
])('navigates %s to %s via @ury/core logout() after clearing storage and caches', async (pathname, expected) => {
  const { replace } = stubWindowLocation(pathname);
  const remove = vi.fn().mockResolvedValue(true);
  vi.stubGlobal('caches', { keys: async () => ['ury-pos-reads', 'other'], delete: remove });
  sessionStorage.setItem('posProfile', '{"name":"POS-1"}');
  localStorage.setItem('userAuth', 'true');

  const { logout } = await import('../src/frappe/auth');
  await logout();

  expect(authLogout).toHaveBeenCalledOnce();
  expect(sessionStorage.getItem('posProfile')).toBeNull();
  expect(localStorage.getItem('userAuth')).toBeNull();
  expect(remove).toHaveBeenCalledWith('ury-pos-reads');
  expect(replace).toHaveBeenCalledExactlyOnceWith(expected);
  expect(remove.mock.invocationCallOrder[0]).toBeLessThan(replace.mock.invocationCallOrder[0]);
});

it('does not navigate itself when floorUser is passed (POS handles PIN vs seam navigation)', async () => {
  const { replace } = stubWindowLocation('/pos');
  const fetchMock = vi.fn().mockResolvedValue(new Response('{}'));
  vi.stubGlobal('fetch', fetchMock);
  document.cookie = 'user_id=waiter%40example.test; Path=/';
  try {
    const { logout } = await import('../src/frappe/auth');
    await logout('waiter@example.test');
    expect(fetchMock).toHaveBeenCalledWith('/api/method/logout', expect.objectContaining({ method: 'POST' }));
    expect(replace).not.toHaveBeenCalled();
  } finally {
    document.cookie = 'user_id=; Max-Age=0; Path=/';
  }
});

it('does not clear storage or navigate when @ury/core logout() fails', async () => {
  const { replace } = stubWindowLocation('/ury/serve');
  authLogout.mockRejectedValueOnce(new Error('Network down'));
  sessionStorage.setItem('posProfile', '{"name":"POS-1"}');

  const { logout } = await import('../src/frappe/auth');
  const result = await logout();

  expect(result).toBe(false);
  expect(sessionStorage.getItem('posProfile')).toBe('{"name":"POS-1"}');
  expect(replace).not.toHaveBeenCalled();
});

it('routes legacy packages/core/src/logout.js through /login after POST logout and cache purge', async () => {
  const { replace } = stubWindowLocation('/mosaic');
  const fetchMock = vi.fn().mockResolvedValue(new Response('{}'));
  const remove = vi.fn().mockResolvedValue(true);
  vi.stubGlobal('fetch', fetchMock);
  vi.stubGlobal('caches', { keys: async () => ['ury-pos-reads'], delete: remove });
  localStorage.setItem('ticket_1_strike', '1');

  const { logout } = await import('../src/logout.js');
  await logout({ includeMosaicStrikes: true });

  expect(fetchMock).toHaveBeenCalledWith('/api/method/logout', expect.objectContaining({ method: 'POST' }));
  expect(localStorage.getItem('ticket_1_strike')).toBeNull();
  expect(remove).toHaveBeenCalledWith('ury-pos-reads');
  expect(replace).toHaveBeenCalledExactlyOnceWith('/login');
  expect(remove.mock.invocationCallOrder[0]).toBeLessThan(replace.mock.invocationCallOrder[0]);
});

it('supports { navigate: false } in packages/core/src/logout.js and skips navigation on refusal', async () => {
  const { replace } = stubWindowLocation('/urypos');
  const fetchMock = vi.fn()
    .mockResolvedValueOnce(new Response('{}'))
    .mockResolvedValueOnce(new Response('{}', { status: 403 }));
  vi.stubGlobal('fetch', fetchMock);

  const { logout } = await import('../src/logout.js');
  await logout({ navigate: false });
  expect(replace).not.toHaveBeenCalled();

  await expect(logout()).rejects.toThrow('Logout refused');
  expect(replace).not.toHaveBeenCalled();
});
