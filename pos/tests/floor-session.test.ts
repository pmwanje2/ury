import { billJobKey, pendingJobs, replaceJobs } from '../src/lib/pending-bill-jobs';
import { testLocks } from './offline-locks';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

import { hasFloorSessionMarker, setFloorSessionMarker } from '../src/lib/floor-session';

// Theme T4 (fork #62 e56a8211/f6a8d7b9): ending a shared-tablet session always
// clears the tab and returns to the floor pad, even when the server logout fails.

const guard = vi.hoisted(() => vi.fn(async (run: () => Promise<void>) => run()));
vi.mock('../src/offline/outbox', async (original) => ({
  ...await original<typeof import('../src/offline/outbox')>(), withEmptyOutbox: guard,
}));

const boundary = vi.hoisted(() => ({
  logout: vi.fn(),
  disconnectQzPrinter: vi.fn(),
  callPost: vi.fn(),
}));

vi.mock('@ury/core', () => ({
  getSessionUser: () => 'waiter@example.test',
  logout: boundary.logout,
  disconnectQzPrinter: boundary.disconnectQzPrinter,
  call: { post: boundary.callPost },
  watchIdle: () => () => {},
}));

type FloorSession = {
  floorSignOut: () => Promise<string>;
  isStaySignedIn: (user: { roles: string[] }, profile: unknown) => boolean;
  isFloorPadActive: () => boolean;
  startDeviceIdpLogout: () => Promise<boolean>;
};

async function floorSession(): Promise<FloorSession> {
  const path = '../src/lib/floor-session';
  const mod = await import(/* @vite-ignore */ path).catch(() => null);
  expect(mod, 'pos/src/lib/floor-session.ts must provide the floor session seam').not.toBeNull();
  return mod as FloorSession;
}

let replacement: ReturnType<typeof vi.fn>;
let assignment: ReturnType<typeof vi.fn>;

beforeEach(() => {
  vi.stubGlobal('navigator', { onLine: true, locks: testLocks() });
  vi.clearAllMocks();
  boundary.callPost.mockReset();
  localStorage.clear();
  sessionStorage.clear();
  setFloorSessionMarker('waiter@example.test', false);
  localStorage.setItem('ury_language', 'fr');
  sessionStorage.setItem('posProfile', '{"name":"POS-1"}');
  replacement = vi.fn();
  assignment = vi.fn();
  const browserWindow = window;
  vi.stubGlobal('window', new Proxy(browserWindow, {
    get(target, key) {
      if (key === 'location') return { replace: replacement, assign: assignment };
      return Reflect.get(target, key, target);
    },
  }));
});

afterEach(() => {
  vi.unstubAllGlobals();
  delete (window as Window & { floor_pad?: unknown }).floor_pad;
});

it('clears the tab, disconnects QZ and returns to the pad after a logout failure', async () => {
  const key = billJobKey('INV', 'A', 'waiter@example.test');
  replaceJobs(key, undefined, ['job-a']);
  boundary.logout.mockRejectedValue(new Error('logout failed online'));
  const { floorSignOut } = await floorSession();
  await floorSignOut();
  expect(pendingJobs(key)).toBeUndefined();
  expect(boundary.logout).toHaveBeenCalledOnce();
  expect(sessionStorage.getItem('userAuth')).toBeNull();
  expect(sessionStorage.getItem('posProfile')).toBeNull();
  expect(localStorage.getItem('ury_language')).toBe('fr');
  expect(boundary.disconnectQzPrinter).toHaveBeenCalledExactlyOnceWith();
  expect(replacement).toHaveBeenCalledExactlyOnceWith('/pos');
  expect(localStorage.getItem('ury_floor_logout_failed')).toBe('waiter@example.test');
});

