import { afterEach, expect, it, vi } from 'vitest';
import router from './index';

afterEach(() => vi.unstubAllGlobals());

function guest(central_login) {
  const replace = vi.fn();
  const original = window;
  vi.stubGlobal('window', new Proxy(original, {
    get(target, key) {
      if (key === 'location') return { ...original.location, replace };
      if (key === 'frappe') return { boot: { central_login, authenticated: false } };
      return Reflect.get(target, key, target);
    },
  }));
  return replace;
}

it.each([
  ['/', '/mosaic'],
  ['/Kitchen?foo=1#bar', '/mosaic/Kitchen?foo=1#bar'],
  [{ name: 'Login', query: { redirect: '//outside.example/path' } }, '/mosaic'],
  [{ name: 'Login', query: { redirect: 'https://outside.example/path' } }, '/mosaic'],
])('returns a central-login guest from %j to %s', async (route, target) => {
  const replace = guest(true);
  await router.push(route);
  expect(router.currentRoute.value.name).toBe('Login');
  if (typeof route === 'string') expect(router.currentRoute.value.query.redirect).toBe(target);
  expect(replace).not.toHaveBeenCalled();
});

it.each(['/', '/Kitchen?foo=1#bar'])('sends a local-policy guest on %s to the local login', async path => {
  const replace = guest(false);
  await router.push(path);
  expect(router.currentRoute.value.name).toBe('Login');
  expect(router.currentRoute.value.query.redirect).toBe(path === '/' ? '/mosaic' : '/mosaic' + path);
  await router.push({ name: 'Login' });
  expect(router.currentRoute.value.name).toBe('Login');
  expect(replace).not.toHaveBeenCalled();
});
