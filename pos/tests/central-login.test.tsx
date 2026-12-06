import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import AuthGuard from '../src/components/AuthGuard';
import FloorPinPad from '../src/components/FloorPinPad';
import { startFloorSso } from '../src/lib/floor-session';
import mosaicLogin from '../../mosaic/src/views/Login.vue?raw';
import uryposLogin from '../../urypos/src/components/Login.vue?raw';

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

it.each(['signed out', 'cold boot', 'logout failed', 'passwordOnly', 'paired open', 'paired closed', 'cancelled', 'boot flag'])(
  'offers one central sign-in action when %s', async mode => {
    window.floor_pad = {
      central_login: mode !== 'boot flag', paired: mode.startsWith('paired') || mode === 'cold boot',
      till_open: mode !== 'paired closed', idp_logout_url: null, auth_method: 'pin',
    };
    vi.stubGlobal('frappe', { boot: { central_login: mode === 'boot flag' } });
    if (mode === 'cold boot' || mode === 'logout failed') state.user = { name: 'last-cashier', roles: [] };
    if (mode === 'logout failed') session.failed = true;
    if (mode === 'cancelled') state.error = 'Sign-in cancelled';
    const { container } = render(mode === 'passwordOnly'
      ? <FloorPinPad usernameOnly />
      : <AuthGuard><main>Workspace</main></AuthGuard>);
    const signIn = await screen.findByRole('button', { name: 'Sign in with MAX\\MUS' });
    expect(screen.getAllByRole('button')).toEqual([signIn]);
    expect(container.querySelectorAll('input, form')).toHaveLength(0);
    expect(container.querySelectorAll('p')).toHaveLength(1);
    expect(container).not.toHaveTextContent(/ask a POS manager|unpair this device|try PIN again/i);
    fireEvent.click(signIn);
    await waitFor(() => expect(startFloorSso).toHaveBeenCalledWith('maximus', undefined));
  },
);

it.each([['mosaic', mosaicLogin], ['urypos', uryposLogin]])(
  '%s guards its form and sends central sign-in to the site login', (_, source) => {
    expect(source).toContain('v-if="!centralLogin"');
    expect(source).toMatch(/if \(this\.centralLogin\)[\s\S]*?window\.location\.replace\(["']\/login["']\)/);
  },
);
