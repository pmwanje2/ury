import { bindFloorRequestUser, sdkFloorRequestUser, disposeFloorRequests } from '@ury/core/floor-request';
import { testLocks } from './offline-locks';
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { initI18n } from '../src/i18n';
import { pendingIdpLogout, startFloorSso, beginFloorLogin, hasFloorSessionMarker, setFloorSessionMarker } from '../src/lib/floor-session';
import { showToast } from '@ury/ui';
import FloorPinPad from '../src/components/FloorPinPad';
import AuthGuard from '../src/components/AuthGuard';

// Theme T4 (fork #62): paired floor tablets show an in-app PIN pad while the till is open.

let pendingOwner: string | null = null;
vi.mock('../src/offline/outbox', async (original) => ({
  ...await original<typeof import('../src/offline/outbox')>(),
  queuedOrderOwner: async () => pendingOwner,
  withOutboxLogin: async (user: string | null, run: (owner: string | null) => Promise<void>) => {
    if (pendingOwner && user !== pendingOwner) throw new Error('Queued orders belong to another waiter');
    await run(pendingOwner);
  },
}));

const boundary = vi.hoisted(() => ({
  callPost: vi.fn(),
  callGet: vi.fn(),
  login: vi.fn(),
  logout: vi.fn(),
  disconnectQzPrinter: vi.fn(),
  state: {
    user: null as null | { name: string; roles: string[]; provisional?: boolean },
    isLoading: false,
    error: null as string | null,
    posProfile: null as Record<string, unknown> | null,
    hasAccess: true,
    allowedRoles: ['URY Captain'],
    fetchPosProfile: vi.fn(),
    checkAuth: vi.fn(),
  },
}));

vi.mock('@ury/core', () => ({
  call: { post: boundary.callPost, get: boundary.callGet },
  auth: { loginWithUsernamePassword: boundary.login, getLoggedInUser: async () => 'waiter@example.test' },
  getSessionUser: () => 'waiter@example.test',
  logout: boundary.logout,
  disconnectQzPrinter: boundary.disconnectQzPrinter,
  watchIdle: () => () => {},
  parseFrappeError: (error: unknown, fallback = '') =>
    String((error as { message?: unknown })?.message || fallback),
}));

vi.mock('../src/store/root-store', () => ({
  useRootStore: (selector?: (state: typeof boundary.state) => unknown) =>
    selector ? selector(boundary.state) : boundary.state,
}));

let container: HTMLDivElement;
let root: Root;
let replace: ReturnType<typeof vi.fn>;

function setFloorPad(value: { paired: boolean; till_open: boolean }) {
  Object.defineProperty(window, 'floor_pad', { configurable: true, value });
}

async function render() {
  await act(async () => root.render(
    <AuthGuard><main data-testid="captain-shell">Captain shell</main></AuthGuard>,
  ));
}

function digit(value: string): HTMLButtonElement {
  const button = [...container.querySelectorAll<HTMLButtonElement>('button')]
    .find((candidate) => candidate.textContent?.trim() === value);
  expect(button, `PIN digit ${value} should be rendered`).toBeDefined();
  return button!;
}

async function enterPin(pin: string) {
  await act(async () => {
    for (const value of pin) digit(value).click();
  });
}

function setInput(input: HTMLInputElement, value: string) {
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, value);
  input.dispatchEvent(new Event('input', { bubbles: true }));
}

async function openUsernameForm() {
  const fallback = [...container.querySelectorAll('button')]
    .find((button) => button.textContent?.includes('username'));
  expect(fallback, 'username fallback should be offered').toBeDefined();
  await act(async () => fallback!.click());
}

beforeEach(async () => {
  vi.stubGlobal('navigator', { onLine: true, locks: testLocks() });
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  pendingOwner = null;
  boundary.callGet.mockResolvedValue({ message: false });
  vi.clearAllMocks();
  boundary.callPost.mockReset();
  localStorage.clear();
  sessionStorage.clear();
  vi.stubGlobal('frappe', { boot: { receipt_copy_session: 'current', disable_user_pass_login: 0 } });
  boundary.state.user = null;
  boundary.state.posProfile = null;
  boundary.state.hasAccess = true;
  boundary.logout.mockResolvedValue(undefined);
  replace = vi.fn();
  const browserWindow = window;
  vi.stubGlobal('window', new Proxy(browserWindow, {
    get(target, key) {
      if (key === 'location') return { replace, reload: vi.fn(), href: location.href, pathname: location.pathname, search: location.search, assign: replace };
      return Reflect.get(target, key, target);
    },
  }));
  await initI18n('en');
  setFloorPad({ paired: true, till_open: true });
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
  document.cookie = 'ury_floor_generation=; Path=/pos; Max-Age=0';
  history.replaceState(null, '', '/');
  vi.unstubAllGlobals();
  delete (window as Window & { floor_pad?: unknown }).floor_pad;
});

