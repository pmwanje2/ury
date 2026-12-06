import { createApp } from 'vue';
import { afterEach, expect, it, vi } from 'vitest';
import UryposLogin from '../src/components/Login.vue';
import MosaicLogin from '../../mosaic/src/views/Login.vue';

vi.mock('../src/stores/Auth.js', () => ({ useAuthStore: () => ({}) }));
afterEach(() => vi.unstubAllGlobals());

it.each([['URY POS', UryposLogin], ['Mosaic', MosaicLogin]])(
  '%s redirects only when central login is enabled', (_, component) => {
    for (const central_login of [true, false]) {
      const replace = vi.fn();
      vi.stubGlobal('window', { frappe: { boot: { central_login } }, location: { replace } });
      const host = document.createElement('div');
      const app = createApp(component);
      app.provide('$auth', {});
      app.config.globalProperties.__ = value => value;
      app.config.globalProperties.$route = { query: {} };
      app.mount(host);
      try {
        expect(host.querySelectorAll('input')).toHaveLength(central_login ? 0 : 2);
        if (central_login) expect(replace).toHaveBeenCalledExactlyOnceWith('/login');
        else expect(replace).not.toHaveBeenCalled();
      } finally {
        app.unmount();
      }
    }
  },
);