it('treats a logout that resolves false as failed and sets the failed-logout marker', async () => {
  // @ury/core logout() catches the server failure, purges the offline session and resolves false.
  boundary.logout.mockResolvedValue(false);
  const { floorSignOut } = await floorSession();
  await floorSignOut();
  expect(boundary.logout).toHaveBeenCalledOnce();
  expect(localStorage.getItem('ury_floor_logout_failed')).toBe('waiter@example.test');
  expect(sessionStorage.getItem('userAuth')).toBeNull();
  expect(sessionStorage.getItem('posProfile')).toBeNull();
  expect(boundary.disconnectQzPrinter).toHaveBeenCalledExactlyOnceWith();
  expect(replacement).toHaveBeenCalledExactlyOnceWith('/pos');
});

it('clears a stale failed-logout marker when logout succeeds', async () => {
  Object.defineProperty(window, 'floor_pad', { configurable: true, value: { paired: true, till_open: true, auth_method: 'pin' } });
  boundary.logout.mockResolvedValue(undefined);
  localStorage.setItem('ury_floor_logout_failed', 'waiter@example.test');
  const { floorSignOut } = await floorSession();
  await floorSignOut();
  expect(boundary.disconnectQzPrinter).toHaveBeenCalledExactlyOnceWith();
  expect(replacement).toHaveBeenCalledExactlyOnceWith('/pos');
  expect(localStorage.getItem('ury_floor_logout_failed')).toBeNull();
  expect(sessionStorage.getItem('userAuth')).toBeNull();
});

it('treats a configured stay-signed-in role as exempt and anything else as not', async () => {
  const { isStaySignedIn } = await floorSession();
  const profile = { custom_floor_stay_signed_in_roles: [{ role: 'URY Manager' }] };
  expect(isStaySignedIn({ roles: ['URY Captain', 'URY Manager'] }, profile)).toBe(true);
  expect(isStaySignedIn({ roles: ['URY Captain'] }, profile)).toBe(false);
  expect(isStaySignedIn({ roles: ['URY Captain'] }, {})).toBe(false);
  expect(isStaySignedIn({ roles: ['URY Captain'] }, null)).toBe(false);
});

it('is active only when the tablet is paired and its till is open', async () => {
  const { isFloorPadActive } = await floorSession();
  expect(isFloorPadActive()).toBe(false);
  for (const [pad, active] of [
    [{ paired: true, till_open: true }, true],
    [{ paired: true, till_open: false }, false],
    [{ paired: false, till_open: true }, false],
  ] as const) {
    Object.defineProperty(window, 'floor_pad', { configurable: true, value: pad });
    expect(isFloorPadActive()).toBe(active);
  }
});

it('disconnects the printer and leaves the floor even when stored markers cannot be removed', async () => {
  Object.defineProperty(window, 'floor_pad', { configurable: true, value: { paired: true, till_open: true, auth_method: 'pin' } });
  boundary.logout.mockResolvedValue(true);
  const { floorSignOut } = await floorSession();
  const blocked = vi.spyOn(Storage.prototype, 'removeItem').mockImplementation(() => {
    throw new DOMException('Blocked', 'SecurityError');
  });
  try {
    await expect(floorSignOut()).resolves.toBe('signed_out');
    expect(boundary.disconnectQzPrinter).toHaveBeenCalledOnce();
    expect(replacement).toHaveBeenCalledWith('/pos');
  } finally {
    blocked.mockRestore();
  }
});

it('preserves the session while offline orders await sync', async () => {
  guard.mockRejectedValueOnce(new Error('Offline outbox has pending items'));
  const { floorSignOut } = await floorSession();
  await expect(floorSignOut()).resolves.toBe('blocked');
  expect(boundary.logout).not.toHaveBeenCalled();
  expect(hasFloorSessionMarker('waiter@example.test')).toBe(true);
  expect(replacement).not.toHaveBeenCalled();
});

