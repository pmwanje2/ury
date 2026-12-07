// @vitest-environment node
// Real workbox-strategies 7.4.1 NetworkFirst through the worker's routes.
import { beforeEach, expect, test, vi } from 'vitest';
import { lazyModule } from './helpers/lazy';
import { deferred, installWorkerGlobals, ORIGIN, setCookieUser, ownedResponse, TestExtendableEvent, type MemoryCacheStorage } from './helpers/sw-env';

let storage: MemoryCacheStorage;
const PROFILE = ORIGIN + '/api/method/ury.ury_pos.api.getPosProfile';

async function worker() {
  const { Router } = await import('workbox-routing');
  const { createOfflineWorker } = await lazyModule('src/pwa/offline-sw-core.ts', 'the POS service worker core');
  const router = new Router();
  const instance = createOfflineWorker({ origin: ORIGIN });
  for (const route of instance.routes) router.registerRoute(route);
  await instance.handleMessage({ type: 'URY_BIND_SESSION', user: 'alice@ury.com' });
  // Alice's earlier read, cached while her session was bound.
  await (await storage.open('ury-pos-reads')).put(PROFILE, ownedResponse('Alice prior cached profile', 'alice@ury.com'));
  return {
    instance,
    async get(href: string, headers?: HeadersInit) {
      const request = new Request(href, { headers });
      const url = new URL(href);
      const event = new TestExtendableEvent('fetch');
      const { route } = router.findMatchingRoute({ url, request, sameOrigin: true, event: event as unknown as ExtendableEvent });
      const response = await route!.handler.handle({ request, event: event as unknown as ExtendableEvent, url });
      await event.settle();
      return response as Response;
    },
  };
}

function reply(status: number, body: string, delayMs = 0) {
  return vi.fn(() => new Promise<Response>((resolve) => setTimeout(
    () => resolve(new Response(body, { status, headers: { 'content-type': 'application/json' } })),
    delayMs,
  )));
}

beforeEach(async () => {
  vi.resetModules();
  storage = installWorkerGlobals();
  vi.unstubAllGlobals();
});

test.each([401, 403])('a denial (%i) that arrives after 3 s is returned, not the cached profile', async (code) => {
  vi.stubGlobal('fetch', reply(code, '{"exc_type":"AuthenticationError"}', 3300));
  const { get } = await worker();
  const response = await get(PROFILE);
  expect(response.status).toBe(code);
  expect(await response.text()).not.toContain('Alice');
}, 10000);

test.each([401, 403])('a denial (%i) purges the URY read and shell caches', async (code) => {
  await (await storage.open('ury-pos-shell')).put(ORIGIN + '/pos', new Response('shell'));
  await storage.open('desk-cache');
  vi.stubGlobal('fetch', reply(code, '{}'));
  const { get } = await worker();
  expect((await get(PROFILE)).status).toBe(code);
  expect((await storage.keys()).sort()).toEqual(['desk-cache']);
  vi.stubGlobal('fetch', vi.fn(() => Promise.reject(new TypeError('Failed to fetch'))));
  await expect(get(PROFILE)).rejects.toThrow();
});

test('a genuine transport outage falls back to the cached read', async () => {
  vi.stubGlobal('fetch', vi.fn(() => Promise.reject(new TypeError('Failed to fetch'))));
  const { get } = await worker();
  const response = await get(PROFILE);
  expect(response.status).toBe(200);
  expect(await response.text()).toBe('Alice prior cached profile');
});

test('a full profile cached before the pairing guard cannot enable Pair offline', async () => {
  const { get } = await worker();
  const url = PROFILE + 'Full?pos_profile=Bar';
  const body = JSON.stringify({ message: { name: 'Bar', floor_pin_login: true } });
  await (await storage.open('ury-pos-reads')).put(url, ownedResponse(body, 'alice@ury.com'));
  vi.stubGlobal('fetch', reply(503, 'unreachable'));
  expect(await (await get(url)).json()).toEqual({ message: { name: 'Bar', floor_pin_login: false } });
  vi.stubGlobal('fetch', reply(200, body));
  expect(await (await get(url)).json()).toEqual(JSON.parse(body));
});

