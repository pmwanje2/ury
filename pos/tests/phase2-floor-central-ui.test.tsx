import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { IDBFactory } from 'fake-indexeddb';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import AuthGuard from '../src/components/AuthGuard';
import FloorPinPad from '../src/components/FloorPinPad';
import { initI18n } from '../src/i18n';
import en from '../src/i18n/locales/en.json';
import fr from '../src/i18n/locales/fr.json';
import es from '../src/i18n/locales/es.json';
import ar from '../src/i18n/locales/ar.json';
import {
  beginFloorLogin,
  confirmVerifiedLogin,
  finishIdpLogoutReturn,
  floorSignOut,
  hasFloorLogoutFailureMarker,
  hasFloorSessionMarker,
  isStaySignedIn,
  logoutWithFloorMarker,
  pendingIdpLogout,
  setFloorSessionMarker,
  startFloorSso,
  useFloorIdle,
  type FloorPadContext,
} from '../src/lib/floor-session';
import { readLogoutMarker } from '../src/lib/logout-store';
import { testLocks } from './offline-locks';

const outboxControl = vi.hoisted(() => ({
  pendingOwner: null as string | null,
  blockEmptyOutbox: false,
}));

vi.mock('../src/offline/outbox', async (original) => ({
  ...await original<typeof import('../src/offline/outbox')>(),
  queuedOrderOwner: async () => outboxControl.pendingOwner,
  assertOutboxEmpty: async () => {
    if (outboxControl.blockEmptyOutbox || outboxControl.pendingOwner) {
      throw new Error('Offline outbox has pending items');
    }
  },
  withEmptyOutbox: async <T,>(run: () => Promise<T>) => {
    if (outboxControl.blockEmptyOutbox || outboxControl.pendingOwner) {
      throw new Error('Offline outbox has pending items');
    }
    return run();
  },
  withOutboxLogin: async (user: string | null, run: (owner: string | null) => Promise<void>) => {
    if (outboxControl.pendingOwner && user !== outboxControl.pendingOwner) {
      throw new Error('Queued orders belong to another waiter');
    }
    await run(outboxControl.pendingOwner);
  },
}));

const storeState = vi.hoisted(() => ({
  user: null as null | { name: string; roles: string[]; provisional?: boolean },
  isLoading: false,
  error: null as string | null,
  posProfile: null as Record<string, unknown> | null,
  hasAccess: true,
  allowedRoles: ['URY Captain', 'URY Manager', 'URY Cashier'],
  fetchPosProfile: vi.fn(),
  syncOutletProfile: vi.fn(),
  checkAuth: vi.fn(),
}));

vi.mock('../src/store/root-store', () => ({
  useRootStore: (selector?: (state: typeof storeState) => unknown) =>
    selector ? selector(storeState) : storeState,
}));

const coreMocks = vi.hoisted(() => ({
  callPost: vi.fn(),
  callGet: vi.fn(),
  login: vi.fn(),
  getLoggedInUser: vi.fn(),
  logout: vi.fn(),
  disconnectQzPrinter: vi.fn(),
}));

vi.mock('@ury/core', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@ury/core')>();
  return {
    ...actual,
    call: { post: coreMocks.callPost, get: coreMocks.callGet },
    auth: {
      ...actual.auth,
      loginWithUsernamePassword: coreMocks.login,
      getLoggedInUser: coreMocks.getLoggedInUser,
    },
    logout: coreMocks.logout,
    disconnectQzPrinter: coreMocks.disconnectQzPrinter,
  };
});

let replaceMock: ReturnType<typeof vi.fn>;
let reloadMock: ReturnType<typeof vi.fn>;
let assignMock: ReturnType<typeof vi.fn>;

function setPad(pad: Partial<FloorPadContext> & { paired: boolean; till_open: boolean }) {
  Object.defineProperty(window, 'floor_pad', {
    configurable: true,
    value: { idp_logout_url: null, ...pad },
  });
}

function setSessionCookie(user: string | null) {
  document.cookie = user
    ? `user_id=${encodeURIComponent(user)}; Path=/`
    : 'user_id=; Max-Age=0; Path=/';
}

