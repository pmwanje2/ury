import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { MemoryRouter } from 'react-router-dom';
import { ApprovalPinProvider } from '../src/components/ApprovalPinProvider';
import Header from '../src/components/Header';
import Settings from '../src/pages/Settings';
import { ownedSessionKey } from '@ury/core';
import { floorPinError } from '../src/lib/floor-pin-errors';
import { initI18n, t } from '../src/i18n';
import en from '../src/i18n/locales/en.json';
import fr from '../src/i18n/locales/fr.json';
import es from '../src/i18n/locales/es.json';
import ar from '../src/i18n/locales/ar.json';
import { usePOSStore } from '../src/store/pos-store';
import { useRootStore } from '../src/store/root-store';
import { saveTabletSignInSettings } from '../src/lib/tablet-signin-api';
import type { PosProfileCombined } from '../src/lib/pos-profile-api';

const { callGet, callPost, pinStatus } = vi.hoisted(() => ({
  callGet: vi.fn(),
  callPost: vi.fn(),
  pinStatus: vi.fn(),
}));

vi.mock('@ury/core', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@ury/core')>()),
  call: { get: callGet, post: callPost },
  isPrintStatusDisabled: () => true,
}));
vi.mock('../src/lib/override-api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../src/lib/override-api')>()),
  getMyPinStatus: pinStatus,
}));
vi.mock('../src/components/ReceiptCalibrationCard', () => ({ default: () => null }));
vi.mock('../src/components/POSCloseFlow', () => ({ default: () => null }));
vi.mock('../src/components/PrinterWatch', () => ({ PrinterStatusButton: () => null }));
vi.mock('../src/components/FloorAlertsBell', () => ({ default: () => null }));
vi.mock('../src/offline/use-outbox', () => ({
  useOutbox: () => ({ offline: false, replaying: false, rows: [] }),
}));

const OWNER_NOTICE = 'Only an owner or Accounts Manager can change waiter PIN sign-in.';
const PROFILE_NAME = 'Tankhill Grill Room POS';
const PROFILE_URL = `/api/resource/POS%20Profile/${encodeURIComponent(PROFILE_NAME)}`;

