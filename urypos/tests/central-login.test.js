import { createApp } from 'vue';
import { afterEach, expect, it, vi } from 'vitest';
import UryposLogin from '../src/components/Login.vue';
import MosaicLogin from '../../mosaic/src/views/Login.vue';

vi.mock('../src/stores/Auth.js', () => ({ useAuthStore: () => ({}) }));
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