beforeEach(async () => {
  vi.clearAllMocks();
  outboxControl.pendingOwner = null;
  outboxControl.blockEmptyOutbox = false;
  storeState.user = null;
  storeState.isLoading = false;
  storeState.error = null;
  storeState.posProfile = null;
  storeState.hasAccess = true;
  coreMocks.callGet.mockResolvedValue({ message: false });
  coreMocks.callPost.mockReset();
  coreMocks.login.mockReset();
  coreMocks.getLoggedInUser.mockResolvedValue('waiter@example.test');
  coreMocks.logout.mockResolvedValue(true);

  localStorage.clear();
  sessionStorage.clear();
  window.name = '';
  setSessionCookie(null);
  document.cookie = 'ury_floor_generation=; Path=/pos; Max-Age=0';
  document.cookie = 'ury_floor_logout_failed=; Path=/pos; Max-Age=0';
  document.cookie = 'ury_floor_idp_logout_state=; Path=/pos; Max-Age=0';
  history.replaceState(null, '', '/pos');

  vi.stubGlobal('indexedDB', new IDBFactory());
  vi.stubGlobal('navigator', { onLine: true, locks: testLocks() });
  vi.stubGlobal('BroadcastChannel', undefined);
  vi.stubGlobal('frappe', { boot: { receipt_copy_session: 'current', disable_user_pass_login: 1, central_login: true } });

  replaceMock = vi.fn();
  reloadMock = vi.fn();
  assignMock = vi.fn();
  const browserWindow = window;
  vi.stubGlobal('window', new Proxy(browserWindow, {
    get(target, key) {
      if (key === 'location') {
        return {
          replace: replaceMock,
          reload: reloadMock,
          assign: assignMock,
          get href() { return location.href; },
          get origin() { return location.origin; },
          get pathname() { return location.pathname; },
          get search() { return location.search; },
          get hash() { return location.hash; },
          get protocol() { return location.protocol; },
        };
      }
      return Reflect.get(target, key, target);
    },
  }));

  await initI18n('en');
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  localStorage.clear();
  sessionStorage.clear();
  window.name = '';
  setSessionCookie(null);
  document.cookie = 'ury_floor_generation=; Path=/pos; Max-Age=0';
  document.cookie = 'ury_floor_logout_failed=; Path=/pos; Max-Age=0';
  document.cookie = 'ury_floor_idp_logout_state=; Path=/pos; Max-Age=0';
  delete (window as Window & { floor_pad?: unknown }).floor_pad;
});

