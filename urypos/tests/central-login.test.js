import { createApp } from 'vue';
import { afterEach, expect, it, vi } from 'vitest';
import router from '../src/router';
import UryposLogin from '../src/components/Login.vue';
import MosaicLogin from '../../mosaic/src/views/Login.vue';

const auth = vi.hoisted(() => ({ userAuth: false, login: vi.fn() }));
vi.mock('../src/stores/Auth.js', () => ({ useAuthStore: () => auth }));
afterEach(() => vi.unstubAllGlobals());

it.each([['URY POS', UryposLogin], ['Mosaic', MosaicLogin]])(
  '%s redirects only when central login is enabled', (_, component) => {
    for (const [boot, redirect] of [
      [{ central_login: true }, true], [{ central_login: 1 }, true], [{ central_login: '1' }, true],
      [{ disable_user_pass_login: '1' }, true], [{}, true], [{ central_login: null }, true],
      [{ central_login: 'invalid' }, true], [{ central_login: false, disable_user_pass_login: 1 }, true],
      [{ central_login: false }, false], [{ central_login: 0 }, false], [{ central_login: '0' }, false],
      [{ disable_user_pass_login: 0 }, false],
    ]) {
      const replace = vi.fn();
      vi.stubGlobal('window', { frappe: { boot }, location: { replace } });
      const host = document.createElement('div');
      const app = createApp(component);
      app.provide('$auth', {});
      app.config.globalProperties.__ = value => value;
      app.config.globalProperties.$route = { query: {} };
      app.mount(host);
      try {
        expect(host.querySelectorAll('input')).toHaveLength(redirect ? 0 : 2);
        if (redirect) expect(replace).toHaveBeenCalledExactlyOnceWith(
          '/login?redirect-to=' + encodeURIComponent(_ === 'Mosaic' ? '/mosaic' : '/urypos'),
        );
        else expect(replace).not.toHaveBeenCalled();
      } finally {
        app.unmount();
      }
    }
  },
);

it('carries the Cart destination through the URY POS guest route and central login', async () => {
  await router.push('/Cart?order=1#top');
  const route = router.currentRoute.value;
  expect(route.name).toBe('Login');
  expect(route.query.redirect).toBe('/urypos/Cart?order=1#top');
  const replace = vi.fn();
  vi.stubGlobal('window', { frappe: { boot: { central_login: true } }, location: { replace } });
  const app = createApp(UryposLogin);
  app.config.globalProperties.$route = route;
  app.mount(document.createElement('div'));
  expect(replace).toHaveBeenCalledExactlyOnceWith('/login?redirect-to=%2Furypos%2FCart%3Forder%3D1%23top');
  app.unmount();
});

for (const [base, component, target] of [
  ['/urypos', UryposLogin, '/urypos/Cart?order=1#top'],
  ['/mosaic', MosaicLogin, '/mosaic/Kitchen?foo=1#bar'],
]) {
  it.each([target, '//outside.example', 'https://outside.example', base + '/../login', base + '/login'])(
    base + ' preserves only safe return destinations (%s)', async redirect => {
      for (const central_login of [true, false]) {
        const replace = vi.fn();
        vi.stubGlobal('window', { frappe: { boot: { central_login } }, location: { replace } });
        const host = document.createElement('div');
        const app = createApp(component);
        app.config.globalProperties.$route = { query: { redirect } };
        app.config.globalProperties.$router = { push: vi.fn() };
        app.config.globalProperties.__ = value => value;
        app.provide('$auth', { login: vi.fn().mockResolvedValue({ message: 'Logged In' }) });
        auth.login.mockResolvedValue(true);
        const vm = app.mount(host);
        try {
          const expected = redirect === target ? target : base;
          if (!central_login) {
            if (component === MosaicLogin) Object.assign(vm, { email: 'staff', password: 'fixture' });
            host.querySelector('form').dispatchEvent(new Event('submit', { cancelable: true }));
            await vi.waitFor(() => expect(replace).toHaveBeenCalledExactlyOnceWith(expected));
          } else {
            expect(replace).toHaveBeenCalledExactlyOnceWith('/login?redirect-to=' + encodeURIComponent(expected));
          }
        } finally {
          app.unmount();
        }
      }
    },
  );
}