function makeProfile(overrides: Partial<PosProfileCombined> = {}): PosProfileCombined {
  return {
    name: PROFILE_NAME,
    pos_profile: PROFILE_NAME,
    owner: 'Administrator',
    creation: '2026-11-01 08:00:00',
    modified: '2026-12-11 10:00:00',
    modified_by: 'owner@example.test',
    docstatus: 0,
    idx: 0,
    company: 'Tankhill Hotel',
    customer: 'Walk-In',
    country: 'Uganda',
    disabled: 0,
    warehouse: 'Grill Bar - TH',
    campaign: null,
    company_address: null,
    restaurant: 'Tankhill Grill',
    branch: 'Tankhill Grill',
    currency: 'UGX',
    role_allowed_for_billing: [],
    waiter: 'waiter@example.test',
    cashier: 'cashier@example.test',
    print_format: 'Thermal Receipt',
    qz_print: 0,
    qz_host: null,
    printer: null,
    print_type: 'Network',
    tableAttention: 10,
    paid_limit: 0,
    disable_rounded_total: 0,
    enable_discount: 0,
    multiple_cashier: 0,
    floor_pin_login: false,
    floor_idle_signout_seconds: 0,
    floor_signout_after_send: 0,
    floor_device_epoch: 3,
    can_configure_floor_login: true,
    can_write_pos_profile: true,
    can_unpair_all_tablets: true,
    ...overrides,
  };
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function seedStores(profile: PosProfileCombined, user = { name: 'owner@example.test', full_name: 'Owner', roles: ['Accounts Manager'] }) {
  document.cookie = `user_id=${encodeURIComponent(user.name)}`;
  useRootStore.setState({ user, posProfile: profile });
  usePOSStore.setState({
    posProfile: profile,
    lastConfirmedOutlet: { owner: user.name, name: profile.name },
  });
}

function renderSettings() {
  return render(
    <MemoryRouter initialEntries={['/settings']}>
      <ApprovalPinProvider>
        <Settings />
      </ApprovalPinProvider>
    </MemoryRouter>,
  );
}

describe('POS Settings — Tablet sign-in (URY-3)', () => {
  let fetchMock: ReturnType<typeof vi.fn>;

  beforeEach(async () => {
    await initI18n('en');
    localStorage.clear();
    sessionStorage.clear();
    vi.clearAllMocks();
    fetchMock = vi.fn();
    vi.stubGlobal('fetch', fetchMock);
    vi.stubGlobal('csrf_token', 'test-csrf-token');
    vi.stubGlobal('floor_pad', { paired: false, till_open: false, central_login: false });
    callGet.mockImplementation(async (method: string) => {
      if (method === 'frappe.client.has_permission') return { message: { has_permission: true } };
      return { message: [] };
    });
    callPost.mockResolvedValue({ message: {} });
    pinStatus.mockResolvedValue({ has_pin: false });
  });

  afterEach(() => {
    document.cookie = 'user_id=; max-age=0';
    usePOSStore.setState({ posProfile: null, lastConfirmedOutlet: null });
    useRootStore.setState({ user: null, posProfile: null });
    vi.unstubAllGlobals();
  });

  const tankhill = {
    ready: false, policy_enabled: true, profile_pairable: true, floor_roles_configured: true,
    manager_role_eligible: true, manager_pin_count: 0, staff_pin_count: 4, caller_is_manager: true,
    caller_can_enroll_self: true, caller_has_floor_pin: false, blocking_reasons: ['NO_MANAGER_PIN' as const],
  };

  it('guides Tankhill from the checklist to the caller, then refreshes both stores and cache', async () => {
    const profile = makeProfile({ floor_pin_login: true, floor_pairing_readiness: tankhill });
    seedStores(profile);
    const key = ownedSessionKey('posProfile')!;
    sessionStorage.setItem(key, JSON.stringify(profile));
    const ready = { ...tankhill, ready: true, blocking_reasons: [], manager_pin_count: 1,
      caller_has_floor_pin: true, caller_can_enroll_self: false };
    callGet.mockImplementation(async (method: string) => {
      if (method.endsWith('pin_staff')) return { message: [
        { user: 'a', full_name: 'Amy', has_pin: false, can_issue: true },
        { user: 'owner@example.test', full_name: 'Zoe', has_pin: false, can_issue: true, is_self: true, is_manager: true },
      ] };
      if (method.endsWith('getPosProfileFull')) return { message: { ...profile, floor_pairing_readiness: ready } };
      return { message: { has_permission: true } };
    });
    callPost.mockResolvedValue({ message: { pin: '5283' } });
    renderSettings();
    const steps = await screen.findAllByRole('listitem');
    expect(steps).toHaveLength(3);
    expect(steps[0]).toHaveTextContent(/waiter PIN sign-in/i);
    expect(steps[1]).toHaveTextContent(/floor and manager roles/i);
    expect(steps[2]).toHaveTextContent(/manager floor PIN/i);
    for (const name of ['Sign-In Policy', 'Shift Lock Rules', 'Emergency Device Reset']) {
      expect(screen.getByRole('heading', { name })).toBeVisible();
    }
    fireEvent.click(screen.getByRole('button', { name: 'Enroll my Floor PIN' }));
    const staff = within(await screen.findByRole('dialog'));
    expect(await staff.findByText(/personal Approval PIN/i)).toBeVisible();
    expect(staff.getByText('Zoe').compareDocumentPosition(staff.getByText('Amy')) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    fireEvent.click(staff.getAllByRole('button', { name: 'Give PIN' })[0]);
    expect(await staff.findByText('5283')).toBeVisible();
    expect(callPost).toHaveBeenCalledWith('ury.ury_pos.floor_pin.issue_pin', { pos_profile: PROFILE_NAME, user: 'owner@example.test' });
    await waitFor(() => expect(usePOSStore.getState().posProfile?.floor_pairing_readiness).toEqual(ready));
    expect(useRootStore.getState().posProfile?.floor_pairing_readiness).toEqual(ready);
    expect(JSON.parse(sessionStorage.getItem(key)!).floor_pairing_readiness).toEqual(ready);
    fireEvent.click(staff.getByText('Done'));
    fireEvent.click(staff.getByText('Close'));
    fireEvent.click(screen.getByText('Pair this tablet'));
    expect(screen.getByRole('button', { name: 'Pair tablet' })).toBeEnabled();
  });

  it.each(['NO_FLOOR_ROLES', 'MANAGER_ROLE_NOT_ELIGIBLE', 'NO_MANAGER_PIN'] as const)(
    'explains %s without offering ineligible self-enrollment', async reason => {
      seedStores(makeProfile({ floor_pin_login: true, floor_pairing_readiness: {
        ...tankhill, caller_can_enroll_self: false, floor_roles_configured: reason !== 'NO_FLOOR_ROLES',
        manager_role_eligible: reason === 'NO_MANAGER_PIN', blocking_reasons: [reason],
      } }));
      renderSettings();
      expect(await screen.findByText(reason === 'NO_MANAGER_PIN' ? /active outlet manager/i : /owner or Accounts Manager.*role/i)).toBeVisible();
      expect(screen.queryByText(/Enroll my Floor PIN/i)).toBeNull();
    },
  );

  it('distinguishes unavailable readiness from a ready outlet', async () => {
    seedStores(makeProfile({ floor_pin_login: true, floor_pairing_readiness: null }));
    renderSettings();
    expect(await screen.findByText(/readiness is unavailable/i)).toBeVisible();
    fireEvent.click(screen.getByText('Pair this tablet'));
    expect(screen.getByRole('button', { name: 'Pair tablet' })).toBeDisabled();
  });

  it.each([true, false])('requires full sign-in for tablet administration (server flag %s)', async flag => {
    seedStores(makeProfile({ floor_pin_login: true, is_pin_session: flag }));
    if (!flag) vi.stubGlobal('floor_pad', { paired: true, auth_method: 'pin' });
    renderSettings();
    expect(await screen.findByText(/full account to manage tablet settings/i)).toBeVisible();
    expect(screen.queryByRole('switch', { name: en.tablet_signin.pin_login_label })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Staff PINs' })).toBeNull();
    expect(screen.queryByText('Pair this tablet')).toBeNull();
  });

  it('uses the post-unpair policy when another owner switched it off', async () => {
    seedStores(makeProfile({ floor_pin_login: true }));
    const after = { custom_floor_pin_login: 0, custom_floor_device_epoch: 4 };
    fetchMock.mockResolvedValueOnce(jsonResponse({ data: { custom_floor_pin_login: 1, custom_floor_device_epoch: 3 } }))
      .mockResolvedValueOnce(jsonResponse({ data: after })).mockResolvedValueOnce(jsonResponse({ data: after }));
    renderSettings();
    fireEvent.click(await screen.findByText('Unpair all tablets'));
    fireEvent.click(within(await screen.findByRole('dialog')).getByText('Unpair all tablets'));
    expect(await screen.findByText(en.tablet_signin.unpair_all_done_off)).toBeVisible();
    expect(screen.getByRole('switch', { name: en.tablet_signin.pin_login_label })).not.toBeChecked();
  });

  it('retires stale readiness when the post-save profile refresh fails', async () => {
    seedStores(makeProfile({ floor_pin_login: true, floor_pairing_readiness: {
      ...tankhill, manager_pin_count: 1, ready: true, blocking_reasons: [],
    } }));
    callGet.mockImplementation(async (method: string) => {
      if (method.endsWith('getPosProfileFull')) throw new Error('offline');
      return { message: { has_permission: true } };
    });
    fetchMock.mockImplementation(async () => jsonResponse({ data: {
      custom_floor_pin_login: 1, custom_floor_idle_signout_seconds: 60,
    } }));
    renderSettings();
    fireEvent.change(await screen.findByLabelText('Lock after inactivity'), { target: { value: '60' } });
    fireEvent.click(screen.getByText('Save'));
    expect(await screen.findByText('Saved')).toBeVisible();
    expect(await screen.findByText(/readiness is unavailable/i)).toBeVisible();
    expect(usePOSStore.getState().posProfile?.floor_pairing_readiness).toBeNull();
  });

  it('lets an owner save Tablet sign-in settings via native REST PUT + readback and immediately enables Staff PINs & Pair this tablet', async () => {
    seedStores(makeProfile({
      floor_pin_login: false,
      floor_idle_signout_seconds: 0,
      floor_signout_after_send: 0,
      floor_device_epoch: 3,
      can_configure_floor_login: true,
    }));

    fetchMock
      .mockResolvedValueOnce(jsonResponse({
        data: {
          name: PROFILE_NAME,
          custom_floor_pin_login: 1,
          custom_floor_idle_signout_seconds: 60,
          custom_floor_signout_after_send: 1,
          custom_floor_device_epoch: 3,
        },
      }))
      .mockResolvedValueOnce(jsonResponse({
        data: {
          name: PROFILE_NAME,
          custom_floor_pin_login: 1,
          custom_floor_idle_signout_seconds: 60,
          custom_floor_signout_after_send: 1,
          custom_floor_device_epoch: 3,
        },
      }));

    renderSettings();

    expect(await screen.findByRole('heading', { name: 'Tablet sign-in' })).toBeVisible();

    const staffPinsBtn = screen.getByRole('button', { name: 'Staff PINs' });
    const pairBtn = screen.getByRole('button', { name: 'Pair this tablet' });
    expect(staffPinsBtn).toBeDisabled();
    expect(pairBtn).toBeDisabled();

    const pinSwitch = screen.getByRole('switch', { name: 'Waiters sign in with a PIN on paired tablets' });
    const idleSelect = screen.getByLabelText('Lock after inactivity') as HTMLSelectElement;
    const sendSwitch = screen.getByRole('switch', { name: 'Sign out after sending an order' });

    expect(pinSwitch).toHaveAttribute('aria-checked', 'false');
    expect(idleSelect.value).toBe('0');
    expect(sendSwitch).toHaveAttribute('aria-checked', 'false');

    fireEvent.click(pinSwitch);
    fireEvent.change(idleSelect, { target: { value: '60' } });
    fireEvent.click(sendSwitch);

    fireEvent.click(screen.getByRole('button', { name: 'Save' }));

    await waitFor(() => expect(screen.getByText('Saved')).toBeVisible());

    expect(fetchMock).toHaveBeenCalledTimes(2);
    const [putUrl, putInit] = fetchMock.mock.calls[0];
    expect(putUrl).toBe(PROFILE_URL);
    expect(putInit.method).toBe('PUT');
    expect(new Headers(putInit.headers).get('X-Frappe-CSRF-Token')).toBe('test-csrf-token');
    expect(JSON.parse(putInit.body as string)).toEqual({
      custom_floor_pin_login: 1,
      custom_floor_idle_signout_seconds: 60,
      custom_floor_signout_after_send: 1,
    });
    expect(JSON.parse(putInit.body as string)).not.toHaveProperty('custom_floor_device_epoch');

    const [getUrl, getInit] = fetchMock.mock.calls[1];
    expect(getUrl).toBe(PROFILE_URL);
    expect(getInit.method).toBe('GET');

    expect(usePOSStore.getState().posProfile).toMatchObject({
      floor_pin_login: true,
      floor_idle_signout_seconds: 60,
      floor_signout_after_send: 1,
    });
    expect(screen.getByRole('button', { name: 'Staff PINs' })).toBeEnabled();
    expect(screen.getByRole('button', { name: 'Pair this tablet' })).toBeEnabled();
  });

  it('preserves a custom non-preset inactivity interval (e.g. 90 s) without clobbering it on save', async () => {
    seedStores(makeProfile({
      floor_pin_login: false,
      floor_idle_signout_seconds: 90,
      floor_signout_after_send: 0,
      can_configure_floor_login: true,
    }));

    fetchMock
      .mockResolvedValueOnce(jsonResponse({
        data: {
          custom_floor_pin_login: 1,
          custom_floor_idle_signout_seconds: 90,
          custom_floor_signout_after_send: 0,
          custom_floor_device_epoch: 3,
        },
      }))
      .mockResolvedValueOnce(jsonResponse({
        data: {
          custom_floor_pin_login: 1,
          custom_floor_idle_signout_seconds: 90,
          custom_floor_signout_after_send: 0,
          custom_floor_device_epoch: 3,
        },
      }));

    renderSettings();

    const idleSelect = (await screen.findByLabelText('Lock after inactivity')) as HTMLSelectElement;
    expect(idleSelect.value).toBe('90');
    expect(idleSelect.selectedOptions[0]?.textContent).toContain('90');

    fireEvent.click(screen.getByRole('switch', { name: 'Waiters sign in with a PIN on paired tablets' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));

    await waitFor(() => expect(screen.getByText('Saved')).toBeVisible());
    expect(JSON.parse(fetchMock.mock.calls[0][1].body as string)).toEqual({
      custom_floor_pin_login: 1,
      custom_floor_idle_signout_seconds: 90,
      custom_floor_signout_after_send: 0,
    });
  });

  it('refuses to show Saved and reconciles UI when post-write readback shows Frappe silently reset custom_floor_pin_login', async () => {
    seedStores(makeProfile({
      floor_pin_login: false,
      floor_idle_signout_seconds: 0,
      floor_signout_after_send: 0,
      can_configure_floor_login: true,
    }));

    fetchMock
      .mockResolvedValueOnce(jsonResponse({
        data: {
          custom_floor_pin_login: 0,
          custom_floor_idle_signout_seconds: 0,
          custom_floor_signout_after_send: 0,
          custom_floor_device_epoch: 3,
        },
      }))
      .mockResolvedValueOnce(jsonResponse({
        data: {
          custom_floor_pin_login: 0,
          custom_floor_idle_signout_seconds: 0,
          custom_floor_signout_after_send: 0,
          custom_floor_device_epoch: 3,
        },
      }));

    renderSettings();

    const pinSwitch = await screen.findByRole('switch', { name: 'Waiters sign in with a PIN on paired tablets' });
    fireEvent.click(pinSwitch);
    expect(pinSwitch).toHaveAttribute('aria-checked', 'true');

    fireEvent.click(screen.getByRole('button', { name: 'Save' }));

    await waitFor(() =>
      expect(screen.getByText(OWNER_NOTICE)).toBeVisible(),
    );
    expect(screen.queryByText('Saved')).toBeNull();
    expect(pinSwitch).toHaveAttribute('aria-checked', 'false');
    expect(usePOSStore.getState().posProfile?.floor_pin_login).toBe(false);
    expect(screen.getByRole('button', { name: 'Staff PINs' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Pair this tablet' })).toBeDisabled();
  });

  function seedManager(canConfigureLocks = true, pinLogin = true) {
    seedStores(makeProfile({
      floor_pin_login: pinLogin,
      can_configure_floor_login: false,
      can_configure_floor_locks: canConfigureLocks,
      can_write_pos_profile: true,
      can_unpair_all_tablets: true,
    }), { name: 'manager@example.test', full_name: 'Simon Manager', roles: ['URY Manager'] });
  }

  it('places the policy notice immediately below the disabled PIN switch for a manager', async () => {
    seedManager();
    renderSettings();
    const pin = await screen.findByRole('switch', { name: en.tablet_signin.pin_login_label });
    expect(pin).toBeDisabled();
    const notice = screen.getByText(OWNER_NOTICE);
    expect(notice).toBeVisible();
    expect(pin.parentElement?.nextElementSibling).toBe(notice);
    expect(screen.queryByText(/ask MAX\\MUS chat/i)).toBeNull();
  });

  it('lets a manager save only locks, verifies readback and updates both stores', async () => {
    seedManager();
    const locks = { custom_floor_idle_signout_seconds: 60, custom_floor_signout_after_send: 1 };
    fetchMock
      .mockResolvedValueOnce(jsonResponse({ data: locks }))
      .mockResolvedValueOnce(jsonResponse({ data: {
        ...locks, custom_floor_pin_login: 1, custom_floor_device_epoch: 3,
      } }));
    renderSettings();
    const idle = await screen.findByLabelText('Lock after inactivity');
    const send = screen.getByRole('switch', { name: 'Sign out after sending an order' });
    expect(idle).toBeEnabled();
    expect(send).toBeEnabled();
    const save = screen.getByRole('button', { name: 'Save' });
    expect(save).toBeDisabled();
    fireEvent.change(idle, { target: { value: '60' } });
    fireEvent.click(send);
    expect(save).toBeEnabled();
    fireEvent.click(save);

    expect(await screen.findByText('Saved')).toBeVisible();
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(fetchMock).toHaveBeenNthCalledWith(1, PROFILE_URL, expect.objectContaining({ method: 'PUT' }));
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual(locks);
    expect(fetchMock).toHaveBeenNthCalledWith(2, PROFILE_URL, expect.objectContaining({ method: 'GET' }));
    for (const profile of [usePOSStore.getState().posProfile, useRootStore.getState().posProfile]) {
      expect(profile).toMatchObject({
        floor_pin_login: true, floor_idle_signout_seconds: 60, floor_signout_after_send: 1,
      });
    }
    expect(save).toBeDisabled();
  });

  it.each([[0, 1], [60, 0]])('rejects mismatched lock readback (%i seconds, after send %i)', async (idle, send) => {
    seedManager();
    fetchMock
      .mockResolvedValueOnce(jsonResponse({ data: {} }))
      .mockResolvedValueOnce(jsonResponse({ data: {
        custom_floor_pin_login: 1,
        custom_floor_idle_signout_seconds: idle,
        custom_floor_signout_after_send: send,
      } }));
    renderSettings();
    fireEvent.change(await screen.findByLabelText('Lock after inactivity'), { target: { value: '60' } });
    fireEvent.click(screen.getByRole('switch', { name: 'Sign out after sending an order' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(await screen.findByText(en.tablet_signin.save_failed)).toBeVisible();
    expect(screen.queryByText('Saved')).toBeNull();
    expect(screen.getByLabelText('Lock after inactivity')).toHaveValue(String(idle));
    expect(screen.getByLabelText('Sign out after sending an order')).toHaveAttribute('aria-checked', String(Boolean(send)));
  });

  it('keeps saved PIN sign-in on and reports a lock save error after a manager gets a 403', async () => {
    seedManager();
    fetchMock.mockResolvedValueOnce(jsonResponse({}, 403));
    renderSettings();
    fireEvent.change(await screen.findByLabelText('Lock after inactivity'), { target: { value: '60' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(await screen.findByText(en.tablet_signin.save_failed)).toBeVisible();
    expect(screen.getByLabelText(en.tablet_signin.pin_login_label)).toHaveAttribute('aria-checked', 'true');
    expect(screen.getByLabelText('Lock after inactivity')).toHaveValue('0');
    expect(usePOSStore.getState().posProfile?.floor_pin_login).toBe(true);
  });

  it('omits explicitly denied locks even if the PIN policy is editable', async () => {
    seedStores(makeProfile({ can_configure_floor_locks: false }));
    fetchMock
      .mockResolvedValueOnce(jsonResponse({ data: {} }))
      .mockResolvedValueOnce(jsonResponse({ data: {
        custom_floor_pin_login: 1, custom_floor_idle_signout_seconds: 120, custom_floor_signout_after_send: 1,
      } }));
    renderSettings();
    expect(await screen.findByLabelText('Lock after inactivity')).toBeDisabled();
    expect(screen.getByLabelText('Sign out after sending an order')).toBeDisabled();
    fireEvent.click(screen.getByLabelText(en.tablet_signin.pin_login_label));
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(await screen.findByText('Saved')).toBeVisible();
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual({ custom_floor_pin_login: 1 });
  });

  it('rejects an empty save without issuing a PUT', async () => {
    await expect(saveTabletSignInSettings(PROFILE_NAME, {})).rejects.toThrow();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it.each([true, false])('allows unpairing without edit rights and reflects saved PIN sign-in (%s)', async (pinLogin) => {
    seedManager(false, pinLogin);
    const state = pinLogin ? 'Waiter PIN sign-in stays on.' : 'Waiter PIN sign-in stays off.';
    const device = { custom_floor_pin_login: Number(pinLogin), custom_floor_device_epoch: 3 };
    const unpaired = { ...device, custom_floor_device_epoch: 4 };
    fetchMock
      .mockResolvedValueOnce(jsonResponse({ data: device }))
      .mockResolvedValueOnce(jsonResponse({ data: unpaired }))
      .mockResolvedValueOnce(jsonResponse({ data: unpaired }));

    renderSettings();
    expect(await screen.findByRole('heading', { name: 'Tablet sign-in' })).toBeVisible();
    expect(screen.getByText(/Signs out every paired tablet/i)).toHaveTextContent(state);
    if (!pinLogin) expect(screen.queryByText(/stays on/i)).toBeNull();

    expect(screen.getByRole('switch', { name: 'Waiters sign in with a PIN on paired tablets' })).toBeDisabled();
    expect(screen.getByLabelText('Lock after inactivity')).toBeDisabled();
    expect(screen.getByRole('switch', { name: 'Sign out after sending an order' })).toBeDisabled();
    expect(screen.queryByRole('button', { name: 'Save' })).toBeNull();

    const unpairAllBtn = screen.getByRole('button', { name: 'Unpair all tablets' });
    expect(unpairAllBtn).toBeEnabled();

    // Opening and cancelling sends zero requests.
    fireEvent.click(unpairAllBtn);
    const cancelDialog = await screen.findByRole('dialog');
    expect(cancelDialog).toHaveTextContent(state);
    if (!pinLogin) expect(cancelDialog).not.toHaveTextContent(/stays on/i);
    fireEvent.click(within(cancelDialog).getByRole('button', { name: 'Cancel' }));
    expect(fetchMock).not.toHaveBeenCalled();

    // Confirming reads current epoch, PUTs ONLY { custom_floor_device_epoch: 4 }, and reads back.
    fireEvent.click(unpairAllBtn);
    const confirmDialog = await screen.findByRole('dialog');
    fireEvent.click(within(confirmDialog).getByRole('button', { name: 'Unpair all tablets' }));

    const done = await screen.findByText(/all paired tablets have been unpaired/i);
    expect(done).toBeVisible();
    expect(done).toHaveTextContent(state);
    if (!pinLogin) expect(screen.queryByText(/stays on/i)).toBeNull();

    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(fetchMock.mock.calls[0][0]).toBe(PROFILE_URL);
    expect(fetchMock.mock.calls[0][1].method).toBe('GET');

    const [putUrl, putInit] = fetchMock.mock.calls[1];
    expect(putUrl).toBe(PROFILE_URL);
    expect(putInit.method).toBe('PUT');
    const putBody = JSON.parse(putInit.body as string);
    expect(putBody).toEqual({ custom_floor_device_epoch: 4 });
    expect(Object.keys(putBody)).toEqual(['custom_floor_device_epoch']);
    expect(putBody).not.toHaveProperty('custom_floor_pin_login');

    expect(fetchMock.mock.calls[2][0]).toBe(PROFILE_URL);
    expect(fetchMock.mock.calls[2][1].method).toBe('GET');

    expect(usePOSStore.getState().posProfile).toMatchObject({
      floor_device_epoch: 4,
      floor_pin_login: pinLogin,
    });
  });

  it('reports an error and does not confirm when Unpair all tablets readback fails to increment the epoch', async () => {
    seedStores(makeProfile({
      floor_pin_login: true,
      floor_device_epoch: 3,
      can_configure_floor_login: false,
      can_write_pos_profile: true,
      can_unpair_all_tablets: true,
    }));

    fetchMock
      .mockResolvedValueOnce(jsonResponse({ data: { custom_floor_device_epoch: 3, custom_floor_pin_login: 1 } }))
      .mockResolvedValueOnce(jsonResponse({ data: { custom_floor_device_epoch: 3, custom_floor_pin_login: 1 } }))
      .mockResolvedValueOnce(jsonResponse({ data: { custom_floor_device_epoch: 3, custom_floor_pin_login: 1 } }));

    renderSettings();
    fireEvent.click(await screen.findByRole('button', { name: 'Unpair all tablets' }));
    const confirmDialog = await screen.findByRole('dialog');
    fireEvent.click(within(confirmDialog).getByRole('button', { name: 'Unpair all tablets' }));

    await waitFor(() =>
      expect(screen.getByText(/could not unpair all tablets/i)).toBeVisible(),
    );
    expect(screen.queryByText(/all paired tablets have been unpaired/i)).toBeNull();
  });

  it('disables Staff PINs in BOTH POS Settings and Header avatar menu when floor_pin_login is off and works under central login', async () => {
    vi.stubGlobal('floor_pad', { paired: false, till_open: false, central_login: true });
    seedStores(
      makeProfile({
        floor_pin_login: false,
        can_configure_floor_login: false,
        can_write_pos_profile: true,
        can_unpair_all_tablets: true,
      }),
      { name: 'manager@example.test', full_name: 'Simon Manager', roles: ['URY Manager'] },
    );

    const view = render(
      <MemoryRouter initialEntries={['/settings']}>
        <ApprovalPinProvider>
          <Header />
          <Settings />
        </ApprovalPinProvider>
      </MemoryRouter>,
    );

    // Settings surface: Staff PINs and Pair this tablet are disabled, with zero "POS Profile" jargon.
    const settingsStaffPins = await screen.findByRole('button', { name: 'Staff PINs' });
    expect(settingsStaffPins).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Pair this tablet' })).toBeDisabled();
    expect(view.container.textContent).not.toMatch(/POS Profile/i);

    // Header avatar menu surface: Staff PINs is also disabled and clicking never fetches pin_staff.
    fireEvent.click(screen.getByRole('button', { name: /Simon Manager/i }));
    const allStaffPins = screen.getAllByRole('button', { name: 'Staff PINs' });
    expect(allStaffPins).toHaveLength(2);
    for (const btn of allStaffPins) {
      expect(btn).toBeDisabled();
      fireEvent.click(btn);
    }
    expect(callGet).not.toHaveBeenCalledWith('ury.ury_pos.floor_pin.pin_staff', expect.anything());
    expect(screen.queryByRole('dialog', { name: 'Staff PINs' })).toBeNull();
  });
});

describe('Floor & Tablet sign-in locale parity and jargon-free copy (P3-4)', () => {
  const locales = [
    ['en', en],
    ['fr', fr],
    ['es', es],
    ['ar', ar],
  ] as const;

  const placeholders = (text: string) => (text.match(/\{\{\w+\}\}/g) ?? []).sort().join(',');

  // Forbid Desk/DocType jargon ("POS Profile" and localized equivalents) in floor-staff copy.
  const POS_PROFILE_JARGON =
    /\b(?:Frappe|ERPNext|URY|Desk|permlevel)\b|pos\s*profile|profil\s+(?:de\s+)?(?:pos|pdv|point de vente)|perfil\s+(?:de\s+)?(?:pos|pdv|punto de venta)|ملف(?:ات)?\s+(?:تعريف\s+)?نقط(?:ة|ات)\s+البيع|ملفات\s+نقاط\s+البيع/i;

  it.each(locales)('localizes readiness and both manager refusals in %s', async (lang, catalog) => {
    await initI18n(lang);
    for (const [code, key] of [
      ['URY_FLOOR_PAIR_NO_MANAGER_PIN', 'tablet_signin.need_manager'],
      ['URY_FLOOR_ADMIN_REQUIRES_FULL_SIGNIN', 'tablet_signin.full_account'],
    ]) {
      expect(t(key)).not.toBe(key);
      expect(floorPinError(code, 'pair_tablet')).toBe(t(key));
      expect(floorPinError(code, 'staff_pins')).toBe(t(key));
    }
    for (const section of ['tablet_signin', 'staff_pins', 'pair_tablet'] as const) {
      const strings: Record<string, string> = catalog[section];
      for (const [key, value] of Object.entries(en[section])) {
        expect(strings[key]?.trim()).toBeTruthy();
        expect(placeholders(strings[key])).toEqual(placeholders(value));
        expect(strings[key]).not.toMatch(/System Manager/i);
      }
    }
  });

  it.each(locales)('ships complete tablet_signin and header hint keys with matching placeholders in %s', (_lang, catalog) => {
    const enTablet = (en as Record<string, Record<string, string>>).tablet_signin;
    const catTablet = (catalog as Record<string, Record<string, string>>).tablet_signin;
    expect(enTablet).toBeDefined();
    expect(catTablet).toBeDefined();
    for (const key of ['unpair_all_hint', 'unpair_all_confirm_description', 'unpair_all_done']) {
      expect(catTablet[key + '_off']?.trim()).toBeTruthy();
      expect(catTablet[key + '_off']).not.toBe(catTablet[key]);
    }
    expect(catTablet.owner_only).not.toMatch(/MAX\\MUS/i);
    expect(Object.keys(catTablet).sort()).toEqual(Object.keys(enTablet).sort());
    for (const [key, enVal] of Object.entries(enTablet)) {
      expect(catTablet[key]?.trim(), `tablet_signin.${key}`).toBeTruthy();
      expect(placeholders(catTablet[key])).toBe(placeholders(enVal));
    }
    const header = (catalog as Record<string, Record<string, string>>).header;
    expect(header.staff_pins_disabled_hint?.trim()).toBeTruthy();
  });

  it.each(locales)('contains zero POS Profile jargon across floor_pin, pair_tablet, staff_pins, and tablet_signin in %s', (lang, catalog) => {
    const dict = catalog as Record<string, Record<string, string>>;
    for (const section of ['floor_pin', 'pair_tablet', 'staff_pins', 'tablet_signin']) {
      const entries = dict[section];
      expect(entries, `${lang}.${section} missing`).toBeDefined();
      for (const [key, value] of Object.entries(entries)) {
        expect(value, `${lang}.${section}.${key} contains POS Profile jargon`).not.toMatch(POS_PROFILE_JARGON);
      }
    }
    expect(dict.header.staff_pins_disabled_hint, `${lang}.header.staff_pins_disabled_hint`).not.toMatch(POS_PROFILE_JARGON);
  });
});