describe('URY-2: Phase 2 Floor PIN + Central Login UI', () => {
  it('shows the Floor PIN pad plus secondary Manager sign-in (MAX\\MUS) with zero password inputs when paired, central, and till open', async () => {
    setPad({
      central_login: true,
      paired: true,
      till_open: true,
      social_logins: [{ name: 'maximus', provider_name: 'MAX\\MUS' }],
    });
    coreMocks.callPost.mockResolvedValueOnce({
      message: { auth_url: 'https://auth.example.test/authorize?state=mgr-1', previous_session: 'current' },
    });

    const { container } = render(<AuthGuard><main>POS Workspace</main></AuthGuard>);

    expect(await screen.findByLabelText('4-digit PIN')).toBeInTheDocument();
    for (const d of ['0', '1', '2', '3', '4', '5', '6', '7', '8', '9']) {
      expect(screen.getByRole('button', { name: d })).toBeEnabled();
    }
    const managerBtn = screen.getByRole('button', { name: 'Manager sign-in (MAX\\MUS)' });
    expect(managerBtn).toBeEnabled();
    expect(container.querySelectorAll('input, form')).toHaveLength(0);
    expect(container).not.toHaveTextContent(/sign in with username|local password/i);

    fireEvent.click(managerBtn);
    await waitFor(() => {
      expect(coreMocks.callPost).toHaveBeenCalledWith('ury.www.pos.start_floor_sso', { provider: 'maximus' });
      expect(assignMock).toHaveBeenCalledWith('https://auth.example.test/authorize?state=mgr-1');
    });
  });

  it('submits a Floor PIN normally on a paired central tablet when the till is open', async () => {
    setPad({
      central_login: true,
      paired: true,
      till_open: true,
      social_logins: [{ name: 'maximus', provider_name: 'MAX\\MUS' }],
    });
    coreMocks.callPost.mockResolvedValueOnce({
      message: { user: 'waiter@example.test', csrf_token: 'fresh-csrf' },
    });

    render(<FloorPinPad guestSignIn />);
    for (const digit of '0527') {
      fireEvent.click(screen.getByRole('button', { name: digit }));
    }

    await waitFor(() => {
      expect(coreMocks.callPost).toHaveBeenCalledWith('ury.ury_pos.floor_pin.sign_in', { pin: '0527' });
      expect(hasFloorSessionMarker('waiter@example.test')).toBe(true);
      expect(replaceMock).toHaveBeenCalledWith('/pos');
    });
  });

  it('keeps the PIN pad usable on a paired central open tablet even if MAX\\MUS provider is temporarily unavailable', () => {
    setPad({
      central_login: true,
      paired: true,
      till_open: true,
      social_logins: [],
    });

    const { container } = render(<FloorPinPad guestSignIn />);
    expect(screen.getByLabelText('4-digit PIN')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '1' })).toBeEnabled();
    expect(screen.getByRole('button', { name: 'Manager sign-in (MAX\\MUS)' })).toBeDisabled();
    expect(container.querySelectorAll('input, form')).toHaveLength(0);
  });

  it.each([
    ['URY_FLOOR_PIN_LOCKED', /paused on this tablet/i, false],
    ['URY_FLOOR_TILL_CLOSED', /open the shift/i, false],
    ['URY_FLOOR_DEVICE_NOT_PAIRED', /Sign in with MAX\\MUS to pair this tablet/i, true],
  ] as const)(
    'falls back to MAX\\MUS + Try PIN again (never password inputs) when PIN returns %s in central mode',
    async (code, expectedCopy, reloadsOnRetry) => {
      setPad({
        central_login: true,
        paired: true,
        till_open: true,
        social_logins: [{ name: 'maximus', provider_name: 'MAX\\MUS' }],
      });
      coreMocks.callPost.mockRejectedValueOnce({ message: `${code}: refused` });

      const { container } = render(<FloorPinPad guestSignIn />);
      for (const digit of '0527') {
        fireEvent.click(screen.getByRole('button', { name: digit }));
      }

      await waitFor(() => {
        expect(screen.getByRole('button', { name: 'Sign in with MAX\\MUS' })).toBeEnabled();
      });
      expect(container).toHaveTextContent(expectedCopy);
      expect(container.querySelectorAll('input, form')).toHaveLength(0);
      expect(screen.queryByLabelText('4-digit PIN')).toBeNull();

      const retryBtn = screen.getByRole('button', { name: 'Try PIN again' });
      fireEvent.click(retryBtn);
      if (reloadsOnRetry) {
        expect(reloadMock).toHaveBeenCalledOnce();
      } else {
        expect(screen.getByLabelText('4-digit PIN')).toBeInTheDocument();
      }
    },
  );

  it('shows till-closed state with Sign in with MAX\\MUS and Try PIN again (zero password inputs) when paired, central, and till closed', async () => {
    setPad({
      central_login: true,
      paired: true,
      till_open: false,
      social_logins: [{ name: 'maximus', provider_name: 'MAX\\MUS' }],
    });
    coreMocks.callPost.mockResolvedValueOnce({
      message: { auth_url: 'https://auth.example.test/authorize?state=open-till', previous_session: 'current' },
    });

    const { container } = render(<AuthGuard><main>POS Workspace</main></AuthGuard>);

    expect(await screen.findByRole('heading', { name: 'The till shift is closed' })).toBeInTheDocument();
    expect(container).toHaveTextContent(/Sign in with MAX\\MUS to open the shift/i);
    const signIn = screen.getByRole('button', { name: 'Sign in with MAX\\MUS' });
    const tryPin = screen.getByRole('button', { name: 'Try PIN again' });
    expect(container.querySelectorAll('input, form')).toHaveLength(0);

    fireEvent.click(tryPin);
    expect(reloadMock).toHaveBeenCalledOnce();

    fireEvent.click(signIn);
    await waitFor(() => {
      expect(coreMocks.callPost).toHaveBeenCalledWith('ury.www.pos.start_floor_sso', { provider: 'maximus' });
      expect(assignMock).toHaveBeenCalledWith('https://auth.example.test/authorize?state=open-till');
    });
  });

  it('preserves non-central paired behavior with zero SSO buttons on open and closed till', async () => {
    vi.stubGlobal('frappe', { boot: { receipt_copy_session: 'current', disable_user_pass_login: 0, central_login: false } });
    setPad({
      central_login: false,
      paired: true,
      till_open: true,
      social_logins: [{ name: 'maximus', provider_name: 'MAX\\MUS' }],
    });

    const openView = render(<AuthGuard><main>POS Workspace</main></AuthGuard>);
    expect(await screen.findByLabelText('4-digit PIN')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /MAX\\MUS/i })).toBeNull();
    expect(screen.getByRole('button', { name: 'Sign in with username' })).toBeEnabled();
    openView.unmount();

    setPad({
      central_login: false,
      paired: true,
      till_open: false,
      social_logins: [{ name: 'maximus', provider_name: 'MAX\\MUS' }],
    });
    render(<AuthGuard><main>POS Workspace</main></AuthGuard>);
    expect(await screen.findByRole('heading', { name: 'The till shift is closed' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /MAX\\MUS/i })).toBeNull();
    expect(screen.getByRole('button', { name: 'Sign in with username' })).toBeEnabled();
  });
});

