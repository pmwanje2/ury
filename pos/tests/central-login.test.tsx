import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import AuthGuard from '../src/components/AuthGuard';
import FloorPinPad from '../src/components/FloorPinPad';
import { startFloorSso } from '../src/lib/floor-session';

const state = vi.hoisted(() => ({
  user: null as null | { name: string; roles: string[] },
  error: null as string | null, checkAuth: vi.fn(), fetchPosProfile: vi.fn(),
}));
const session = vi.hoisted(() => ({ failed: false }));
vi.mock('../src/store/root-store', () => ({ useRootStore: () => state }));
vi.mock('../src/lib/floor-session', async (original) => ({
  ...await original<typeof import('../src/lib/floor-session')>(),
  currentFloorGeneration: async () => 'current',
  recoverGuestBoot: async () => false,
  readFloorLogoutFailureMarker: async () => session.failed,
  hasFloorLogoutFailureMarker: () => session.failed,
  retryFloorSignOut: (done: (result: string) => void) => {
    done(session.failed ? 'logout_failed' : 'signed_out');
  },
  startFloorSso: vi.fn(),
}));

afterEach(() => {
  delete window.floor_pad;
  state.user = null;
  state.error = null;
  session.failed = false;
  sessionStorage.clear();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

it.each(['signed out', 'logout failed', 'passwordOnly', 'cancelled', 'boot flag'])(
  'offers one central sign-in action on unpaired workstation when %s', async mode => {
    window.floor_pad = {
      central_login: mode !== 'boot flag', paired: false,
      social_logins: [{ name: 'maximus', provider_name: 'Staff' }],
      till_open: true, auth_method: 'pin',
    };
    vi.stubGlobal('frappe', { boot: { central_login: mode === 'boot flag' } });
    if (mode === 'logout failed') {
      state.user = { name: 'last-cashier', roles: [] };
      session.failed = true;
    }
    if (mode === 'cancelled') state.error = 'Sign-in cancelled';
    const { container } = render(mode === 'passwordOnly'
      ? <FloorPinPad usernameOnly />
      : <AuthGuard><main>Workspace</main></AuthGuard>);
    const signIn = await screen.findByRole('button', { name: 'Sign in with MAX\\MUS' });
    const deviceSignOut = screen.getByRole('button', { name: 'Sign out of MAX\\MUS on this device' });
    expect(screen.getAllByRole('button')).toEqual([signIn, deviceSignOut]);
    expect(container.querySelectorAll('input, form')).toHaveLength(0);
    expect(container.querySelectorAll('p')).toHaveLength(1);
    expect(container).not.toHaveTextContent(/ask a POS manager|unpair this device|try PIN again/i);
    fireEvent.click(signIn);
    await waitFor(() => expect(startFloorSso).toHaveBeenCalledWith('maximus', undefined));
  },
);

it.each(['paired open', 'cold boot'])(
  'offers the Floor PIN pad plus secondary Manager sign-in (MAX\\MUS) when %s under central login', async mode => {
    window.floor_pad = {
      central_login: true, paired: true, till_open: true,
      social_logins: [{ name: 'maximus', provider_name: 'Staff' }],
      auth_method: 'pin',
    };
    vi.stubGlobal('frappe', { boot: { central_login: true } });
    if (mode === 'cold boot') state.user = { name: 'last-cashier', roles: [] };
    const { container } = render(<AuthGuard><main>Workspace</main></AuthGuard>);
    expect(await screen.findByLabelText('4-digit PIN')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '1' })).toBeEnabled();
    const managerSignIn = screen.getByRole('button', { name: 'Manager sign-in (MAX\\MUS)' });
    expect(container.querySelectorAll('input, form')).toHaveLength(0);
    expect(container).not.toHaveTextContent(/sign in with username/i);
    fireEvent.click(managerSignIn);
    await waitFor(() => expect(startFloorSso).toHaveBeenCalledWith('maximus', undefined));
  },
);

it('shows till-closed MAX\\MUS sign-in with Try PIN again and zero password inputs when paired closed under central login', async () => {
  window.floor_pad = {
    central_login: true, paired: true, till_open: false,
    social_logins: [{ name: 'maximus', provider_name: 'Staff' }],
  };
  vi.stubGlobal('frappe', { boot: { central_login: true } });
  const { container } = render(<AuthGuard><main>Workspace</main></AuthGuard>);
  expect(await screen.findByRole('heading', { name: 'The till shift is closed' })).toBeInTheDocument();
  const signIn = screen.getByRole('button', { name: 'Sign in with MAX\\MUS' });
  expect(screen.getByRole('button', { name: 'Try PIN again' })).toBeEnabled();
  expect(container.querySelectorAll('input, form')).toHaveLength(0);
  fireEvent.click(signIn);
  await waitFor(() => expect(startFloorSso).toHaveBeenCalledWith('maximus', undefined));
});

it.each(['paired logout failed', 'paired passwordOnly'])(
  'keeps MAX\\MUS sign-in and Try PIN again with zero password inputs on %s under central login', async mode => {
    window.floor_pad = {
      central_login: true, paired: true, till_open: true,
      social_logins: [{ name: 'maximus', provider_name: 'Staff' }],
      auth_method: 'pin',
    };
    vi.stubGlobal('frappe', { boot: { central_login: true } });
    if (mode === 'paired logout failed') {
      state.user = { name: 'last-cashier', roles: [] };
      session.failed = true;
    }
    const { container } = render(mode === 'paired passwordOnly'
      ? <FloorPinPad usernameOnly />
      : <AuthGuard><main>Workspace</main></AuthGuard>);
    const signIn = await screen.findByRole('button', { name: 'Sign in with MAX\\MUS' });
    expect(screen.getByRole('button', { name: 'Try PIN again' })).toBeEnabled();
    expect(container.querySelectorAll('input, form')).toHaveLength(0);
    fireEvent.click(signIn);
    await waitFor(() => expect(startFloorSso).toHaveBeenCalledWith('maximus', undefined));
  },
);

it.each([{ social_logins: [] }, { social_logins: [{ name: 'other', provider_name: 'Other' }] }, {}])(
  'disables central sign-in when the provider is unavailable (%j)', async ({ social_logins }) => {
    window.floor_pad = { central_login: true, social_logins, paired: false, till_open: false };
    const { container } = render(<FloorPinPad />);
    const button = screen.getByRole('button', { name: 'Sign in with MAX\\MUS' });
    expect(button).toBeDisabled();
    expect(screen.getByRole('status')).toHaveTextContent(/unavailable/i);
    expect(container.querySelector('input')).toBeNull();
    fireEvent.click(button);
    expect(startFloorSso).not.toHaveBeenCalled();
  },
);

it.each([undefined, {}, { paired: false, till_open: false }, { central_login: false, policy_error: true }])(
  'retries instead of offering credentials for unknown policy (%j)', async pad => {
    vi.stubGlobal('floor_pad', pad);
    const { container } = render(<AuthGuard><main>Workspace</main></AuthGuard>);
    expect(await screen.findByRole('button', { name: 'Retry' })).toBeEnabled();
    expect(container.querySelector('input')).toBeNull();
  },
);
