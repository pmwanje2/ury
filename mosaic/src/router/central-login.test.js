import { afterEach, expect, it, vi } from 'vitest';
import router from './index';

afterEach(() => vi.unstubAllGlobals());

it.each(['/', '/Kitchen'])('redirects guest navigation to %s before the dashboard mounts', async path => {
  const replace = vi.fn();
  const original = window;
  vi.stubGlobal('window', new Proxy(original, {
    get(target, key) {
      if (key === 'location') return { replace };
      if (key === 'frappe') return { boot: { central_login: true, authenticated: false } };
      return Reflect.get(target, key, target);
    },
  }));
  const failure = await router.push(path);
  expect(failure).toBeTruthy();
  expect(replace).toHaveBeenCalledExactlyOnceWith('/login?redirect-to=%2Fmosaic');
  expect(router.currentRoute.value.matched).toHaveLength(0);
});