describe('URY-2: AuthGuard fallbacks and lockLogoutTab marker hygiene (P1-4, P3-1)', () => {
  it.each([
    ['paired open', true, true],
    ['paired closed', true, false],
    ['unpaired', false, false],
  ] as const)('never traps central %s in a password form on gate=revoked', async (_label, paired, tillOpen) => {
    setPad({
      central_login: true,
      paired,
      till_open: tillOpen,
      social_logins: [{ name: 'maximus', provider_name: 'MAX\\MUS' }],
    });
    storeState.user = { name: 'manager@example.test', roles: ['URY Manager'] };
    sessionStorage.setItem('userAuth', 'revoked');

    const { container } = render(<AuthGuard><main>POS Workspace</main></AuthGuard>);
    expect(await screen.findByRole('button', { name: 'Sign in with MAX\\MUS' })).toBeEnabled();
    expect(container.querySelectorAll('input, form')).toHaveLength(0);
    if (paired) {
      expect(screen.getByRole('button', { name: 'Try PIN again' })).toBeEnabled();
    } else {
      expect(screen.queryByRole('button', { name: 'Try PIN again' })).toBeNull();
    }
  });

  it.each([
    ['paired open', true, true],
    ['paired closed', true, false],
    ['unpaired', false, false],
  ] as const)('never traps central %s in a password form on logoutFailed', async (_label, paired, tillOpen) => {
    setPad({
      central_login: true,
      paired,
      till_open: tillOpen,
      social_logins: [{ name: 'maximus', provider_name: 'MAX\\MUS' }],
    });
    coreMocks.logout.mockResolvedValue(false);
    storeState.user = { name: 'manager@example.test', roles: ['URY Manager'] };
    setSessionCookie('manager@example.test');
    localStorage.setItem('ury_floor_logout_failed', 'manager@example.test');

    const { container } = render(<AuthGuard><main>POS Workspace</main></AuthGuard>);
    expect(await screen.findByRole('button', { name: 'Sign in with MAX\\MUS' })).toBeEnabled();
    expect(container.querySelectorAll('input, form')).toHaveLength(0);
    if (paired) {
      expect(screen.getByRole('button', { name: 'Try PIN again' })).toBeEnabled();
    }
  });

  it('shows owner_required notice with PIN pad + Manager MAX\\MUS and zero password inputs on paired open central outbox recovery', async () => {
    setPad({
      central_login: true,
      paired: true,
      till_open: true,
      social_logins: [{ name: 'maximus', provider_name: 'MAX\\MUS' }],
    });
    outboxControl.pendingOwner = 'waiter@example.test';
    storeState.user = { name: 'waiter@example.test', roles: ['URY Captain'] };
    storeState.posProfile = { name: 'Till', custom_floor_stay_signed_in_roles: [{ role: 'URY Captain' }] };
    // Stay-role / unconfirmed workspace hits UnconfirmedWorkspace -> OwnerSignIn
    const { container } = render(<AuthGuard><main>POS Workspace</main></AuthGuard>);
    expect(await screen.findByText(/account that owns the queued orders/i)).toBeInTheDocument();
    expect(screen.getByLabelText('4-digit PIN')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Manager sign-in (MAX\\MUS)' })).toBeEnabled();
    expect(container.querySelectorAll('input, form')).toHaveLength(0);
  });

  it('clears optimistically written logout-failure markers when logout throws URY_FLOOR_SESSION_MISMATCH (P3-1)', async () => {
    setPad({
      central_login: true,
      paired: true,
      till_open: true,
      social_logins: [{ name: 'maximus', provider_name: 'MAX\\MUS' }],
    });
    const user = 'waiter@example.test';
    setSessionCookie(user);
    const generation = await beginFloorLogin();
    await confirmVerifiedLogin(user, false, generation, 'pin');
    coreMocks.logout.mockRejectedValueOnce(new Error('URY_FLOOR_SESSION_MISMATCH'));

    const result = await floorSignOut();
    expect(result).toBe('logout_failed');
    expect(replaceMock).toHaveBeenCalledWith('/pos');
    // Stale failure markers MUST NOT remain after session mismatch.
    expect(localStorage.getItem('ury_floor_logout_failed')).toBeNull();
    expect(sessionStorage.getItem('ury_floor_logout_failed')).toBeNull();
    expect(await readLogoutMarker()).toBe(false);
    expect(hasFloorLogoutFailureMarker()).toBe(false);

    // And if this locked tab boots under central login while server is another user, it shows MAX\MUS (never password-only).
    storeState.user = { name: 'other@example.test', roles: ['URY Manager'] };
    const { container } = render(<AuthGuard><main>POS Workspace</main></AuthGuard>);
    expect(await screen.findByRole('button', { name: 'Sign in with MAX\\MUS' })).toBeEnabled();
    expect(container.querySelectorAll('input, form')).toHaveLength(0);
  });

  it('clears a stale private sessionStorage retry marker when lockLogoutTab runs for a changed live cookie (P3-1)', async () => {
    const generation = await beginFloorLogin();
    await confirmVerifiedLogin('old-waiter@example.test', false, generation, 'pin');
    sessionStorage.setItem('ury_floor_logout_failed', generation);
    // Live cookie already changed to someone else (e.g., Desk sign-in).
    setSessionCookie('new-user@example.test');

    const signedOut = await logoutWithFloorMarker(undefined, 'old-waiter@example.test', true);
    expect(signedOut).toBe(false);
    expect(sessionStorage.getItem('ury_floor_logout_failed')).toBeNull();
    expect(hasFloorLogoutFailureMarker()).toBe(false);
  });
});

describe('URY-2: useFloorIdle on paired devices under Phase 2 (P1-3)', () => {
  function IdleHarness({
    user,
    profile,
  }: {
    user: { name: string; roles: string[] } | null;
    profile: { floor_idle_signout_seconds?: number; custom_floor_stay_signed_in_roles?: Array<{ role?: string }> } | null;
  }) {
    useFloorIdle(user, profile);
    return <div>Active session</div>;
  }

  it.each([
    ['paired floor_sso open till with stay role', { central_login: true, paired: true, till_open: true, auth_method: 'floor_sso' as const }],
    ['paired floor_sso closed till with stay role', { central_login: true, paired: true, till_open: false, auth_method: 'floor_sso' as const }],
    ['paired central open till without auth_method and with stay role', { central_login: true, paired: true, till_open: true }],
    ['paired central closed till without auth_method and with stay role', { central_login: true, paired: true, till_open: false }],
    ['paired floor_sso even if central_login flag is false', { central_login: false, paired: true, till_open: false, auth_method: 'floor_sso' as const }],
  ])('arms idle lock and signs out after idleSeconds on %s', async (_label, pad) => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'Date'] });
    if (pad.central_login === false) {
      vi.stubGlobal('frappe', { boot: { receipt_copy_session: 'current', disable_user_pass_login: 0, central_login: false } });
    }
    setPad(pad);
    const manager = { name: 'manager@example.test', roles: ['URY Manager'] };
    setSessionCookie(manager.name);
    setFloorSessionMarker(manager.name, false);

    render(
      <IdleHarness
        user={manager}
        profile={{
          floor_idle_signout_seconds: 60,
          custom_floor_stay_signed_in_roles: [{ role: 'URY Manager' }],
        }}
      />,
    );

    await act(async () => vi.advanceTimersByTimeAsync(59_999));
    expect(coreMocks.logout).not.toHaveBeenCalled();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
      for (let i = 0; i < 30; i++) await vi.advanceTimersByTimeAsync(0);
    });
    expect(coreMocks.logout).toHaveBeenCalledOnce();
    expect(replaceMock).toHaveBeenCalledWith('/pos');
  });

  it('does NOT arm idle lock for an unpaired central cashier workstation with a stay-signed-in role', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'Date'] });
    setPad({
      central_login: true,
      paired: false,
      till_open: true,
      auth_method: 'social_unverified',
    });
    const cashier = { name: 'cashier@example.test', roles: ['URY Cashier'] };
    setSessionCookie(cashier.name);
    setFloorSessionMarker(cashier.name, false);

    render(
      <IdleHarness
        user={cashier}
        profile={{
          floor_idle_signout_seconds: 60,
          custom_floor_stay_signed_in_roles: [{ role: 'URY Cashier' }],
        }}
      />,
    );

    expect(isStaySignedIn(cashier, { custom_floor_stay_signed_in_roles: [{ role: 'URY Cashier' }] })).toBe(true);
    await act(async () => vi.advanceTimersByTimeAsync(120_000));
    expect(coreMocks.logout).not.toHaveBeenCalled();
  });

  it('does NOT arm idle lock on paired floor_sso when floor_idle_signout_seconds is 0', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'Date'] });
    setPad({
      central_login: true,
      paired: true,
      till_open: true,
      auth_method: 'floor_sso',
    });
    const manager = { name: 'manager@example.test', roles: ['URY Manager'] };
    setSessionCookie(manager.name);
    setFloorSessionMarker(manager.name, false);

    render(
      <IdleHarness
        user={manager}
        profile={{
          floor_idle_signout_seconds: 0,
          custom_floor_stay_signed_in_roles: [{ role: 'URY Manager' }],
        }}
      />,
    );

    await act(async () => vi.advanceTimersByTimeAsync(120_000));
    expect(coreMocks.logout).not.toHaveBeenCalled();
  });

  it('respects offline outbox protection when paired floor_sso idle lock fires', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'Date'] });
    outboxControl.blockEmptyOutbox = true;
    setPad({
      central_login: true,
      paired: true,
      till_open: false,
      auth_method: 'floor_sso',
    });
    const manager = { name: 'manager@example.test', roles: ['URY Manager'] };
    setSessionCookie(manager.name);
    setFloorSessionMarker(manager.name, false);

    render(
      <IdleHarness
        user={manager}
        profile={{
          floor_idle_signout_seconds: 60,
          custom_floor_stay_signed_in_roles: [{ role: 'URY Manager' }],
        }}
      />,
    );

    await act(async () => vi.advanceTimersByTimeAsync(60_000));
    expect(coreMocks.logout).not.toHaveBeenCalled();
    expect(hasFloorSessionMarker(manager.name)).toBe(true);
    expect(replaceMock).not.toHaveBeenCalled();
  });

  it('arms idle lock inside AuthGuard for a confirmed floor_sso manager even when the till is closed', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'Date'] });
    setPad({
      central_login: true,
      paired: true,
      till_open: false,
      auth_method: 'floor_sso',
      social_provider: 'maximus',
    });
    const manager = { name: 'manager@example.test', roles: ['URY Manager'] };
    storeState.user = manager;
    storeState.posProfile = {
      name: 'Grill Room POS',
      floor_idle_signout_seconds: 60,
      custom_floor_stay_signed_in_roles: [{ role: 'URY Manager' }],
    };
    setSessionCookie(manager.name);
    setFloorSessionMarker(manager.name, false);

    render(<AuthGuard><main>Open Till Screen</main></AuthGuard>);
    await act(async () => {
      for (let i = 0; i < 30; i++) await vi.advanceTimersByTimeAsync(0);
    });
    expect(screen.getByText('Open Till Screen')).toBeInTheDocument();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(60_000);
      for (let i = 0; i < 30; i++) await vi.advanceTimersByTimeAsync(0);
    });
    expect(coreMocks.logout).toHaveBeenCalledOnce();
    expect(replaceMock).toHaveBeenCalledWith('/pos');
  });
});