describe('paired floor tablet sign-in', () => {
  it.each(['pending', 'different', 'matching'])('handles a %s MAX\\MUS logout return', async kind => {
    const key = 'ury_floor_idp_logout_state';
    const marker = JSON.stringify({ state: 'nonce', createdAt: Date.now() });
    localStorage.setItem(key, marker);
    const endpoint = 'https://id.test/logout?client_id=pos';
    const pad = { paired: false, till_open: false, idp_logout_url: endpoint,
      social_logins: [{ name: 'maximus', provider_name: 'Staff ID' }] };
    setFloorPad(pad);
    history.replaceState(null, '', '/pos?keep=1' + (kind === 'pending' ? '' : '&state=' + (kind === 'matching' ? 'nonce' : 'other')));
    await render();
    if (kind === 'matching') {
      expect(localStorage.getItem(key)).toBeNull();
      expect(location.search).toBe('?keep=1');
      expect(digit('Sign in with Staff ID')).toBeTruthy();
    } else {
      await act(async () => digit('Finish signing out of Staff ID').click());
      expect(boundary.callPost).not.toHaveBeenCalled();
      expect(replace).toHaveBeenCalledExactlyOnceWith(endpoint + '&state=nonce');
      expect(localStorage.getItem(key)).toBe(marker);
    }
  });

  it.each(['expired', 'malformed'])('discards a %s logout marker', kind => {
    const key = 'ury_floor_idp_logout_state';
    const pad = { paired: false, till_open: false, idp_logout_url: 'https://id.test/logout' };
    setFloorPad(pad);
    localStorage.setItem(key, kind === 'expired'
      ? JSON.stringify({ state: 'nonce', createdAt: Date.now() - 28_800_000 }) : 'legacy');
    expect(pendingIdpLogout()).toBeNull();
    expect(localStorage.getItem(key)).toBeNull();
  });

  it('expires the finish-logout button on an idle pad at the original deadline', async () => {
    vi.useFakeTimers();
    try {
      const key = 'ury_floor_idp_logout_state';
      const pad = { paired: false, till_open: false, idp_logout_url: 'https://id.test/logout',
        social_logins: [{ name: 'maximus', provider_name: 'Staff ID' }] };
      setFloorPad(pad);
      localStorage.setItem(key, JSON.stringify({ state: 'idle', createdAt: Date.now() - 28_799_000 }));
      await render();
      await act(async () => vi.advanceTimersByTime(999));
      expect(digit('Finish signing out of Staff ID')).toBeTruthy();
      await act(async () => vi.advanceTimersByTime(1));
      expect(digit('Sign in with Staff ID')).toBeTruthy();
      expect(localStorage.getItem(key)).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it.each([null, 'https://192.0.2.999/logout', 'https://id.example:6000/logout',
    'https://id.example:0/logout', 'https://id.example:6679/logout', 'http://id.example/logout'])('resumes sign-in with unusable endpoint %s', async endpoint => {
    const pad = { paired: false, till_open: false, idp_logout_url: endpoint };
    setFloorPad(pad);
    const key = 'ury_floor_idp_logout_state';
    localStorage.setItem(key, JSON.stringify({ state: 'nonce', createdAt: Date.now() }));
    const auth = 'https://id.test/auth?state=fresh';
    boundary.callPost.mockResolvedValue({ message: { auth_url: auth, previous_session: 'current' } });
    await startFloorSso('maximus');
    expect(localStorage.getItem(key)).toBeNull();
    expect(replace).toHaveBeenCalledWith(auth);
  });

  it.each(['', ':443', ':8443'])('retries logout on an allowed HTTPS authority id.example%s', async port => {
    const endpoint = 'https://id.example' + port + '/logout';
    const pad = { paired: false, till_open: false, idp_logout_url: endpoint };
    setFloorPad(pad);
    const key = 'ury_floor_idp_logout_state';
    const marker = JSON.stringify({ state: 'nonce', createdAt: Date.now() });
    localStorage.setItem(key, marker);
    await startFloorSso('maximus');
    expect(replace).toHaveBeenCalledExactlyOnceWith(new URL(endpoint).href + '?state=nonce');
    expect(localStorage.getItem(key)).toBe(marker);
    expect(boundary.callPost).not.toHaveBeenCalled();
  });

  it('restores the sign-in button after a cleared logout marker and a failed sign-in', async () => {
    const key = 'ury_floor_idp_logout_state';
    localStorage.setItem(key, JSON.stringify({ state: 'nonce', createdAt: Date.now() }));
    const pad = { paired: false, till_open: false, idp_logout_url: 'https://192.0.2.999/logout',
      social_logins: [{ name: 'maximus', provider_name: 'Staff ID' }] };
    setFloorPad(pad);
    boundary.callPost.mockRejectedValueOnce(new Error('Sign-in unavailable'));
    await render();
    await act(async () => digit('Finish signing out of Staff ID').click());
    expect(localStorage.getItem(key)).toBeNull();
    expect(container.textContent).toContain('Sign-in unavailable');
    expect(digit('Sign in with Staff ID').disabled).toBe(false);
    expect(replace).not.toHaveBeenCalled();
  });

  it.each([null, 'owner@example.test'])('offers workstation SSO above the password form and binds the queued owner (%s)', async owner => {
    pendingOwner = owner;
    const pad = { paired: false, till_open: false, social_logins: [
      { name: 'company', provider_name: 'Company ID', auth_url: 'https://id.test/auth' },
    ] };
    boundary.callPost.mockResolvedValueOnce({ message: {
      auth_url: 'https://id.test/auth?state=fresh', previous_session: 'current',
    } });
    setFloorPad(pad);
    await render();
    expect(digit('Sign in with Company ID').compareDocumentPosition(container.querySelector('input[type=password]')!)
      & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(container.textContent).toContain('Or sign in with local password');
    await act(async () => digit('Sign in with Company ID').click());
    expect(boundary.callPost).toHaveBeenCalledWith('ury.www.pos.start_floor_sso', { provider: 'company' });
    expect(replace).toHaveBeenCalledWith('https://id.test/auth?state=fresh');
    expect(JSON.parse(sessionStorage.getItem('ury_floor_sso_pending')!)).toMatchObject({ recoveryOwner: owner });
    expect(localStorage.getItem('ury_floor_sso_pending')).toBeNull();
  });

  it.each(['valid', 'expired', 'other owner', 'other generation', 'surviving cookie', 'other state', 'other session user', 'missing'])(
    'accepts only a valid single-use SSO return (%s)', async kind => {
      setFloorPad({ paired: false, till_open: false, sso_state: 'from-server',
        sso_user: kind === 'other session user' ? 'other' : 'waiter@example.test' } as NonNullable<Window['floor_pad']>);
      const generation = await beginFloorLogin();
      history.replaceState(null, '', '/pos?sso_login=1&keep=1#counter');
      boundary.state.user = { name: 'waiter@example.test', roles: ['URY Captain'] };
      boundary.state.posProfile = {};
      if (kind !== 'missing') sessionStorage.setItem('ury_floor_sso_pending', JSON.stringify({
        startedAt: Date.now() - (kind === 'expired' ? 300001 : 0),
        generation: kind === 'other generation' ? 'old' : generation,
        recoveryOwner: kind === 'other owner' ? 'other' : null,
        state: kind === 'other state' ? 'unrelated' : 'from-server',
        previousSession: kind === 'surviving cookie' ? 'current' : 'previous',
      }));
      await render();
      expect(replace).toHaveBeenCalledWith('/pos?keep=1');
      expect(container.textContent).not.toContain('Captain shell');
      expect(hasFloorSessionMarker('waiter@example.test')).toBe(kind === 'valid');
      expect(sessionStorage.getItem('ury_floor_sso_pending')).toBeNull();
      expect(location.search).toBe('?keep=1');
    },
  );

  it.each(['pin', 'social_unverified'])('cold boots a surviving %s manager session on a paired tablet', async method => {
    setFloorPad({ paired: true, till_open: true, auth_method: method } as NonNullable<Window['floor_pad']>);
    boundary.state.user = { name: 'waiter@example.test', roles: ['URY Manager'] };
    boundary.state.posProfile = { custom_floor_stay_signed_in_roles: [{ role: 'URY Manager' }] };
    await render();
    expect(boundary.logout).toHaveBeenCalledOnce();
    expect(container.textContent).not.toContain('Captain shell');
  });

  it('permits only the SSO start endpoint from a released SDK admission', () => {
    const release = bindFloorRequestUser('first', vi.fn());
    release();
    try {
      const endpoint = '/api/method/ury.ury_pos.floor_pin.unpair_device';
      expect(sdkFloorRequestUser(endpoint, { expected_user: 'Guest' })).toBeUndefined();
      expect(() => sdkFloorRequestUser(endpoint + '_extra', { expected_user: 'Guest' })).toThrow();
      expect(() => sdkFloorRequestUser(endpoint, { expected_user: 'manager' })).toThrow();
      expect(sdkFloorRequestUser('/api/method/ury.www.pos.start_floor_sso')).toBeUndefined();
      expect(() => sdkFloorRequestUser('/api/method/ury.www.pos.start_floor_sso_extra')).toThrow();
    } finally { disposeFloorRequests(); }
  });

  it('keeps SSO off both paired forms and restores the keypad after local sign-in is dismissed', async () => {
    boundary.callGet.mockResolvedValue({ message: true });
    setFloorPad({ paired: true, till_open: true, social_logins: [{ name: 'id', provider_name: 'Company ID' }] } as NonNullable<Window['floor_pad']>);
    boundary.callPost.mockRejectedValueOnce(new Error('URY_FLOOR_PIN_REFUSED'));
    await render();
    await enterPin('1234');
    expect(container.textContent).not.toContain('Company ID');
    await openUsernameForm();
    expect(container.textContent).not.toContain('Company ID');
    expect(digit('Unpair this device')).toBeDefined();
    await act(async () => digit('Back to PIN').click());
    expect(digit('1').disabled).toBe(false);
  });

  it('keeps the keypad through two refused attempts and admits the third', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    try {
      boundary.callPost.mockRejectedValueOnce(new Error('URY_FLOOR_PIN_REFUSED'))
        .mockRejectedValueOnce(new Error('URY_FLOOR_PIN_REFUSED'))
        .mockResolvedValueOnce({ message: { user: 'waiter@example.test' } });
      await render();
      for (const pin of ['1234', '4321']) {
        await enterPin(pin);
        await act(async () => {
          await vi.advanceTimersByTimeAsync(5000);
          window.dispatchEvent(new Event('focus'));
          document.dispatchEvent(new Event('visibilitychange'));
        });
        expect(digit('1').disabled).toBe(false);
      }
      await enterPin('0527');
      expect(hasFloorSessionMarker('waiter@example.test')).toBe(true);
    } finally { vi.useRealTimers(); }
  });

  it.each(['revoked', 'locked name', 'failed logout'])('recovers a verified Guest boot with %s', async marker => {
    boundary.callGet.mockResolvedValue({ message: true });
    if (marker === 'revoked') sessionStorage.setItem('userAuth', 'revoked');
    if (marker === 'locked name') window.name = 'ury-floor-locked';
    if (marker === 'failed logout') localStorage.setItem('ury_floor_logout_failed', 'waiter@example.test');
    try {
      await render();
      expect(digit('1').disabled).toBe(false);
      expect(localStorage.getItem('ury_floor_logout_failed')).toBeNull();
      expect(sessionStorage.getItem('userAuth')).toBeNull();
    } finally { window.name = ''; }
  });

  it('abandons Guest recovery when an authenticated user arrives before the server replies', async () => {
    let finish!: (value: { message: boolean }) => void;
    boundary.callGet.mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
    sessionStorage.setItem('userAuth', 'revoked');
    localStorage.setItem('ury_floor_logout_failed', 'owner');
    await render();
    expect(boundary.callGet).toHaveBeenCalledWith('ury.ury_pos.floor_pin.is_guest_session');
    boundary.state.user = { name: 'manager', roles: [] };
    await render();
    await act(async () => finish({ message: true }));
    expect(sessionStorage.getItem('userAuth')).toBe('revoked');
    expect(localStorage.getItem('ury_floor_logout_failed')).toBe('owner');
    expect(container.textContent).not.toContain('Captain shell');
  });

  it.each(['revoked', 'failed logout', 'owner', 'surviving cookie'])('hides Guest unpair on the %s form', async kind => {
    if (kind === 'revoked') {
      boundary.state.user = { name: 'manager', roles: [] };
      sessionStorage.setItem('userAuth', 'revoked');
    }
    if (kind === 'failed logout') localStorage.setItem('ury_floor_logout_failed', 'manager');
    if (kind === 'owner') {
      await act(async () => root.render(<FloorPinPad recoveryOwner="owner" usernameOnly />));
    } else {
      await render();
      if (kind === 'surviving cookie') await openUsernameForm();
    }
    expect(container.querySelector('input[type=password]')).toBeTruthy();
    expect(container.textContent).not.toContain('Unpair this device');
    if (kind === 'revoked') expect(boundary.callGet).not.toHaveBeenCalled();
  });

  it('offers unpair to a verified Guest when the paired till is closed', async () => {
    setFloorPad({ paired: true, till_open: false });
    boundary.callGet.mockResolvedValue({ message: true });
    await render();
    expect(container.querySelector('h1')?.textContent).toContain('The till shift is closed');
    expect(container.querySelector('button')).toBe(digit('Try PIN again'));
    expect(container.querySelector('input[type=password]')).toBeNull();
    await openUsernameForm();
    expect(container.querySelector('input[type=password]')).toBeTruthy();
    expect(boundary.callGet).toHaveBeenCalledWith('ury.ury_pos.floor_pin.is_guest_session');
    expect(digit('Unpair this device').disabled).toBe(false);
  });

  it('localizes a refused manager PIN on the unpair form', async () => {
    boundary.callGet.mockResolvedValue({ message: true });
    const error = vi.spyOn(showToast, 'error').mockImplementation(() => undefined as never);
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true);
    try {
      await render();
      await openUsernameForm();
      await act(async () => digit('Unpair this device').click());
      const pin = container.querySelector<HTMLInputElement>('input[name="manager_pin"]')!;
      await act(async () => setInput(pin, '0527'));
      boundary.callPost.mockRejectedValueOnce(new Error('URY_FLOOR_PIN_LOCKED: server refusal'));
      await act(async () => pin.form!.requestSubmit());
      expect(error).toHaveBeenCalledWith('PIN sign-in is paused on this tablet. Ask a manager.');
    } finally { error.mockRestore(); confirm.mockRestore(); }
  });

  it('confirms unpairing before returning the Guest to a fresh sign-in', async () => {
    boundary.callGet.mockResolvedValue({ message: true });
    const confirm = vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true);
    try {
      await render();
      await openUsernameForm();
      await act(async () => digit('Unpair this device').click());
      expect(boundary.callPost).not.toHaveBeenCalled();
      await act(async () => digit('Unpair this device').click());
      expect(boundary.callPost).not.toHaveBeenCalled();
      const managerPin = container.querySelector<HTMLInputElement>('input[name="manager_pin"]')!;
      expect(managerPin.type).toBe('password');
      await act(async () => setInput(managerPin, '0527'));
      await act(async () => managerPin.form!.requestSubmit());
      expect(boundary.callPost).toHaveBeenCalledWith('ury.ury_pos.floor_pin.unpair_device', { expected_user: 'Guest', pin: '0527' });
      expect(replace).toHaveBeenCalledWith('/pos');
    } finally { confirm.mockRestore(); }
  });

  it('shows the PIN pad without redirecting a Guest to native /login', async () => {
    await render();
    expect(container.textContent).toContain('Staff sign-in');
    expect(container.textContent).not.toContain('Captain shell');
  });

  it('submits exactly once at the fourth digit and never persists the PIN', async () => {
    boundary.callPost.mockResolvedValue({ message: { user: 'waiter@example.test', csrf_token: 'fresh-csrf' } });
    await render();
    await enterPin('0527');
    expect(boundary.callPost).toHaveBeenCalledExactlyOnceWith(
      'ury.ury_pos.floor_pin.sign_in', { pin: '0527' },
    );
    expect(JSON.stringify({ ...localStorage, ...sessionStorage })).not.toContain('0527');
    expect(hasFloorSessionMarker('waiter@example.test')).toBe(true);
    expect(JSON.parse(sessionStorage.getItem('userAuth')!)).toMatchObject({ method: 'pin' });
    expect(replace).toHaveBeenCalledExactlyOnceWith('/pos');
  });

  it.each(['PIN', 'unidentified PIN', 'password'])(
    'refuses to confirm a sibling cookie on an unlocked %s sign-in', async method => {
      vi.stubGlobal('navigator', { onLine: true });
      await render();
      // This request authenticated the first cashier. The session probe now sees the sibling's cookie.
      const first = 'first@example.test';
      if (method === 'password') {
        boundary.login.mockResolvedValueOnce({ message: 'Logged In', full_name: 'Cashier' });
        await openUsernameForm();
        await act(async () => {
          setInput(container.querySelector('input[name=user_id]')!, first);
          setInput(container.querySelector('input[type=password]')!, 'secret');
          container.querySelector('form')!.requestSubmit();
        });
        expect(boundary.login).toHaveBeenCalledOnce();
      } else {
        boundary.callPost.mockResolvedValueOnce({ message: method === 'PIN' ? { user: first } : { full_name: 'Cashier' } });
        await enterPin('0527');
        expect(boundary.callPost).toHaveBeenCalledOnce();
      }
      expect(hasFloorSessionMarker('waiter@example.test')).toBe(false);
      expect(hasFloorSessionMarker(first)).toBe(false);
      expect(replace).not.toHaveBeenCalled();
      expect(container.querySelector('[role=alert]')).not.toBeNull();
    },
  );

  it('keeps a failed-logout guest on password sign-in until authenticated', async () => {
    boundary.callPost.mockResolvedValue({ message: { user: 'waiter@example.test', csrf_token: 'fresh-csrf' } });
    localStorage.setItem('ury_floor_logout_failed', 'waiter@example.test');
    await render();
    expect(container.querySelector('input[type=password]')).not.toBeNull();
    expect(container.querySelector('[aria-label="4-digit PIN"]')).toBeNull();
    expect(localStorage.getItem('ury_floor_logout_failed')).not.toBeNull();
  });

  it('clears the visible PIN after the attempt and ignores a fifth press while busy', async () => {
    let finish!: (value: never) => void;
    boundary.callPost.mockReturnValue(new Promise((resolve) => { finish = resolve; }));
    await render();
    await enterPin('0527');
    expect(container.querySelector('[aria-label="4-digit PIN"]')?.textContent).toBe('●●●●');
    await act(async () => digit('1').click());
    expect(boundary.callPost).toHaveBeenCalledExactlyOnceWith(
      'ury.ury_pos.floor_pin.sign_in', { pin: '0527' },
    );
    await act(async () => {
      finish(undefined as never);
      await Promise.resolve();
    });
    expect(container.querySelector('[aria-label="4-digit PIN"]')?.textContent).toBe('');
  });

  it('shows a stable refusal message and clears the entry after a wrong PIN', async () => {
    boundary.callPost.mockRejectedValue({ message: 'URY_FLOOR_PIN_REFUSED: That PIN did not work.' });
    await render();
    await enterPin('0527');
    expect(container.textContent).toContain("That PIN didn't work");
    expect(container.querySelector('[aria-label="4-digit PIN"]')?.textContent).toBe('');
    expect(replace).not.toHaveBeenCalled();
  });

  it.each([
    ['a rate limit', { message: 'Too Many Requests', httpStatus: 429 }],
    ['a server error', { message: 'Internal Server Error', httpStatus: 500 }],
    ['a network failure', new Error('')],
  ])('shows a try-again message, not a wrong-PIN message, after %s', async (_label, reason) => {
    boundary.callPost.mockRejectedValue(reason);
    await render();
    await enterPin('0527');
    expect(container.textContent).toContain('Could not check the PIN. Try again.');
    expect(container.textContent).not.toContain("That PIN didn't work");
    expect(container.querySelector('[aria-label="4-digit PIN"]')?.textContent).toBe('');
    expect(replace).not.toHaveBeenCalled();
  });

  it.each([
    ['URY_FLOOR_PIN_LOCKED', 'PIN sign-in is paused on this tablet. Ask a manager.'],
    ['URY_FLOOR_TILL_CLOSED', 'Sign in on a manager workstation to open the shift'],
    ['URY_FLOOR_DEVICE_NOT_PAIRED', 'Sign in with username to pair this tablet.'],
  ])('maps %s to its distinct refusal copy', async (code, copy) => {
    boundary.callPost.mockRejectedValue({ message: `${code}: refusal` });
    await render();
    await enterPin('0527');
    expect(container.textContent).toContain(copy);
    expect(container.textContent).not.toContain(code);
  });

  it.each(['URY_FLOOR_TILL_CLOSED', 'URY_FLOOR_DEVICE_NOT_PAIRED'])(
    'changes the live keypad to password-only after %s', async (code) => {
      boundary.callPost.mockRejectedValueOnce({ message: code });
      await render();
      await enterPin('0527');
      expect(container.querySelector('input[type=password]')).not.toBeNull();
      expect(container.querySelector('[aria-label="4-digit PIN"]')).toBeNull();
      expect(container.textContent).not.toContain('Back to PIN');
      if (code === 'URY_FLOOR_TILL_CLOSED') {
        await act(async () => digit('Try PIN again').click());
        expect(digit('1').disabled).toBe(false);
      }
    },
  );

  it.each([
    [{ method: 'Email', setup: true, token_delivery: true, prompt: 'Check your registered email for setup instructions.' }, 'Check your registered email', true],
    [{ method: 'SMS', setup: false, token_delivery: false }, 'could not be delivered', false],
    [{ method: 'OTP App', setup: false }, 'contact your administrator', false],
  ] as const)('displays challenge instructions for %j', async (verification, copy, acceptsOtp) => {
    boundary.login.mockResolvedValueOnce({ tmp_id: 'challenge', verification });
    await render();
    await openUsernameForm();
    await act(async () => {
      setInput(container.querySelector('input[name=user_id]')!, 'waiter@example.test');
      setInput(container.querySelector('input[type=password]')!, 'secret');
      container.querySelector('form')!.requestSubmit();
    });
    expect(container.textContent).toContain(copy);
    expect(!!container.querySelector('input[autocomplete=one-time-code]')).toBe(acceptsOtp);
    expect(replace).not.toHaveBeenCalled();
  });

  it('finishes password sign-in only after Frappe accepts the OTP', async () => {
    setFloorPad({ paired: false, till_open: false });
    boundary.login.mockResolvedValueOnce({ verification: { method: 'Email' }, tmp_id: 'challenge' })
      .mockRejectedValueOnce(new Error('Invalid verification code'))
      .mockResolvedValueOnce({ message: 'Logged In' });
    await render();
    const submit = () => container.querySelector('form')!.requestSubmit();
    await act(async () => {
      setInput(container.querySelector('input[name=user_id]')!, 'waiter@example.test');
      setInput(container.querySelector('input[type=password]')!, 'secret');
      submit();
    });
    expect(replace).not.toHaveBeenCalled();
    expect(sessionStorage.getItem('userAuth')).toBeNull();
    expect(container.querySelector('input[type=password]')).toBeNull();
    const otp = container.querySelector<HTMLInputElement>('input[autocomplete=one-time-code]')!;
    await act(async () => { setInput(otp, '000001'); submit(); });
    expect(container.querySelector('[role=alert]')).not.toBeNull();
    expect(sessionStorage.getItem('userAuth')).toBeNull();
    await act(async () => { setInput(otp, '000002'); submit(); });
    expect(boundary.login).toHaveBeenLastCalledWith({ tmp_id: 'challenge', otp: '000002' });
    expect(hasFloorSessionMarker('waiter@example.test')).toBe(true);
    expect(replace).toHaveBeenCalledExactlyOnceWith('/pos');
  });

  it.each([
    ['floor-waiter', false, true], ['+256700001234', true, true],
    ['floor-waiter', false, false], ['+256700001234', true, false],
  ] as const)('binds alias %s (OTP %s, matching cookie %s) to its own login response', async (alias, otp, matches) => {
    vi.stubGlobal('navigator', { onLine: true });
    const canonical = matches ? 'waiter@example.test' : 'another@example.test';
    if (otp) boundary.login.mockResolvedValueOnce({ tmp_id: 'challenge', verification: { method: 'Email' } });
    boundary.login.mockResolvedValueOnce({ message: 'Logged In', authenticated_user: canonical, full_name: 'Cashier' });
    await render();
    await openUsernameForm();
    await act(async () => {
      setInput(container.querySelector('input[name=user_id]')!, alias);
      setInput(container.querySelector('input[type=password]')!, 'secret');
      container.querySelector('form')!.requestSubmit();
    });
    if (otp) {
      expect(replace).not.toHaveBeenCalled();
      await act(async () => {
        setInput(container.querySelector('input[autocomplete=one-time-code]')!, '000002');
        container.querySelector('form')!.requestSubmit();
      });
    }
    expect(hasFloorSessionMarker('waiter@example.test')).toBe(matches);
    expect(replace).toHaveBeenCalledTimes(matches ? 1 : 0);
  });

  it('replaces a failed logout with confirmed password authentication', async () => {
    boundary.login.mockResolvedValue({ message: 'Logged In' });
    localStorage.setItem('ury_floor_logout_failed', 'waiter@example.test');
    await render();
    const username = container.querySelector<HTMLInputElement>('input[name="user_id"]');
    const password = container.querySelector<HTMLInputElement>('input[name="currentPassword"]');
    expect(username).not.toBeNull();
    expect(password).not.toBeNull();
    await act(async () => {
      setInput(username!, 'waiter@example.test');
      setInput(password!, 'secret');
      container.querySelector<HTMLFormElement>('form')!.requestSubmit();
    });
    expect(boundary.login).toHaveBeenCalledExactlyOnceWith({
      username: 'waiter@example.test', password: 'secret',
    });
    expect(hasFloorSessionMarker('waiter@example.test')).toBe(true);
    expect(localStorage.getItem('ury_floor_logout_failed')).toBeNull();
  });

  it('clears the password after a failed username sign-in', async () => {
    boundary.login.mockRejectedValue(new Error('bad credentials'));
    await render();
    await openUsernameForm();
    const username = container.querySelector<HTMLInputElement>('input[name="user_id"]')!;
    const password = container.querySelector<HTMLInputElement>('input[name="currentPassword"]')!;
    await act(async () => {
      setInput(username, 'waiter@example.test');
      setInput(password, 'secret');
      container.querySelector<HTMLFormElement>('form')!.requestSubmit();
      await Promise.resolve();
    });
    await act(async () => { window.dispatchEvent(new Event('focus')); });
    expect(digit('Back to PIN')).toBeDefined();
    expect(password.value).toBe('');
    expect(sessionStorage.getItem('userAuth')).toBeNull();
  });

  it.each([
    ['unpaired tablet', { paired: false, till_open: true }],
  ])('renders only username sign-in for a Guest on a %s', async (_name, floorPad) => {
    setFloorPad(floorPad);
    await render();
    expect(container.querySelector('input[type=password]')).not.toBeNull();
    expect(container.querySelector('[aria-label="4-digit PIN"]')).toBeNull();
    expect(container.textContent).not.toContain('Captain shell');
  });
});

describe('floor session isolation', () => {
  it('protects both provisional sign-in paths and admits only owner password recovery', async () => {
    pendingOwner = 'waiter@example.test';
    boundary.state.user = { name: pendingOwner, roles: ['URY Captain'], provisional: true };
    boundary.state.posProfile = { name: 'Till' };
    await render();
    await enterPin('0527');
    expect(boundary.callPost).not.toHaveBeenCalled();
    await openUsernameForm();
    const submit = async (username: string) => act(async () => {
      setInput(container.querySelector('input[name=user_id]')!, username);
      setInput(container.querySelector('input[type=password]')!, 'secret');
      container.querySelector('form')!.requestSubmit();
    });
    await submit('another@example.test');
    expect(boundary.login).not.toHaveBeenCalled();
    boundary.login.mockResolvedValueOnce({ message: 'Logged In' });
    await submit(pendingOwner);
    expect(boundary.login).toHaveBeenCalledOnce();
    expect(replace).toHaveBeenCalledExactlyOnceWith('/pos');
    expect(sessionStorage.getItem('userAuth')).toBeNull();
  });

  it('loads the provisional cashier profile on an unpaired till', async () => {
    setFloorPad({ paired: false, till_open: true });
    boundary.state.user = { name: 'cashier@example.test', roles: ['URY Cashier'], provisional: true };
    boundary.state.posProfile = { name: 'Till' };
    await render();
    expect(boundary.state.fetchPosProfile).toHaveBeenCalledExactlyOnceWith();
    expect(container.textContent).toContain('Captain shell');
  });

  it.each([false, true])('keeps a provisional cookie on the paired sign-in screen (tab marker: %s)', async (marker) => {
    if (marker) setFloorSessionMarker('waiter@example.test', false);
    boundary.state.user = { name: 'waiter@example.test', roles: ['URY Captain'], provisional: true };
    boundary.state.posProfile = { custom_floor_stay_signed_in_roles: [] };
    await render();
    expect(container.textContent).not.toContain('Captain shell');
    expect(container.querySelector('[role="status"]')?.textContent).toContain('Offline');
    expect(boundary.logout).not.toHaveBeenCalled();
  });

  it('cold-boots a non-stay user without the tab marker back to the PIN pad', async () => {
    boundary.state.user = { name: 'waiter@example.test', roles: ['URY Captain'] };
    boundary.state.posProfile = { custom_floor_stay_signed_in_roles: [{ role: 'URY Manager' }] };
    await render();
    expect(container.textContent).toContain('Staff sign-in');
    expect(container.textContent).not.toContain('Captain shell');
    expect(boundary.logout).toHaveBeenCalledOnce();
  });

  it('keeps a stay-role user signed in without the tab marker', async () => {
    boundary.state.user = { name: 'captain@example.test', roles: ['URY Captain'] };
    boundary.state.posProfile = { custom_floor_stay_signed_in_roles: [{ role: 'URY Captain' }] };
    await render();
    expect(container.textContent).toContain('Captain shell');
    expect(boundary.logout).not.toHaveBeenCalled();
  });

  it.each([null, 'another@example.test'])('rejects legacy local or mismatched tab identity %s', async (marker) => {
    localStorage.setItem('userAuth', 'true');
    if (marker) sessionStorage.setItem('userAuth', marker);
    boundary.state.user = { name: 'waiter@example.test', roles: ['URY Captain'] };
    boundary.state.posProfile = { name: 'Till' };
    await render();
    expect(container.textContent).not.toContain('Captain shell');
    expect(boundary.logout).toHaveBeenCalledOnce();
  });

  it('keeps a signed-in waiter with the tab marker in the app', async () => {
    setFloorSessionMarker('waiter@example.test', false);
    boundary.state.user = { name: 'waiter@example.test', roles: ['URY Captain'] };
    boundary.state.posProfile = { custom_floor_stay_signed_in_roles: [] };
    await render();
    expect(container.textContent).toContain('Captain shell');
    expect(boundary.logout).not.toHaveBeenCalled();
  });

  it.each([{ paired: false, till_open: false }, { paired: true, till_open: false }, { paired: true, till_open: true }])(
    'retries failed logout and locks the surviving session to password sign-in on %j', async (pad) => {
    setFloorPad(pad);
    boundary.logout.mockResolvedValue(false);
    boundary.state.user = { name: 'waiter@example.test', roles: ['URY Captain'] };
    boundary.state.posProfile = { custom_floor_stay_signed_in_roles: [] };
    localStorage.setItem('ury_floor_logout_failed', 'waiter@example.test');
    await render();
    expect(container.querySelector('input[type=password]')).not.toBeNull();
    expect(container.textContent).not.toContain('Captain shell');
    expect(boundary.logout).toHaveBeenCalledOnce();
    expect(replace).not.toHaveBeenCalled();
    expect(localStorage.getItem('ury_floor_logout_failed')).not.toBeNull();
  });

  it('leaves an unpaired device on the normal signed-in flow', async () => {
    setFloorPad({ paired: false, till_open: false });
    boundary.state.user = { name: 'cashier@example.test', roles: ['URY Cashier'] };
    boundary.state.posProfile = { name: 'POS-1', custom_floor_stay_signed_in_roles: [] };
    await render();
    expect(boundary.state.fetchPosProfile).toHaveBeenCalledExactlyOnceWith();
    expect(container.textContent).toContain('Captain shell');
    expect(boundary.logout).not.toHaveBeenCalled();
  });
});

vi.mock('../src/lib/logout-store', () => ({ readLogoutMarker: async () => false, writeLogoutMarker: async () => {}, readGeneration: async () => 0, writeGeneration: async () => {} }));