test('a fresh 200 replaces the cached read; errors are never cached', async () => {
  vi.stubGlobal('fetch', reply(200, 'Alice fresh profile'));
  const { get } = await worker();
  expect(await (await get(PROFILE)).text()).toBe('Alice fresh profile');
  expect(await storage.body('ury-pos-reads', PROFILE)).toBe('Alice fresh profile');
  vi.stubGlobal('fetch', reply(500, 'boom'));
  expect((await get(PROFILE)).status).toBe(500);
  expect(await storage.body('ury-pos-reads', PROFILE)).toBe('Alice fresh profile');
});

test.each([502, 503, 504, 520, 521, 522, 523, 524])(
  'a gateway status (%i) falls back to the cached read and does not store the error',
  async (code) => {
    vi.stubGlobal('fetch', reply(code, `gateway ${code}`));
    const { get } = await worker();
    const response = await get(PROFILE);
    expect(response.status).toBe(200);
    expect(await response.text()).toBe('Alice prior cached profile');
    expect(await storage.body('ury-pos-reads', PROFILE)).toBe('Alice prior cached profile');
  },
);

test('a gateway 502 for the POS shell falls back to the cached shell', async () => {
  vi.stubGlobal('fetch', reply(502, 'bad gateway'));
  const { get } = await worker();
  // Bind purges caches, so the shell entry has to be stored after it.
  await (await storage.open('ury-pos-shell')).put(ORIGIN + '/pos', ownedResponse('cached shell', 'alice@ury.com'));
  const response = await get(ORIGIN + '/pos');
  expect(response.status).toBe(200);
  expect(await response.text()).toBe('cached shell');
});

test.each(['bob@ury.com', 'Guest', null])('withholds the headerless POS shell if the live user becomes %s during fetch', async nextUser => {
  const { get } = await worker();
  const url = ORIGIN + '/pos';
  await (await storage.open('ury-pos-shell')).put(url, ownedResponse('Alice cached shell', 'alice@ury.com'));
  const dispatched = deferred<Request>();
  const network = deferred<Response>();
  vi.stubGlobal('fetch', (request: Request) => {
    dispatched.resolve(request);
    return network.promise;
  });

  const navigation = get(url);
  expect((await dispatched.promise).headers.has('X-URY-Floor-User')).toBe(false);
  setCookieUser(nextUser);
  network.reject(new TypeError('Offline'));
  await expect(navigation).rejects.toThrow();
});

test.each([400, 401, 403, 404, 500])('HTTP %i is returned and is never the cached read', async (code) => {
  vi.stubGlobal('fetch', reply(code, `answer ${code}`));
  const { get } = await worker();
  const response = await get(PROFILE);
  expect(response.status).toBe(code);
  expect(await response.text()).toBe(`answer ${code}`);
});

test('HTTP 500 does not purge the cached read', async () => {
  vi.stubGlobal('fetch', reply(500, 'boom'));
  const { get } = await worker();
  expect((await get(PROFILE)).status).toBe(500);
  expect(await storage.body('ury-pos-reads', PROFILE)).toBe('Alice prior cached profile');
});


test.each([
  ['alice@ury.com', 'alice@ury.com', 200],
  ['bob@ury.com', 'alice@ury.com', 409],
  ['bob@ury.com', 'bob@ury.com', 409],
  ['alice@ury.com', 'bob@ury.com', 409],
  ['Guest', 'alice@ury.com', 409],
  [null, 'alice@ury.com', 409],
] as const)('offline fallback checks live %s and cached owner against expected %s', async (live, expected, status) => {
  const { get } = await worker();
  vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Offline')));
  setCookieUser(live);
  const response = await get(PROFILE, { 'X-URY-Floor-User': expected });
  expect(response.status).toBe(status);
  if (status === 409) {
    expect(response.headers.get('X-URY-Floor-Error')).toBe('URY_FLOOR_SESSION_MISMATCH');
    expect(await response.text()).toContain('URY_FLOOR_SESSION_MISMATCH');
  } else expect(await response.text()).toBe('Alice prior cached profile');
});