describe('URY-2: One-shot pendingIdpLogout and central recovery affordance (P1-6, P3-1)', () => {
  const LOGOUT_KEY = 'ury_floor_idp_logout_state';
  const ENDPOINT = 'https://auth.example.test/realms/maximus/protocol/openid-connect/logout?client_id=tenant-web';

  it('clears pendingIdpLogout BEFORE navigating to Keycloak so a failed redirect does not loop', async () => {
    setPad({
      central_login: true,
      paired: false,
      till_open: false,
      idp_logout_url: ENDPOINT,
      social_logins: [{ name: 'maximus', provider_name: 'MAX\\MUS' }],
    });
    localStorage.setItem(LOGOUT_KEY, JSON.stringify({ state: 'nonce-1', createdAt: Date.now() }));

    let markerDuringReplace: string | null = 'not-checked';
    replaceMock.mockImplementationOnce(() => {
      markerDuringReplace = localStorage.getItem(LOGOUT_KEY);
    });

    await startFloorSso('maximus');
    expect(replaceMock).toHaveBeenCalledExactlyOnceWith(`${ENDPOINT}&state=nonce-1`);
    expect(markerDuringReplace).toBeNull();
    expect(pendingIdpLogout()).toBeNull();
    expect(coreMocks.callPost).not.toHaveBeenCalled();

    // Subsequent sign-in attempt goes straight to SSO instead of looping on logout.
    coreMocks.callPost.mockResolvedValueOnce({
      message: { auth_url: 'https://auth.example.test/authorize?state=fresh', previous_session: 'current' },
    });
    await startFloorSso('maximus');
    expect(coreMocks.callPost).toHaveBeenCalledWith('ury.www.pos.start_floor_sso', { provider: 'maximus' });
    expect(assignMock).toHaveBeenCalledWith('https://auth.example.test/authorize?state=fresh');
  });

  it('shows ONE clear cause-and-next-step error and exits the loop when Keycloak returns without ?state= (Invalid redirect uri)', async () => {
    setPad({
      central_login: true,
      paired: false,
      till_open: false,
      idp_logout_url: ENDPOINT,
      social_logins: [{ name: 'maximus', provider_name: 'MAX\\MUS' }],
    });
    localStorage.setItem(LOGOUT_KEY, JSON.stringify({ state: 'nonce-loop', createdAt: Date.now() }));

    // 1. User returns to /pos with pending marker -> central mode shows Finish signing out + notice.
    const firstVisit = render(<FloorPinPad guestSignIn />);
    expect(screen.getByRole('button', { name: 'Finish signing out of MAX\\MUS' })).toBeEnabled();
    expect(firstVisit.container).toHaveTextContent(/sign-out did not finish/i);

    // 2. User taps Finish signing out -> marker cleared before navigating to Keycloak.
    fireEvent.click(screen.getByRole('button', { name: 'Finish signing out of MAX\\MUS' }));
    await waitFor(() => expect(replaceMock).toHaveBeenCalledWith(`${ENDPOINT}&state=nonce-loop`));
    expect(localStorage.getItem(LOGOUT_KEY)).toBeNull();
    firstVisit.unmount();

    // 3. Keycloak returned "Invalid redirect uri" and user navigates back to /pos without ?state=.
    const returnVisit = render(<FloorPinPad guestSignIn />);
    expect(returnVisit.container).toHaveTextContent(/could not finish signing out of MAX\\MUS/i);
    // Button is now Sign in with MAX\MUS (no loop!), and explicit device sign-out link remains reachable.
    const signInBtn = screen.getByRole('button', { name: 'Sign in with MAX\\MUS' });
    expect(screen.getByRole('button', { name: 'Sign out of MAX\\MUS on this device' })).toBeEnabled();

    // 4. Clicking Sign in proceeds directly to SSO (no loop).
    coreMocks.callPost.mockResolvedValueOnce({
      message: { auth_url: 'https://auth.example.test/authorize?state=ok', previous_session: 'current' },
    });
    fireEvent.click(signInBtn);
    await waitFor(() => expect(assignMock).toHaveBeenCalledWith('https://auth.example.test/authorize?state=ok'));
    returnVisit.unmount();

    // 5. Next reload does not keep showing the one-shot error forever.
    const cleanVisit = render(<FloorPinPad guestSignIn />);
    expect(cleanVisit.container).not.toHaveTextContent(/could not finish signing out of MAX\\MUS/i);
  });

  it('clears the attempted logout cleanly with no error when Keycloak returns with matching ?state=', async () => {
    setPad({
      central_login: true,
      paired: false,
      till_open: false,
      idp_logout_url: ENDPOINT,
      social_logins: [{ name: 'maximus', provider_name: 'MAX\\MUS' }],
    });
    localStorage.setItem(LOGOUT_KEY, JSON.stringify({ state: 'nonce-ok', createdAt: Date.now() }));
    await startFloorSso('maximus');
    expect(localStorage.getItem(LOGOUT_KEY)).toBeNull();

    history.replaceState(null, '', '/pos?state=nonce-ok&keep=1');
    const view = render(<FloorPinPad guestSignIn />);
    expect(location.search).toBe('?keep=1');
    expect(view.container).not.toHaveTextContent(/could not finish signing out/i);
    expect(screen.getByRole('button', { name: 'Sign in with MAX\\MUS' })).toBeEnabled();
    expect(finishIdpLogoutReturn()).toBe('none');
  });

  it('shows clear error and clears marker when window.location.replace throws during pending logout', async () => {
    setPad({
      central_login: true,
      paired: false,
      till_open: false,
      idp_logout_url: ENDPOINT,
      social_logins: [{ name: 'maximus', provider_name: 'MAX\\MUS' }],
    });
    localStorage.setItem(LOGOUT_KEY, JSON.stringify({ state: 'nonce-throw', createdAt: Date.now() }));
    replaceMock.mockImplementationOnce(() => { throw new Error('Navigation blocked'); });

    const view = render(<FloorPinPad guestSignIn />);
    fireEvent.click(screen.getByRole('button', { name: 'Finish signing out of MAX\\MUS' }));
    await waitFor(() => {
      expect(view.container).toHaveTextContent(/could not finish signing out of MAX\\MUS/i);
    });
    expect(localStorage.getItem(LOGOUT_KEY)).toBeNull();
    expect(screen.getByRole('button', { name: 'Sign in with MAX\\MUS' })).toBeEnabled();
  });

  it.each([
    ['unpaired central', false, false],
    ['paired closed central', true, false],
    ['paired open central', true, true],
  ] as const)('exposes Finish signing out and Sign out of MAX\\MUS on this device in %s mode', async (_label, paired, tillOpen) => {
    setPad({
      central_login: true,
      paired,
      till_open: tillOpen,
      idp_logout_url: ENDPOINT,
      social_logins: [{ name: 'maximus', provider_name: 'MAX\\MUS' }],
    });

    // Without pending marker: "Sign out of MAX\MUS on this device" is reachable and performs one-shot logout.
    const view = render(<FloorPinPad guestSignIn />);
    const deviceSignOut = screen.getByRole('button', { name: 'Sign out of MAX\\MUS on this device' });
    expect(deviceSignOut).toBeEnabled();
    fireEvent.click(deviceSignOut);
    await waitFor(() => expect(replaceMock).toHaveBeenCalledOnce());
    const targetUrl = new URL(replaceMock.mock.calls[0][0] as string);
    expect(targetUrl.origin + targetUrl.pathname).toBe('https://auth.example.test/realms/maximus/protocol/openid-connect/logout');
    expect(targetUrl.searchParams.get('state')).toMatch(/^[a-f0-9-]{36}$/i);
    expect(localStorage.getItem(LOGOUT_KEY)).toBeNull();
    view.unmount();

    // With pending marker: "Finish signing out of MAX\MUS" is shown in central mode too.
    sessionStorage.clear();
    localStorage.setItem(LOGOUT_KEY, JSON.stringify({ state: 'nonce-central', createdAt: Date.now() }));
    render(<FloorPinPad guestSignIn />);
    expect(screen.getByRole('button', { name: 'Finish signing out of MAX\\MUS' })).toBeEnabled();
  });
});

describe('URY-2: i18n parity for new floor_pin keys across all POS locales', () => {
  const newKeys = [
    'manager_sso',
    'central_till_closed_help',
    'central_device_not_paired',
    'finish_logout_notice',
    'idp_logout_failed',
    'sign_out_idp',
  ] as const;

  const placeholders = (text: string) => (text.match(/\{\{\w+\}\}/g) ?? []).sort().join(',');

  it.each([['en', en], ['fr', fr], ['es', es], ['ar', ar]] as const)(
    'defines all new floor_pin copy cleanly without vendor or POS Profile jargon in %s',
    (_locale, catalog) => {
      const enFloorPin = en.floor_pin as Record<string, string>;
      const locFloorPin = catalog.floor_pin as Record<string, string>;
      for (const key of newKeys) {
        const value = locFloorPin[key];
        expect(typeof value, `${_locale}.floor_pin.${key}`).toBe('string');
        expect(value?.trim(), `${_locale}.floor_pin.${key} non-empty`).toBeTruthy();
        expect(placeholders(value ?? '')).toBe(placeholders(enFloorPin[key] ?? ''));
        expect(value).not.toMatch(/POS Profile|\bDesk\b|Keycloak|Frappe|ERPNext/i);
      }
    },
  );
});