it('retains confirmation on reload and rejects a copy inherited from the opener', () => {
  const user = 'waiter@example.test';
  window.name = 'unrelated-window';
  setFloorSessionMarker(user, false);
  const original = window.name;
  expect(original).toMatch(/^ury-floor-tab:/);
  expect(JSON.parse(sessionStorage.getItem('userAuth')!)).toMatchObject({ user, tabId: original });
  expect(hasFloorSessionMarker(user)).toBe(true);
  expect(hasFloorSessionMarker('other@example.test')).toBe(false);
  window.name = '';
  expect(hasFloorSessionMarker(user)).toBe(false);
  window.name = 'another-window';
  expect(hasFloorSessionMarker(user)).toBe(false);
});

it.each([
  ['floor_sso', 'maximus', '/login?redirect-to=/pos&signed-out=1'],
  ['social_unverified', 'maximus', '/login?redirect-to=/pos&signed-out=1'],
  [undefined, undefined, '/login?redirect-to=/pos&signed-out=1'],
  ['pin', undefined, '/pos'],
] as const)(
  'routes %s floorSignOut to %s after server logout without client IdP URL construction',
  async (method, provider, expectedDestination) => {
    Object.defineProperty(window, 'floor_pad', {
      configurable: true,
      value: {
        paired: method === 'pin' || method === 'floor_sso',
        till_open: true,
        ...(method ? { auth_method: method } : {}),
        ...(provider ? { social_provider: provider } : {}),
      },
    });
    boundary.logout.mockResolvedValue(true);
    await expect((await floorSession()).floorSignOut()).resolves.toBe('signed_out');
    expect(boundary.logout).toHaveBeenCalledBefore(replacement);
    expect(replacement).toHaveBeenCalledExactlyOnceWith(expectedDestination);
    expect(localStorage.getItem('ury_floor_idp_logout_state')).toBeNull();
  },
);

it('removes client-side IdP logout URL builder exports from floor-session', async () => {
  const mod = await floorSession() as Record<string, unknown>;
  expect(mod.startIdpLogout).toBeUndefined();
  expect(mod.pendingIdpLogout).toBeUndefined();
  expect(mod.finishIdpLogoutReturn).toBeUndefined();
  expect(mod.hasIdpLogoutEndpoint).toBeUndefined();
});

it('posts ury.www.pos.start_device_idp_logout and assigns the validated https:// IdP logout URL', async () => {
  const idpLogoutUrl = 'https://auth.example.test/realms/maximus/protocol/openid-connect/logout?client_id=pos&post_logout_redirect_uri=https%3A%2F%2Fpos.example.test%2Fpos';
  boundary.callPost.mockResolvedValueOnce({ message: { logout_url: idpLogoutUrl } });
  const { startDeviceIdpLogout } = await floorSession();

  await expect(startDeviceIdpLogout()).resolves.toBe(true);
  expect(boundary.callPost).toHaveBeenCalledExactlyOnceWith('ury.www.pos.start_device_idp_logout');
  expect(assignment).toHaveBeenCalledExactlyOnceWith(idpLogoutUrl);
  expect(replacement).not.toHaveBeenCalled();
});

it.each([
  ['POST error', () => boundary.callPost.mockRejectedValueOnce(new Error('Network down'))],
  ['null logout_url', () => boundary.callPost.mockResolvedValueOnce({ message: { logout_url: null } })],
  ['empty logout_url', () => boundary.callPost.mockResolvedValueOnce({ message: { logout_url: '' } })],
  ['http logout_url', () => boundary.callPost.mockResolvedValueOnce({ message: { logout_url: 'http://auth.example.test/logout' } })],
  ['relative path', () => boundary.callPost.mockResolvedValueOnce({ message: { logout_url: '/login?redirect-to=/pos&signed-out=1' } })],
  ['javascript scheme', () => boundary.callPost.mockResolvedValueOnce({ message: { logout_url: 'javascript:alert(1)' } })],
] as const)(
  'fails closed without bouncing to /pos or /login when startDeviceIdpLogout gets %s',
  async (_label, arrange) => {
    arrange();
    const { startDeviceIdpLogout } = await floorSession();

    await expect(startDeviceIdpLogout()).resolves.toBe(false);
    expect(assignment).not.toHaveBeenCalled();
    expect(replacement).not.toHaveBeenCalled();
  },
);
