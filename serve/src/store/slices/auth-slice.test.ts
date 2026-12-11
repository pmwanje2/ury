import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { create } from 'zustand';
import { auth } from '@ury/core';
import { createAuthSlice, type AuthSlice } from './auth-slice';

function createStore() {
  return create<AuthSlice>()((...a) => createAuthSlice(...a));
}

function stubWindowLocation(pathname = '/ury/serve') {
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

describe('URY-4: Serve auth-slice logout routes through L0 /login RP-logout seam (S01)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    sessionStorage.clear();
    localStorage.clear();
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it('ends the Frappe session, clears local state, and navigates to /login on logoutUser()', async () => {
    const { replace } = stubWindowLocation('/ury/serve');
    const authLogout = vi.spyOn(auth, 'logout').mockResolvedValueOnce(undefined);
    const store = createStore();
    store.getState().setUser({ name: 'captain@example.test', roles: ['URY Captain'] });
    sessionStorage.setItem('posProfile', '{"name":"POS-1"}');

    const ok = await store.getState().logoutUser();

    expect(ok).toBe(true);
    expect(authLogout).toHaveBeenCalledOnce();
    expect(sessionStorage.getItem('posProfile')).toBeNull();
    expect(store.getState().user).toBeNull();
    expect(replace).toHaveBeenCalledExactlyOnceWith('/login');
  });

  it('preserves user state, returns false, and does not navigate when server logout fails', async () => {
    const { replace } = stubWindowLocation('/ury/serve');
    const authLogout = vi.spyOn(auth, 'logout').mockRejectedValueOnce(new Error('Logout failed'));
    const store = createStore();
    store.getState().setUser({ name: 'captain@example.test', roles: ['URY Captain'] });
    sessionStorage.setItem('posProfile', '{"name":"POS-1"}');

    const ok = await store.getState().logoutUser();

    expect(ok).toBe(false);
    expect(authLogout).toHaveBeenCalledOnce();
    expect(store.getState().user).toEqual({ name: 'captain@example.test', roles: ['URY Captain'] });
    expect(sessionStorage.getItem('posProfile')).toBe('{"name":"POS-1"}');
    expect(replace).not.toHaveBeenCalled();
  });
});
